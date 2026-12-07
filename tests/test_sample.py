"""The sampler's guarantees: exact totals, determinism, coverage, no overlap."""

import pytest

from audit.sample import DEFAULT_SEED, N_RESERVE, N_SAMPLE, Candidate, draw

CATEGORIES = ["Productivity", "Photo & Video", "Education", "Health & Fitness",
              "Lifestyle", "Social Networking", "Utilities"]

# Uneven on purpose: a realistic frame is lopsided, and the awkward cases
# (Social Networking with 6 apps) are where allocation bugs surface.
SIZES = {"Productivity": 120, "Photo & Video": 60, "Education": 45,
         "Health & Fitness": 30, "Lifestyle": 25, "Social Networking": 6,
         "Utilities": 40}


def make_frame() -> list[Candidate]:
    out, n = [], 0
    for cat in CATEGORIES:
        for i in range(SIZES[cat]):
            n += 1
            out.append(Candidate(
                frame_id=f"FRAME-{n:03d}",
                category=cat,
                dev_scale="large" if i % 4 == 0 else "small",
                processing_claim="on_device" if i % 7 == 0 else "cloud_or_unstated",
                user_rating_count=50_000 if i % 4 == 0 else 100,
                content_advisory_rating="4+" if i % 5 == 0 else "12+",
                coppa_candidate=(i % 5 == 0),
                ai_centrality="ai_first" if i % 3 == 0 else "ai_feature",
            ))
    return out


@pytest.fixture
def frame():
    return make_frame()


def test_totals_are_exact(frame):
    sample, reserve, _ = draw(frame)
    assert len(sample) == N_SAMPLE
    assert len(reserve) == N_RESERVE


def test_same_seed_is_identical(frame):
    a_s, a_r, a_t = draw(frame, seed=DEFAULT_SEED)
    b_s, b_r, b_t = draw(frame, seed=DEFAULT_SEED)
    assert [c.frame_id for c in a_s] == [c.frame_id for c in b_s]
    assert [c.frame_id for c in a_r] == [c.frame_id for c in b_r]
    assert a_t == b_t


def test_different_seed_differs(frame):
    a, _, _ = draw(frame, seed=DEFAULT_SEED)
    b, _, _ = draw(frame, seed=DEFAULT_SEED + 1)
    assert [c.frame_id for c in a] != [c.frame_id for c in b]


def test_input_order_does_not_matter(frame):
    """Candidates arriving in a different order must not change the draw."""
    ref, _, _ = draw(frame)
    shuffled = list(reversed(frame))
    got, _, _ = draw(shuffled)
    assert [c.frame_id for c in ref] == [c.frame_id for c in got]


def test_no_overlap_between_sample_and_reserve(frame):
    sample, reserve, _ = draw(frame)
    assert not ({c.frame_id for c in sample} & {c.frame_id for c in reserve})


def test_no_duplicates(frame):
    sample, reserve, _ = draw(frame)
    ids = [c.frame_id for c in sample] + [c.frame_id for c in reserve]
    assert len(ids) == len(set(ids))


def test_every_category_present(frame):
    """Social Networking has 6 apps out of 326; it must still be represented."""
    sample, _, _ = draw(frame)
    assert {c.category for c in sample} == set(CATEGORIES)


def test_allocation_is_proportional(frame):
    """The largest category gets the largest share."""
    sample, _, _ = draw(frame)
    counts = {c: sum(1 for x in sample if x.category == c) for c in CATEGORIES}
    assert counts["Productivity"] == max(counts.values())
    assert counts["Productivity"] > counts["Social Networking"]


def test_strata_table_accounts_for_every_app(frame):
    _, _, strata = draw(frame)
    assert sum(r["frame_n"] for r in strata) == len(frame)
    assert sum(r["sample_n"] for r in strata) == N_SAMPLE
    assert sum(r["reserve_n"] for r in strata) == N_RESERVE


def test_sampled_apps_come_from_their_stratum(frame):
    sample, _, strata = draw(frame)
    by_stratum = {r["stratum"]: r for r in strata}
    for c in sample:
        assert c.stratum in by_stratum
        assert by_stratum[c.stratum]["primary_genre"] == c.category


def test_adding_to_one_stratum_does_not_disturb_another(frame):
    """Per-stratum RNG streams: growing Utilities must not reshuffle Education."""
    ref, _, _ = draw(frame)
    ref_edu = [c.frame_id for c in ref if c.category == "Education"]

    grown = list(frame) + [Candidate(
        frame_id="FRAME-901", category="Utilities", dev_scale="small",
        processing_claim="cloud_or_unstated", user_rating_count=5,
        content_advisory_rating="12+", coppa_candidate=False,
        ai_centrality="ai_feature",
    )]
    got, _, _ = draw(grown)
    got_edu = [c.frame_id for c in got if c.category == "Education"]
    assert ref_edu == got_edu


def test_small_frame_does_not_crash():
    tiny = [Candidate(f"FRAME-{i:03d}", "Utilities", "small", "cloud_or_unstated",
                      10, "4+", False, "ai_feature") for i in range(1, 6)]
    sample, reserve, _ = draw(tiny)
    assert len(sample) + len(reserve) <= 5
    assert not ({c.frame_id for c in sample} & {c.frame_id for c in reserve})


def test_thin_category_still_gets_a_slot():
    """2 of ~730 eligible apps is 0.1 of a slot at n=40; it must still get one."""
    frame = [c for c in make_frame() if c.category != "Social Networking"]
    frame += [Candidate(frame_id=f"FRAME-9{i:02d}", category="Social Networking",
                        dev_scale="small", processing_claim="cloud_or_unstated",
                        user_rating_count=100, content_advisory_rating="12+",
                        coppa_candidate=False, ai_centrality="ai_feature")
              for i in range(2)]
    frame += [Candidate(frame_id=f"FRAME-8{i:03d}", category="Productivity",
                        dev_scale="small", processing_claim="cloud_or_unstated",
                        user_rating_count=100, content_advisory_rating="12+",
                        coppa_candidate=False, ai_centrality="ai_feature")
              for i in range(400)]
    sample, _, _ = draw(frame)
    assert len(sample) == N_SAMPLE == 40
    assert {c.category for c in sample} == set(CATEGORIES)
