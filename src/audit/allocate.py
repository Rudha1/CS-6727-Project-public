"""Proportional allocation that hits an exact total and respects supply limits.

Used twice by the sampler: splitting the sample across categories, then across the
strata inside each one. Largest-remainder rounding keeps the total exact;
sorting every tie-break by key keeps it reproducible.
"""

from __future__ import annotations

from collections.abc import Mapping


def largest_remainder(weights: Mapping[str, float], total: int) -> dict[str, int]:
    """Apportion `total` across `weights`, summing to exactly `total`.

    Ties on the remainder break by larger weight first, then key ascending - never
    by dict order, which would make the result depend on how the frame happened to
    get assembled.
    """
    keys = sorted(weights)
    tw = sum(max(0.0, weights[k]) for k in keys)
    if total <= 0 or tw <= 0:
        return {k: 0 for k in keys}

    exact = {k: total * max(0.0, weights[k]) / tw for k in keys}
    base = {k: int(exact[k]) for k in keys}
    left = total - sum(base.values())
    if left:
        order = sorted(keys, key=lambda k: (-(exact[k] - base[k]), -weights[k], k))
        for k in order[:left]:
            base[k] += 1
    return base


def allocate(weights: Mapping[str, float], total: int,
             capacity: Mapping[str, int], min_each: int = 0) -> dict[str, int]:
    """Same thing, but a stratum can't yield more apps than it contains.

    Over-allocation gets pushed onto strata that still have room. `min_each` is how
    the sampler guarantees a category present in the frame can't be missing from
    the sample.
    """
    keys = sorted(weights)
    cap = {k: max(0, int(capacity.get(k, 0))) for k in keys}
    supply = sum(cap.values())
    total = min(total, supply)
    if total <= 0:
        return {k: 0 for k in keys}

    alloc = {k: 0 for k in keys}
    remaining = total
    active = {k: float(max(0.0, weights[k])) for k in keys if cap[k] > 0}

    # place what fits, then re-apportion the overflow
    while remaining > 0 and active:
        step = largest_remainder(active, remaining)
        placed = 0
        for k in sorted(step):
            room = cap[k] - alloc[k]
            take = min(step[k], room)
            alloc[k] += take
            placed += take
        remaining -= placed
        active = {k: w for k, w in active.items() if cap[k] - alloc[k] > 0}
        if placed == 0:
            # everything active was already full, so hand out one at a time
            for k in sorted(active, key=lambda k: (-active[k], k)):
                if remaining <= 0:
                    break
                if cap[k] - alloc[k] > 0:
                    alloc[k] += 1
                    remaining -= 1
            break

    if min_each > 0:
        _enforce_minimum(alloc, cap, weights, min_each)
    return alloc


def _enforce_minimum(alloc: dict[str, int], cap: dict[str, int],
                     weights: Mapping[str, float], min_each: int) -> None:
    """Top up under-filled strata, taking from the largest.

    Donors go largest-first so the proportional shape moves as little as possible,
    and a donor never drops below `min_each` itself.
    """
    need = [k for k in sorted(alloc) if 0 < cap[k] and alloc[k] < min(min_each, cap[k])]
    for k in need:
        while alloc[k] < min(min_each, cap[k]):
            donors = sorted(
                (d for d in alloc if d != k and alloc[d] > min(min_each, cap[d])),
                key=lambda d: (-alloc[d], -weights.get(d, 0.0), d),
            )
            if not donors:
                return
            alloc[donors[0]] -= 1
            alloc[k] += 1
