"""Privacy policies: archive each sampled app's policy, then code it for AI disclosure.

fetch   follows the privacy policy link on each app's App Store page and saves
        what came back in private/policies/APP-xx/, with the URL and the fetch
        time. data/policies/policy_fetch.csv records the outcome without the
        URL, since the URL names the app. A re-fetch adds a new snapshot; the
        latest one is what gets coded.
code    has an LLM code the latest snapshot for what it says about AI. Every
        judgment carries a quote, checked against the archived text, and every
        raw response is kept in private/policy_llm/ so a re-run replays it. All
        rows go to private/policy_worksheet.csv for me to confirm.
import  copies my confirmations from the worksheet into policy_codes.csv.

The committed codes carry no quotes: a policy quote usually names the app.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import os
from typing import Any, Literal

import requests
import yaml
from bs4 import BeautifulSoup
from pydantic import BaseModel, ValidationError

from . import paths
from .labels import AppStoreClient, _find_policy_url
from .schemas import COLUMNS
from .screen import quote_on_page
from .util import atomic_write_json, read_csv, rel, sha256_text, utc_now_iso, write_csv

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Safari/605.1.15")
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
GDOC = re.compile(r"https://docs\.google\.com/document/d/([\w-]+)")
NOTION = re.compile(r"notion\.(?:so|site|com)/\S*?([0-9a-f]{32})")
MIN_WORDS = 300


def policy_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "noscript", "svg", "template"]):
        t.decompose()
    return (soup.body or soup).get_text("\n", strip=True)


def latest(app_id: str) -> dict | None:
    """The most recent archived fetch for an app, with its text."""
    d = paths.POLICIES / app_id
    metas = sorted(d.glob("*.json")) if d.exists() else []
    if not metas:
        return None
    meta = json.loads(metas[-1].read_text())
    txt = d / meta["text_file"]
    meta["text"] = txt.read_text(encoding="utf-8") if txt.exists() else ""
    return meta


def render(url: str) -> str:
    """The page's DOM after its scripts ran, from headless Chrome."""
    if not CHROME.exists():
        return ""
    with tempfile.TemporaryDirectory() as prof:
        try:
            out = subprocess.run([str(CHROME), "--headless=new", "--disable-gpu", "--no-first-run",
                                  f"--user-data-dir={prof}", "--virtual-time-budget=15000",
                                  "--dump-dom", url], capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            return ""
    return out.stdout.decode("utf-8", errors="replace")


def notion_text(raw: dict, page_id: str) -> str:
    blocks = raw["recordMap"]["block"]
    lines: list[str] = []

    def walk(bid: str, top: bool) -> None:
        b = blocks.get(bid, {}).get("value", {})
        v = b.get("value", b)
        lines.append("".join(x[0] for x in v.get("properties", {}).get("title", [])))
        if top or v.get("type") != "page":
            for c in v.get("content", []):
                walk(c, False)

    walk(page_id, True)
    return "\n".join(x for x in lines if x.strip())


def fetch_notion(page_id: str, session: requests.Session) -> tuple[bytes, str]:
    pid = f"{page_id[:8]}-{page_id[8:12]}-{page_id[12:16]}-{page_id[16:20]}-{page_id[20:]}"
    r = session.post("https://www.notion.so/api/v3/loadPageChunk", timeout=30,
                     json={"pageId": pid, "limit": 500, "cursor": {"stack": []},
                           "chunkNumber": 0, "verticalColumns": False})
    r.raise_for_status()
    return r.content, notion_text(r.json(), pid)


def fetch_one(app_id: str, url: str, session: requests.Session, published: str = "") -> dict:
    """Plain HTTP first. A Google Doc is fetched as its text export and a Notion
    page through Notion's public page endpoint; any other page that yields under
    MIN_WORDS is rendered in headless Chrome, and the longer text kept."""
    stamp = datetime.now(timezone.utc)
    stem = stamp.strftime("%Y%m%dT%H%M%SZ")
    d = paths.POLICIES / app_id
    d.mkdir(parents=True, exist_ok=True)
    meta = {"app_id": app_id, "url": url, "fetched_at": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fetch_method": "http", "final_url": "", "http_status": "", "content_type": "",
            "raw_file": "", "raw_sha256": "", "text_file": f"{stem}.txt", "note": "",
            "published_url": published or url}
    if published:
        meta["note"] = "published link failed; fetched from another address on the same site"
    notion = NOTION.search(url)
    if notion:
        try:
            raw, text = fetch_notion(notion.group(1), session)
        except (requests.RequestException, KeyError, ValueError) as e:
            raw, text = b"", ""
            meta["note"] = f"notion fetch failed: {type(e).__name__}"
        if raw:
            (d / f"{stem}.json.raw").write_bytes(raw)
            meta.update(fetch_method="notion_api", http_status=200, content_type="application/json",
                        raw_file=f"{stem}.json.raw", raw_sha256=hashlib.sha256(raw).hexdigest())
        (d / meta["text_file"]).write_text(text, encoding="utf-8")
        atomic_write_json(d / f"{stem}.json", meta)
        meta["text"] = text
        return meta
    gdoc = GDOC.match(url)
    get = f"https://docs.google.com/document/d/{gdoc.group(1)}/export?format=txt" if gdoc else url
    text, ext = "", "html"
    try:
        r = session.get(get, timeout=30, allow_redirects=True)
    except requests.RequestException as e:
        meta["note"] = f"http failed: {type(e).__name__}"
    else:
        ct = r.headers.get("content-type", "").split(";")[0].strip()
        ext = "pdf" if "pdf" in ct else "txt" if gdoc else "html"
        (d / f"{stem}.{ext}").write_bytes(r.content)
        meta.update(final_url=r.url, http_status=r.status_code, content_type=ct,
                    raw_file=f"{stem}.{ext}", raw_sha256=hashlib.sha256(r.content).hexdigest(),
                    fetch_method="gdoc_export" if gdoc else "http")
        body = r.content.decode(r.encoding if "charset" in r.headers.get("content-type", "")
                                else "utf-8", errors="replace")
        if ext == "pdf":
            meta["note"] = "PDF: text not extracted"
        else:
            text = body.strip() if gdoc else policy_text(body)
    if ext != "pdf" and len(text.split()) < MIN_WORDS:
        dom = render(url)
        rendered = policy_text(dom) if dom else ""
        if len(rendered.split()) > len(text.split()):
            (d / f"{stem}.rendered.html").write_text(dom, encoding="utf-8")
            meta["note"] = "; ".join(x for x in (meta["note"], f"http gave {len(text.split())} words") if x)
            meta.update(fetch_method="headless_chrome", raw_file=f"{stem}.rendered.html",
                        raw_sha256=sha256_text(dom))
            text = rendered
    (d / meta["text_file"]).write_text(text, encoding="utf-8")
    atomic_write_json(d / f"{stem}.json", meta)
    meta["text"] = text
    return meta


def fetch_row(meta: dict) -> dict:
    text = meta.get("text", "")
    return {
        "app_id": meta["app_id"], "fetched_at": meta["fetched_at"],
        "fetch_method": meta["fetch_method"], "http_status": meta["http_status"],
        "content_type": meta["content_type"], "n_words": len(text.split()),
        "text_sha256": sha256_text(text) if text else "", "note": meta["note"],
    }


def run_fetch(refetch: bool = False, only: str = "", url: str = "") -> int:
    paths.ensure_dirs()
    sample = read_csv(paths.SAMPLE_CSV)
    tids = {r["frame_id"]: r["trackId"] for r in read_csv(paths.ID_MAP)}
    store = AppStoreClient()
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})

    rows = []
    for s in sample:
        app_id = s["app_id"]
        meta = None if refetch or app_id == only else latest(app_id)
        if meta is None:
            html, status, _ = store.product_page(tids[s["frame_id"]])
            found = _find_policy_url(BeautifulSoup(html, "lxml")) if status == 200 else ""
            if not found:
                rows.append({"app_id": app_id, "note": "no policy link on the product page"})
                print(f"  {app_id}  no policy link")
                continue
            if app_id == only and url:
                meta = fetch_one(app_id, url, session, published=found)
            else:
                meta = fetch_one(app_id, found, session)
        row = fetch_row(meta)
        rows.append(row)
        print(f"  {app_id}  {row['http_status'] or '-':>3}  {row['n_words']:>6} words"
              + (f"  {row['note']}" if row["note"] else ""))
    write_csv(paths.POLICY_FETCH_CSV, rows, COLUMNS["policy_fetch"], sort_key=lambda r: r["app_id"])
    print(f"  written to {rel(paths.POLICY_FETCH_CSV)}")
    return 0


