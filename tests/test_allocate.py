"""Allocation must be exact, capacity-respecting, and order-independent."""

import random

import pytest

from audit.allocate import allocate, largest_remainder


def test_largest_remainder_sums_exactly():
    w = {"A": 100, "B": 50, "C": 33, "D": 17}
    for total in (1, 7, 60, 75, 999):
        a = largest_remainder(w, total)
        assert sum(a.values()) == total


def test_allocate_never_exceeds_capacity():
    w = {"A": 100, "B": 50, "C": 50}
    cap = {"A": 3, "B": 40, "C": 2}
    a = allocate(w, 60, cap)
    assert all(a[k] <= cap[k] for k in a)
    assert sum(a.values()) == min(60, sum(cap.values()))


def test_allocate_redistributes_overflow():
    """A stratum capped below its proportional share pushes the excess elsewhere."""
    w = {"big": 1000, "small": 10}
    cap = {"big": 5, "small": 100}
    a = allocate(w, 60, cap)
    assert a["big"] == 5
    assert a["small"] == 55
    assert sum(a.values()) == 60


def test_min_each_guarantees_representation():
    w = {"huge": 10_000, "tiny": 1}
    cap = {"huge": 10_000, "tiny": 1}
    a = allocate(w, 60, cap, min_each=1)
    assert a["tiny"] == 1
    assert sum(a.values()) == 60


def test_min_each_cannot_exceed_supply():
    w = {"a": 5, "b": 5}
    cap = {"a": 1, "b": 0}
    a = allocate(w, 10, cap, min_each=3)
    assert a["a"] == 1 and a["b"] == 0


def test_order_independent():
    """Dict insertion order must not change the result."""
    w = {"A": 100, "B": 50, "C": 50, "D": 33, "E": 17, "F": 10, "G": 5}
    cap = dict(w)
    ref = allocate(w, 60, cap, min_each=1)
    for _ in range(100):
        keys = list(w)
        random.shuffle(keys)
        assert allocate({k: w[k] for k in keys}, 60, cap, min_each=1) == ref


@pytest.mark.parametrize("total", [0, 1, 60, 75])
def test_zero_supply(total):
    assert sum(allocate({"a": 1}, total, {"a": 0}).values()) == 0
