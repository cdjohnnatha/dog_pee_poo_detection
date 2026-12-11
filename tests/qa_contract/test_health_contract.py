"""Spec 019: the HA scripts of the vet health log publish what the service accepts."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from hasim import Ha

from helpers import FakeClock, build_rig, make_visit

NOW = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
HA_REPO = Path(os.environ.get("ELLIE_HA_REPO", "/homeassistant"))
SCRIPTS_FILE = HA_REPO / "custom/scripts/ellie-health.yaml"
AUTOMATIONS_FILE = HA_REPO / "custom/automations/ellie-health.yaml"

pytestmark = pytest.mark.skipif(
    not SCRIPTS_FILE.exists(), reason="spec 019 HA files are not merged here yet"
)


def scripts():
    return yaml.safe_load(SCRIPTS_FILE.read_text())


def render_script(name, ha, **fields):
    """Run the variables and the first mqtt.publish of a script; returns (topic, payload)."""
    for step in scripts()[name]["sequence"]:
        if "variables" in step:
            for key, template in step["variables"].items():
                text = template.strip()
                if text.startswith("{{") and text.endswith("}}") and "{%" not in text:
                    fields[key] = ha.env.compile_expression(text[2:-2].strip())(**fields)
                else:
                    fields[key] = ha.render(template, **fields)
        if step.get("action") == "mqtt.publish":
            return step["data"]["topic"], json.loads(ha.render(step["data"]["payload"], **fields))
    raise AssertionError(f"{name} publishes nothing")


@pytest.fixture
def rig(tmp_path):
    rig = build_rig(tmp_path, FakeClock(NOW))
    yield rig
    rig.store.close()


def put_poop(rig, vid="v_20261210_100000", at="2026-12-10T10:00:00Z"):
    rig.store.insert_visit(
        make_visit(id=vid, started_at=at, ended_at=at, final_poop="poop", state="LABELLED")
    )


async def send(rig, topic, payload):
    name = topic.removeprefix("ellie/cmd/")
    await rig.service.on_message(f"ellie/cmd/{name}", json.dumps(payload).encode())
    await rig.service.wait_idle()


def sensor_states(rig):
    """What HA would hold for the two health sensors after the app published them."""
    states = {}
    for topic, body, _ in rig.published:
        for name in ("pending", "today", "summary"):
            if topic == f"ellie/health/{name}":
                states[f"sensor.ellie_health_{name}"] = (str(body["state"]), body["attrs"])
    return states


async def test_answer_script_targets_the_oldest_pending_poop(rig):
    put_poop(rig, "v_20261210_100000", "2026-12-10T10:00:00Z")
    put_poop(rig, "v_20261210_120000", "2026-12-10T12:00:00Z")
    await rig.service.publish_health()
    ha = Ha(sensor_states(rig), NOW)
    topic, payload = render_script(
        "ellie_health_answer", ha, blood="no", prolapse="yes", consistency="soft", note="mole"
    )
    assert topic == "ellie/cmd/health_answer"
    assert payload == {
        "visit_id": "v_20261210_100000",
        "blood": "no",
        "prolapse": "yes",
        "consistency": "soft",
        "note": "mole",
    }
    await send(rig, topic, payload)
    row = rig.store.poop_health_for(["v_20261210_100000"])["v_20261210_100000"]
    assert row["prolapse"] == "yes" and row["consistency"] == "soft" and row["note"] == "mole"
    assert rig.store.poop_health_for(["v_20261210_120000"]) == {}


async def test_answer_script_can_correct_the_last_poop_of_today(rig):
    put_poop(rig)
    await rig.service.publish_health()
    ha = Ha(sensor_states(rig), NOW)
    _, payload = render_script("ellie_health_answer", ha, which="last", blood="yes")
    assert payload == {"visit_id": "v_20261210_100000", "blood": "yes"}


async def test_add_poop_script_counts_once_with_the_answers(rig):
    ha = Ha({}, NOW)
    topic, payload = render_script(
        "ellie_health_add_poop", ha, at="2026-12-10 09:30:00", where="walk", consistency="hard"
    )
    assert topic == "ellie/cmd/health_poop"
    assert payload == {"at": "2026-12-10 09:30:00", "where": "walk", "consistency": "hard"}
    await send(rig, topic, payload)
    (v,) = rig.store.health_poops("2026-12-10T00:00:00Z")
    assert rig.store.poop_health_for([v["id"]])[v["id"]]["consistency"] == "hard"


async def test_observation_scripts_create_and_delete(rig):
    ha = Ha({}, NOW)
    topic, payload = render_script(
        "ellie_health_observation", ha, at="2026-12-10 13:00:00", prolapse=True, note="x"
    )
    assert topic == "ellie/cmd/health_observation" and payload["prolapse"] is True
    await send(rig, topic, payload)
    ha = Ha(sensor_states(rig), NOW)
    topic, payload = render_script("ellie_health_observation_delete_last", ha)
    assert payload == {"id": "o_20261210_130000", "delete": True}
    await send(rig, topic, payload)
    assert rig.store.observations("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z") == []


def test_push_automation_goes_to_the_jetsons_phone_only_with_the_two_buttons():
    automations = {a["id"]: a for a in yaml.safe_load(AUTOMATIONS_FILE.read_text())}
    push = automations["ellie_health_poop_push"]
    notify = [s for s in push["actions"] if str(s.get("action", "")).startswith("notify.")]
    assert [s["action"] for s in notify] == ["notify.mobile_app_iphone_claudio_2"]  # nobody else
    assert push["triggers"][0]["topic"] == "ellie/health/question"
    assert not push.get("conditions"), "no time condition: also at night (ADR-0004)"
    actions = notify[0]["data"]["data"]["actions"]
    assert [a["title"] for a in actions] == ["Tudo normal", "Responder"]
    assert actions[1]["uri"] == "/dashboard-ellie/saude"
    ok = automations["ellie_health_push_action"]
    assert ok["actions"][0]["data"]["topic"] == "ellie/cmd/health_ok"


def _forward_payload(trigger_id, state, attributes, ha):
    from types import SimpleNamespace

    action = {a["id"]: a for a in yaml.safe_load(AUTOMATIONS_FILE.read_text())}[
        "ellie_health_feeder_forward"
    ]["actions"][0]
    to_state = SimpleNamespace(
        state=state,
        attributes=attributes,
        last_changed=datetime(2026, 12, 10, 12, 32, 37, tzinfo=UTC),
    )
    trigger = SimpleNamespace(id=trigger_id, to_state=to_state)
    return action["data"]["topic"], json.loads(
        ha.render(action["data"]["payload"], trigger=trigger)
    )


async def test_feeder_forward_automation_feeds_the_meal(rig):
    ha = Ha({}, NOW)
    topic, serving = _forward_payload(
        "serving",
        "2026-12-10T12:31:08.113+00:00",
        {"Feeding Measure": 30, "Feeding Type": 2},
        ha,
    )
    assert topic == "ellie/cmd/feeder_event"
    await send(rig, topic, serving)
    _, total = _forward_payload(
        "bout", "2026-12-10T12:34:19.286+00:00", {"Eaten Food Measure": 70, "Status": 1}, ha
    )
    _, bout = _forward_payload(
        "bout", "2026-12-10T12:34:20.301+00:00", {"Eaten Food Measure": 29, "Status": 0}, ha
    )
    _, weight = _forward_payload("weight", "4.0", {}, ha)
    _, unknown = _forward_payload("weight", "unavailable", {}, ha)
    assert weight["grams"] == 4.0 and unknown["grams"] is None
    for payload in (total, bout, weight, unknown):
        await send(rig, topic, payload)
    schedule = next(
        a
        for a in yaml.safe_load(AUTOMATIONS_FILE.read_text())
        if a["id"] == "ellie_health_feeder_schedule_forward"
    )["actions"][0]["data"]
    raw = ha.render(schedule["payload"])  # no sensor states in this Ha: only the shape is checked
    assert json.loads(raw).keys() == {"raw"} and schedule["retain"] is True
    await send(rig, "ellie/cmd/feeder_schedule", {"raw": "[1,12300300]"})
    (meal,) = [
        m
        for m in [b for t, b, _ in rig.published if t == "ellie/health/today"][-1]["attrs"]["meals"]
    ]
    assert (meal["expected_g"], meal["served_g"], meal["eaten_g"]) == (30.0, 30.0, 29.0)


async def test_bout_label_script_answers_the_pending_question(rig):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=UTC)
    rig.clock.set(now)
    await send(rig, "ellie/cmd/feeder_schedule", {"raw": "[1,12300300]"})
    await send(
        rig,
        "ellie/cmd/feeder_event",
        {"kind": "serving", "at": "2026-12-10T12:31:08Z", "grams": 30, "feeding_type": 2},
    )
    for at, grams in (("2026-12-10T12:31:20Z", 29), ("2026-12-10T14:21:10Z", 0)):
        await send(rig, "ellie/cmd/feeder_event", {"kind": "weight", "at": at, "grams": grams})
    await send(
        rig,
        "ellie/cmd/feeder_event",
        {"kind": "bout", "at": "2026-12-10T14:21:40Z", "grams": 28, "status": 0},
    )
    ha = Ha(sensor_states(rig), now)
    topic, payload = render_script("ellie_health_bout_label", ha, answer="removed")
    assert topic == "ellie/cmd/bout_label"
    assert payload == {"bout_at": "2026-12-10T14:21:40Z", "answer": "removed"}
    await send(rig, topic, payload)
    ha = Ha(sensor_states(rig), now)
    _, again = render_script("ellie_health_bout_label", ha, answer="ate", which="last")
    assert again["bout_at"] == "2026-12-10T14:21:40Z"  # "last" finds the marked meal to correct
