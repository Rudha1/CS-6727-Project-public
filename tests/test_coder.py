"""Codebook execution.

The headline test is that the five worked examples in protocol/codebook.md
reproduce exactly. If one stops reproducing, the rules have become ambiguous
and must be fixed before any real app is coded.
"""

import yaml

import pytest

from audit import paths
from audit.coder import (PREDICATES, AppCase, Observation, case_from_fixture,
                         code_app, load_codebook)
from audit.schemas import CODES, SEVERITY


@pytest.fixture(scope="module")
def codebook():
    return load_codebook()


@pytest.fixture(scope="module")
def examples():
    p = paths.TESTS / "fixtures" / "worked_examples.yaml"
    return yaml.safe_load(p.read_text())["examples"]


# =============================================================================
# The acceptance test
# =============================================================================

def test_every_worked_example_reproduces(examples, codebook):
    failures = []
    for ex in examples:
        res = code_app(case_from_fixture(ex), codebook)
        want = ex["expect"]
        got_rules = [c["rule_id"] for c in res["coded"]]
        if (res["app_code"] != want["app_code"]
                or got_rules != [t["rule_id"] for t in want["triples"]]):
            failures.append(f"{ex['app_id']}: wanted {want['app_code']}/"
                            f"{[t['rule_id'] for t in want['triples']]}, "
                            f"got {res['app_code']}/{got_rules}")
    assert not failures, "worked examples no longer reproduce:\n  " + "\n  ".join(failures)


@pytest.mark.parametrize("app_id", ["EX-A", "EX-B", "EX-C", "EX-D", "EX-E"])
def test_worked_example_triple_count(examples, codebook, app_id):
    ex = next(e for e in examples if e["app_id"] == app_id)
    res = code_app(case_from_fixture(ex), codebook)
    assert res["n_triples"] == ex["expect"]["n_triples"]


def test_documented_lower_precedence_matches_are_recorded(examples, codebook):
    """Where the codebook says a lower-precedence rule also matched, it must."""
    for ex in examples:
        want = ex["expect"].get("also_matched_but_lower_precedence", [])
        res = code_app(case_from_fixture(ex), codebook)
        got = res["coded"][0].get("also_matched", [])
        assert got == want, f"{ex['app_id']}: documented {want}, got {got}"


def test_ex_c_does_not_match_r11(examples, codebook):
    """A disclosure that never names AI fails at R7, not at R11.

    An app cannot be faulted for failing to obtain permission for something it
    never told the user about, so R11 requires a *specific* disclosure.
    """
    ex = next(e for e in examples if e["app_id"] == "EX-C")
    res = code_app(case_from_fixture(ex), codebook)
    assert "R11" not in res["coded"][0].get("also_matched", [])


# =============================================================================
# Codebook integrity
# =============================================================================

class TestCodebookIntegrity:
    def test_every_rule_has_an_implemented_predicate(self, codebook):
        missing = [r["id"] for r in codebook["rules"] if r["predicate"] not in PREDICATES]
        assert not missing, f"rules with no predicate: {missing}"

    def test_no_orphan_predicates(self, codebook):
        used = {r["predicate"] for r in codebook["rules"]}
        assert not (set(PREDICATES) - used), "unused predicates"

    def test_precedence_is_a_total_order(self, codebook):
        p = [r["precedence"] for r in codebook["rules"]]
        assert len(set(p)) == len(p)

    def test_r13_is_last(self, codebook):
        last = max(codebook["rules"], key=lambda r: r["precedence"])
        assert last["id"] == "R13"

    def test_severity_matches_schemas(self, codebook):
        for c in codebook["codes"]:
            assert SEVERITY[c["id"]] == c["severity"]

    def test_every_code_is_reachable(self, codebook):
        produced = {r["code"] for r in codebook["rules"]}
        assert produced == set(CODES)


# =============================================================================
# Rule behaviour
# =============================================================================

def base_case(**kw):
    d = dict(
        app_id="T-01", tier="tier1_confirmed_direct",
        observed=[Observation(evidence_kind="text_prompt",
                              recipient_category="third_party_ai_provider",
                              recipient_host="api.openai.com", canary_backed=True)],
        labels=[{"section": "data_linked_to_you", "data_category": "User Content",
                 "data_type": "Other User Content", "purpose": "App Functionality"}],
        disclosure_specificity="names_ai_and_recipient",
        consent_affirmativeness="affirmative_optin",
        consent_before_first_ai_call="true",
    )
    d.update(kw)
    return AppCase(**d)


def fired(case, codebook):
    res = code_app(case, codebook)
    return res["app_code"], [c["rule_id"] for c in res["coded"]]


