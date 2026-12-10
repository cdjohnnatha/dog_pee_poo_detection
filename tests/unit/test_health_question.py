"""Spec 019 FR-003: one push question per counted poop, never for manual or older poops."""

import json
from datetime import UTC, datetime

import pytest

from helpers import FakeClock, build_rig, make_visit

NOW = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
Q = "ellie/health/question"


@pytest.fixture
def rig(tmp_path):
    rig = build_rig(tmp_path, FakeClock(NOW))
    yield rig
    rig.store.close()


def questions(rig):
    return [b for t, b, _ in rig.published if t == Q]


def put(rig, vid, at="2026-12-10T10:00:00Z", **kw):
    fields = {"state": "DECIDED", "poop_observed": "on_pad", "final_poop": None}
    rig.store.insert_visit(make_visit(id=vid, started_at=at, ended_at=at, **{**fields, **kw}))


async def test_a_poop_decided_by_the_analysis_asks_once(rig):
    put(rig, "v_20261210_100001", final_poop="poop")
    await rig.service._visit_decided("v_20261210_100001", None)
    await rig.service._visit_decided(
        "v_20261210_100001", None
    )  # decided again (relabel of the pee, etc.)
    (q,) = questions(rig)
    assert q == {"visit_id": "v_20261210_100001", "at": "2026-12-10T10:00:00Z", "where": "on_pad"}
    assert rig.store.get_visit("v_20261210_100001")["health_question_at"] not in (
        None,
        "manual",
        "migration",
    )
    assert not [r for t, _, r in rig.published if t == Q and r]  # an event, never retained


async def test_a_poop_the_owner_labels_asks_too(rig):
    put(rig, "v_20261210_100002", state="LABELLED", auto_poop="uncertain", needs_review=True)
    await rig.service.on_message(
        "ellie/cmd/label",
        json.dumps({"visit_id": "v_20261210_100002", "kind": "poop", "label": "poop"}).encode(),
    )
    await rig.service.wait_idle()
    assert [q["visit_id"] for q in questions(rig)] == ["v_20261210_100002"]


async def test_no_poop_no_question(rig):
    put(rig, "v_20261210_100003", final_poop="no_poop")
    await rig.service._visit_decided("v_20261210_100003", None)
    assert questions(rig) == []
    assert rig.store.get_visit("v_20261210_100003")["health_question_at"] is None


async def test_manual_poops_never_ask(rig):
    for name, at in (
        ("manual_poop", "2026-12-10 08:00:00"),
        ("health_poop", "2026-12-10 11:00:00"),
    ):
        payload = json.dumps({"at": at, "where": "walk"}).encode()
        await rig.service.on_message(f"ellie/cmd/{name}", payload)
    await rig.service.wait_idle()
    assert questions(rig) == []
    marks = {v["health_question_at"] for v in rig.store.health_poops("2026-12-10T00:00:00Z")}
    assert marks == {"manual"}


async def test_poops_older_than_the_record_and_migrated_ones_do_not_ask(rig):
    put(rig, "v_20261209_220000", at="2026-12-09T22:00:00Z", final_poop="poop")
    put(rig, "v_20261210_100004", final_poop="poop", health_question_at="migration")
    await rig.service._visit_decided("v_20261209_220000", None)
    await rig.service._visit_decided("v_20261210_100004", None)
    assert questions(rig) == []
    assert rig.store.get_visit("v_20261209_220000")["health_question_at"] == "migration"
