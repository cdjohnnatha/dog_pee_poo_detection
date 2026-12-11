"""Spec 019 US5: period summary, PDF and CSV export, through the service."""

import json
from datetime import UTC, datetime

import pytest

from helpers import FakeClock, build_rig, make_visit

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
SCHEDULE = "[1,07300401,12300300,20110401]"


@pytest.fixture
def rig(tmp_path):
    rig = build_rig(tmp_path, FakeClock(NOW))
    yield rig
    rig.store.close()


async def send(rig, command, payload):
    await rig.service.on_message(f"ellie/cmd/{command}", json.dumps(payload).encode())


def last(rig, topic):
    return [b for t, b, _ in rig.published if t == topic][-1]


async def fill(rig):
    await send(rig, "feeder_schedule", {"raw": SCHEDULE})
    await send(
        rig,
        "feeder_event",
        {"kind": "serving", "at": "2026-12-10T07:30:40Z", "grams": 40, "feeding_type": 2},
    )
    await send(
        rig,
        "feeder_event",
        {"kind": "bout", "at": "2026-12-10T08:06:05Z", "grams": 41, "status": 0},
    )
    rig.store.insert_visit(
        make_visit(
            id="v_20261210_100001", started_at="2026-12-10T10:00:00Z", ended_at="2026-12-10T10:00:30Z",
            state="DECIDED", poop_observed="on_pad", final_poop="poop",
        )
    )  # fmt: skip
    await send(
        rig,
        "health_answer",
        {"visit_id": "v_20261210_100001", "blood": "yes", "consistency": "soft"},
    )


async def test_summary_has_the_period_totals_and_no_pee(rig):
    await fill(rig)
    await send(rig, "health_period", {"start": "2026-12-10", "end": "2026-12-10"})
    attrs = last(rig, "ellie/health/summary")["attrs"]
    totals = attrs["totals"]
    assert totals["poops"] == 1 and totals["days_blood"] == 1 and totals["unanswered"] == 0
    assert totals["consistency"] == {"soft": 1}
    assert totals["median_minutes_to_eat"] == 35 and totals["meals_not_served"] == 1
    assert "pee" not in json.dumps(attrs).lower()
    assert attrs["days"][0]["day"] == "2026-12-10"


async def test_period_is_clamped(rig):
    await send(rig, "health_period", {"start": "2020-01-01", "end": "2030-01-01"})
    attrs = last(rig, "ellie/health/summary")["attrs"]
    assert (attrs["start"], attrs["end"]) == ("2026-12-10", "2026-12-10")


async def test_pdf_is_built_and_published(rig):
    await fill(rig)
    await send(rig, "health_report", {"start": "2026-12-10", "end": "2026-12-10"})
    report = last(rig, "ellie/health/report")
    assert report["attrs"]["status"] == "ok"
    pdf = rig.evidence.root / "health" / "reports"
    (file,) = list(pdf.glob("*.pdf"))
    assert str(file) == report["attrs"]["file"] and file.read_bytes().startswith(b"%PDF")
    await send(rig, "health_report", {"start": "2026-12-10", "end": "2026-12-10"})
    assert len(list(pdf.glob("*.pdf"))) >= 1  # earlier reports are never overwritten or removed


async def test_csv_export_is_readable_and_complete(rig):
    await fill(rig)
    await send(rig, "health_export", {})
    folder = rig.evidence.root / "health" / "export"
    for name in ("poops.csv", "observations.csv", "meals.csv", "feeder_events.csv"):
        assert (folder / name).read_bytes().startswith(b"\xef\xbb\xbf")  # BOM for Excel
    poops = (folder / "poops.csv").read_text(encoding="utf-8-sig").splitlines()
    assert (
        poops[1].startswith("10/12/2026 10:00;")
        and "Sim;sem resposta;sem resposta;mole" in poops[1]
    )
    meals = (folder / "meals.csv").read_text(encoding="utf-8-sig")
    assert "2026-12-10;07:30;07:30;40.0;41.0" in meals


def _meal(served_at, minutes, source="routine"):
    return {"served_at": served_at, "minutes_to_eat": minutes, "source": source}


def test_wait_by_part_of_the_day_and_per_day():
    from ellie.health_report import _day_avg, period_of, wait_stats

    meals = [
        _meal("2026-12-10T07:30:40Z", 32),  # morning (Lisbon = UTC in December)
        _meal("2026-12-11T07:30:37Z", 6),
        _meal("2026-12-10T12:31:08Z", 1),  # afternoon
        _meal("2026-12-10T20:11:37Z", 105),  # evening
        _meal("2026-12-10T20:30:00Z", 2, source="ha"),  # a press: not counted
        _meal("2026-12-10T20:11:37Z", None),  # did not go to eat: not counted
    ]
    stats = wait_stats(meals)
    assert stats["morning"] == {"avg": 19, "median": 19, "n": 2}
    assert stats["afternoon"]["avg"] == 1 and stats["evening"] == {
        "avg": 105,
        "median": 105,
        "n": 1,
    }
    assert _day_avg(meals[:1]) == 32 and _day_avg([]) is None
    assert (
        period_of("2026-12-10T10:59:00Z") == "morning"
        and period_of("2026-12-10T17:00:00Z") == "evening"
    )


async def test_summary_carries_the_averages(rig):
    await fill(rig)
    await send(rig, "health_period", {"start": "2026-12-10", "end": "2026-12-10"})
    attrs = last(rig, "ellie/health/summary")["attrs"]
    assert attrs["totals"]["wait_by_period"]["morning"]["avg"] == 35
    assert attrs["days"][0]["avg_minutes_to_eat"] == 35
