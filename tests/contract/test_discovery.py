"""Contract tests for the MQTT discovery payloads."""

import json

import jinja2
import pytest

from ellie.discovery import discovery_messages, removal_messages
from ellie.settings import RUNTIME_RANGES

ANALYSERS = ["gemini", "claude"]
IDS = {
    "sensor.ellie_pee_today",
    "sensor.ellie_last_pee",
    "sensor.ellie_pee_daily_history",
    "sensor.ellie_review_queue",
    "sensor.ellie_pee_accuracy",
    "sensor.ellie_last_visit",
    "sensor.ellie_analysis_calls_month",
    "binary_sensor.ellie_at_tray",
    "number.ellie_confidence_threshold",
    "number.ellie_merge_gap",
    "select.ellie_deciding_analyser",
    "switch.ellie_validation_mode",
    "sensor.ellie_pad_changed_at",
    "sensor.ellie_pees_per_pad",
    "sensor.ellie_pads_last_30d",
    "sensor.ellie_pad_change_due",
    "number.ellie_pad_change_days",
    "image.ellie_last_pee_photo",
    "image.ellie_review_before",
    "image.ellie_review_after",
    "image.ellie_review_before_pad",
    "image.ellie_review_before_enh",
    "image.ellie_review_before_yellow",
    "image.ellie_review_after_pad",
    "image.ellie_review_after_enh",
    "image.ellie_review_after_yellow",
    "image.ellie_pad_photo",
    "sensor.ellie_poop_today",
    "sensor.ellie_last_poop",
    "sensor.ellie_poop_daily_history",
    "binary_sensor.ellie_poop_present",
    "binary_sensor.ellie_pee_on_floor",
    "image.ellie_poop_photo",
    "sensor.ellie_poop_hours_since",
    "sensor.ellie_poop_typical_time",
    "sensor.ellie_poop_interval_hours",
    "sensor.ellie_poop_per_day",
    "sensor.ellie_coprophagy_30d",
    "sensor.ellie_health_pending",
    "sensor.ellie_health_today",
    "sensor.ellie_health_summary",
    "sensor.ellie_health_report",
    "sensor.ellie_poop_returns",
    "sensor.ellie_treat_sessions",
}
ABBREV = {
    "dev",
    "ids",
    "uniq_id",
    "avty_t",
    "stat_t",
    "val_tpl",
    "json_attr_t",
    "json_attr_tpl",
    "stat_cla",
    "dev_cla",
    "ent_cat",
    "cmd_t",
    "def_ent_id",
}

