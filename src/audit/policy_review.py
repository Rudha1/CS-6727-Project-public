"""A local page for confirming the policy codings: make policy-review.

Shows each archived policy beside the model's coding, its quotes highlighted
and every AI or third-party term tinted so a "no" can be checked by eye, and
writes my answer into private/policy_worksheet.csv with confirmed=yes. Serves
on 127.0.0.1 only: the worksheet and the policies name the apps.
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import paths, policy
from .review import PAGE as SCREENING_PAGE
from .util import read_csv, write_csv

PORT = 8766


def load_rows() -> list[dict[str, Any]]:
    return [{k: w.get(k, "") for k in ("app_id", "app_name", "developer", "llm_confidence",
                                        "quote_failures", "confirmed", "note") + policy.FIELDS}
            for w in read_csv(policy.worksheet_path())]


def page(app_id: str) -> dict[str, Any]:
    meta = policy.latest(app_id) or {}
    rec = policy.llm_dir() / f"{app_id}.json"
    decision = (json.loads(rec.read_text()).get("decision") or {}) if rec.exists() else {}
    return {"text": meta.get("text", ""), "url": meta.get("url", ""),
            "fetch_method": meta.get("fetch_method", ""), "note": meta.get("note", ""),
            "decision": decision}


def save_row(app_id: str, values: dict[str, Any]) -> list[str]:
    clean = {f: str(values.get(f, "")).strip().lower() for f in policy.FIELDS[:3]}
    clean["ai_providers"] = "|".join(policy.split_providers(values.get("ai_providers", "")))
    problems = policy.row_problems(clean)
    if problems:
        return problems
    rows = read_csv(policy.worksheet_path())
    row = next((r for r in rows if r["app_id"] == app_id), None)
    if row is None:
        return [f"{app_id} is not in the worksheet"]
    row.update(clean, confirmed="yes", note=str(values.get("note", "")).strip())
    write_csv(policy.worksheet_path(), rows, policy.WORKSHEET_COLS, sort_key=lambda r: r["app_id"])
    return []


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
            self._json(load_rows())
        elif u.path == "/api/page":
            self._json(page(parse_qs(u.query).get("app_id", [""])[0]))
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/save":
            self._send(404, b"not found", "text/plain")
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        problems = save_row(body.get("app_id", ""), body.get("values", {}))
        self._json({"ok": not problems, "problems": problems})

    def log_message(self, *args: Any) -> None:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.policy_review")
    ap.add_argument("--port", type=int, default=PORT)
    a = ap.parse_args(argv)
    if not policy.worksheet_path().exists():
        print("No worksheet yet. Run: make policy-code")
        return 1
    server = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"Policy review on http://127.0.0.1:{a.port}  (Ctrl-C to stop, then make policy-import)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


STYLE = SCREENING_PAGE.split("<style>", 1)[1].split("</style>", 1)[0]

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Policy Review</title>
<style>""" + STYLE + r"""
mark.term{background:var(--chip);color:var(--ink)}
.prov{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.prov label{border:1px solid var(--line);border-radius:6px;padding:2px 8px;cursor:pointer}
</style>
</head>
<body>
<header>
  <h1>Policy review</h1>
  <label class="meta"><input type="checkbox" id="todo" checked> unconfirmed only</label>
  <span class="progress" id="progress"></span>
</header>
<main>
  <section class="panel">
    <div class="apphead"><h2 id="name">Loading…</h2><a id="link" target="_blank" rel="noopener">Policy ↗</a></div>
    <div class="meta" id="sub"></div>
    <div id="text"></div>
  </section>
  <section class="panel" id="form"></section>
</main>
<script>
const FIELDS = [["is_app_policy","This app's privacy policy"],["mentions_ai","Says the app processes user content with AI"],
  ["ai_third_party","Says user content goes to a third party for AI"]];
const PROVIDERS = ["openai","google","anthropic","meta","microsoft","amazon","mistral","deepseek","xai","other"];
const TERMS = /\b(artificial intelligence|machine learning|large language models?|language models?|generative|A\.?I\.?|LLMs?|GPT[-\w.]*|ChatGPT|OpenAI|Gemini|Google|Anthropic|Claude|Llama|Mistral|DeepSeek|Grok|xAI|Azure|Bedrock|third[- ]part(?:y|ies)|service providers?|sub-?processors?)\b/g;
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
  if(!r){ document.getElementById("name").innerHTML='<span class="done">Nothing left. Stop the server, then make policy-import.</span>';
    ["text","form","sub"].forEach(id => document.getElementById(id).innerHTML=""); return; }
  document.getElementById("name").textContent = r.app_name || r.app_id;
  const p = await (await fetch("/api/page?app_id="+encodeURIComponent(r.app_id))).json();
  if(cur!==r) return;
  const link = document.getElementById("link"); link.href = p.url; link.style.display = p.url ? "" : "none";
  document.getElementById("sub").textContent = `${r.app_id} · ${r.developer} · ${p.fetch_method || "not fetched"}` +
    (p.note ? ` · ${p.note}` : "") + ` · ${i+1} of ${view.length}` + (r.confirmed==="yes" ? " · confirmed" : "");
  const d = p.decision || {};
  let html = esc(p.text);
  const quotes = FIELDS.map(([k]) => d[k] && d[k].quote).concat((d.ai_providers||[]).map(x => x.quote));
  quotes.forEach(q => { if(q && q.trim()) html = html.replace(reFor(esc(q)), m => `<mark>${m}</mark>`); });
  html = p.text ? html.replace(TERMS, m => `<mark class="term">${m}</mark>`)
                : "<em>No policy text was retrieved. Open the link to check.</em>";
  document.getElementById("text").innerHTML = html;
  form(r, d);
}
function form(r, d){
  const flags = [r.quote_failures && `quote not in the text: ${r.quote_failures}`,
                 r.llm_confidence === "low" && "model confidence low"].filter(Boolean).join(" · ");
  let h = flags ? `<div class="flag">⚑ ${esc(flags)}</div>` : "";
  FIELDS.forEach(([k,label]) => {
    const e = d[k];
    h += `<div class="field"><div class="row"><span class="label">${label}</span>
      <span class="seg" data-c="${k}"><button class="t ${r[k]==="true"?"on":""}" data-v="true">Yes</button><button class="f ${r[k]==="false"?"on":""}" data-v="false">No</button></span></div>
      ${e ? `<div class="why">${e.quote&&e.quote.trim()?`<q>${esc(e.quote)}</q> — `:""}${esc(e.justification)}</div>` : ""}</div>`;
  });
  const on = new Set((r.ai_providers||"").split("|").filter(Boolean));
  h += `<div class="field"><div class="label">AI providers named as receiving user content</div><div class="prov">` +
    PROVIDERS.map(x => `<label><input type="checkbox" value="${x}" ${on.has(x)?"checked":""}> ${x}</label>`).join("") + `</div>` +
    (d.ai_providers||[]).map(x => `<div class="why">${esc(x.provider)} (${esc(x.name_as_written)}): <q>${esc(x.quote)}</q></div>`).join("") + `</div>
    <div class="field"><div class="label">Note</div><input type="text" id="note" value="${esc(r.note)}"></div>
    <div class="actions"><button class="btn" id="prev">← <kbd>k</kbd></button><button class="btn primary" id="ok">Confirm &amp; next <kbd>Enter</kbd></button><button class="btn" id="next"><kbd>j</kbd> →</button></div>
    <div class="err" id="err"></div>`;
  const f = document.getElementById("form"); f.innerHTML = h;
  f.querySelectorAll(".seg").forEach(s => s.querySelectorAll("button").forEach(b => b.onclick = () => {
    s.querySelectorAll("button").forEach(x=>x.classList.remove("on")); b.classList.add("on");}));
  document.getElementById("ok").onclick = save;
  document.getElementById("prev").onclick = () => {i=Math.max(0,i-1); show();};
  document.getElementById("next").onclick = () => {i=Math.min(view.length-1,i+1); show();};
}
async function save(){
  const r = cur, values = {};
  document.querySelectorAll(".seg").forEach(s => { const on = s.querySelector("button.on"); values[s.dataset.c] = on ? on.dataset.v : ""; });
  values.ai_providers = [...document.querySelectorAll(".prov input:checked")].map(x => x.value).join("|");
  values.note = document.getElementById("note").value;
  const res = await (await fetch("/api/save",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({app_id:r.app_id, values})})).json();
  if(!res.ok){ document.getElementById("err").textContent = res.problems.join("; "); return; }
  Object.assign(r, values, {confirmed:"yes"});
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