# =============================================================================
# Coding
# =============================================================================

PROMPT_VERSION = 1
PROVIDERS = ("openai", "google", "anthropic", "meta", "microsoft", "amazon", "mistral",
             "deepseek", "xai", "other")
FIELDS = ("is_app_policy", "mentions_ai", "ai_third_party", "ai_providers")
HUMAN_SOURCES = ("llm+human", "human")


class Judgement(BaseModel):
    value: bool
    quote: str
    justification: str


class ProviderMention(BaseModel):
    provider: Literal[PROVIDERS]  # type: ignore[valid-type]
    name_as_written: str
    quote: str


class PolicyCoding(BaseModel):
    is_app_policy: Judgement
    mentions_ai: Judgement
    ai_third_party: Judgement
    ai_providers: list[ProviderMention]
    confidence: Literal["high", "medium", "low"]


SYSTEM = """You code the privacy policy of one iOS app for a research study on whether AI apps disclose that user content goes to third-party AI providers. You are given the app's name, its developer as listed on the App Store, and the text of the page the app's privacy policy link leads to. Code only what this text says. Do not use anything you know about the app, its developer or any provider from elsewhere.

Every judgment needs a quote: one contiguous span copied character for character from the policy text, with no ellipses, no paraphrase and no joining of separate passages. If a judgment rests on the text saying nothing, leave the quote empty and say so in the justification.

Fields:
- is_app_policy: true if the text is a privacy policy that covers this app or its developer. False for an error page, a parked or for-sale domain, a page with no privacy policy on it, or a policy belonging to a different company. When it is false, set mentions_ai and ai_third_party to false and leave ai_providers empty.
- mentions_ai: true if the policy says the app processes what the user enters, uploads or says with artificial intelligence, machine learning, a language model or generative AI. Product marketing elsewhere on the page does not count; it has to be in the policy.
- ai_third_party: true if the policy says user content (prompts, messages, text, files, images, audio) is sent to, shared with or processed by a third party to provide AI features. A general statement that data is shared with service providers counts only if it says those providers process user content for AI.
- ai_providers: every third-party AI provider the policy names as receiving or processing user content, each with the provider, the name as written and a quote. Use "other" for a provider not in the list. Empty if none is named. A company named only for sign-in, analytics, advertising, payments or hosting is not an AI provider here.
- confidence: high if the text settles every field; medium if one field needed interpretation; low if the text is ambiguous or contradicts itself on mentions_ai or ai_third_party."""


