"""The 10-app device subset: selection constraints and the agreement arithmetic."""

import pytest

from audit import groundtruth as gt

CATS = ["Productivity", "Photo & Video", "Education", "Health & Fitness", "Utilities", "Lifestyle"]


def cands():
    out = []
    for i in range(40):
        pred = "direct" if i % 4 == 0 else ("on_device_only" if i % 13 == 0 else "no_direct_signal")
        out.append({"app_id": f"APP-{i + 1:02d}", "primary_genre": CATS[i % len(CATS)],
                    "ai_centrality": "ai_first" if i % 3 == 0 else "ai_feature",
                    "static_prediction": pred, "predicts": gt.predicts(pred)})
    return out


def test_balanced_between_predictions_and_meets_constraints():
    pick, reserve, attempt = gt.select(cands(), seed=7)
    assert attempt > 0 and len(pick) == 10
    assert sum(c["predicts"] == "direct" for c in pick) == 5
    assert len({c["primary_genre"] for c in pick}) >= gt.MIN_CATEGORIES
    assert {c["ai_centrality"] for c in pick} == {"ai_first", "ai_feature"}
    assert not {c["app_id"] for c in pick} & {c["app_id"] for c in reserve}
    assert len(pick) + len(reserve) == 40


def test_seeded_and_reproducible():
    a = [c["app_id"] for c in gt.select(cands(), seed=7)[0]]
    assert a == [c["app_id"] for c in gt.select(cands(), seed=7)[0]]
    assert a != [c["app_id"] for c in gt.select(cands(), seed=8)[0]]


def test_on_device_only_predicts_not_direct():
    assert gt.predicts("on_device_only") == gt.predicts("no_direct_signal") == "not_direct"


def test_too_few_direct_apps_fills_from_the_other_group():
    c = [x for x in cands() if x["predicts"] == "not_direct"] + cands()[:1]
    pick, _, _ = gt.select(c, seed=7)
    assert len(pick) == 10 and sum(x["predicts"] == "direct" for x in pick) == 1


def test_unmeetable_constraints_are_reported_not_hidden():
    c = [dict(x, primary_genre="Productivity") for x in cands()]
    _, _, attempt = gt.select(c, seed=7)
    assert attempt == 0


def test_agreement_ppv_npv_and_reweighting():
    rows = [{"app_id": f"A{i}", "predicts": "direct" if i < 5 else "not_direct"} for i in range(10)]
    tiers = {"A0": "tier1_confirmed_direct", "A1": "tier1_confirmed_direct",
             "A2": "tier1_confirmed_direct", "A3": "tier2_inferred_relay",
             "A4": "tier3_unresolved",
             "A5": "tier2_inferred_relay", "A6": "clean_negative", "A7": "tier2_inferred_relay",
             "A8": "tier2_inferred_relay", "A9": "tier1_confirmed_direct"}
    res = gt.agreement(rows, tiers, ["direct"] * 6 + ["not_direct"] * 24)
    assert res["unresolved"] == ["A4"] and res["n_resolved"] == 9
    assert (res["ppv"]["k"], res["ppv"]["n"]) == (3, 4)
    assert (res["npv"]["k"], res["npv"]["n"]) == (4, 5)
    assert res["n_agree"] == 7
    assert res["reweighted_agreement"] == pytest.approx(0.2 * 0.75 + 0.8 * 0.8)


def test_i4_check_counts_page_judgments_the_device_contradicted():
    rows = [{"app_id": "A1"}, {"app_id": "A2"}, {"app_id": "A3"}]
    sessions = {"A1": {"ai_usable_unpaid_on_device": "true"},
                "A2": {"ai_usable_unpaid_on_device": "false"}}
    assert gt.i4_check(rows, sessions)["n_wrong"] == 1
    assert gt.i4_check(rows, sessions)["n"] == 2