FULL = {
    "pee_today": 3,
    "poop_today": 2,
    "poops_by_day": [{"date": "2026-10-28", "poops": 1, "floor": 0}],
    "poop_place": {
        "floor_poops_7d": 1,
        "poops_7d": 9,
        "floor_poops_30d": 6,
        "poops_30d": 40,
        "floor_share_30d": 0.15,
    },
    "last_poop": {
        "at": "2026-10-29T06:13:00Z",
        "visit_id": "v1",
        "where": "beside_tray",
        "image": "p.jpg",
        "reason": "r",
        "cleared_at": None,
        "cleared_by": None,
    },
    "poop_present": {
        "on": True,
        "count": 1,
        "since": "2026-10-29T06:13:00Z",
        "visit_id": "v1",
        "where": "beside_tray",
        "image": "p.jpg",
    },
    "poop_returns": {
        "unmarked": 1,
        "total": 1,
        "last": {"return_id": "r_v_20261201_050230", "mark": None},
        "recent": [{"return_id": "r_v_20261201_050230", "mark": None}],
    },
    "treat_sessions": {"count": 3, "day": 2, "night": 1, "no_video": 0, "goal": 25, "last": None},
    "coprophagy": {
        "eaten_30d": 1,
        "suspected": 0,
        "last": {
            "at": "2026-12-01T05:02:30Z",
            "visit_id": "v_20261201_050230",
            "state": "eaten",
            "poop_at": "2026-12-01T01:47:26Z",
            "image": "/media/local/ellie/after.jpg",
        },
    },
    "floor_pee": {
        "on": True,
        "count": 1,
        "since": "2026-10-29T08:24:00Z",
        "visit_id": "v2",
        "where": "off_pad",
        "by": "owner",
        "image": "f.jpg",
    },
    "poop_habits": {
        "window_days": 14,
        "n": 11,
        "ready": True,
        "last_at": "2026-11-05T06:13:00Z",
        "hours_since": 5.8,
        "typical_time": "09:37",
        "typical_from": "08:14",
        "typical_to": "18:00",
        "interval_hours": 15.1,
        "per_day": 1.5,
        "periods": {"madrugada": 2, "manha": 6, "tarde": 1, "noite": 2},
    },
    "visits_today": 5,
    "uncertain_open": 1,
    "at_tray": True,
    "last_pee": {"at": "2026-10-29T08:00:00Z", "visit_id": "v1", "image": "a.jpg", "reason": "r"},
    "last_visit": {
        "visit_id": "v1",
        "auto_outcome": "pee",
        "final_outcome": "pee",
        "started_at": "2026-10-29T07:59:00Z",
        "ended_at": "2026-10-29T08:00:00Z",
        "reason": "r",
        "poop_observed": False,
        "auto_poop": "no_poop",
        "final_poop": "no_poop",
        "needs_review": False,
        "deciding_analyser": "gemini",
    },
    "review_queue": {
        "count": 2,
        "items": [
            {
                "visit_id": "v2",
                "time": "t",
                "auto_outcome": "uncertain",
                "reason": "r",
                "before": "b.jpg",
                "after": "a.jpg",
            }
        ],
    },
    "daily_history": {"days": [{"date": "2026-10-28", "pees": 4, "visits": 6, "corrected": 0}]},
    "accuracy": {
        "pct": 92.5,
        "window_days": 30,
        "analysers": {"gemini": {"labelled": 10, "agree": 9, "accuracy": 0.9}},
    },
    "analysis_calls": {
        "calls": 12,
        "tokens_in": 100,
        "tokens_out": 50,
        "estimated_cost_eur": 0.5,
        "estimated_cost_eur_total": 1.5,
    },
    "settings": {
        "confidence_threshold": 0.8,
        "merge_gap_s": 60,
        "deciding_analyser": "gemini",
        "validation_mode": True,
        "pad_change_days": 3,
    },
    "pad": {
        "changed_at": "2026-10-27T10:00:00Z",
        "due_at": "2026-10-30T10:00:00Z",
        "source": "manual",
        "days_in_use": 2.0,
        "pees_since": 7,
        "avg_pees_per_pad": 12.5,
        "pads_counted": 3,
        "pad_color": "blue",
        "image": "p.jpg",
        "image_at": "2026-10-27T10:00:00Z",
        "history": [],
        "avg_days_per_pad": 2.4,
        "pads_per_month": 12.5,
        "pads_last_30d": 9,
        "overflow_pees": [6],
        "avg_overflow_pee": 6.0,
        "floor_pees_30d": 1,
    },
}
NULLED = {
    **FULL,
    "last_pee": None,
    "last_poop": None,
    "coprophagy": {"eaten_30d": 0, "suspected": 0, "last": None},
    "poop_returns": {"unmarked": 0, "total": 0, "last": None, "recent": []},
    "floor_pee": {
        "on": False,
        "count": 0,
        "since": None,
        "visit_id": None,
        "where": None,
        "by": None,
        "image": None,
    },
    "poop_present": {
        "on": False,
        "count": 0,
        "since": None,
        "visit_id": None,
        "where": None,
        "image": None,
    },
    "poop_habits": {
        "window_days": 14,
        "n": 0,
        "ready": False,
        "last_at": None,
        "hours_since": None,
        "typical_time": None,
        "typical_from": None,
        "typical_to": None,
        "interval_hours": None,
        "per_day": None,
        "periods": {"madrugada": 0, "manha": 0, "tarde": 0, "noite": 0},
    },
    "last_visit": None,
    "pad": None,
}

MSGS = discovery_messages("1.2.3", ANALYSERS)
BY_ID = {p["default_entity_id"]: p for _, p in MSGS}
ENV = jinja2.Environment()
ENV.policies["json.dumps_function"] = json.dumps


def _render(template: str, state: dict) -> str:
    return ENV.from_string(template).render(value_json=state).strip()


def test_entities_exist_once() -> None:
    ids = [p["default_entity_id"] for _, p in MSGS]
    assert len(ids) == len(set(ids))
    assert set(ids) == IDS


def test_unique_ids_and_topics() -> None:
    uids = [p["unique_id"] for _, p in MSGS]
    assert len(uids) == len(set(uids))
    for topic, p in MSGS:
        assert p["unique_id"].startswith("ellie_v3_")
        component = p["default_entity_id"].split(".")[0]
        assert topic == f"homeassistant/{component}/ellie/{p['unique_id']}/config"
    assert removal_messages() == [t for t, _ in MSGS]


def test_common_keys_and_no_abbreviations() -> None:
    for _, p in MSGS:
        for key in ("device", "availability_topic", "origin", "name"):
            assert key in p
        if p["default_entity_id"].startswith("image."):  # bytes come from image_topic
            assert p["image_topic"].startswith("ellie/image/") and "state_topic" not in p
        else:
            assert "state_topic" in p
        assert p["origin"]["sw_version"] == "1.2.3"
        assert not ABBREV & set(p)
        json.dumps(p)


def test_select_and_number_ranges() -> None:
    assert BY_ID["select.ellie_deciding_analyser"]["options"] == ANALYSERS
    for key, eid in [
        ("confidence_threshold", "number.ellie_confidence_threshold"),
        ("merge_gap_s", "number.ellie_merge_gap"),
        ("pad_change_days", "number.ellie_pad_change_days"),
    ]:
        p = BY_ID[eid]
        assert (p["min"], p["max"]) == RUNTIME_RANGES[key]
        assert p["command_topic"] == f"ellie/set/{key}"


