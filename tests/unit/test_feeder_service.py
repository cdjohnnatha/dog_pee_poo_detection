"""Spec 019 US3/US4 through the service: feeder events, the question, the 23:30 record."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from helpers import FakeClock, build_rig

SCHEDULE = "[1,07300401,12300300,20110401]"
NOW = datetime(2026, 12, 10, 12, 40, tzinfo=UTC)


@pytest.fixture
def rig(tmp_path):
    rig = build_rig(tmp_path, FakeClock(NOW))
    yield rig
    rig.store.close()


async def send(rig, command, payload):
    await rig.service.on_message(f"ellie/cmd/{command}", json.dumps(payload).encode())


def last(rig, topic):
    return [b for t, b, _ in rig.published if t == topic][-1]


async def serve(rig, at, grams=30, kind=2):
    await send(
        rig, "feeder_event", {"kind": "serving", "at": at, "grams": grams, "feeding_type": kind}
    )


async def bout(rig, at, grams, total=None):
    if total:
        await send(rig, "feeder_event", {"kind": "bout", "at": at, "grams": total, "status": 1})
    await send(rig, "feeder_event", {"kind": "bout", "at": at, "grams": grams, "status": 0})


async def test_lunch_shows_expected_dropped_and_minutes(rig):
    await send(rig, "feeder_schedule", {"raw": SCHEDULE})
    await serve(rig, "2026-12-10T12:31:08Z")
    await send(rig, "feeder_event", {"kind": "weight", "at": "2026-12-10T12:31:23Z", "grams": 29})
    await send(rig, "feeder_event", {"kind": "weight", "at": "2026-12-10T12:32:37Z", "grams": 4})
    await bout(rig, "2026-12-10T12:34:20Z", 29, total=70)
    (meal,) = [m for m in last(rig, "ellie/health/today")["attrs"]["meals"] if m["slot"] == "12:30"]
    assert (meal["expected_g"], meal["served_g"], meal["eaten_g"]) == (30.0, 30.0, 29.0)
    assert meal["minutes_to_eat"] == 1 and meal["status"] == "ate"


async def test_repeats_and_restarts_do_not_duplicate(rig):
    await serve(rig, "2026-12-10T12:31:08Z")
    await serve(rig, "2026-12-10T12:31:08Z")
    assert len(rig.store.feeder_events("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z")) == 1


async def test_removal_question_then_owner_answer(rig):
    rig.clock.set(NOW + timedelta(hours=3))
    await send(rig, "feeder_schedule", {"raw": SCHEDULE})
    await serve(rig, "2026-12-10T12:31:08Z")
    await send(rig, "feeder_event", {"kind": "weight", "at": "2026-12-10T14:20:00Z", "grams": 28})
    await send(rig, "feeder_event", {"kind": "weight", "at": "2026-12-10T14:21:10Z", "grams": 0})
    await bout(rig, "2026-12-10T14:21:40Z", 28)
    (q,) = [
        i for i in last(rig, "ellie/health/pending")["attrs"]["items"] if i["kind"] == "removal"
    ]
    assert q["bout_at"] == "2026-12-10T14:21:40Z" and q["minutes_after_serving"] == 110

    await send(rig, "bout_label", {"bout_at": q["bout_at"], "answer": "removed"})
    assert not [
        i for i in last(rig, "ellie/health/pending")["attrs"]["items"] if i["kind"] == "removal"
    ]
    (meal,) = [m for m in last(rig, "ellie/health/today")["attrs"]["meals"] if m["slot"] == "12:30"]
    assert meal["status"] == "removed" and meal["removal"]["by"] == "owner"
    assert meal["removed_g"] == 28.0 and meal["eaten_g"] == 0.0


async def test_bad_label_is_ignored(rig):
    await send(rig, "bout_label", {"bout_at": "2026-12-10T14:21:40Z", "answer": "removed"})
    await send(rig, "bout_label", {"bout_at": "x", "answer": "maybe"})
    assert rig.store.bout_labels() == {}


async def test_day_is_recorded_from_23_30_local(rig):
    await send(rig, "feeder_schedule", {"raw": SCHEDULE})
    await serve(rig, "2026-12-10T07:30:40Z", 40)
    await bout(rig, "2026-12-10T08:06:05Z", 41)
    rig.clock.set(datetime(2026, 12, 10, 23, 29, tzinfo=UTC))
    await rig.service.minute_tasks()
    assert rig.store.meal_days("2026-12-10") == {}  # not yet (the days before had no events)
    rig.clock.set(datetime(2026, 12, 10, 23, 31, tzinfo=UTC))
    await rig.service.minute_tasks()
    day = rig.store.meal_days("2026-12-10")["2026-12-10"]
    assert day["served_g"] == 41.0 and day["eaten_g"] == 41.0 and day["meals_eaten"] == 1
    # the whole schedule counts as expected: lunch and dinner never dropped in this test
    assert day["expected_g"] == 110.0 and day["meals"] == 1 and day["meals_not_eaten"] == 0


async def test_schedule_survives_a_restart(tmp_path):
    first = build_rig(tmp_path, FakeClock(NOW))
    await send(first, "feeder_schedule", {"raw": SCHEDULE})
    first.store.close()
    second = build_rig(tmp_path, FakeClock(NOW))
    assert len(second.service._slots) == 3
    second.store.close()


async def test_import_only_reads_under_the_import_folder(rig, tmp_path):
    inside = rig.evidence.root / "import"
    inside.mkdir(parents=True)
    (inside / "f.jsonl").write_text(
        '{"kind":"serving","at":"2026-12-10T07:30:40Z","grams":40,"feeding_type":2}\n'
        '{"kind":"weight","at":"2026-12-10T07:31:00Z","grams":null}\n'
        "not json\n"
    )
    outside = tmp_path / "x.jsonl"
    outside.write_text(
        '{"kind":"serving","at":"2026-12-10T08:30:40Z","grams":40,"feeding_type":2}\n'
    )
    await send(rig, "feeder_import", {"file": str(outside)})
    assert rig.store.feeder_events("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z") == []
    await send(rig, "feeder_import", {"file": str(inside / "f.jsonl")})
    await send(rig, "feeder_import", {"file": str(inside / "f.jsonl")})  # twice: no duplicates
    assert len(rig.store.feeder_events("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z")) == 2


async def test_health_sensors_are_sent_again_every_hour(rig):
    await rig.service.publish_health()
    count = len([1 for t, _, _ in rig.published if t == "ellie/health/pending"])
    await rig.service.publish_health()
    assert len([1 for t, _, _ in rig.published if t == "ellie/health/pending"]) == count  # deduped
    rig.clock.set(datetime(2026, 12, 10, 13, 0, tzinfo=UTC))
    await rig.service.minute_tasks()
    assert len([1 for t, _, _ in rig.published if t == "ellie/health/pending"]) == count + 1


async def test_import_refreshes_a_day_closed_before_it(rig):
    await send(rig, "feeder_schedule", {"raw": SCHEDULE})
    await serve(rig, "2026-12-10T07:30:40Z", 40)
    rig.clock.set(datetime(2026, 12, 10, 23, 31, tzinfo=UTC))
    await rig.service.minute_tasks()
    assert rig.store.meal_days("2026-12-10")["2026-12-10"]["eaten_g"] == 0.0
    folder = rig.evidence.root / "import"
    folder.mkdir(parents=True)
    (folder / "f.jsonl").write_text(
        '{"kind":"bout","at":"2026-12-10T08:06:05Z","grams":41,"status":0}\n'
    )
    await send(rig, "feeder_import", {"file": str(folder / "f.jsonl")})
    assert rig.store.meal_days("2026-12-10")["2026-12-10"]["eaten_g"] == 41.0


async def test_import_can_take_old_abrupt_drops_as_removed_by_the_owner(rig):
    await send(rig, "feeder_schedule", {"raw": SCHEDULE})
    folder = rig.evidence.root / "import"
    folder.mkdir(parents=True)
    rows = [
        {"kind": "serving", "at": "2026-12-08T20:11:37Z", "grams": 40, "feeding_type": 2},
        {"kind": "weight", "at": "2026-12-08T20:11:50Z", "grams": 36},
        {"kind": "weight", "at": "2026-12-08T21:38:00Z", "grams": 33},
        {"kind": "weight", "at": "2026-12-08T21:40:00Z", "grams": 0},
        {"kind": "bout", "at": "2026-12-08T21:40:20Z", "grams": 36, "status": 0},
        {"kind": "serving", "at": "2026-12-09T20:11:29Z", "grams": 40, "feeding_type": 2},
        {"kind": "weight", "at": "2026-12-09T20:11:40Z", "grams": 38},
        {"kind": "weight", "at": "2026-12-09T20:12:10Z", "grams": 20},
        {"kind": "weight", "at": "2026-12-09T20:13:00Z", "grams": 0},
        {"kind": "bout", "at": "2026-12-09T20:13:20Z", "grams": 38, "status": 0},
    ]
    (folder / "h.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    rig.clock.set(datetime(2026, 12, 11, 12, 0, tzinfo=UTC))
    await send(
        rig,
        "feeder_import",
        {"file": str(folder / "h.jsonl"), "assume_removed_before": "2026-12-10"},
    )
    labels = rig.store.bout_labels()
    assert list(labels) == ["2026-12-08T21:40:20Z"]  # the one-step drop; the gradual one is eating
    assert labels["2026-12-08T21:40:20Z"]["answer"] == "removed"
    assert rig.store.meal_days("2026-11-25")["2026-12-08"]["removed_g"] == 36.0