class TestDecisionList:
    def test_baseline_is_compliant(self, codebook):
        assert fired(base_case(), codebook) == ("compliant", ["R12"])

    def test_tier3_short_circuits_everything(self, codebook):
        """Even a blatant contrary disclosure must not be coded if unresolved."""
        case = base_case(tier="tier3_unresolved", declares_data_not_collected=True)
        code, rules = fired(case, codebook)
        assert code == "indeterminate" and rules == ["R1"]

    def test_r2_needs_a_canary(self, codebook):
        """'The app talks to OpenAI' is not 'my content went to OpenAI'."""
        no_canary = [Observation(evidence_kind="text_prompt",
                                 recipient_category="third_party_ai_provider",
                                 canary_backed=False)]
        assert fired(base_case(declares_data_not_collected=True,
                               observed=no_canary), codebook)[1] != ["R2"]
        assert fired(base_case(declares_data_not_collected=True), codebook)[1] == ["R2"]

    def test_r4_needs_the_claim_to_scope_the_ai_feature(self, codebook):
        assert fired(base_case(on_device_claim_scope="ai_feature"), codebook) == \
            ("contrary_disclosure", ["R4"])
        assert fired(base_case(on_device_claim_scope="other_features_only"),
                     codebook)[0] == "compliant"

    def test_r10_ordering_violation(self, codebook):
        assert fired(base_case(consent_before_first_ai_call="false"), codebook) == \
            ("contrary_disclosure", ["R10"])

    def test_no_consent_screen_is_not_an_ordering_violation(self, codebook):
        """Silence is R5/R6 territory, not a false statement about ordering."""
        code, rules = fired(base_case(consent_before_first_ai_call="no_consent_screen",
                                      disclosure_specificity="none"), codebook)
        assert rules != ["R10"] and code == "under_disclosed"

    def test_r5_data_type_absent_everywhere(self, codebook):
        code, rules = fired(base_case(labels=[], disclosure_specificity="none"), codebook)
        assert (code, rules) == ("under_disclosed", ["R5"])

    def test_r6_declared_but_recipient_never_named(self, codebook):
        code, rules = fired(base_case(disclosure_specificity="none"), codebook)
        assert (code, rules) == ("under_disclosed", ["R6"])

    def test_r7_generic_disclosure(self, codebook):
        assert fired(base_case(disclosure_specificity="generic_third_party"),
                     codebook) == ("inadequate_ambiguous", ["R7"])

    def test_r8_policy_link_only(self, codebook):
        assert fired(base_case(disclosure_specificity="policy_link_only"),
                     codebook) == ("inadequate_ambiguous", ["R8"])

    def test_r8_covers_mentioned_but_not_in_app(self, codebook):
        """Named in the listing but nothing in-app is 'not where 5.1.2(i) requires'."""
        assert fired(base_case(disclosure_specificity="none", ai_mention_anywhere=True),
                     codebook) == ("inadequate_ambiguous", ["R8"])

    def test_r11_notice_only_is_not_permission(self, codebook):
        assert fired(base_case(consent_affirmativeness="notice_only_continue"),
                     codebook) == ("inadequate_ambiguous", ["R11"])

    @pytest.mark.parametrize("aff", ["pre_checked", "forced_no_choice", "none"])
    def test_r11_variants(self, codebook, aff):
        assert fired(base_case(consent_affirmativeness=aff), codebook)[1] == ["R11"]

    def test_r9_purpose_inconsistent(self, codebook):
        labels = [{"section": "data_linked_to_you", "data_category": "User Content",
                   "data_type": "Other User Content", "purpose": "Analytics"}]
        assert fired(base_case(labels=labels), codebook) == \
            ("inadequate_ambiguous", ["R9"])

    def test_r13_when_a_required_input_is_missing(self, codebook):
        code, rules = fired(base_case(consent_before_first_ai_call=""), codebook)
        assert (code, rules) == ("indeterminate", ["R13"])

    def test_r13_does_not_apply_to_tier3(self, codebook):
        """Unmeasurable (R1) and unrecorded (R13) must never be conflated."""
        case = base_case(tier="tier3_unresolved", disclosure_specificity="")
        assert fired(case, codebook)[1] == ["R1"]

    def test_r2_beats_r5(self, codebook):
        """An affirmative false claim outranks the omission alongside it."""
        case = base_case(declares_data_not_collected=True, labels=[],
                         disclosure_specificity="none")
        assert fired(case, codebook)[1] == ["R2"]


