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
        for name in ("pending", "today"):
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