def load_config() -> dict[str, Any]:
    return yaml.safe_load(paths.POLICY_YAML.read_text())["coder"]


def llm_dir():
    return paths.PRIVATE / "policy_llm"


def worksheet_path():
    return paths.PRIVATE / "policy_worksheet.csv"


def prompt_sha() -> str:
    schema = json.dumps(PolicyCoding.model_json_schema(), sort_keys=True)
    return sha256_text("\n".join((str(PROMPT_VERSION), SYSTEM, schema)))[:16]


def classify(client: Any, app: str, developer: str, text: str, cfg: dict[str, Any]) -> dict[str, Any]:
    content = (f"<app>{app}</app>\n<developer>{developer}</developer>\n\n"
               f"<policy_text>\n{text}\n</policy_text>")
    try:
        resp = client.messages.parse(
            model=cfg["model"], max_tokens=cfg["max_tokens"],
            output_config={"effort": cfg["effort"]},
            system=SYSTEM, messages=[{"role": "user", "content": content}],
            output_format=PolicyCoding,
        )
    except (ValidationError, ValueError) as e:
        return {"decision": None, "error": f"unparseable output: {str(e)[:200]}"}
    parsed = resp.parsed_output if resp.stop_reason == "end_turn" else None
    usage = getattr(resp, "usage", None)
    return {
        "decision": parsed.model_dump() if parsed is not None else None,
        "error": "" if parsed is not None else f"stop_reason={resp.stop_reason}",
        "stop_reason": resp.stop_reason, "model": resp.model,
        "request_id": getattr(resp, "_request_id", "") or "",
        "input_tokens": getattr(usage, "input_tokens", 0),
        "output_tokens": getattr(usage, "output_tokens", 0),
    }


def quote_failures(d: dict[str, Any], text: str) -> list[str]:
    bad = [f for f in ("is_app_policy", "mentions_ai", "ai_third_party")
           if d[f]["quote"].strip() and not quote_on_page(d[f]["quote"], text)]
    bad += [f"ai_providers:{p['provider']}" for p in d["ai_providers"]
            if not quote_on_page(p["quote"], text)]
    return bad