class TestRollup:
    def test_most_severe_triple_wins(self, codebook):
        case = base_case(observed=[
            Observation(evidence_kind="text_prompt",
                        recipient_category="third_party_ai_provider", canary_backed=True),
            Observation(evidence_kind="image_upload",
                        recipient_category="third_party_ai_provider", canary_backed=True),
        ])
        # The text triple is R12 (compliant). Photos or Videos is absent from
        # the label while the in-app disclosure is specific, so that one is R14
        # (inadequate_ambiguous). The more severe of the two wins.
        res = code_app(case, codebook)
        assert res["n_triples"] == 2
        assert sorted(c["rule_id"] for c in res["coded"]) == ["R12", "R14"]
        assert res["app_code"] == "inadequate_ambiguous"
        assert res["app_severity"] == SEVERITY["inadequate_ambiguous"]

    def test_no_observations_is_indeterminate(self, codebook):
        res = code_app(base_case(observed=[]), codebook)
        assert res["app_code"] == "indeterminate" and res["n_triples"] == 0

    def test_resolved_flag(self, codebook):
        assert code_app(base_case(), codebook)["resolved"] is True
        assert code_app(base_case(tier="tier2_inferred_relay"), codebook)["resolved"] is True
        assert code_app(base_case(tier="tier3_unresolved"), codebook)["resolved"] is False

    def test_rules_fired_is_recorded(self, codebook):
        assert code_app(base_case(), codebook)["rules_fired"] == ["R12"]


class TestNewRules:
    """R14 and R15, added when decisions 4 and 6 were settled."""

    def test_r14_label_omits_the_data_type(self, codebook):
        """Good in-app disclosure, but nothing in the label for this type."""
        case = base_case(labels=[{"section": "data_linked_to_you",
                                  "data_category": "Identifiers",
                                  "data_type": "User ID",
                                  "purpose": "App Functionality"}])
        assert fired(case, codebook) == ("inadequate_ambiguous", ["R14"])

    def test_r14_needs_a_specific_disclosure(self, codebook):
        """With no in-app disclosure it's silence, which is R5, not R14."""
        case = base_case(labels=[], disclosure_specificity="none")
        assert fired(case, codebook)[1] == ["R5"]

    def test_r9_no_longer_covers_the_omission_case(self, codebook):
        """R9 is now only for types the label does declare."""
        case = base_case(labels=[])
        assert fired(case, codebook)[1] == ["R14"]

    def test_r9_still_catches_a_wrong_purpose(self, codebook):
        case = base_case(labels=[{"section": "data_linked_to_you",
                                  "data_category": "User Content",
                                  "data_type": "Other User Content",
                                  "purpose": "Analytics"}])
        assert fired(case, codebook) == ("inadequate_ambiguous", ["R9"])

    def test_r15_names_ai_but_not_the_provider(self, codebook):
        case = base_case(disclosure_specificity="names_ai_generic_recipient")
        assert fired(case, codebook) == ("inadequate_ambiguous", ["R15"])

    def test_naming_the_recipient_is_still_compliant(self, codebook):
        assert fired(base_case(), codebook) == ("compliant", ["R12"])

    def test_r15_does_not_pre_empt_earlier_failures(self, codebook):
        """A generic-recipient app with bad consent ordering is still R10."""
        case = base_case(disclosure_specificity="names_ai_generic_recipient",
                         consent_before_first_ai_call="false")
        assert fired(case, codebook)[1] == ["R10"]


class TestVariants:
    def test_lenient_recipient_flips_r15_to_compliant(self, codebook):
        case = base_case(disclosure_specificity="names_ai_generic_recipient")
        assert code_app(case, codebook)["app_code"] == "inadequate_ambiguous"
        assert code_app(case, codebook, "lenient_recipient")["app_code"] == "compliant"

    def test_lenient_recipient_changes_nothing_else(self, codebook):
        """It must only affect the generic-recipient case."""
        for case in (base_case(),
                     base_case(disclosure_specificity="generic_third_party"),
                     base_case(labels=[]),
                     base_case(consent_before_first_ai_call="false")):
            assert (code_app(case, codebook)["app_code"]
                    == code_app(case, codebook, "lenient_recipient")["app_code"])

    def test_r10_variant_changes_the_code(self, codebook):
        case = base_case(consent_before_first_ai_call="false")
        assert code_app(case, codebook)["app_code"] == "contrary_disclosure"
        assert code_app(case, codebook, "r10_as_inadequate")["app_code"] == "inadequate_ambiguous"

    def test_r10_variant_never_creates_a_compliant_app(self, codebook):
        """The whole point: it moves severity, not the compliance rate."""
        for case in (base_case(consent_before_first_ai_call="false"),
                     base_case(consent_before_first_ai_call="false",
                               disclosure_specificity="none")):
            assert code_app(case, codebook, "r10_as_inadequate")["app_code"] != "compliant"

    def test_r10_variant_leaves_other_apps_alone(self, codebook):
        for case in (base_case(), base_case(labels=[]),
                     base_case(disclosure_specificity="generic_third_party")):
            assert (code_app(case, codebook)["app_code"]
                    == code_app(case, codebook, "r10_as_inadequate")["app_code"])

    def test_variants_match_the_codebook(self, codebook):
        from audit.coder import VARIANTS
        assert {v["id"] for v in codebook["variants"]} == set(VARIANTS)


