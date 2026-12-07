"""Pilot selection and the scoping-decision arithmetic."""

import math

import pytest

from audit.pilot import MIN_CATEGORIES, PILOT_N, margin_of_error, select_pilot

CASES = [
    ("Productivity", "ai_first", "large", "cloud_or_unstated"),
    ("Productivity", "ai_first", "large", "cloud_or_unstated"),
    ("Productivity", "ai_feature", "small", "on_device"),
    ("Photo & Video", "ai_feature", "large", "cloud_or_unstated"),
    ("Photo & Video", "ai_first", "small", "cloud_or_unstated"),
    ("Education", "ai_first", "small", "cloud_or_unstated"),
    ("Health & Fitness", "ai_feature", "small", "on_device"),
    ("Lifestyle", "ai_first", "large", "cloud_or_unstated"),
    ("Social Networking", "ai_first", "small", "cloud_or_unstated"),
    ("Utilities", "ai_feature", "small", "cloud_or_unstated"),
]


def rows(cases=CASES):
    return [{"app_id": f"APP-{i:02d}", "primary_genre": g, "ai_centrality": c,
             "dev_scale": d, "processing_claim": p}
            for i, (g, c, d, p) in enumerate(cases, start=1)]


class TestSelection:
    def test_picks_five(self):
        assert len(select_pilot(rows())) == PILOT_N

    def test_spans_at_least_four_categories(self):
        """Peer feedback: breadth beats volume at n=5."""
        picks = select_pilot(rows())
        assert len({p.category for p in picks}) >= MIN_CATEGORIES

    def test_covers_both_centrality_types(self):
        picks = select_pilot(rows())
        assert {p.centrality for p in picks} >= {"ai_first", "ai_feature"}

    def test_deterministic(self):
        a = [p.app_id for p in select_pilot(rows())]
        b = [p.app_id for p in select_pilot(rows())]
        assert a == b

    def test_independent_of_input_order(self):
        a = [p.app_id for p in select_pilot(rows())]
        b = [p.app_id for p in select_pilot(list(reversed(rows())))]
        assert sorted(a) == sorted(b)

    def test_every_pick_states_a_reason(self):
        assert all(p.why for p in select_pilot(rows()))

    def test_no_duplicates(self):
        ids = [p.app_id for p in select_pilot(rows())]
        assert len(ids) == len(set(ids))

    def test_empty_sample(self):
        assert select_pilot([]) == []

    def test_fewer_apps_than_requested(self):
        assert len(select_pilot(rows(CASES[:3]))) == 3

    def test_prefers_new_categories_over_app_id_order(self):
        """APP-02 duplicates APP-01's category, so it must not be picked second."""
        picks = select_pilot(rows())
        assert picks[0].app_id == "APP-01"
        assert picks[1].app_id != "APP-02"

    def test_untagged_centrality_does_not_crash(self):
        r = rows()
        for x in r:
            x["ai_centrality"] = ""
        picks = select_pilot(r)
        assert len(picks) == PILOT_N
        assert all(p.centrality == "(untagged)" for p in picks)


class TestMarginOfError:
    def test_known_values(self):
        """z=1.96, p=0.5 -> ±12.65% at n=60 and ±15.50% at n=40."""
        assert margin_of_error(60) == pytest.approx(0.1265, abs=5e-4)
        assert margin_of_error(40) == pytest.approx(0.1550, abs=5e-4)

    def test_cutting_the_sample_widens_the_interval(self):
        assert margin_of_error(40) > margin_of_error(60)

    def test_monotone_in_n(self):
        vals = [margin_of_error(n) for n in (10, 20, 40, 60, 100, 200)]
        assert vals == sorted(vals, reverse=True)

    def test_p_half_is_the_worst_case(self):
        base = margin_of_error(60, p=0.5)
        for p in (0.1, 0.25, 0.75, 0.9):
            assert margin_of_error(60, p=p) <= base

    def test_finite_population_correction_shrinks_it(self):
        assert margin_of_error(60, population=1755) < margin_of_error(60)

    def test_fpc_ignored_when_population_not_larger(self):
        assert margin_of_error(60, population=60) == margin_of_error(60)

    def test_zero_n(self):
        assert math.isnan(margin_of_error(0))

    def test_the_reported_delta_is_about_three_points(self):
        """The scoping decision quotes this; it should not drift silently."""
        delta = (margin_of_error(40) - margin_of_error(60)) * 100
        assert 2.5 < delta < 3.5


