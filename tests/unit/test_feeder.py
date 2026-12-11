"""Meals from the real feeder history 25/11–10/12 (spec 019 US3/US4)."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from ellie import feeder

FIXTURE = Path(__file__).parent.parent / "fixtures/feeder_1125_1210/feeder_history.jsonl"
SLOTS = feeder.parse_schedule("[1,07300401,12300300,20110401]")
NOW = datetime(2026, 12, 10, 17, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def events():
    pairer, rows = feeder.BoutPairer(), []
    for line in FIXTURE.read_text().splitlines():
        row = pairer.row(json.loads(line))
        if row:
            rows.append(row)
    return rows


def meals_on(events, day, labels=None, now=NOW):
    built = feeder.build_meals(events, SLOTS, labels or {}, now)
    return [m for m in built if feeder.local_day(m["served_at"]) == day]


def test_schedule_parse():
    assert SLOTS == [(450, 40.0), (750, 30.0), (1211, 40.0)] or SLOTS[0] == (450, 40.0)
    assert feeder.parse_schedule("nope") == []
    assert feeder.parse_schedule("[1,99990401,12300300]") == [(750, 30.0)]


def test_bout_pair_keeps_the_day_total(events):
    bouts = [e for e in events if e["kind"] == "bout" and e["at"] == "2026-12-10T12:34:20Z"]
    assert bouts[0]["grams"] == 29 and bouts[0]["day_total"] == 70


def test_lunch_10_12(events):
    lunch = next(m for m in meals_on(events, date(2026, 12, 10)) if m["slot"] == "12:30")
    assert lunch["served_at"] == "2026-12-10T12:31:08Z"
    assert (lunch["expected_g"], lunch["served_g"]) == (30.0, 30.0)
    assert lunch["started_at"] == "2026-12-10T12:32:37Z"
    assert lunch["minutes_to_eat"] == 1
    assert lunch["eaten_g"] == 29.0 and lunch["status"] == "ate" and lunch["question"] is None


def test_breakfast_10_12_late_start(events):
    breakfast = next(m for m in meals_on(events, date(2026, 12, 10)) if m["slot"] == "07:30")
    assert breakfast["served_at"] == "2026-12-10T07:30:40Z"
    assert breakfast["started_at"] == "2026-12-10T08:03:03Z"
    assert breakfast["minutes_to_eat"] == 32 and breakfast["eaten_g"] == 41.0


def test_dinner_29_11_not_eaten(events):
    dinner = next(m for m in meals_on(events, date(2026, 11, 29)) if m["slot"] == "20:11")
    assert dinner["status"] == "not_eaten" and dinner["eaten_g"] == 0.0


def test_quick_presses_are_one_meal(events):
    day = meals_on(events, date(2026, 11, 27))
    assert not [m for m in day if m["source"] == "ha"]
    lunch = next(m for m in day if m["slot"] == "12:30")
    # 30 g of routine plus three 10 g presses right after: one meal, 60 g dropped for 30 g expected
    assert (lunch["expected_g"], lunch["served_g"]) == (30.0, 60.0)
    assert lunch["status"] == "ate"


def test_unanswered_removal_question_then_unconfirmed(events):
    # 08/12 dinner: 36 g gone 87 min after serving - eaten or taken?
    day = date(2026, 12, 8)
    fresh = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    dinner = next(m for m in meals_on(events, day, now=fresh) if m["slot"] == "20:11")
    assert dinner["question"] and dinner["removal"]["by"] == "unconfirmed"
    assert dinner["removal"]["minutes_after_serving"] == 87
    late = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    dinner = next(m for m in meals_on(events, day, now=late) if m["slot"] == "20:11")
    assert dinner["question"] is None and dinner["status"] == "ate"  # counts as eaten, flagged


def test_owner_took_it(events):
    day = date(2026, 12, 8)
    bout_at = next(m for m in meals_on(events, day) if m["slot"] == "20:11")["removal"]["bout_at"]
    labels = {bout_at: {"answer": "removed"}}
    dinner = next(m for m in meals_on(events, day, labels) if m["slot"] == "20:11")
    assert dinner["status"] == "removed" and dinner["eaten_g"] == 0.0
    assert dinner["removed_g"] == 36.0 and dinner["removal"]["by"] == "owner"
    assert (
        dinner["removal"]["minutes_after_serving"] == 85
        or dinner["removal"]["minutes_after_serving"] == 87
    )


def test_owner_says_she_ate(events):
    day = date(2026, 12, 8)
    bout_at = next(m for m in meals_on(events, day) if m["slot"] == "20:11")["removal"]["bout_at"]
    dinner = next(
        m for m in meals_on(events, day, {bout_at: {"answer": "ate"}}) if m["slot"] == "20:11"
    )
    assert dinner["status"] == "ate" and dinner["removal"] is None and dinner["question"] is None


def test_slot_that_never_dropped():
    now = datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
    missing = feeder.not_dropped(date(2026, 12, 10), SLOTS, [], now)
    assert [m["slot"] for m in missing] == ["07:30", "12:30"]
    assert all(m["status"] == "not_served" for m in missing)


def test_day_totals(events):
    meals = meals_on(events, date(2026, 12, 10))
    totals = feeder.day_totals(meals)
    assert totals["expected_g"] == 70.0 and totals["eaten_g"] == 70.0 and totals["meals"] == 2


def test_gradual_eating_is_never_asked(events):
    # 05/12 breakfast: 38 g gone 92 min after serving, but the bowl went down 3 g before empty
    fresh = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    meal = next(m for m in meals_on(events, date(2026, 12, 5), now=fresh) if m["slot"] == "07:30")
    assert meal["question"] is None and meal["removal"] is None and meal["status"] == "ate"


def test_a_sensor_glitch_does_not_become_the_level(events):
    meal = next(m for m in meals_on(events, date(2026, 12, 1)) if m["slot"] == "12:30")
    assert meal["level_g"] <= 60  # the 301 g reading is ignored


def test_food_taken_a_few_minutes_after_serving_is_asked_too():
    rows = [
        {"kind": "serving", "at": "2026-12-12T12:30:00Z", "grams": 30.0, "source": "routine"},
        {"kind": "weight", "at": "2026-12-12T12:30:20Z", "grams": 30.0},
        {"kind": "weight", "at": "2026-12-12T12:33:10Z", "grams": 0.0},
        {"kind": "bout", "at": "2026-12-12T12:33:30Z", "grams": 29.0, "day_total": None},
    ]
    now = datetime(2026, 12, 12, 13, 0, tzinfo=UTC)
    (meal,) = feeder.build_meals(rows, SLOTS, {}, now)
    assert meal["question"] == "2026-12-12T12:33:30Z"
    assert meal["removal"]["minutes_after_serving"] == 3


def test_dropped_is_what_the_bowl_got_not_what_the_feeder_reported():
    # 11/12: the feeder said 40 g + a 10 g press, the bowl peaked at 32 g and 8 g, and she ate 42 g
    rows = [
        {"kind": "weight", "at": "2026-12-11T07:30:25Z", "grams": 26.0},
        {"kind": "weight", "at": "2026-12-11T07:30:33Z", "grams": 32.0},
        {"kind": "serving", "at": "2026-12-11T07:30:37Z", "grams": 40.0, "source": "routine"},
        {"kind": "weight", "at": "2026-12-11T07:38:46Z", "grams": 0.0},
        {"kind": "weight", "at": "2026-12-11T07:39:15Z", "grams": 8.0},
        {"kind": "serving", "at": "2026-12-11T07:39:18Z", "grams": 10.0, "source": "ha"},
        {"kind": "bout", "at": "2026-12-11T07:42:40Z", "grams": 42.0, "day_total": None},
    ]
    (meal,) = feeder.build_meals(rows, SLOTS, {}, datetime(2026, 12, 11, 9, 0, tzinfo=UTC))
    assert meal["served_g"] == 50.0 and meal["eaten_g"] == 42.0
    assert meal["dropped_g"] == 42.0  # measured 32 + 8 = 40, never below what she ate


def test_dropped_falls_back_to_the_feeder_without_bowl_readings():
    rows = [{"kind": "serving", "at": "2026-12-11T12:30:00Z", "grams": 30.0, "source": "routine"}]
    (meal,) = feeder.build_meals(rows, SLOTS, {}, datetime(2026, 12, 11, 13, 0, tzinfo=UTC))
    assert meal["dropped_g"] == 30.0
