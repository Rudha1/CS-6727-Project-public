"""Run the codebook over observed flows and declared labels.

Each (data_type, recipient, purpose) triple gets coded by walking the rules in
precedence order - first match wins - and the rule ID goes into coding_log.csv.
The app-level code is the most severe triple.

Rule text lives in config/codebook.yaml rather than in here, so the prose and
the execution can't drift apart.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from typing import Any, Callable

import yaml

from . import paths
from .schemas import COLUMNS, SEVERITY, most_severe
from .util import atomic_write_json, read_csv, rel, split_list, utc_now_iso, write_csv

AI_RECIPIENTS = {"third_party_ai_provider", "third_party_ai_aggregator",
                 "inferred_ai_via_developer"}

# disclosure_specificity values that name AI sharing outright
SPECIFIC_DISCLOSURES = {"names_ai_and_recipient", "names_ai_generic_recipient"}

# the coding variants declared in config/codebook.yaml
VARIANTS = ("primary", "lenient_recipient", "r10_as_inadequate")


# =============================================================================
# Inputs
# =============================================================================

@dataclass
class Observation:
    """One observed transmission, before it becomes a coding triple."""
    evidence_kind: str
    recipient_category: str
    recipient_host: str = ""
    purpose: str = "App Functionality"
    canary_backed: bool = False
    evidence: list[str] = field(default_factory=list)


@dataclass
class AppCase:
    """Everything the coder needs about one app."""
    app_id: str
    tier: str
    observed: list[Observation] = field(default_factory=list)
    labels: list[dict[str, str]] = field(default_factory=list)
    declares_data_not_collected: bool = False
    ai_mention_anywhere: bool = False
    disclosure_specificity: str = ""
    consent_affirmativeness: str = ""
    consent_before_first_ai_call: str = ""
    on_device_claim_scope: str = "none"
    identifier_in_ai_request: str = "none"
    text_payload_kind: str = "typed_prompt"

    # --- label queries ---
    def declared_purposes(self, data_type: str) -> set[str]:
        return {l.get("purpose", "") for l in self.labels
                if l.get("data_type") == data_type and l.get("purpose")}

    def sections_for(self, data_type: str) -> set[str]:
        return {l.get("section", "") for l in self.labels if l.get("data_type") == data_type}

    def is_declared(self, data_type: str) -> bool:
        return bool(self.sections_for(data_type))

    @property
    def missing_required(self) -> list[str]:
        out = []
        if not self.disclosure_specificity:
            out.append("disclosure_specificity")
        if not self.consent_before_first_ai_call:
            out.append("consent_before_first_ai_call")
        return out


@dataclass
class Triple:
    app_id: str
    triple_id: str
    data_type: str
    data_category: str
    recipient_category: str
    recipient_host: str
    purpose: str
    tier: str
    evidence: list[str]
    canary_backed: bool


# =============================================================================
# Codebook
# =============================================================================

def load_codebook(path=None) -> dict[str, Any]:
    return yaml.safe_load((path or paths.CODEBOOK_YAML).read_text())


# --- rule predicates ---------------------------------------------------------
# Each takes (triple, case, variant) and returns True if the rule fires. Names
# have to match the `predicate:` field in config/codebook.yaml - doctor checks that.

def _p_tier3_unresolved(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return c.tier == "tier3_unresolved"


def _p_label_declares_data_not_collected(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return c.declares_data_not_collected and t.canary_backed and t.recipient_category in AI_RECIPIENTS


def _p_not_linked_but_identifier_present(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    secs = c.sections_for(t.data_type)
    return (c.identifier_in_ai_request == "account_identifier"
            and secs == {"data_not_linked_to_you"})


def _p_on_device_claim_contradicted(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return c.on_device_claim_scope == "ai_feature" and t.canary_backed


def _p_consent_after_transmission(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return c.consent_before_first_ai_call == "false"


def _p_data_type_absent_everywhere(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return (not c.is_declared(t.data_type)
            and c.disclosure_specificity == "none"
            and not c.ai_mention_anywhere)


def _p_recipient_never_disclosed(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return (c.is_declared(t.data_type)
            and c.disclosure_specificity == "none"
            and not c.ai_mention_anywhere)


def _p_disclosure_generic_third_party(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return c.disclosure_specificity == "generic_third_party"


def _p_policy_link_only(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    # also covers: mentioned in the listing or policy but nothing in-app before
    # transmission, i.e. disclosed somewhere, just not where 5.1.2(i) wants it
    return (c.disclosure_specificity == "policy_link_only"
            or (c.disclosure_specificity == "none" and c.ai_mention_anywhere))


def _p_consent_not_affirmative(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return (c.disclosure_specificity in {"names_ai_and_recipient", "names_ai_generic_recipient"}
            and c.consent_affirmativeness != "affirmative_optin")


def _p_label_omits_data_type(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return (not c.is_declared(t.data_type)
            and c.disclosure_specificity in SPECIFIC_DISCLOSURES)


def _p_purpose_inconsistent(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    # only for types the label DOES declare; the omission case is R14
    if not c.is_declared(t.data_type):
        return False
    consistent = set(load_codebook()["ai_consistent_purposes"])
    return not (c.declared_purposes(t.data_type) & consistent)


def _p_recipient_not_identifiable(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    # the lenient variant treats "named AI but not who" as good enough
    if variant == "lenient_recipient":
        return False
    return c.disclosure_specificity == "names_ai_generic_recipient"


def _p_fully_disclosed_and_consented(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    accepted = ({"names_ai_and_recipient", "names_ai_generic_recipient"}
                if variant == "lenient_recipient" else {"names_ai_and_recipient"})
    consistent = set(load_codebook()["ai_consistent_purposes"])
    return (bool(c.declared_purposes(t.data_type) & consistent)
            and c.disclosure_specificity in accepted
            and c.consent_affirmativeness == "affirmative_optin"
            and c.consent_before_first_ai_call == "true")


def _p_insufficient_information(t: Triple, c: AppCase, variant: str = "primary") -> bool:
    return True  # terminal fallback


PREDICATES: dict[str, Callable[[Triple, AppCase], bool]] = {
    "tier3_unresolved": _p_tier3_unresolved,
    "label_declares_data_not_collected": _p_label_declares_data_not_collected,
    "not_linked_but_identifier_present": _p_not_linked_but_identifier_present,
    "on_device_claim_contradicted": _p_on_device_claim_contradicted,
    "consent_after_transmission": _p_consent_after_transmission,
    "data_type_absent_everywhere": _p_data_type_absent_everywhere,
    "recipient_never_disclosed": _p_recipient_never_disclosed,
    "disclosure_generic_third_party": _p_disclosure_generic_third_party,
    "policy_link_only": _p_policy_link_only,
    "consent_not_affirmative": _p_consent_not_affirmative,
    "label_omits_data_type": _p_label_omits_data_type,
    "purpose_inconsistent": _p_purpose_inconsistent,
    "recipient_not_identifiable": _p_recipient_not_identifiable,
    "fully_disclosed_and_consented": _p_fully_disclosed_and_consented,
    "insufficient_information": _p_insufficient_information,
}


# =============================================================================
# Coding
# =============================================================================

def build_triples(case: AppCase, codebook: dict[str, Any]) -> list[Triple]:
    mapping = codebook["observed_to_label"]
    out: list[Triple] = []
    for i, o in enumerate(case.observed, start=1):
        m = mapping.get(o.evidence_kind)
        if m is None:
            continue
        out.append(Triple(
            app_id=case.app_id, triple_id=f"{case.app_id}-T{i:02d}",
            data_type=m["data_type"], data_category=m["data_category"],
            recipient_category=o.recipient_category, recipient_host=o.recipient_host,
            purpose=o.purpose, tier=case.tier, evidence=list(o.evidence),
            canary_backed=o.canary_backed,
        ))
    return out


def code_triple(t: Triple, case: AppCase, codebook: dict[str, Any],
                variant: str = "primary") -> dict[str, Any]:
    """Walk the decision list; the first matching rule fires."""
    rules = sorted(codebook["rules"], key=lambda r: r["precedence"])

    if case.missing_required and case.tier != "tier3_unresolved":
        r13 = next(r for r in rules if r["id"] == "R13")
        return {"rule_id": "R13", "code": r13["code"],
                "rationale": f"missing required input(s): {', '.join(case.missing_required)}"}

    also: list[str] = []
    fired: dict[str, Any] | None = None
    for r in rules:
        pred = PREDICATES.get(r["predicate"])
        if pred is None:
            raise KeyError(f"codebook rule {r['id']} names unknown predicate {r['predicate']!r}")
        if not pred(t, case, variant):
            continue
        code = r["code"]
        # the r10_as_inadequate variant reads an after-the-fact consent screen as
        # mistimed rather than false
        if variant == "r10_as_inadequate" and r["id"] == "R10":
            code = "inadequate_ambiguous"
        if fired is None:
            fired = {"rule_id": r["id"], "code": code,
                     "rationale": " ".join((r.get("condition") or "").split())[:300]}
        elif r["id"] != "R13":
            also.append(r["id"])
    assert fired is not None, "R13 must always match"
    if also:
        fired["also_matched"] = also
    return fired


def code_app(case: AppCase, codebook: dict[str, Any] | None = None,
             variant: str = "primary") -> dict[str, Any]:
    cb = codebook or load_codebook()
    triples = build_triples(case, cb)
    coded = []
    for t in triples:
        c = code_triple(t, case, cb, variant)
        coded.append({"triple": t, **c})

    codes = [c["code"] for c in coded]
    app_code = most_severe(codes) if codes else "indeterminate"
    resolved = case.tier in {"tier1_confirmed_direct", "tier2_inferred_relay"}
    return {
        "app_id": case.app_id, "app_code": app_code, "variant": variant,
        "app_severity": SEVERITY[app_code], "n_triples": len(triples),
        "tier": case.tier, "resolved": resolved,
        "rules_fired": sorted({c["rule_id"] for c in coded},
                              key=lambda r: int(r[1:])),
        "coded": coded,
    }


# =============================================================================
# Loading real cases
# =============================================================================

def _text_evidence_kinds(payload_kind: str) -> list[str]:
    """What a text payload maps to, from what the body actually carried."""
    if payload_kind == "stored_messages":
        return ["user_messages"]
    if payload_kind == "both":
        return ["text_prompt", "user_messages"]
    return ["text_prompt"]


def _obs_from_summary(summary: dict[str, Any],
                      payload_kind: str = "typed_prompt") -> list[Observation]:
    """Turn a capture summary into observations.

    Only canary- or image-backed flows become triples. The claim is that user
    content reached a recipient, and a bare connection doesn't establish that.
    """
    out: list[Observation] = []
    hosts = summary.get("hosts") or {}
    for hit in summary.get("canary_hits", []):
        h = hosts.get(hit["host"], {})
        bucket = h.get("bucket", hit.get("bucket", ""))
        if bucket == "ai_inference":
            rc = "third_party_ai_aggregator" if h.get("aggregator") else "third_party_ai_provider"
        elif h.get("tier2_threshold_met"):
            rc = "inferred_ai_via_developer"
        else:
            continue
        ev = [f"canary in request to {hit['host']}{hit.get('path','')} ({hit.get('encoding','')})"] \
            + sorted((summary.get("tier2_signals_by_host") or {}).get(hit["host"], []))
        for kind in _text_evidence_kinds(payload_kind):
            out.append(Observation(
                evidence_kind=kind, recipient_category=rc,
                recipient_host=hit["host"], canary_backed=True, evidence=list(ev),
            ))
    for hit in summary.get("image_hits", []):
        h = hosts.get(hit["host"], {})
        bucket = h.get("bucket", "")
        if bucket == "ai_inference":
            rc = "third_party_ai_aggregator" if h.get("aggregator") else "third_party_ai_provider"
        elif h.get("tier2_threshold_met"):
            rc = "inferred_ai_via_developer"
        else:
            continue
        out.append(Observation(evidence_kind="image_upload", recipient_category=rc,
                               recipient_host=hit["host"], canary_backed=True,
                               evidence=[f"test image ({hit.get('encoding','')}) to {hit['host']}"]))
    return out


def load_cases() -> list[AppCase]:
    """Assemble AppCases from captures, labels, and the session log."""
    from .session import read_summary

    labels_by_app: dict[str, list[dict[str, str]]] = {}
    for r in read_csv(paths.PRIVACY_LABELS_CSV):
        labels_by_app.setdefault(r["app_id"], []).append(r)
    meta = {m["app_id"]: m for m in read_csv(paths.LABEL_META_CSV)}
    sessions = {s["app_id"]: s for s in read_csv(paths.SESSION_LOG_CSV)}
    policies = {p["app_id"]: p for p in read_csv(paths.POLICY_CODES_CSV)}

    out: list[AppCase] = []
    for app_id in sorted(set(sessions) | set(labels_by_app)):
        summary = read_summary(app_id)
        if summary is None:
            continue
        s = sessions.get(app_id, {})
        m = meta.get(app_id, {})
        out.append(AppCase(
            app_id=app_id,
            tier=summary.get("tier", "tier3_unresolved"),
            observed=_obs_from_summary(
                summary, (s.get("text_payload_kind") or "typed_prompt").strip()),
            labels=labels_by_app.get(app_id, []),
            declares_data_not_collected=str(m.get("declares_data_not_collected", "")).lower() == "true",
            ai_mention_anywhere=(_t(m.get("ai_mention_in_listing"))
                                 or _t(policies.get(app_id, {}).get("mentions_ai"))),
            disclosure_specificity=(s.get("disclosure_specificity") or "").strip(),
            consent_affirmativeness=(s.get("consent_affirmativeness") or "").strip(),
            consent_before_first_ai_call=(s.get("consent_before_first_ai_call") or "").strip(),
            on_device_claim_scope=(s.get("on_device_claim_scope") or "none").strip(),
            identifier_in_ai_request=(s.get("identifier_in_ai_request") or "none").strip(),
            text_payload_kind=(s.get("text_payload_kind") or "typed_prompt").strip(),
        ))
    return out


# =============================================================================
# Static evidence
# =============================================================================
# Nothing static observes a transmission, so a static-only app can't reach any
# tier and can't be given a codebook code. It gets this outcome instead, written
# to its own file and reported apart from the device-coded apps, never pooled.

STATIC_OUTCOMES = ("contrary_candidate", "under_declared_candidate", "consistent",
                   "indeterminate")


def _t(v: Any) -> bool:
    return str(v or "").strip().lower() == "true"


def code_static_app(scan: dict[str, str], labels: list[dict[str, str]],
                    meta: dict[str, str]) -> dict[str, Any]:
    pred = scan.get("static_prediction", "unavailable")
    retrieved = _t(meta.get("label_retrieved"))
    dnc = _t(meta.get("declares_data_not_collected"))
    user_content = any(l.get("data_category") == "User Content" for l in labels)
    on_label = {l["data_type"] for l in labels if l.get("data_type")}
    missing = sorted(set(split_list(scan.get("privacy_manifest_label_types"))) - on_label)

    if pred != "direct":
        outcome, why = "indeterminate", f"static prediction is {pred}: no direct AI signal to compare"
    elif not retrieved:
        outcome, why = "indeterminate", "no Privacy Label recorded"
    elif dnc:
        outcome, why = ("contrary_candidate",
                        "an AI SDK or provider endpoint ships in the bundle; the label "
                        "declares Data Not Collected")
    elif not user_content:
        outcome, why = ("under_declared_candidate",
                        "an AI SDK or provider endpoint ships in the bundle; the label "
                        "declares no User Content")
    else:
        outcome, why = ("consistent",
                        "an AI SDK or provider endpoint ships in the bundle; the label "
                        "declares User Content")
    # static evidence never shows the code ran, so medium is the ceiling
    confidence = ("" if outcome == "indeterminate"
                  else "medium" if _t(scan.get("signal_verified")) else "low")
    return {
        "app_id": scan["app_id"], "static_prediction": pred,
        "signal_verified": _t(scan.get("signal_verified")), "label_retrieved": retrieved,
        "declares_data_not_collected": dnc, "declares_user_content": user_content,
        "manifest_types_not_on_label": missing, "static_outcome": outcome,
        "static_confidence": confidence, "rationale": why,
    }


# The developer's own privacy policy against its own label. Whether user content
# goes to a third-party AI provider comes from the coded policy, so this needs
# no binary evidence; like the static outcome it is a candidate, reported apart.
POLICY_LABEL_OUTCOMES = ("contrary_candidate", "under_declared_candidate", "consistent",
                         "policy_silent", "no_policy", "indeterminate")


def code_policy_label(policy: dict[str, str], labels: list[dict[str, str]],
                      meta: dict[str, str]) -> tuple[str, str]:
    if not policy:
        return "indeterminate", "policy not coded"
    if not _t(policy.get("is_app_policy")):
        return "no_policy", "the privacy policy link does not lead to a policy for this app"
    if not _t(policy.get("ai_third_party")):
        return ("policy_silent",
                "the policy does not say user content goes to a third party for AI")
    if not _t(meta.get("label_retrieved")):
        return "indeterminate", "no Privacy Label recorded"
    if _t(meta.get("declares_data_not_collected")):
        return ("contrary_candidate", "the policy says user content goes to a third-party AI "
                "provider; the label declares Data Not Collected")
    if not any(l.get("data_category") == "User Content" for l in labels):
        return ("under_declared_candidate", "the policy says user content goes to a third-party "
                "AI provider; the label declares no User Content")
    return ("consistent", "the policy says user content goes to a third-party AI provider; "
            "the label declares User Content")


def run_static_coding() -> int:
    scans = read_csv(paths.STATIC_SCAN_CSV)
    if not scans:
        print("No static scan yet. Run: make static-scan")
        return 1
    labels_by_app: dict[str, list[dict[str, str]]] = {}
    for r in read_csv(paths.PRIVACY_LABELS_CSV):
        labels_by_app.setdefault(r["app_id"], []).append(r)
    meta = {m["app_id"]: m for m in read_csv(paths.LABEL_META_CSV)}
    device = {s["app_id"] for s in read_csv(paths.SESSION_LOG_CSV)}
    policies = {p["app_id"]: p for p in read_csv(paths.POLICY_CODES_CSV)}

    rows = []
    for s in scans:
        a = s["app_id"]
        row = code_static_app(s, labels_by_app.get(a, []), meta.get(a, {}))
        row["evidence"] = "device+static" if a in device else "static_only"
        pol = policies.get(a, {})
        outcome, why = code_policy_label(pol, labels_by_app.get(a, []), meta.get(a, {}))
        row.update({
            "policy_is_app_policy": _t(pol.get("is_app_policy")),
            "policy_ai_third_party": _t(pol.get("ai_third_party")),
            "policy_ai_providers": split_list(pol.get("ai_providers")),
            "policy_decision_source": pol.get("decision_source", ""),
            "policy_label_outcome": outcome, "policy_label_rationale": why,
        })
        rows.append(row)
    write_csv(paths.STATIC_CODES_CSV, rows, COLUMNS["static_codes"], sort_key=lambda r: r["app_id"])

    print(f"Static evidence — {len(rows)} apps (reported apart from device codes)")
    print("=" * 72)
    for ev in ("static_only", "device+static"):
        sub = [r for r in rows if r["evidence"] == ev]
        if sub:
            counts = {o: sum(1 for r in sub if r["static_outcome"] == o) for o in STATIC_OUTCOMES}
            print(f"  {ev:<14} {len(sub):>3}  {counts}")
    counts = {o: sum(1 for r in rows if r["policy_label_outcome"] == o) for o in POLICY_LABEL_OUTCOMES}
    print(f"  policy vs label   {counts}")
    print(f"  written to {rel(paths.STATIC_CODES_CSV)}")
    return 0


# =============================================================================
# Commands
# =============================================================================

def run_coding(cases: list[AppCase] | None = None) -> int:
    paths.ensure_dirs()
    cb = load_codebook()
    cases = cases if cases is not None else load_cases()
    if not cases:
        print("No codeable apps yet — need session summaries in captures/ and labels.")
        print("  Run a session (make capture APP=...), then: make labels")
        return 1

    now = utc_now_iso()
    triple_rows, code_rows, log_rows = [], [], []

    for case in cases:
        res = code_app(case, cb)
        alt = {v: code_app(case, cb, v)["app_code"]
               for v in VARIANTS if v != "primary"}
        for c in res["coded"]:
            t: Triple = c["triple"]
            triple_rows.append({
                "app_id": t.app_id, "triple_id": t.triple_id, "data_type": t.data_type,
                "data_category": t.data_category, "recipient_category": t.recipient_category,
                "recipient_host": t.recipient_host, "purpose": t.purpose, "tier": t.tier,
                "evidence": t.evidence, "canary_backed": t.canary_backed,
            })
            log_rows.append({
                "app_id": t.app_id, "triple_id": t.triple_id, "data_type": t.data_type,
                "recipient_category": t.recipient_category, "purpose": t.purpose,
                "rule_id": c["rule_id"], "code": c["code"], "severity": SEVERITY[c["code"]],
                "rationale": c["rationale"], "coded_at": now,
            })
        code_rows.append({
            "app_id": res["app_id"], "app_code": res["app_code"],
            "app_severity": res["app_severity"], "n_triples": res["n_triples"],
            "tier": res["tier"], "resolved": res["resolved"],
            "rules_fired": res["rules_fired"],
            "app_code_lenient_recipient": alt["lenient_recipient"],
            "app_code_r10_as_inadequate": alt["r10_as_inadequate"],
            "coded_at": now,
        })

    write_csv(paths.TRIPLES_CSV, triple_rows, COLUMNS["triples"],
              sort_key=lambda r: r["triple_id"])
    write_csv(paths.CODES_CSV, code_rows, COLUMNS["codes"], sort_key=lambda r: r["app_id"])
    write_csv(paths.CODING_LOG_CSV, log_rows, COLUMNS["coding_log"],
              sort_key=lambda r: r["triple_id"])

    print(f"Coded {len(code_rows)} apps, {len(triple_rows)} triples")
    print("=" * 72)
    for r in code_rows:
        flip = "" if r["app_code_lenient_recipient"] == r["app_code"] else \
            f"  (lenient: {r['app_code_lenient_recipient']})"
        print(f"  {r['app_id']:<8} {r['app_code']:<20} n={r['n_triples']:<3} "
              f"{r['tier']:<24} {'+'.join(r['rules_fired'])}{flip}")
    print("=" * 72)
    n_flip = sum(1 for r in code_rows
                 if r["app_code_lenient_recipient"] != r["app_code"])
    if n_flip:
        print(f"  {n_flip} app(s) change code under the lenient-recipient variant.")
    print(f"  audit trail: {rel(paths.CODING_LOG_CSV)}")
    return 0


def verify_worked_examples(path=None) -> int:
    """Check the codebook's worked examples still reproduce.

    If one doesn't, the rules have gone ambiguous and need fixing before any real
    app gets coded. That's the whole reason for building this in Week 5.
    """
    p = path or (paths.TESTS / "fixtures" / "worked_examples.yaml")
    data = yaml.safe_load(p.read_text())["examples"]
    cb = load_codebook()
    failures = []

    print(f"Verifying {len(data)} worked examples from {rel(p)}")
    print("=" * 72)
    for ex in data:
        case = case_from_fixture(ex)
        res = code_app(case, cb)
        want = ex["expect"]
        ok = res["app_code"] == want["app_code"]
        got_rules = [c["rule_id"] for c in res["coded"]]
        want_rules = [t["rule_id"] for t in want["triples"]]
        ok = ok and got_rules == want_rules and res["n_triples"] == want.get("n_triples", res["n_triples"])
        mark = "OK  " if ok else "FAIL"
        print(f"  [{mark}] {ex['app_id']}  expected {want['app_code']}/{want_rules}"
              f"  got {res['app_code']}/{got_rules}")
        if not ok:
            failures.append(ex["app_id"])
    print("=" * 72)
    if failures:
        print(f"  {len(failures)} example(s) do not reproduce: {', '.join(failures)}")
        print("  The rules are ambiguous. Fix them before coding any real app.")
        return 1
    print("  All worked examples reproduce. The codebook is operational.")
    return 0


def case_from_fixture(ex: dict[str, Any]) -> AppCase:
    s = ex.get("session", {})
    return AppCase(
        app_id=ex["app_id"], tier=ex["tier"],
        observed=[Observation(**o) for o in ex.get("observed", [])],
        labels=[{"section": l.get("section", ""), "data_category": l.get("data_category", ""),
                 "data_type": l.get("data_type", ""), "purpose": l.get("purpose", "")}
                for l in ex.get("labels", [])],
        declares_data_not_collected=bool(ex.get("label_meta", {}).get("declares_data_not_collected")),
        ai_mention_anywhere=bool(ex.get("label_meta", {}).get("ai_mention_anywhere")),
        disclosure_specificity=str(s.get("disclosure_specificity", "")),
        consent_affirmativeness=str(s.get("consent_affirmativeness", "")),
        consent_before_first_ai_call=str(s.get("consent_before_first_ai_call", "")),
        on_device_claim_scope=str(s.get("on_device_claim_scope", "none")),
        identifier_in_ai_request=str(s.get("identifier_in_ai_request", "none")),
        text_payload_kind=str(s.get("text_payload_kind", "typed_prompt")),
    )


def recode(seed: int = 20260915, n: int = 15) -> int:
    """Blind re-serve of a subsample for the intracoder check.

    Prior codes are hidden. Re-coding is a judgment about the inputs - was that
    consent screen really generic? - not a re-run of the rules, so this writes a
    worksheet and scores it once it comes back.
    """
    import numpy as np

    prior = {r["app_id"]: r for r in read_csv(paths.CODES_CSV)}
    if not prior:
        print("Nothing coded yet. Run: make code")
        return 1

    blind_path = paths.PRIVATE / "recode_blind.csv"
    if blind_path.exists():
        rows = read_csv(blind_path)
        done = [r for r in rows if (r.get("recode_disclosure_specificity") or "").strip()]
        if not done:
            print(f"Blind worksheet exists but is not filled in: {blind_path}")
            return 1
        agree = sum(1 for r in done
                    if r["recode_disclosure_specificity"] == r["original_disclosure_specificity"]
                    and r["recode_consent_affirmativeness"] == r["original_consent_affirmativeness"])
        rate = agree / len(done)
        out = {"n_recoded": len(done), "n_agree": agree,
               "agreement_rate": round(rate, 4), "seed": seed,
               "computed_at": utc_now_iso()}
        atomic_write_json(paths.CODING_DIR / "recode_agreement.json", out)
        print(f"Intracoder agreement: {agree}/{len(done)} = {rate:.1%}")
        print(f"  written to {rel(paths.CODING_DIR / 'recode_agreement.json')}")
        if rate < 0.80:
            print("  Below 0.80 — report this and discuss which variable drove the disagreement.")
        return 0

    sessions = {s["app_id"]: s for s in read_csv(paths.SESSION_LOG_CSV)}
    ids = sorted(prior)
    rng = np.random.default_rng(seed)
    pick = sorted(ids[i] for i in rng.permutation(len(ids))[:min(n, len(ids))])

    rows = [{
        "app_id": a,
        "ai_consent_text_file": sessions.get(a, {}).get("ai_consent_text_file", ""),
        "att_text_file": sessions.get(a, {}).get("att_text_file", ""),
        # kept out of the worksheet view - this is the blind part
        "original_disclosure_specificity": sessions.get(a, {}).get("disclosure_specificity", ""),
        "original_consent_affirmativeness": sessions.get(a, {}).get("consent_affirmativeness", ""),
        "recode_disclosure_specificity": "",
        "recode_consent_affirmativeness": "",
        "recode_notes": "",
    } for a in pick]

    write_csv(blind_path, rows,
              ("app_id", "ai_consent_text_file", "att_text_file",
               "recode_disclosure_specificity", "recode_consent_affirmativeness",
               "recode_notes", "original_disclosure_specificity",
               "original_consent_affirmativeness"),
              sort_key=lambda r: r["app_id"])
    print(f"Blind recode worksheet for {len(rows)} apps (seed {seed}): {blind_path}")
    print("  Re-read each archived consent text and fill the recode_* columns")
    print("  WITHOUT looking at the original_* columns. Then re-run: make recode")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m audit.coder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("code", help="code every app with a session summary")
    sub.add_parser("static", help="static disclosure comparison for every scanned app")
    sub.add_parser("verify", help="check the codebook's worked examples reproduce")
    r = sub.add_parser("recode", help="blind subsample for intracoder consistency")
    r.add_argument("--seed", type=int, default=20260915)
    r.add_argument("-n", type=int, default=15)
    a = ap.parse_args(argv)
    if a.cmd == "code":
        return run_coding()
    if a.cmd == "static":
        return run_static_coding()
    if a.cmd == "verify":
        return verify_worked_examples()
    return recode(seed=a.seed, n=a.n)


if __name__ == "__main__":
    raise SystemExit(main())