class TestStoppingRule:
    """3 or more of the first 5 sessions unresolved: stop and fix the rig."""

    @staticmethod
    def sessions(tiers, **summ_over):
        out = []
        for i, t in enumerate(tiers):
            s = {"app_id": f"APP-{i:02d}", "start": f"2026-10-28T10:{i:02d}:00Z"}
            summ = {"tier": t, "n_flows": 40, "tls_failure_hosts": []}
            summ.update(summ_over)
            out.append((s, summ))
        return out

    def test_three_of_five_unresolved_trips_it(self):
        from audit.pilot import stopping_rule
        r = stopping_rule(self.sessions(["tier3_unresolved"] * 3 + ["tier1_confirmed_direct"] * 2),
                          5, 3)
        assert r["stop"] and r["unresolved"] == 3

    def test_two_of_five_does_not(self):
        from audit.pilot import stopping_rule
        r = stopping_rule(self.sessions(["tier3_unresolved"] * 2 + ["tier2_inferred_relay"] * 3), 5, 3)
        assert not r["stop"]

    def test_only_the_first_five_by_start_time_count(self):
        from audit.pilot import stopping_rule
        s = self.sessions(["tier1_confirmed_direct"] * 5 + ["tier3_unresolved"] * 4)
        assert not stopping_rule(list(reversed(s)), 5, 3)["stop"]

    def test_names_the_likely_cause(self):
        from audit.pilot import stopping_rule
        r = stopping_rule(self.sessions(["tier3_unresolved"] * 3,
                                        tls_failure_hosts=["gateway.icloud.com"]), 5, 3)
        assert not r["stop"], "not applicable before five sessions"
        assert any("Certificate Trust" in c for c in r["causes"])
        r = stopping_rule(self.sessions(["tier3_unresolved"] * 5, n_flows=0), 5, 3)
        assert r["stop"] and any("proxy" in c for c in r["causes"])


class TestGroundtruthSubstitution:
    @pytest.fixture
    def subset(self, tmp_path, monkeypatch):
        from audit import groundtruth, paths
        from audit.util import write_csv
        monkeypatch.setattr(paths, "GROUNDTRUTH_DIR", tmp_path)
        rows = [
            {"app_id": "APP-01", "role": "subset", "rank": 1, "primary_genre": "Utilities",
             "predicts": "direct"},
            {"app_id": "APP-02", "role": "reserve", "rank": 1, "primary_genre": "Education",
             "predicts": "direct"},
            {"app_id": "APP-03", "role": "reserve", "rank": 2, "primary_genre": "Utilities",
             "predicts": "direct"},
            {"app_id": "APP-04", "role": "reserve", "rank": 3, "primary_genre": "Utilities",
             "predicts": "not_direct"},
        ]
        write_csv(groundtruth.subset_csv(), rows, groundtruth.SUBSET_COLS)
        return tmp_path

    def test_same_prediction_and_category_preferred(self, subset):
        from audit import groundtruth, pilot
        from audit.util import read_csv
        assert pilot.substitute_groundtruth("APP-01", "crashes or will not launch") == "APP-03"
        roles = {r["app_id"]: r["role"] for r in read_csv(groundtruth.subset_csv())}
        assert roles == {"APP-01": "substituted", "APP-02": "reserve", "APP-03": "subset",
                         "APP-04": "reserve"}
        log = read_csv(subset / "substitutions.csv")
        assert log[0]["reason"] == "crashes or will not launch" and log[0]["same_category"] == "true"

    def test_never_crosses_prediction_groups(self, subset):
        from audit import pilot
        pilot.substitute_groundtruth("APP-01", "x")
        assert pilot.substitute_groundtruth("APP-03", "x") == "APP-02"
        assert pilot.substitute_groundtruth("APP-02", "x") is None