def draft_values(d: dict[str, Any] | None) -> dict[str, str]:
    if d is None:
        return {"is_app_policy": "false", "mentions_ai": "false",
                "ai_third_party": "false", "ai_providers": ""}
    return {
        "is_app_policy": str(d["is_app_policy"]["value"]).lower(),
        "mentions_ai": str(d["mentions_ai"]["value"]).lower(),
        "ai_third_party": str(d["ai_third_party"]["value"]).lower(),
        "ai_providers": "|".join(sorted({p["provider"] for p in d["ai_providers"]})),
    }


def _evidence(d: dict[str, Any]) -> str:
    out = []
    for f in ("is_app_policy", "mentions_ai", "ai_third_party"):
        q = f'"{d[f]["quote"]}"' if d[f]["quote"].strip() else "(policy silent)"
        out.append(f"{f}={str(d[f]['value']).lower()}: {q} - {d[f]['justification']}")
    out += [f'provider {p["provider"]} ({p["name_as_written"]}): "{p["quote"]}"'
            for p in d["ai_providers"]]
    return "\n".join(out)


def run_code(client: Any = None) -> int:
    cfg = load_config()
    psha = prompt_sha()
    sample = read_csv(paths.SAMPLE_CSV)
    names = {r["frame_id"]: r for r in read_csv(paths.ID_MAP)}
    llm_dir().mkdir(parents=True, exist_ok=True)

    recs: dict[str, dict[str, Any] | None] = {}
    texts: dict[str, str] = {}
    for s in sample:
        app_id = s["app_id"]
        meta = latest(app_id)
        texts[app_id] = (meta or {}).get("text", "")
        if not texts[app_id].strip():
            recs[app_id] = None
            continue
        path = llm_dir() / f"{app_id}.json"
        rec = json.loads(path.read_text()) if path.exists() else None
        same = rec is not None and (rec.get("model") == cfg["model"] and rec.get("prompt_sha") == psha
                                    and rec.get("text_sha") == sha256_text(texts[app_id])
                                    and rec.get("effort") == cfg["effort"])
        recs[app_id] = rec if same else {"todo": True}

    todo = [a for a, r in recs.items() if r and r.get("todo")]
    if todo and client is None:
        if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
            print(f"ANTHROPIC_API_KEY is not set; {len(todo)} policies left uncoded. Put it in .env.")
            return 1
        import anthropic
        client = anthropic.Anthropic(max_retries=4)

    n_fail = 0
    for s in sample:
        app_id = s["app_id"]
        if app_id not in todo:
            continue
        m = names.get(s["frame_id"], {})
        try:
            rec = classify(client, m.get("trackName", ""), m.get("sellerName", ""), texts[app_id], cfg)
        except Exception as e:  # noqa: BLE001 - logged and retried on the next run
            if type(e).__name__ == "AuthenticationError":
                print(f"  API key rejected: {e}")
                return 1
            n_fail += 1
            print(f"  {app_id}  API error, left for the next run: {type(e).__name__}")
            recs[app_id] = None
            continue
        rec.update({
            "app_id": app_id, "model": cfg["model"], "effort": cfg["effort"],
            "max_tokens": cfg["max_tokens"], "prompt_version": PROMPT_VERSION, "prompt_sha": psha,
            "text_sha": sha256_text(texts[app_id]), "coded_at": utc_now_iso(),
            "quote_failures": quote_failures(rec["decision"], texts[app_id]) if rec["decision"] else [],
        })
        atomic_write_json(llm_dir() / f"{app_id}.json", rec)
        recs[app_id] = rec
        print(f"  {app_id}  {draft_values(rec['decision'])}  "
              f"{(rec['decision'] or {}).get('confidence', rec.get('error'))}"
              + (f"  quote check failed: {rec['quote_failures']}" if rec["quote_failures"] else ""))

    _write_worksheet(sample, names, recs)
    write_codes()
    if n_fail:
        print(f"  {n_fail} API failure(s). Re-run; coded policies are replayed, not re-asked.")
    return 1 if n_fail else 0


WORKSHEET_COLS = ("app_id", "app_name", "developer", "policy_text_file", "llm_confidence",
                  "quote_failures", "llm_evidence", "draft_values") + FIELDS + ("confirmed", "note")