@pytest.mark.parametrize("state", [FULL, NULLED], ids=["full", "nulls"])
def test_templates_render(state: dict) -> None:
    for p in BY_ID.values():
        if p.get("state_topic", "ellie/state") != "ellie/state":
            continue  # health sensors have their own payload, tested below
        if "value_template" in p:
            _render(p["value_template"], state)
        if "json_attributes_template" in p:
            assert isinstance(json.loads(_render(p["json_attributes_template"], state)), dict)


def test_rendered_values() -> None:
    def val(eid: str, state: dict = FULL) -> str:
        return _render(BY_ID[eid]["value_template"], state)

    assert val("sensor.ellie_pee_today") == "3"
    assert val("sensor.ellie_review_queue") == "2"
    assert val("sensor.ellie_pee_accuracy") == "92.5"
    assert val("binary_sensor.ellie_at_tray") == "ON"
    assert val("switch.ellie_validation_mode") == "ON"
    assert val("sensor.ellie_last_pee") == "2026-10-29T08:00:00Z"
    assert val("sensor.ellie_last_pee", NULLED) == "None"
    attrs = json.loads(
        _render(BY_ID["sensor.ellie_review_queue"]["json_attributes_template"], FULL)
    )
    assert attrs["items"][0]["visit_id"] == "v2"


def test_poop_entities_render() -> None:
    def val(eid: str, state: dict = FULL) -> str:
        return _render(BY_ID[eid]["value_template"], state)

    assert val("sensor.ellie_poop_today") == "2"
    assert val("sensor.ellie_poop_daily_history") == "1"
    assert val("binary_sensor.ellie_poop_present") == "ON"
    assert val("binary_sensor.ellie_poop_present", NULLED) == "OFF"
    assert val("sensor.ellie_last_poop") == "2026-10-29T06:13:00Z"
    assert val("sensor.ellie_last_poop", NULLED) == "None"
    present = json.loads(
        _render(BY_ID["binary_sensor.ellie_poop_present"]["json_attributes_template"], FULL)
    )
    assert present == {
        "count": 1,
        "since": "2026-10-29T06:13:00Z",
        "visit_id": "v1",
        "where": "beside_tray",
        "image": "p.jpg",
    }
    assert BY_ID["binary_sensor.ellie_poop_present"]["payload_on"] == "ON"
    assert val("binary_sensor.ellie_pee_on_floor") == "ON"
    assert val("binary_sensor.ellie_pee_on_floor", NULLED) == "OFF"
    floor = json.loads(
        _render(BY_ID["binary_sensor.ellie_pee_on_floor"]["json_attributes_template"], FULL)
    )
    assert floor == {"count": 1, "since": "2026-10-29T08:24:00Z", "visit_id": "v2",
                     "where": "off_pad", "by": "owner", "image": "f.jpg"}  # fmt: skip


def test_poop_habit_entities_render() -> None:
    def val(eid: str, state: dict = FULL) -> str:
        return _render(BY_ID[eid]["value_template"], state)

    assert val("sensor.ellie_poop_hours_since") == "5.8"
    assert val("sensor.ellie_poop_hours_since", NULLED) == "None"  # HA shows it as unknown
    assert val("sensor.ellie_poop_typical_time") == "09:37"
    assert val("sensor.ellie_poop_typical_time", NULLED) == "coletando dados"
    assert val("sensor.ellie_poop_interval_hours") == "15.1"
    assert val("sensor.ellie_poop_interval_hours", NULLED) == "None"
    assert val("sensor.ellie_poop_per_day") == "1.5"
    assert BY_ID["sensor.ellie_poop_hours_since"]["unit_of_measurement"] == "h"
    assert BY_ID["sensor.ellie_poop_per_day"]["unit_of_measurement"] == "cocôs/dia"
    assert val("sensor.ellie_coprophagy_30d") == "1"
    attrs = json.loads(
        _render(BY_ID["sensor.ellie_poop_typical_time"]["json_attributes_template"], FULL)
    )
    assert attrs["typical_from"] == "08:14" and attrs["typical_to"] == "18:00"
    assert attrs["n"] == 11 and attrs["ready"] is True and attrs["window_days"] == 14
    assert attrs["periods"]["manha"] == 6
    last = json.loads(
        _render(BY_ID["sensor.ellie_poop_hours_since"]["json_attributes_template"], FULL)
    )
    assert last == {"last_at": "2026-11-05T06:13:00Z"}


def test_health_sensors_read_their_own_topics() -> None:
    """Spec 019: payload {"state": ..., "attrs": {...}} on ellie/health/<name>."""
    for obj, topic in (
        ("health_pending", "ellie/health/pending"),
        ("health_today", "ellie/health/today"),
        ("health_summary", "ellie/health/summary"),
        ("health_report", "ellie/health/report"),
    ):
        p = BY_ID[f"sensor.ellie_{obj}"]
        assert p["state_topic"] == topic and p["json_attributes_topic"] == topic
        state = {"state": 3, "attrs": {"items": [1, 2]}}
        assert _render(p["value_template"], state) == "3"
        assert json.loads(_render(p["json_attributes_template"], state)) == {"items": [1, 2]}
