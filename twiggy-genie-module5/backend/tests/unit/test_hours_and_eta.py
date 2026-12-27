from datetime import datetime, timedelta, timezone

import pytest

from app.domain.clock import IST
from app.domain.eta import dish_eta, order_eta, travel_minutes
from app.domain.hours import is_open_now, within_hours


def at(hour, minute=0):
    return datetime(2026, 12, 24, hour, minute, tzinfo=IST)


@pytest.mark.parametrize("window, now, expected", [
    ("10:00-23:00", at(9, 59), False), ("10:00-23:00", at(10, 0), True), ("10:00-23:00", at(22, 59), True),
    ("10:00-23:00", at(23, 0), False), ("10:00-23:00", at(3, 0), False),
    ("18:00-02:00", at(17, 59), False), ("18:00-02:00", at(18, 0), True), ("18:00-02:00", at(23, 59), True),
    ("18:00-02:00", at(0, 0), True), ("18:00-02:00", at(1, 59), True), ("18:00-02:00", at(2, 0), False),
    ("18:00-02:00", at(12, 0), False),
])
def test_opening_windows_include_the_start_and_exclude_the_end(window, now, expected):
    assert within_hours(window, now) is expected


@pytest.mark.parametrize("bad", ["", None, "10-23", "10:00 - 23:00", "25:00-26:00", "10:60-12:00", "10:00-10:00", "abc"])
def test_unparseable_or_empty_windows_count_as_closed(bad):
    assert within_hours(bad, at(12, 0)) is False


def test_the_clock_is_read_in_indian_time_whatever_zone_it_arrives_in():
    utc = timezone.utc
    assert within_hours("10:00-23:00", datetime(2026, 12, 24, 4, 30, tzinfo=utc)) is True   # 10:00 IST
    assert within_hours("10:00-23:00", datetime(2026, 12, 24, 4, 29, tzinfo=utc)) is False  # 09:59 IST
    assert within_hours("10:00-23:00", datetime(2026, 12, 24, 12, 0, tzinfo=timezone(timedelta(hours=-5)))) is True  # 22:30 IST


def test_the_closed_flag_always_wins_and_hours_apply_only_when_enforced():
    assert is_open_now(False, "10:00-23:00", at(12), enforce_hours=False) is False
    assert is_open_now(False, "10:00-23:00", at(12), enforce_hours=True) is False
    assert is_open_now(True, "10:00-23:00", at(3), enforce_hours=False) is True    # hours ignored by default
    assert is_open_now(True, "10:00-23:00", at(3), enforce_hours=True) is False
    assert is_open_now(True, "10:00-23:00", at(12), enforce_hours=True) is True


@pytest.mark.parametrize("km, speed, minutes", [
    (0, 20, 0), (1, 20, 3), (1.0001, 20, 4), (0.01, 20, 1), (10, 20, 30), (10, 40, 15), (12.2, 20, 37),
])
def test_travel_minutes_round_up_to_whole_minutes(km, speed, minutes):
    assert travel_minutes(km, speed) == minutes  # exactly 3.0 minutes stays 3, not 4


def test_eta_is_preparation_plus_travel():
    assert dish_eta(15, 5.0, 20) == 15 + 15
    assert dish_eta(30, 0, 20) == 30


def test_order_eta_uses_the_slowest_dish():
    assert order_eta([10, 25, 15], 5.0, 20) == 25 + 15
