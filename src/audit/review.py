"""A local page for confirming the drafted worksheet rows: make review.

Shows each row's saved App Store page beside the second model's draft, with the
draft's quotes highlighted, and writes my answer straight back into the private
worksheet with confirmed=yes. Serves on 127.0.0.1 only: the worksheets carry app
names. Saving runs the same row validator as screening-import.
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import paths
from .frame import DRAFTED_FIELDS, IMPORT_COLS, row_problems
from .util import read_csv, write_csv

PORT = 8765


def sheets() -> dict[str, Any]:
    from .rejected import worksheet_path as audit_worksheet
    from .screen import blind_path, worksheet_path
    return {"validation": blind_path(), "audit": audit_worksheet(), "routed": worksheet_path()}


def load_rows() -> list[dict[str, Any]]:
    out = []
    for sheet, path in sheets().items():
        for w in read_csv(path):
            out.append({"sheet": sheet, "frame_id": w["frame_id"],
                        "name": w.get("trackName", ""), "url": w.get("app_store_url", ""),
                        "values": {c: w.get(c, "") for c in IMPORT_COLS},
                        "draft_source": w.get("draft_source", ""),
                        "draft_confidence": w.get("draft_confidence", ""),
                        "draft_flags": w.get("draft_flags", ""),
                        "routed_because": w.get("routed_because", ""),
                        "confirmed": w.get("confirmed", "")})
    return out


def page(frame_id: str) -> dict[str, Any]:
    """The saved product page and the draft's per-field evidence. Never fetches."""
    from .labels import AppStoreClient
    from .screen import draft_dir, page_text
    tid = next((r["trackId"] for r in read_csv(paths.ID_MAP) if r["frame_id"] == frame_id), "")
    text, status = "", 0
    if tid:
        try:
            html, status, _ = AppStoreClient(offline=True).product_page(tid)
            text = page_text(html) if status == 200 else ""
        except LookupError:
            status = -1
    rec = draft_dir() / f"{frame_id}.json"
    decision = (json.loads(rec.read_text()).get("decision") or {}) if rec.exists() else {}
    evidence = {f: decision[f] for f in ("free", "english", "ai_feature", "ai_usable_unpaid",
                                         "on_device_claim", "include", "ai_centrality")
                if f in decision}
    return {"status": status, "text": text, "evidence": evidence,
            "exclusion_code": decision.get("exclusion_code", "")}


def save_row(sheet: str, frame_id: str, values: dict[str, str]) -> list[str]:
    """Write my answer into the worksheet and mark it confirmed. Returns problems."""
    path = sheets()[sheet]
    clean = {c: str(values.get(c, "")).strip() for c in IMPORT_COLS}
    for c in DRAFTED_FIELDS:
        clean[c] = clean[c].lower()
    problems = row_problems(clean)
    if problems:
        return problems
    rows = read_csv(path)
    row = next((r for r in rows if r["frame_id"] == frame_id), None)
    if row is None:
        return [f"{frame_id} is not in the {sheet} worksheet"]
    row.update(clean)
    row["confirmed"] = "yes"
    cols = tuple(rows[0]) + (() if "confirmed" in rows[0] else ("confirmed",))
    write_csv(path, rows, cols, sort_key=lambda r: r["frame_id"])
    return []


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        if u.path == "/":
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        elif u.path == "/api/rows":
            self._json(load_rows())
        elif u.path == "/api/page":
            self._json(page(parse_qs(u.query).get("frame_id", [""])[0]))
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/save":
            self._send(404, b"not found", "text/plain")
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        problems = save_row(body.get("sheet", ""), body.get("frame_id", ""), body.get("values", {}))
        self._json({"ok": not problems, "problems": problems})

    def log_message(self, *args: Any) -> None:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.review")
    ap.add_argument("--port", type=int, default=PORT)
    a = ap.parse_args(argv)
    server = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"Review page on http://127.0.0.1:{a.port}  (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Screening Review</title>