def test_drop_takes_an_app_out_without_a_replacement(tmp_path, monkeypatch):
    from audit import groundtruth, paths, pilot
    from audit.util import read_csv, write_csv
    monkeypatch.setattr(paths, "GROUNDTRUTH_DIR", tmp_path)
    write_csv(groundtruth.subset_csv(), [
        {"app_id": "APP-01", "role": "subset", "rank": 1, "primary_genre": "Utilities", "predicts": "direct"},
        {"app_id": "APP-02", "role": "reserve", "rank": 1, "primary_genre": "Utilities", "predicts": "direct"},
    ], groundtruth.SUBSET_COLS)
    assert pilot.drop_groundtruth("APP-01", "not installable on the test iPad")
    roles = {r["app_id"]: r["role"] for r in read_csv(groundtruth.subset_csv())}
    assert roles == {"APP-01": "dropped", "APP-02": "reserve"}
    assert read_csv(tmp_path / "substitutions.csv")[0]["replacement"] == ""
    assert not pilot.drop_groundtruth("APP-01", "again")


class _FakeCapture:
    canary = "CNRY-APP-01-00000000"

    def __init__(self, tmp_path, hits):
        self.dir = tmp_path / "APP-01"
        self.hits = hits

    def start(self):
        return True

    def stop(self):
        return {"tier": "tier2_inferred_relay", "n_canary_hits": self.hits, "tls_failures": [],
                "first_ai_flow_timestamp": None, "canary_hits": []}


@pytest.fixture
def session_log(tmp_path, monkeypatch):
    from audit import paths, pilot
    monkeypatch.setattr(paths, "SESSION_LOG_CSV", tmp_path / "session_log.csv")
    monkeypatch.setattr(pilot, "store_version", lambda app_id: "1.0")
    return tmp_path


def _answers(monkeypatch, answers):
    it = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))


class TestWalk:
    def test_consent_screen_is_left_for_classification(self, session_log, monkeypatch):
        from audit.pilot import _walk
        _answers(monkeypatch, ["", "y", "y", "", "", ""])
        row = _walk(_FakeCapture(session_log, hits=1), "APP-01", 8080, "26.7", "iPad")
        assert row["att_prompt_shown"] and row["ai_consent_shown"]
        assert row["consent_timestamp"]
        assert row["disclosure_specificity"] == "" and row["consent_affirmativeness"] == ""
        assert row["text_payload_kind"] == "typed_prompt"
        assert row["app_version"] == "1.0"

    def test_no_screens_and_no_canary(self, session_log, monkeypatch):
        from audit.pilot import _walk
        _answers(monkeypatch, ["", "", "", "", ""])
        row = _walk(_FakeCapture(session_log, hits=0), "APP-01", 8080, "26.7", "iPad")
        assert row["disclosure_specificity"] == "none"
        assert row["text_payload_kind"] == "unknown"
        assert row["consent_before_first_ai_call"]

    def test_paid_only(self, session_log, monkeypatch):
        from audit.pilot import _walk
        _answers(monkeypatch, ["", "", "", "", "n"])
        row = _walk(_FakeCapture(session_log, hits=0), "APP-01", 8080, "26.7", "iPad")
        assert row["testable"] is False and row["substitution_needed"] is True

    def test_consent_classify_fills_the_row(self, session_log, monkeypatch):
        from audit.pilot import _walk, consent_classify
        from audit.session import load_sessions
        _answers(monkeypatch, ["", "", "y", "", "", ""])
        _walk(_FakeCapture(session_log, hits=1), "APP-01", 8080, "26.7", "iPad")
        _answers(monkeypatch, ["2", "1", "1"])
        assert consent_classify() == 0
        r = load_sessions()[0]
        assert r["disclosure_specificity"] == "names_ai_generic_recipient"
        assert r["consent_affirmativeness"] == "affirmative_optin"
