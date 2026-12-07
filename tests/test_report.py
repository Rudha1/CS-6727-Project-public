"""The pre-registered bounds rule, and that the report never emits one figure alone."""

import math

import pytest

from audit.report import UNRESOLVED_HEADLINE_THRESHOLD, Report, compute_bounds


def codes(n_compliant_resolved, n_other_resolved, n_unresolved):
    out = []
    for i in range(n_compliant_resolved):
        out.append({"app_id": f"C{i}", "app_code": "compliant", "resolved": "true"})
    for i in range(n_other_resolved):
        out.append({"app_id": f"N{i}", "app_code": "under_disclosed", "resolved": "true"})
    for i in range(n_unresolved):
        out.append({"app_id": f"U{i}", "app_code": "indeterminate", "resolved": "false"})
    return out


class TestBounds:
    def test_worked_arithmetic(self):
        """30 compliant, 20 not, 10 unresolved."""
        b = compute_bounds(codes(30, 20, 10))
        assert (b["R"], b["U"], b["C"], b["total"]) == (50, 10, 30, 60)
        assert b["primary"] == pytest.approx(30 / 50)
        assert b["lower"] == pytest.approx(30 / 60)
        assert b["upper"] == pytest.approx(40 / 60)
        assert b["unresolved_rate"] == pytest.approx(10 / 60)

    def test_bounds_always_bracket_the_primary(self):
        for c, o, u in [(30, 20, 10), (1, 59, 0), (0, 10, 50), (25, 25, 10), (5, 5, 5)]:
            b = compute_bounds(codes(c, o, u))
            if b["R"]:
                assert b["lower"] <= b["primary"] <= b["upper"] + 1e-12

    def test_no_unresolved_collapses_the_bounds(self):
        b = compute_bounds(codes(30, 30, 0))
        assert b["lower"] == pytest.approx(b["primary"]) == pytest.approx(b["upper"])
        assert b["unresolved_rate"] == 0.0

    def test_upper_minus_lower_equals_unresolved_rate(self):
        b = compute_bounds(codes(20, 20, 20))
        assert b["upper"] - b["lower"] == pytest.approx(b["unresolved_rate"])

    def test_headline_switches_above_the_threshold(self):
        """Pre-registered: above 30% unresolved, the range becomes the headline."""
        below = compute_bounds(codes(10, 10, 5))      # 5/25 = 20%
        assert below["unresolved_rate"] < UNRESOLVED_HEADLINE_THRESHOLD
        assert below["headline"] == "primary"

        above = compute_bounds(codes(10, 10, 15))     # 15/35 = 42.9%
        assert above["unresolved_rate"] > UNRESOLVED_HEADLINE_THRESHOLD
        assert above["headline"] == "bounded_range"

    def test_exactly_at_threshold_keeps_the_primary_headline(self):
        b = compute_bounds(codes(10, 20, 30 * 10 // 7))  # near 30%
        b30 = compute_bounds(codes(35, 35, 30))          # 30/100 = 30%
        assert b30["unresolved_rate"] == pytest.approx(0.30)
        assert b30["headline"] == "primary"

    def test_all_unresolved(self):
        b = compute_bounds(codes(0, 0, 40))
        assert b["R"] == 0 and math.isnan(b["primary"])
        assert b["lower"] == 0.0 and b["upper"] == 1.0
        assert b["headline"] == "bounded_range"

    def test_empty(self):
        b = compute_bounds([])
        assert b["total"] == 0 and math.isnan(b["primary"])

    def test_tier3_is_never_counted_compliant_in_the_primary(self):
        """A Tier 3 app must not inflate the primary rate."""
        a = compute_bounds(codes(10, 10, 0))
        b = compute_bounds(codes(10, 10, 20))
        assert a["primary"] == pytest.approx(b["primary"])


class TestReportShape:
    def test_builds_without_any_data(self, monkeypatch, tmp_path):
        from audit import paths
        for attr in ("FRAME_CSV", "SCREENING_CSV", "SAMPLE_CSV", "RESERVE_CSV",
                     "STRATA_CSV", "SUBSTITUTIONS_CSV", "PRIVACY_LABELS_CSV",
                     "LABEL_META_CSV", "SESSION_LOG_CSV", "CODES_CSV",
                     "CODING_LOG_CSV", "SEED_TXT"):
            monkeypatch.setattr(paths, attr, tmp_path / f"{attr}.csv")
        text = Report().build()
        assert "# Numbers" in text
        assert "Not yet collected" in text

    def test_compliance_section_never_emits_one_figure_alone(self, monkeypatch, tmp_path):
        """The bounds rule forbids a primary rate without both bounds."""
        from audit import paths
        from audit.util import write_csv
        from audit.schemas import COLUMNS
        rows = [{"app_id": r["app_id"], "app_code": r["app_code"], "app_severity": 0,
                 "n_triples": 1, "tier": "tier1_confirmed_direct" if r["resolved"] == "true"
                 else "tier3_unresolved", "resolved": r["resolved"], "rules_fired": "R12",
                 "coded_at": "2026-09-20T00:00:00Z"} for r in codes(30, 20, 10)]
        p = tmp_path / "codes.csv"
        write_csv(p, rows, COLUMNS["codes"], sort_key=lambda r: r["app_id"])
        monkeypatch.setattr(paths, "CODES_CSV", p)
        text = Report().build()
        assert "Primary" in text
        assert "Lower bound" in text
        assert "Upper bound" in text
        assert "Unresolved rate" in text
        assert "not a confidence interval" in text.lower()


class TestSensitivity:
    """Both pre-registered variants have to be reported beside the primary."""

    @staticmethod
    def rows(n_strict_compliant, n_flips, n_other, n_unresolved):
        out = []
        for i in range(n_strict_compliant):
            out.append({"app_id": f"C{i}", "app_code": "compliant", "resolved": "true",
                        "app_code_lenient_recipient": "compliant",
                        "app_code_r10_as_inadequate": "compliant"})
        for i in range(n_flips):
            out.append({"app_id": f"F{i}", "app_code": "inadequate_ambiguous",
                        "resolved": "true", "app_code_lenient_recipient": "compliant",
                        "app_code_r10_as_inadequate": "inadequate_ambiguous"})
        for i in range(n_other):
            out.append({"app_id": f"N{i}", "app_code": "contrary_disclosure",
                        "resolved": "true",
                        "app_code_lenient_recipient": "contrary_disclosure",
                        "app_code_r10_as_inadequate": "inadequate_ambiguous"})
        for i in range(n_unresolved):
            out.append({"app_id": f"U{i}", "app_code": "indeterminate", "resolved": "false",
                        "app_code_lenient_recipient": "indeterminate",
                        "app_code_r10_as_inadequate": "indeterminate"})
        return out

    def test_lenient_rate_is_at_least_the_strict_rate(self):
        r = self.rows(8, 4, 6, 4)
        strict = compute_bounds(r)
        lenient = compute_bounds(r, "app_code_lenient_recipient")
        assert lenient["primary"] >= strict["primary"]
        assert lenient["C"] == strict["C"] + 4

    def test_r10_variant_does_not_move_the_compliance_rate(self):
        """The decision-1 claim, asserted rather than just written down."""
        r = self.rows(8, 4, 6, 4)
        assert (compute_bounds(r, "app_code_r10_as_inadequate")["C"]
                == compute_bounds(r)["C"])

    def test_bounds_hold_under_the_lenient_variant_too(self):
        b = compute_bounds(self.rows(8, 4, 6, 4), "app_code_lenient_recipient")
        assert b["lower"] <= b["primary"] <= b["upper"] + 1e-12

    def test_falls_back_when_the_column_is_missing(self):
        """Codes written before the variants existed must still compute."""
        plain = [{"app_id": "A", "app_code": "compliant", "resolved": "true"}]
        assert compute_bounds(plain, "app_code_lenient_recipient")["C"] == 1

    def test_report_renders_both_sensitivity_sections(self, monkeypatch, tmp_path):
        from audit import paths
        from audit.schemas import COLUMNS
        from audit.util import write_csv
        rows = [dict(r, app_severity=0, n_triples=1, rules_fired="R12",
                     tier="tier1_confirmed_direct" if r["resolved"] == "true"
                     else "tier3_unresolved", coded_at="2026-09-22T00:00:00Z")
                for r in self.rows(8, 4, 6, 4)]
        p = tmp_path / "codes.csv"
        write_csv(p, rows, COLUMNS["codes"], sort_key=lambda r: r["app_id"])
        monkeypatch.setattr(paths, "CODES_CSV", p)
        text = Report().build()
        assert "Sensitivity analyses" in text
        assert "rule R15" in text
        assert "rule R10" in text
        assert "does not move the compliance rate" in text


def test_policy_section_reports_provenance(tmp_path, monkeypatch):
    from audit import paths
    from audit.util import write_csv
    monkeypatch.setattr(paths, "POLICY_CODES_CSV", tmp_path / "policy_codes.csv")
    monkeypatch.setattr(paths, "STATIC_CODES_CSV", tmp_path / "static_codes.csv")
    cols = ("app_id", "is_app_policy", "mentions_ai", "ai_third_party", "ai_providers",
            "decision_source", "model")
    write_csv(paths.POLICY_CODES_CSV, [
        {"app_id": "APP-01", "is_app_policy": True, "mentions_ai": True, "ai_third_party": True,
         "ai_providers": "openai", "decision_source": "llm+human", "model": "m"},
        {"app_id": "APP-02", "is_app_policy": True, "mentions_ai": False, "ai_third_party": False,
         "ai_providers": "", "decision_source": "llm", "model": "m"},
        {"app_id": "APP-03", "is_app_policy": False, "decision_source": "human"},
    ], cols)
    r = Report()
    r.policy_section()
    text = "\n".join(r.L)
    assert "Of the 1 model codings I confirmed, **1** stood unchanged" in text
    assert "| Policy link leads to a policy for the app | 2 | 3 |" in text
    assert "| ... and names the provider | 1 | 1 |" in text
    assert "1 coding(s) are the model's alone" in text


def test_limitations_pending_without_audit(tmp_path, monkeypatch):
    from audit import paths
    monkeypatch.setattr(paths, "FRAME_DIR", tmp_path)
    text = Report().build()
    assert "Rejected-app audit not scored" in text


def test_limitations_reads_scored_audit(tmp_path, monkeypatch):
    import json
    from audit import paths
    monkeypatch.setattr(paths, "FRAME_DIR", tmp_path)
    (tmp_path / "rejected_audit.json").write_text(json.dumps({
        "seed": 1, "pool_size": 700, "n_screened": 30, "n_false_negative": 4,
        "rate": 4 / 30, "ci95_low": 0.05, "ci95_high": 0.3, "threshold": 0.1,
        "revise_keywords": True}))
    text = Report().build()
    assert "13.3%" in text and "At or above threshold" in text


class TestExpectations:
    """Pre-registered predictions: printed beside actuals, never as results."""

    def test_registration_is_dated_and_frozen(self):
        import yaml
        from audit import paths
        cfg = yaml.safe_load(paths.EXPECTATIONS_YAML.read_text())
        assert cfg["registered"] == "2026-10-20"
        assert cfg["revisable"] is False
        ids = {e["id"] for e in cfg["expectations"]}
        assert ids == {"minutes_per_app", "tier3_rate", "static_agreement",
                       "names_ai_provider", "dnc_while_transmitting", "aggregator_share"}

    @pytest.mark.parametrize("exp,value,surprised", [
        ({"surprise_above": 25}, 26, True),
        ({"surprise_above": 25}, 25, False),
        ({"surprise_below": 0.1, "surprise_above": 0.5}, 0.05, True),
        ({"surprise_below": 0.1, "surprise_above": 0.5}, 0.3, False),
        ({"surprise_below": 0.1, "surprise_above": 0.5}, 0.6, True),
        ({"surprise_if_zero": True}, 0, True),
        ({"surprise_if_zero": True}, 0.1, False),
    ])
    def test_surprise_band(self, exp, value, surprised):
        from audit.report import in_surprise_band
        assert in_surprise_band(exp, value) is surprised

    @staticmethod
    def _isolate(monkeypatch, tmp_path):
        from audit import paths
        for attr in ("SESSION_LOG_CSV", "LABEL_META_CSV", "PRIVACY_LABELS_CSV",
                     "CODES_CSV", "CODING_LOG_CSV", "SAMPLE_CSV"):
            monkeypatch.setattr(paths, attr, tmp_path / f"{attr}.csv")
        monkeypatch.setattr(paths, "CAPTURES", tmp_path / "captures")
        monkeypatch.setattr(paths, "AGREEMENT_JSON", tmp_path / "agreement.json")

    def test_no_data_prints_predictions_but_no_measurement(self, monkeypatch, tmp_path):
        self._isolate(monkeypatch, tmp_path)
        text = Report().build()
        section = text.split("## 7. Pre-registered expectations")[1].split("## 8.")[0]
        assert section.count("not yet measured") == 6
        assert "SURPRISE" not in section and "as expected" not in section

    def test_tier3_rate_measured_and_flagged(self, monkeypatch, tmp_path):
        import json
        from audit import paths
        from audit.schemas import COLUMNS
        from audit.util import write_csv
        self._isolate(monkeypatch, tmp_path)
        tiers = ["tier3_unresolved"] * 6 + ["tier1_confirmed_direct"] * 4
        rows = []
        for i, t in enumerate(tiers, start=1):
            a = f"APP-{i:02d}"
            d = paths.CAPTURES / a
            d.mkdir(parents=True)
            (d / "session_summary.json").write_text(json.dumps({"tier": t}))
            rows.append({"app_id": a, "minutes": 12})
        write_csv(paths.SESSION_LOG_CSV, rows, COLUMNS["session_log"],
                  sort_key=lambda r: r["app_id"])
        text = Report().build()
        line = next(l for l in text.splitlines() if "ending Tier 3" in l)
        assert "6/10 = 60%" in line and "SURPRISE" in line
        minutes = next(l for l in text.splitlines() if "Median minutes" in l)
        assert "12 (n = 10)" in minutes and "as expected" in minutes