<style>
:root{--bg:#f7f7f5;--panel:#fff;--ink:#1d1d1b;--muted:#6b6b66;--line:#e2e1dc;--accent:#2f5d8a;
--hl:#fff1a8;--hl-ink:#1d1d1b;--warn:#a2541b;--warn-bg:#fdf1e6;--ok:#2e7d4f;--bad:#b3362c;--chip:#eef1f5}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--panel:#1d1d1b;--ink:#ecebe6;--muted:#9c9b95;--line:#33322f;
--accent:#8ab4e0;--hl:#5c4f12;--hl-ink:#fff6d6;--warn:#f0a868;--warn-bg:#3a2a1c;--ok:#6fcf97;--bad:#ef8178;--chip:#262b33}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{display:flex;gap:16px;align-items:center;padding:10px 16px;border-bottom:1px solid var(--line);background:var(--panel);position:sticky;top:0;z-index:2;flex-wrap:wrap}
header h1{font-size:15px;margin:0;font-weight:600}
.tabs button,.seg button,.btn{border:1px solid var(--line);background:var(--panel);color:var(--ink);padding:5px 10px;border-radius:6px;cursor:pointer;font:inherit}
.tabs button.on{background:var(--accent);border-color:var(--accent);color:#fff}
.progress{color:var(--muted);margin-left:auto}
main{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(320px,1fr);gap:16px;padding:16px;height:calc(100vh - 52px)}
@media (max-width:860px){main{grid-template-columns:1fr;height:auto}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px;overflow:auto}
.apphead{display:flex;justify-content:space-between;gap:10px;align-items:baseline;margin-bottom:8px}
.apphead h2{margin:0;font-size:17px}
.apphead a{color:var(--accent)}
.meta{color:var(--muted);font-size:12px}
#text{white-space:pre-wrap;font-size:13px;line-height:1.55}
mark{background:var(--hl);color:var(--hl-ink);padding:0 1px;border-radius:2px}
.flag{background:var(--warn-bg);color:var(--warn);border-radius:6px;padding:8px 10px;margin-bottom:10px;font-size:13px}
.field{border-top:1px solid var(--line);padding:9px 0}
.field:first-of-type{border-top:0}
.row{display:flex;justify-content:space-between;align-items:center;gap:8px}
.label{font-weight:600}
.code{color:var(--muted);font-size:12px;margin-left:4px}
.seg{display:flex;gap:4px}
.seg button.on.t{background:var(--ok);border-color:var(--ok);color:#fff}
.seg button.on.f{background:var(--bad);border-color:var(--bad);color:#fff}
.why{color:var(--muted);font-size:12px;margin-top:4px}
.why q{color:var(--ink)}
select,input[type=text]{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:6px;background:var(--panel);color:var(--ink);width:100%}
.actions{display:flex;gap:8px;margin-top:14px;position:sticky;bottom:0;background:var(--panel);padding-top:10px}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff;flex:1}
.err{color:var(--bad);font-size:13px;margin-top:8px}
.done{color:var(--ok);font-weight:600}
.chip{background:var(--chip);border-radius:999px;padding:1px 8px;font-size:12px}
kbd{border:1px solid var(--line);border-radius:4px;padding:0 4px;font-size:11px}
</style>
</head>
<body>
<header>
  <h1>Screening review</h1>
  <div class="tabs" id="tabs"></div>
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
const FIELDS = [["confirm_free","Free","I1","free"],["confirm_english","English","I2","english"],
  ["confirm_ai_feature","AI feature","I3","ai_feature"],["confirm_ai_usable_unpaid","Usable unpaid","I4","ai_usable_unpaid"],
  ["confirm_on_device_claim","On-device claim","§4.3","on_device_claim"],["confirm_include","Include","","include"]];
const SHEETS = [["all","All"],["validation","Validation 40"],["audit","Audit 60"],["routed","Routed"]];
let rows = [], view = [], i = 0, sheet = "all", cur = null;

const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const reFor = q => new RegExp(q.trim().replace(/[.*+?^${}()|[\]\\]/g,"\\$&").replace(/\s+/g,"\\s+"), "gi");

async function load(){ rows = await (await fetch("/api/rows")).json(); filter(); }
function filter(){
  const todo = document.getElementById("todo").checked;
  view = rows.filter(r => (sheet==="all"||r.sheet===sheet) && (!todo || r.confirmed!=="yes"));
  i = Math.min(i, Math.max(view.length-1,0)); tabs(); show();
}
function tabs(){
  document.getElementById("tabs").innerHTML = SHEETS.map(([k,l]) => {
    const all = rows.filter(r=>k==="all"||r.sheet===k), left = all.filter(r=>r.confirmed!=="yes").length;
    return `<button class="${k===sheet?"on":""}" data-k="${k}">${l} <span class="chip">${left}</span></button>`;}).join(" ");
  document.querySelectorAll("#tabs button").forEach(b => b.onclick = () => {sheet=b.dataset.k; i=0; filter();});
  const done = rows.filter(r=>r.confirmed==="yes").length;
  document.getElementById("progress").textContent = `${done} / ${rows.length} confirmed`;
}
async function show(){
  const r = view[i]; cur = r;
  if(!r){ document.getElementById("name").innerHTML='<span class="done">Nothing left here.</span>';
    document.getElementById("text").textContent=""; document.getElementById("form").innerHTML=""; document.getElementById("sub").textContent=""; return; }
  document.getElementById("name").textContent = r.name || r.frame_id;
  const link = document.getElementById("link"); link.href = r.url; link.style.display = r.url ? "" : "none";
  document.getElementById("sub").textContent = `${r.frame_id} · ${r.sheet} · ${i+1} of ${view.length}` + (r.confirmed==="yes" ? " · confirmed" : "");
  const p = await (await fetch("/api/page?frame_id="+encodeURIComponent(r.frame_id))).json();
  if(cur!==r) return;
  let html = p.text ? esc(p.text) : `<em>No saved product page (HTTP ${p.status}). Open the App Store link; if the app is gone, it is X8.</em>`;
  Object.values(p.evidence).forEach(e => { if(e.quote && e.quote.trim()) html = html.replace(reFor(esc(e.quote)), m => `<mark>${m}</mark>`); });
  document.getElementById("text").innerHTML = html;
  form(r, p);
}
function form(r, p){
  const v = {...r.values}, ev = p.evidence;
  const flags = [r.draft_flags, r.routed_because && !r.draft_source ? r.routed_because : ""].filter(Boolean).join(" · ");
  let h = flags ? `<div class="flag">⚑ ${esc(flags)}</div>` : "";
  if(!r.draft_source) h += p.text
    ? `<div class="flag">No model draft for this row. Fill it in yourself.</div>`
    : `<div class="flag">No saved page and no draft. Open the App Store link: if the app is gone,
       <button class="btn" id="x8">App is gone (X8)</button> records it with today's date and leaves the
       criteria blank, since nobody can judge them.</div>`;
  FIELDS.forEach(([col,label,code,key]) => {
    const e = ev[key];
    h += `<div class="field"><div class="row"><span class="label">${label}<span class="code">${code}</span></span>
      <span class="seg" data-c="${col}"><button class="t ${v[col]==="true"?"on":""}" data-v="true">Yes</button><button class="f ${v[col]==="false"?"on":""}" data-v="false">No</button></span></div>
      ${e ? `<div class="why">${e.quote&&e.quote.trim()?`<q>${esc(e.quote)}</q> — `:""}${esc(e.justification)}</div>` : ""}</div>`;
  });
  const ce = ev.ai_centrality;
  h += `<div class="field"><div class="label">AI centrality <span class="code">§5.1, included apps only</span></div>
    <select id="cen"><option value=""></option><option value="ai_first">ai_first</option><option value="ai_feature">ai_feature</option></select>
    ${ce ? `<div class="why">${ce.quote&&ce.quote.trim()?`<q>${esc(ce.quote)}</q> — `:""}${esc(ce.justification)}</div>`:""}</div>
    <div class="field"><div class="label">Notes <span class="code">X-code when excluded</span></div>
    <input type="text" id="notes" value="${esc(v.screening_notes)}" placeholder="e.g. X3 paid-only AI"></div>
    <div class="actions"><button class="btn" id="prev">← <kbd>k</kbd></button><button class="btn primary" id="ok">Confirm &amp; next <kbd>Enter</kbd></button><button class="btn" id="next"><kbd>j</kbd> →</button></div>
    <div class="err" id="err"></div>`;
  const f = document.getElementById("form"); f.innerHTML = h;
  document.getElementById("cen").value = v.ai_centrality || "";
  f.querySelectorAll(".seg").forEach(s => s.querySelectorAll("button").forEach(b => b.onclick = () => {
    s.querySelectorAll("button").forEach(x=>x.classList.remove("on")); b.classList.add("on");}));
  document.getElementById("ok").onclick = save;
  const x8 = document.getElementById("x8");
  if(x8) x8.onclick = () => {
    f.querySelectorAll(".seg button").forEach(b=>b.classList.remove("on"));
    f.querySelector('.seg[data-c="confirm_include"] button[data-v="false"]').classList.add("on");
    document.getElementById("cen").value = "";
    document.getElementById("notes").value = `X8 delisted (App Store 404, checked ${new Date().toISOString().slice(0,10)})`;
    save();
  };
  document.getElementById("prev").onclick = () => {i=Math.max(0,i-1); show();};
  document.getElementById("next").onclick = () => {i=Math.min(view.length-1,i+1); show();};
}
async function save(){
  const r = cur, values = {};
  document.querySelectorAll(".seg").forEach(s => { const on = s.querySelector("button.on"); values[s.dataset.c] = on ? on.dataset.v : ""; });
  values.ai_centrality = document.getElementById("cen").value;
  values.screening_notes = document.getElementById("notes").value;
  const res = await (await fetch("/api/save",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({sheet:r.sheet, frame_id:r.frame_id, values})})).json();
  if(!res.ok){ document.getElementById("err").textContent = res.problems.join("; "); return; }
  r.values = values; r.confirmed = "yes";
  if(document.getElementById("todo").checked){ filter(); } else { i=Math.min(view.length-1,i+1); tabs(); show(); }
}
document.getElementById("todo").onchange = () => {i=0; filter();};
document.addEventListener("keydown", e => {
  if(e.target.tagName==="INPUT"||e.target.tagName==="SELECT"){ if(e.key==="Enter"){e.preventDefault(); save();} return; }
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
