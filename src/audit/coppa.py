"""COPPA sign-off for the sampled candidates: make coppa-review, then make coppa-import.

In screening the model drafted, from each app's App Store page, which FTC
child-directed factors the page shows, each with a quote. The review page shows
the saved page beside that draft and records my determination in
private/coppa_worksheet.csv. coppa-import copies it into
data/sample/coppa_review.csv without the quotes, which name the app.
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import paths
from .review import PAGE as SCREENING_PAGE
from .schemas import COLUMNS
from .util import read_csv, rel, utc_now_iso, write_csv

PORT = 8767
DETERMINATIONS = ("child_directed", "not_child_directed", "unclear")
DRAFT_MAP = {"likely_child_directed": "child_directed", "not_child_directed": "not_child_directed",
             "unclear": "unclear"}
WORKSHEET_COLS = ("app_id", "frame_id", "app_name", "draft", "draft_model", "n_factors_drafted",
                  "determination", "confirmed", "confirmed_at", "note")


def worksheet_path():
    return paths.PRIVATE / "coppa_worksheet.csv"


def draft_record(frame_id: str) -> tuple[dict[str, Any] | None, str]:
    """The screening classifier's child-directed draft, else the drafter's."""
    for d in ("screening_llm", "screening_drafts"):
        p = paths.PRIVATE / d / f"{frame_id}.json"
        if p.exists():
            rec = json.loads(p.read_text())
            cd = (rec.get("decision") or {}).get("child_directed")
            if cd:
                return cd, rec.get("model", "")
    return None, ""


def build_worksheet() -> list[dict[str, str]]:
    """One row per sampled candidate. Rows I have confirmed are kept as they are."""
    old = {r["app_id"]: r for r in read_csv(worksheet_path())}
    names = {r["frame_id"]: r.get("trackName", "") for r in read_csv(paths.ID_MAP)}
    rows = []
    for s in read_csv(paths.SAMPLE_CSV):
        if str(s.get("coppa_candidate")).lower() != "true":
            continue
        if old.get(s["app_id"], {}).get("confirmed") == "yes":
            rows.append(old[s["app_id"]])
            continue
        cd, model = draft_record(s["frame_id"])
        draft = DRAFT_MAP.get((cd or {}).get("draft", ""), "")
        rows.append({"app_id": s["app_id"], "frame_id": s["frame_id"],
                     "app_name": names.get(s["frame_id"], ""), "draft": draft, "draft_model": model,
                     "n_factors_drafted": len((cd or {}).get("indicators", [])),
                     "determination": draft, "confirmed": "", "confirmed_at": "", "note": ""})
    write_csv(worksheet_path(), rows, WORKSHEET_COLS, sort_key=lambda r: r["app_id"])
    return rows


def page(app_id: str) -> dict[str, Any]:
    """The saved product page and the draft. Never fetches."""
    from .labels import AppStoreClient
    from .screen import page_text
    row = next((r for r in read_csv(worksheet_path()) if r["app_id"] == app_id), {})
    tid = next((r["trackId"] for r in read_csv(paths.ID_MAP) if r["frame_id"] == row.get("frame_id")), "")
    text, url = "", ""
    if tid:
        try:
            html, status, _ = AppStoreClient(offline=True).product_page(tid)
            text = page_text(html) if status == 200 else ""
        except LookupError:
            pass
        url = next((r.get("trackViewUrl", "") for r in read_csv(paths.ID_MAP) if r["trackId"] == tid), "")
    cd, _ = draft_record(row.get("frame_id", ""))
    return {"text": text, "url": url, "draft": cd or {}}


def save_row(app_id: str, determination: str, note: str) -> list[str]:
    if determination not in DETERMINATIONS:
        return [f"determination must be one of {', '.join(DETERMINATIONS)}"]
    rows = read_csv(worksheet_path())
    row = next((r for r in rows if r["app_id"] == app_id), None)
    if row is None:
        return [f"{app_id} is not in the worksheet"]
    row.update(determination=determination, note=note.strip(), confirmed="yes",
               confirmed_at=utc_now_iso())
    write_csv(worksheet_path(), rows, WORKSHEET_COLS, sort_key=lambda r: r["app_id"])
    return []


def write_review() -> int:
    rows = []
    for w in read_csv(worksheet_path()):
        done = w.get("confirmed") == "yes"
        rows.append({
            "app_id": w["app_id"], "draft": w["draft"], "draft_model": w["draft_model"],
            "n_factors_drafted": w["n_factors_drafted"],
            "determination": w["determination"] if done else "",
            "decision_source": ("" if not done else
                                "llm+human" if w["determination"] == w["draft"] else "human"),
            "confirmed_at": w["confirmed_at"] if done else "",
        })
    write_csv(paths.COPPA_REVIEW_CSV, rows, COLUMNS["coppa_review"], sort_key=lambda r: r["app_id"])
    left = sum(1 for r in rows if not r["decision_source"])
    print(f"  {rel(paths.COPPA_REVIEW_CSV)}: {len(rows) - left} determined, {left} left")
    return 0


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any) -> None:
        self._send(200, json.dumps(obj).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        if u.path == "/":
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        elif u.path == "/api/rows":
            self._json(read_csv(worksheet_path()))
        elif u.path == "/api/page":
            self._json(page(parse_qs(u.query).get("app_id", [""])[0]))
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/save":
            self._send(404, b"not found", "text/plain")
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        problems = save_row(body.get("app_id", ""), body.get("determination", ""), body.get("note", ""))
        self._json({"ok": not problems, "problems": problems})

    def log_message(self, *args: Any) -> None:
        pass


def serve(port: int) -> int:
    rows = build_worksheet()
    print(f"  {len(rows)} candidates in {rel(worksheet_path())}")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"COPPA review on http://127.0.0.1:{port}  (Ctrl-C to stop, then make coppa-import)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.coppa")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="refresh the worksheet and serve the review page")
    s.add_argument("--port", type=int, default=PORT)
    sub.add_parser("import", help="copy my determinations into data/sample/coppa_review.csv")
    a = ap.parse_args(argv)
    return serve(a.port) if a.cmd == "serve" else write_review()


STYLE = SCREENING_PAGE.split("<style>", 1)[1].split("</style>", 1)[0]

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>COPPA Review</title>
<style>""" + STYLE + r"""
.choice{display:flex;flex-direction:column;gap:6px;margin-top:8px}
.choice button{text-align:left}
.choice button.on{background:var(--accent);border-color:var(--accent);color:#fff}
</style>
</head>
<body>
<header>
  <h1>COPPA review</h1>
  <label class="meta"><input type="checkbox" id="todo" checked> unconfirmed only</label>
  <span class="progress" id="progress"></span>
</header>
<main>
  <section class="panel">
    <div class="apphead"><h2 id="name">Loading…</h2><a id="link" target="_blank" rel="noopener">App Store ↗</a></div>
    <div class="meta" id="sub"></div>
    <div id="text"></div>
  </section>
  <section class="panel" id="form"></section>
</main>
<script>
const CHOICES = [["child_directed","Child-directed"],["not_child_directed","Not child-directed"],
  ["unclear","Unclear from the page"]];
let rows = [], view = [], i = 0, cur = null;
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const reFor = q => new RegExp(q.trim().replace(/[.*+?^${}()|[\]\\]/g,"\\$&").replace(/\s+/g,"\\s+"), "gi");

async function load(){ rows = await (await fetch("/api/rows")).json(); filter(); }
function filter(){
  const todo = document.getElementById("todo").checked;
  view = rows.filter(r => !todo || r.confirmed!=="yes");
  i = Math.min(i, Math.max(view.length-1,0));
  document.getElementById("progress").textContent = `${rows.filter(r=>r.confirmed==="yes").length} / ${rows.length} confirmed`;
  show();
}
async function show(){
  const r = view[i]; cur = r;
  if(!r){ document.getElementById("name").innerHTML='<span class="done">Nothing left. Stop the server, then make coppa-import.</span>';
    ["text","form","sub"].forEach(id => document.getElementById(id).innerHTML=""); return; }
  document.getElementById("name").textContent = r.app_name || r.app_id;
  const p = await (await fetch("/api/page?app_id="+encodeURIComponent(r.app_id))).json();
  if(cur!==r) return;
  const link = document.getElementById("link"); link.href = p.url; link.style.display = p.url ? "" : "none";
  document.getElementById("sub").textContent = `${r.app_id} · draft by ${r.draft_model || "none"} · ${i+1} of ${view.length}` +
    (r.confirmed==="yes" ? " · confirmed" : "");
  let html = p.text ? esc(p.text) : "<em>No saved product page. Open the App Store link.</em>";
  (p.draft.indicators||[]).forEach(x => { if(x.quote && x.quote.trim()) html = html.replace(reFor(esc(x.quote)), m => `<mark>${m}</mark>`); });
  document.getElementById("text").innerHTML = html;
  const d = p.draft;
  let h = `<div class="field"><div class="label">Model draft: ${esc(r.draft || "none")}</div>
    <div class="why">${esc(d.reasoning || "")}</div></div>
    <div class="field"><div class="label">FTC factors it saw on the page</div>` +
    ((d.indicators||[]).length ? d.indicators.map(x => `<div class="why">${esc(x.factor)}: <q>${esc(x.quote)}</q></div>`).join("")
                               : `<div class="why">None.</div>`) + `</div>
    <div class="field"><div class="label">Your determination</div><div class="choice">` +
    CHOICES.map(([k,l]) => `<button class="btn ${r.determination===k?"on":""}" data-v="${k}">${l}</button>`).join("") + `</div></div>
    <div class="field"><div class="label">Note</div><input type="text" id="note" value="${esc(r.note)}"></div>
    <div class="actions"><button class="btn" id="prev">← <kbd>k</kbd></button><button class="btn primary" id="ok">Confirm &amp; next <kbd>Enter</kbd></button><button class="btn" id="next"><kbd>j</kbd> →</button></div>
    <div class="err" id="err"></div>`;
  const f = document.getElementById("form"); f.innerHTML = h;
  f.querySelectorAll(".choice button").forEach(b => b.onclick = () => {
    f.querySelectorAll(".choice button").forEach(x=>x.classList.remove("on")); b.classList.add("on");});
  document.getElementById("ok").onclick = save;
  document.getElementById("prev").onclick = () => {i=Math.max(0,i-1); show();};
  document.getElementById("next").onclick = () => {i=Math.min(view.length-1,i+1); show();};
}
async function save(){
  const r = cur, on = document.querySelector(".choice button.on");
  const body = {app_id:r.app_id, determination: on ? on.dataset.v : "", note: document.getElementById("note").value};
  const res = await (await fetch("/api/save",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify(body)})).json();
  if(!res.ok){ document.getElementById("err").textContent = res.problems.join("; "); return; }
  Object.assign(r, {determination: body.determination, note: body.note, confirmed:"yes"});
  if(document.getElementById("todo").checked){ filter(); } else { i=Math.min(view.length-1,i+1); filter(); }
}
document.getElementById("todo").onchange = () => {i=0; filter();};
document.addEventListener("keydown", e => {
  if(e.target.tagName==="INPUT" && e.target.type==="text"){ if(e.key==="Enter"){e.preventDefault(); save();} return; }
  if(e.key==="Enter"){e.preventDefault(); save();}
  if(e.key==="j"){i=Math.min(view.length-1,i+1); show();}
  if(e.key==="k"){i=Math.max(0,i-1); show();}
});
load();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
