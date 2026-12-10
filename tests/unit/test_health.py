"""Spec 019: poop health answers and observations (pure rules + the service commands)."""

import json
from datetime import UTC, datetime

import pytest

from ellie import health
from helpers import FakeClock, build_rig, make_visit

NOW = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)  # winter: Lisbon = UTC
POOP = "v_20261210_100000"


@pytest.fixture
def rig(tmp_path):
    rig = build_rig(tmp_path, FakeClock(NOW))
    yield rig
    rig.store.close()


def put_poop(rig, vid=POOP, at="2026-12-10T10:00:00Z", **kw):
    fields = {"final_poop": "poop", "state": "LABELLED", "poop_observed": "on_pad"}
    rig.store.insert_visit(make_visit(id=vid, started_at=at, ended_at=at, **{**fields, **kw}))


async def cmd(rig, name, **data):
    await rig.service.on_message(f"ellie/cmd/{name}", json.dumps(data).encode())
    await rig.service.wait_idle()


def last(rig, topic):
    return [b for t, b, _ in rig.published if t == topic][-1]


def sent(rig, topic):
    return [b for t, b, _ in rig.published if t == topic]


# --- pure rules ---


def test_normalise_accepts_stored_and_pt_br_forms():
    assert health.normalise("blood", "Sim") == "yes"
    assert health.normalise("blood", "não vi") == "not_seen"
    assert health.normalise("consistency", "Diarreia") == "diarrhoea"
    assert health.normalise("consistency", "Mole") == "soft"
    assert health.normalise("consistency", "Sim") is None  # not a consistency
    assert health.normalise("blood", "talvez") is None


def test_pending_lists_unanswered_poops_since_the_start_oldest_first():
    poops = [
        make_visit(id="v_old", started_at="2026-12-09T20:00:00Z", final_poop="poop"),
        make_visit(id="v_b", started_at="2026-12-10T12:00:00Z", final_poop="poop"),
        make_visit(id="v_a", started_at="2026-12-10T08:00:00Z", final_poop="poop"),
        make_visit(id="v_done", started_at="2026-12-10T09:00:00Z", final_poop="poop"),
    ]
    poops.sort(key=lambda v: v["started_at"])
    items = health.pending(poops, {"v_done": {"blood": "no"}})
    assert [i["visit_id"] for i in items] == ["v_a", "v_b"]


# --- commands through the service ---


async def test_tudo_normal_stores_the_four_normal_answers_via_push(rig):
    put_poop(rig)
    await cmd(rig, "health_ok", visit_id=POOP)
    row = rig.store.poop_health_for([POOP])[POOP]
    assert (row["blood"], row["prolapse"], row["bum_blood"], row["consistency"]) == (
        "no", "no", "no", "normal",
    )  # fmt: skip
    assert row["answered_via"] == "push"
    assert last(rig, "ellie/health/pending")["state"] == 0


async def test_answer_in_the_tab_can_be_changed_later_and_latest_wins(rig):
    put_poop(rig)
    await cmd(rig, "health_answer", visit_id=POOP, prolapse="Sim", consistency="Mole")
    assert last(rig, "ellie/health/pending")["state"] == 0
    await cmd(rig, "health_answer", visit_id=POOP, prolapse="Não")
    row = rig.store.poop_health_for([POOP])[POOP]
    assert row["prolapse"] == "no" and row["consistency"] == "soft"
    assert row["blood"] is None  # never answered: stays "sem resposta", not "normal"


async def test_an_answer_for_something_that_is_not_a_counted_poop_is_ignored(rig):
    put_poop(rig, "v_nopoop", final_poop="no_poop")
    await cmd(rig, "health_answer", visit_id="v_nopoop", blood="yes")
    await cmd(rig, "health_ok", visit_id="v_missing")
    assert rig.store.poop_health_for(["v_nopoop"]) == {}


async def test_a_poop_relabelled_no_poop_leaves_the_pending_list(rig):
    put_poop(rig)
    await rig.service.publish_health()
    assert last(rig, "ellie/health/pending")["state"] == 1
    rig.store.update_visit(POOP, final_poop="no_poop")
    await rig.service.publish_health()
    assert last(rig, "ellie/health/pending")["state"] == 0


async def test_pending_payload_matches_the_contract(rig):
    put_poop(rig, poop_walk=True)
    await rig.service.publish_health()
    (item,) = last(rig, "ellie/health/pending")["attrs"]["items"]
    assert item["visit_id"] == POOP and item["kind"] == "poop"
    assert item["at"] == "2026-12-10T10:00:00Z" and item["where"] == "walk"
    assert "photo" in item


async def test_unchanged_health_payloads_are_not_resent(rig):
    put_poop(rig)
    await rig.service.publish_health()
    n = len(sent(rig, "ellie/health/pending"))
    await rig.service.publish_health()
    assert len(sent(rig, "ellie/health/pending")) == n


async def test_health_poop_from_the_tab_counts_once_and_gets_the_answers(rig):
    await cmd(rig, "health_poop", at="2026-12-10 09:30:00", where="walk", blood="no",
              prolapse="yes", consistency="soft")  # fmt: skip
    (v,) = rig.store.health_poops("2026-12-10T00:00:00Z")
    assert v["poop_walk"] and v["source"] == "manual"
    row = rig.store.poop_health_for([v["id"]])[v["id"]]
    assert row["prolapse"] == "yes" and row["answered_via"] == "tab"
    # the same poop again, 10 min later: one record, the answers go to it
    await cmd(rig, "health_poop", at="2026-12-10 09:40:00", where="walk", blood="yes")
    assert len(rig.store.health_poops("2026-12-10T00:00:00Z")) == 1
    assert rig.store.poop_health_for([v["id"]])[v["id"]]["blood"] == "yes"
    assert sent(rig, "ellie/health/question") == []  # manual: no push


# --- observations (US2) ---


async def test_observation_is_stored_edited_and_deleted(rig):
    await cmd(rig, "health_observation", at="2026-12-10 13:30:00", prolapse=True)
    (obs,) = rig.store.observations("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z")
    assert obs["id"] == "o_20261210_133000" and obs["prolapse"] == 1
    today = last(rig, "ellie/health/today")["attrs"]["observations"]
    assert [o["id"] for o in today] == ["o_20261210_133000"]
    await cmd(rig, "health_observation", id=obs["id"], at="2026-12-10 13:30:00",
              prolapse=True, bum_blood=True, note="um pouco")  # fmt: skip
    got = rig.store.get_observation(obs["id"])
    assert got["bum_blood"] == 1 and got["note"] == "um pouco"
    assert got["created_at"] == obs["created_at"] and got["changed_at"] >= got["created_at"]
    await cmd(rig, "health_observation", id=obs["id"], delete=True)
    assert last(rig, "ellie/health/today")["attrs"]["observations"] == []


async def test_observation_in_the_future_or_empty_is_rejected(rig):
    await cmd(rig, "health_observation", at="2026-12-11 09:00:00", prolapse=True)
    await cmd(rig, "health_observation", at="2026-12-10 13:00:00", prolapse=False)
    assert rig.store.observations("2026-12-01T00:00:00Z", "2026-12-31T00:00:00Z") == []


async def test_two_observations_in_the_same_second_get_different_ids(rig):
    await cmd(rig, "health_observation", at="2026-12-10 13:30:00", prolapse=True)
    await cmd(rig, "health_observation", at="2026-12-10 13:30:00", bum_blood=True)
    ids = [o["id"] for o in rig.store.observations("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z")]
    assert ids == ["o_20261210_133000", "o_20261210_133000_2"]