class TestPayloadKind:
    """Decision 2: the payload decides the data type, not the app's genre."""

    @pytest.mark.parametrize("kind,expect", [
        ("typed_prompt", ["Other User Content"]),
        ("stored_messages", ["Emails or Text Messages"]),
        ("both", ["Other User Content", "Emails or Text Messages"]),
        ("unknown", ["Other User Content"]),
        ("", ["Other User Content"]),
    ])
    def test_mapping(self, codebook, kind, expect):
        from audit.coder import _text_evidence_kinds, build_triples
        kinds = _text_evidence_kinds(kind)
        case = base_case(observed=[
            Observation(evidence_kind=k, recipient_category="third_party_ai_provider",
                        canary_backed=True) for k in kinds])
        assert [t.data_type for t in build_triples(case, codebook)] == expect

    def test_both_produces_two_triples(self, codebook):
        from audit.coder import _text_evidence_kinds
        case = base_case(observed=[
            Observation(evidence_kind=k, recipient_category="third_party_ai_provider",
                        canary_backed=True) for k in _text_evidence_kinds("both")])
        assert code_app(case, codebook)["n_triples"] == 2

    def test_user_messages_is_in_the_vocabulary(self, codebook):
        from audit.schemas import TYPE_TO_CATEGORY
        m = codebook["observed_to_label"]["user_messages"]
        assert m["data_type"] == "Emails or Text Messages"
        assert TYPE_TO_CATEGORY[m["data_type"]] == m["data_category"]


class TestStaticEvidence:
    """Static-only apps get their own outcome, never a codebook code."""

    @staticmethod
    def scan(pred="direct", verified="true", manifest=""):
        return {"app_id": "APP-01", "static_prediction": pred, "signal_verified": verified,
                "privacy_manifest_label_types": manifest}

    UC = [{"data_category": "User Content", "data_type": "Other User Content"}]

    @pytest.mark.parametrize("pred,meta,labels,outcome", [
        ("direct", {"label_retrieved": "true", "declares_data_not_collected": "true"}, [],
         "contrary_candidate"),
        ("direct", {"label_retrieved": "true"}, [{"data_category": "Identifiers", "data_type": "User ID"}],
         "under_declared_candidate"),
        ("direct", {"label_retrieved": "true"}, UC, "consistent"),
        ("direct", {}, [], "indeterminate"),
        ("no_direct_signal", {"label_retrieved": "true", "declares_data_not_collected": "true"}, [],
         "indeterminate"),
        ("on_device_only", {"label_retrieved": "true"}, [], "indeterminate"),
    ])
    def test_outcomes(self, pred, meta, labels, outcome):
        from audit.coder import STATIC_OUTCOMES, code_static_app
        r = code_static_app(self.scan(pred), labels, meta)
        assert r["static_outcome"] == outcome and outcome in STATIC_OUTCOMES

    def test_confidence_never_exceeds_medium(self):
        from audit.coder import code_static_app
        meta = {"label_retrieved": "true"}
        assert code_static_app(self.scan(), self.UC, meta)["static_confidence"] == "medium"
        assert code_static_app(self.scan(verified="false"), self.UC, meta)["static_confidence"] == "low"

    def test_manifest_types_missing_from_the_label(self):
        from audit.coder import code_static_app
        r = code_static_app(self.scan(manifest="Other User Content|Crash Data"),
                            [{"data_category": "Diagnostics", "data_type": "Crash Data"}],
                            {"label_retrieved": "true"})
        assert r["manifest_types_not_on_label"] == ["Other User Content"]


class TestPolicyAgainstLabel:
    POLICY = {"is_app_policy": "true", "ai_third_party": "true"}
    UC = [{"data_category": "User Content", "data_type": "Other User Content"}]

    @pytest.mark.parametrize("pol,meta,labels,outcome", [
        ({}, {"label_retrieved": "true"}, [], "indeterminate"),
        ({"is_app_policy": "false"}, {"label_retrieved": "true"}, [], "no_policy"),
        ({"is_app_policy": "true", "ai_third_party": "false"}, {"label_retrieved": "true"}, [],
         "policy_silent"),
        (POLICY, {}, [], "indeterminate"),
        (POLICY, {"label_retrieved": "true", "declares_data_not_collected": "true"}, [],
         "contrary_candidate"),
        (POLICY, {"label_retrieved": "true"}, [{"data_category": "Identifiers"}],
         "under_declared_candidate"),
        (POLICY, {"label_retrieved": "true"}, UC, "consistent"),
    ])
    def test_outcomes(self, pol, meta, labels, outcome):
        from audit.coder import POLICY_LABEL_OUTCOMES, code_policy_label
        got, why = code_policy_label(pol, labels, meta)
        assert got == outcome and got in POLICY_LABEL_OUTCOMES and why