def _write_worksheet(sample, names, recs) -> None:
    """One row per app, the LLM's values filled in for me to check. Rows I have
    confirmed are kept as they are."""
    old = {r["app_id"]: r for r in read_csv(worksheet_path())} if worksheet_path().exists() else {}
    rows = []
    for s in sample:
        app_id = s["app_id"]
        if str(old.get(app_id, {}).get("confirmed", "")).strip().lower() == "yes":
            rows.append(old[app_id])
            continue
        rec = recs.get(app_id)
        d = rec.get("decision") if rec else None
        meta = latest(app_id)
        draft = draft_values(d)
        m = names.get(s["frame_id"], {})
        rows.append({
            "app_id": app_id, "app_name": m.get("trackName", ""), "developer": m.get("sellerName", ""),
            "policy_text_file": rel(paths.POLICIES / app_id / meta["text_file"]) if meta else "",
            "llm_confidence": d["confidence"] if d else "",
            "quote_failures": "|".join(rec.get("quote_failures", [])) if rec else "",
            "llm_evidence": _evidence(d) if d else "no policy text was retrieved",
            "draft_values": "|".join(draft[f] for f in FIELDS),
            **draft, "confirmed": "", "note": "",
        })
    write_csv(worksheet_path(), rows, WORKSHEET_COLS, sort_key=lambda r: r["app_id"])
    print(f"  worksheet: {rel(worksheet_path())}  (check each row, set confirmed=yes, then make policy-import)")


def row_problems(w: dict[str, str]) -> list[str]:
    bad = [f"{f} must be true or false" for f in ("is_app_policy", "mentions_ai", "ai_third_party")
           if str(w.get(f, "")).strip().lower() not in ("true", "false")]
    unknown = [p for p in split_providers(w.get("ai_providers", "")) if p not in PROVIDERS]
    if unknown:
        bad.append(f"unknown provider(s) {unknown}; use {', '.join(PROVIDERS)}")
    return bad


def split_providers(v: str) -> list[str]:
    return sorted({p.strip().lower() for p in str(v or "").split("|") if p.strip()})


def write_codes() -> int:
    """policy_codes.csv from the fetch log, the LLM records and my confirmations."""
    fetched = {r["app_id"]: r for r in read_csv(paths.POLICY_FETCH_CSV)}
    sheet = {r["app_id"]: r for r in read_csv(worksheet_path())} if worksheet_path().exists() else {}
    rows, problems = [], []
    for s in read_csv(paths.SAMPLE_CSV):
        app_id = s["app_id"]
        path = llm_dir() / f"{app_id}.json"
        rec = json.loads(path.read_text()) if path.exists() else None
        d = (rec or {}).get("decision")
        w = sheet.get(app_id, {})
        values = draft_values(d)
        source = "llm" if d else ("fetch" if not int(fetched.get(app_id, {}).get("n_words") or 0) else "")
        if str(w.get("confirmed", "")).strip().lower() == "yes":
            p = row_problems(w)
            if p:
                problems.append(f"{app_id}: {'; '.join(p)}")
            else:
                mine = {f: str(w[f]).strip().lower() for f in FIELDS[:3]}
                mine["ai_providers"] = "|".join(split_providers(w.get("ai_providers", "")))
                source = "llm+human" if d and mine == values else "human"
                values = mine
        rows.append({
            "app_id": app_id, **values,
            "decision_source": source,
            "decision_confidence": d["confidence"] if d else "",
            "quote_check": ("fail: " + "|".join(rec["quote_failures"])) if rec and rec.get("quote_failures")
                           else ("pass" if d else ""),
            "model": (rec or {}).get("model", "") if d else "",
            "prompt_sha": (rec or {}).get("prompt_sha", "") if d else "",
            "coded_at": (rec or {}).get("coded_at", "") if d else "",
            "policy_fetched_at": fetched.get(app_id, {}).get("fetched_at", ""),
        })
    write_csv(paths.POLICY_CODES_CSV, rows, COLUMNS["policy_codes"], sort_key=lambda r: r["app_id"])
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["decision_source"] or "uncoded"] = counts.get(r["decision_source"] or "uncoded", 0) + 1
    print(f"  {rel(paths.POLICY_CODES_CSV)}: {dict(sorted(counts.items()))}")
    for p in problems:
        print(f"  NOT IMPORTED  {p}")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="audit.policy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="archive each sampled app's privacy policy")
    f.add_argument("--refetch", action="store_true")
    f.add_argument("--app", default="", help="re-fetch one app")
    f.add_argument("--url", default="", help="with --app: fetch from this address "
                   "instead of a published link that fails")
    sub.add_parser("code", help="LLM-code the latest snapshots; write the worksheet")
    sub.add_parser("import", help="copy confirmed worksheet rows into policy_codes.csv")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        return run_fetch(a.refetch, a.app, a.url)
    if a.cmd == "code":
        return run_code()
    return write_codes()


if __name__ == "__main__":
    raise SystemExit(main())
