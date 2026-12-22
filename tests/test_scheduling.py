from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from scheduling import find_slots

MSK = timezone(timedelta(hours = 3), "MSK")

def dt(hour, minute = 0):
    return datetime(2026, 12, 5, hour, minute, tzinfo = MSK)

def win(start, end):
    return SimpleNamespace(start = start, end = end)

def test_empty_availability_return_nothing():
    assert find_slots({}, duration_minutes = 60) == []

def test_two_people_overlap():
    availability = {
        "anya": [win(dt(18), dt(23))],
        "boris": [win(dt(20), dt(23, 30))],
    }
    slots = find_slots(availability, duration_minutes = 120)
    starts = [s["start"] for s in slots]
    assert starts == [dt(20), dt(20, 30), dt(21)]
    assert all(set(s["free"]) == {"anya", "boris"} for s in slots)

def test_duration_too_long_returns_nothing():
    availability = {
        "anya": [win(dt(18), dt(23))],
        "boris": [win(dt(20), dt(23, 30))],
        "carol": [win(dt(21), dt(22))],
    }
    slots = find_slots(availability, duration_minutes = 60, min_people = 3)
    assert len(slots) == 1
    assert slots[0]["start"] == dt(21)
    assert slots[0]["busy"] == []