from datetime import timedelta

import pytest

from app.domain.lifecycle import CANCELLABLE, CHAIN, offsets, status_at, timeline
from tests.helpers import at

T0, PREP, ETA = at(12), 20, 45


def status(seconds, **kw):
    return status_at(T0, T0 + timedelta(seconds=seconds), kw.pop("prep", PREP), kw.pop("eta", ETA), **kw)


@pytest.mark.parametrize("seconds, expected", [
    (-100, "PLACED"), (0, "PLACED"), (59, "PLACED"),
    (60, "ACCEPTED"), (179, "ACCEPTED"),
    (180, "PREPARING"), (PREP * 60 - 1, "PREPARING"),
    (PREP * 60, "OUT_FOR_DELIVERY"), (ETA * 60 - 1, "OUT_FOR_DELIVERY"),
    (ETA * 60, "DELIVERED"), (ETA * 60 + 1, "DELIVERED"), (10**7, "DELIVERED"),
])
def test_status_at_every_boundary(seconds, expected):
    assert status(seconds) == expected


def test_the_simulator_can_be_sped_up():
    # speed 60: one real second counts as one simulated minute
    assert [status(s, speed=60) for s in (0.5, 1, 3, 20, 45)] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def test_cancelled_overrides_everything():
    assert status(0, cancelled_at=T0) == status(10**7, cancelled_at=T0) == "CANCELLED"


def test_timeline_lists_the_five_steps_in_order_at_the_right_times():
    steps = timeline(T0, PREP, ETA)
    assert [s["status"] for s in steps] == list(CHAIN)
    assert [(s["at"] - T0).total_seconds() / 60 for s in steps] == [0, 1, 3, PREP, ETA]


@pytest.mark.parametrize("prep", range(1, 31, 3))
@pytest.mark.parametrize("extra_travel", [0, 1, 5, 40])
def test_offsets_are_strictly_increasing_for_any_prep_and_eta(prep, extra_travel):
    values = list(offsets(prep, prep + extra_travel).values())
    assert values == sorted(values) and len(set(values)) == 5


@pytest.mark.parametrize("prep, eta", [(1, 1), (2, 2), (10, 10), (30, 31), (15, 60)])
def test_a_status_never_goes_backwards_over_time(prep, eta):
    seen = [CHAIN.index(status(s, prep=prep, eta=eta)) for s in range(0, (eta + 10) * 60, 5)]
    assert seen == sorted(seen) and seen[0] == 0 and seen[-1] == 4


def test_only_placed_and_accepted_orders_can_be_cancelled():
    assert CANCELLABLE == {"PLACED", "ACCEPTED"}
    assert [s for s in CHAIN if s in CANCELLABLE] == list(CHAIN[:2])
