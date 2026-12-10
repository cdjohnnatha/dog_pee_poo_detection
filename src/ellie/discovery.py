"""Home Assistant MQTT discovery payloads for Ellie.

Contract for the single JSON object published (retained) on ``ellie/state``::

    pee_today: int, visits_today: int, uncertain_open: int, at_tray: bool,
    last_pee: null | {at: ISO-8601 UTC, visit_id, image, reason},
    poop_today: int, poops_by_day: [{date, poops, floor}] (90 days, oldest first),
    poop_place: {floor_poops_7d, poops_7d, floor_poops_30d, poops_30d, floor_share_30d | null},
    last_poop: null | {at, visit_id, where: on_pad|beside_tray|walk|null, image, reason,
                       cleared_at | null, cleared_by | null},
    poop_present: {on: bool, count: int, since: ISO-8601 UTC | null, visit_id | null,
                   where | null, image | null},
    poop_habits: {window_days: 14, n, ready: bool (n >= 5), last_at: ISO-8601 UTC | null,
                  hours_since: float | null, typical_time: "HH:MM" | null,
                  typical_from | typical_to: "HH:MM" | null, interval_hours: float | null,
                  per_day: float | null,
                  periods: {madrugada, manha, tarde, noite: int}},
    last_visit: null | {visit_id, auto_outcome, final_outcome, started_at, ended_at,
                        reason, poop_observed, auto_poop, final_poop, needs_review,
                        deciding_analyser},
    review_queue: {count: int, items: [{visit_id, time, auto_outcome, final_outcome, reason,
                  pee_question, poop_question, coprophagy_question, poop_observed, before,
                  after}]},
    coprophagy: {eaten_30d: int, suspected: int,
                 last: null | {at, visit_id, state: suspected|eaten, poop_at | null, image}},
    daily_history: {days: [{date, pees, visits, corrected}]},
    accuracy: {pct: float|null, window_days: int,
               analysers: {id: {labelled, agree, accuracy}}},
    analysis_calls: {calls: int, tokens_in: int, tokens_out: int, estimated_cost_eur: float,
                     estimated_cost_eur_total: float},
    settings: {confidence_threshold: float, merge_gap_s: int, deciding_analyser: str,
               validation_mode: bool, pad_change_days: int},
    pad: null | {changed_at, due_at | null, source, days_in_use: float, pees_since: int,
                 avg_pees_per_pad: float | null, pads_counted: int,
                 pad_color: str | null, image: str | null, history: [...],
                 avg_days_per_pad: float | null, pads_per_month: float | null,
                 pads_last_30d: int, overflow_pees: [int]}

Commands arrive on ``ellie/set/<setting>``; availability on ``ellie/status``.
Five image entities get raw JPEG bytes (retained) on the topics in ``IMAGE_TOPICS``: HA serves
them with its own auth, which a plain /media/local URL in a dashboard card cannot do.
"""

from collections.abc import Sequence
from typing import Any

from ellie.settings import RUNTIME_RANGES

DISCOVERY_PREFIX = "homeassistant"
STATE_TOPIC = "ellie/state"
STATUS_TOPIC = "ellie/status"
SET_TOPIC_PREFIX = "ellie/set"
IMAGE_TOPICS = {
    "last_pee_photo": "ellie/image/last_pee",
    "review_before": "ellie/image/review_before",
    "review_after": "ellie/image/review_after",
    # pad close-ups of the review photos, shown on tap (ADR-0023)
    **{
        f"review_{frame}_{kind}": f"ellie/image/review_{frame}_{kind}"
        for frame in ("before", "after")
        for kind in ("pad", "enh", "yellow")
    },
    "pad_photo": "ellie/image/pad",
    "poop_photo": "ellie/image/poop",
}
# vet health log (spec 019): own retained state topics, payload {"state": ..., "attrs": {...}}
HEALTH_TOPICS = {
    "health_pending": "ellie/health/pending",
    "health_today": "ellie/health/today",
    "health_summary": "ellie/health/summary",
    "health_report": "ellie/health/report",
}
HEALTH_QUESTION_TOPIC = "ellie/health/question"  # event, not retained, not a sensor
DEVICE: dict[str, Any] = {
    "identifiers": ["ellie_v3"],
    "name": "Ellie",
    "manufacturer": "Ellie Watcher",
    "model": "v3",
}

_NONE = "None"


def _attrs(**fields: str) -> str:
    """Build a json_attributes_template from attribute name -> Jinja expression."""
    body = ", ".join(f"'{k}': {v}" for k, v in fields.items())
    return "{{ {" + body + "} | tojson }}"


def _val(path: str) -> str:
    return "{{ value_json." + path + " }}"


def _opt(obj: str, key: str) -> str:
    """Null-safe lookup of ``value_json.<obj>.<key>``."""
    return f"(value_json.{obj}.{key} if value_json.{obj} else none)"


def _specs(analysers: Sequence[str]) -> list[tuple[str, str, dict[str, Any]]]:
    """(component, object, extra payload) for every entity."""
    last_visit_keys = [
        "visit_id",
        "auto_outcome",
        "final_outcome",
        "started_at",
        "ended_at",
        "reason",
        "poop_observed",
        "auto_poop",
        "final_poop",
        "needs_review",
        "deciding_analyser",
    ]
    pad_keys = [
        "source",
        "days_in_use",
        "pees_since",
        "avg_pees_per_pad",
        "pads_counted",
        "pad_color",
        "image",
        "image_at",
        "history",
        "avg_days_per_pad",
        "pads_per_month",
        "pads_last_30d",
        "overflow_pees",
        "avg_overflow_pee",
        "floor_pees_30d",
    ]
    lo_c, hi_c = RUNTIME_RANGES["confidence_threshold"]
    lo_m, hi_m = RUNTIME_RANGES["merge_gap_s"]
    lo_p, hi_p = RUNTIME_RANGES["pad_change_days"]

    def cmd(setting: str) -> dict[str, Any]:
        return {"command_topic": f"{SET_TOPIC_PREFIX}/{setting}", "entity_category": "config"}

    return [
        (
            "sensor",
            "pee_today",
            {
                "name": "Xixis hoje",
                "state_class": "measurement",
                "unit_of_measurement": "xixis",
                "value_template": _val("pee_today"),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    visits_today="value_json.visits_today",
                    uncertain_open="value_json.uncertain_open",
                ),
            },
        ),
        (
            "sensor",
            "last_pee",
            {
                "name": "Último xixi",
                "device_class": "timestamp",
                "value_template": "{{ " + _opt("last_pee", "at") + " }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    **{k: _opt("last_pee", k) for k in ("visit_id", "image", "reason")}
                ),
            },
        ),
        (
            "sensor",
            "poop_today",
            {
                "name": "Cocôs hoje",
                "state_class": "measurement",
                "unit_of_measurement": "cocôs",
                "icon": "mdi:emoticon-poop",
                "value_template": _val("poop_today"),
            },
        ),
        (
            "sensor",
            "last_poop",
            {
                "name": "Último cocô",
                "device_class": "timestamp",
                "value_template": "{{ " + _opt("last_poop", "at") + " }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    **{
                        k: _opt("last_poop", k)
                        for k in (
                            "visit_id",
                            "where",
                            "image",
                            "reason",
                            "cleared_at",
                            "cleared_by",
                        )
                    }
                ),
            },
        ),
        (
            "sensor",
            "poop_daily_history",
            {
                "name": "Histórico diário de cocô",
                "value_template": "{{ value_json.poops_by_day | length }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(days="value_json.poops_by_day"),
            },
        ),
        (
            "sensor",
            "poop_hours_since",
            {
                "name": "Horas sem cocô",
                "state_class": "measurement",
                "unit_of_measurement": "h",
                "icon": "mdi:timer-sand",
                "value_template": "{{ value_json.poop_habits.hours_since }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(last_at="value_json.poop_habits.last_at"),
            },
        ),
        (
            "sensor",
            "poop_typical_time",
            {
                "name": "Horário habitual do cocô",
                "icon": "mdi:clock-outline",
                "value_template": (
                    "{{ value_json.poop_habits.typical_time"
                    " if value_json.poop_habits.ready else 'coletando dados' }}"
                ),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    **{
                        k: f"value_json.poop_habits.{k}"
                        for k in (
                            "typical_from",
                            "typical_to",
                            "n",
                            "ready",
                            "periods",
                            "window_days",
                        )
                    }
                ),
            },
        ),
        (
            "sensor",
            "poop_interval_hours",
            {
                "name": "Intervalo entre cocôs",
                "state_class": "measurement",
                "unit_of_measurement": "h",
                "icon": "mdi:swap-horizontal",
                "value_template": "{{ value_json.poop_habits.interval_hours }}",
            },
        ),
        (
            "sensor",
            "poop_per_day",
            {
                "name": "Cocôs por dia",
                "state_class": "measurement",
                "unit_of_measurement": "cocôs/dia",
                "icon": "mdi:emoticon-poop",
                "value_template": "{{ value_json.poop_habits.per_day }}",
                # where she pooped, 7/30 days (ADR-0034): the dashboard's "Cocô no chão"
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    **{
                        k: f"value_json.poop_place.{k}"
                        for k in (
                            "floor_poops_7d",
                            "poops_7d",
                            "floor_poops_30d",
                            "poops_30d",
                            "floor_share_30d",
                        )
                    }
                ),
            },
        ),
        (
            "sensor",
            "poop_returns",
            {
                # spec 017: returns to an uncleared poop, not yet checked by the owner (detect only)
                "name": "Voltas ao cocô a conferir",
                "state_class": "measurement",
                "icon": "mdi:emoticon-poop-outline",
                "value_template": _val("poop_returns.unmarked"),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    total="value_json.poop_returns.total",
                    last="value_json.poop_returns['last']",
                    recent="value_json.poop_returns.recent",
                ),
            },
        ),
        (
            "sensor",
            "treat_sessions",
            {
                # spec 017: clips of Ellie eating next to the tray (eating dataset)
                "name": "Sessões de petisco",
                "state_class": "measurement",
                "icon": "mdi:food-drumstick",
                "value_template": _val("treat_sessions.count"),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    day="value_json.treat_sessions.day",
                    night="value_json.treat_sessions.night",
                    no_video="value_json.treat_sessions.no_video",
                    goal="value_json.treat_sessions.goal",
                    last="value_json.treat_sessions['last']",
                ),
            },
        ),
        *[
            (
                "sensor",
                obj,
                {
                    "name": name,
                    "icon": icon,
                    "state_topic": HEALTH_TOPICS[obj],
                    "value_template": _val("state"),
                    "json_attributes_topic": HEALTH_TOPICS[obj],
                    "json_attributes_template": "{{ value_json.attrs | tojson }}",
                    **({"state_class": "measurement"} if obj != "health_report" else {}),
                    **({"device_class": "timestamp"} if obj == "health_report" else {}),
                },
            )
            for obj, name, icon in (
                ("health_pending", "Saúde: perguntas pendentes", "mdi:comment-question-outline"),
                ("health_today", "Saúde: hoje", "mdi:heart-pulse"),
                ("health_summary", "Saúde: resumo do período", "mdi:clipboard-text-clock-outline"),
                ("health_report", "Saúde: último PDF", "mdi:file-pdf-box"),
            )
        ],
        (
            "sensor",
            "coprophagy_30d",
            {
                # poops she ate (ADR-0035): only the owner's "Comeu" counts
                "name": "Comeu cocô (30 dias)",
                "state_class": "measurement",
                "unit_of_measurement": "vezes",
                "icon": "mdi:emoticon-sick-outline",
                "value_template": _val("coprophagy.eaten_30d"),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    suspected="value_json.coprophagy.suspected",
                    last="value_json.coprophagy['last']",
                ),
            },
        ),
        (
            "binary_sensor",
            "poop_present",
            {
                "name": "Cocô na área",
                "icon": "mdi:emoticon-poop",
                "payload_on": "ON",
                "payload_off": "OFF",
                "value_template": "{{ 'ON' if value_json.poop_present.on else 'OFF' }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    **{
                        k: f"value_json.poop_present.{k}"
                        for k in ("count", "since", "visit_id", "where", "image")
                    }
                ),
            },
        ),
        (
            "binary_sensor",
            "pee_on_floor",
            {
                "name": "Xixi no chão",
                "icon": "mdi:water-alert",
                "payload_on": "ON",
                "payload_off": "OFF",
                "value_template": "{{ 'ON' if value_json.floor_pee.on else 'OFF' }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    **{
                        k: f"value_json.floor_pee.{k}"
                        for k in ("count", "since", "visit_id", "where", "by", "image")
                    }
                ),
            },
        ),
        (
            "sensor",
            "pee_daily_history",
            {
                "name": "Histórico diário de xixi",
                "value_template": "{{ value_json.daily_history.days | length }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(days="value_json.daily_history.days"),
            },
        ),
        (
            "sensor",
            "review_queue",
            {
                "name": "Fila de revisão",
                "value_template": _val("review_queue.count"),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(items="value_json.review_queue['items']"),
            },
        ),
        (
            "sensor",
            "pee_accuracy",
            {
                "name": "Precisão da detecção",
                "unit_of_measurement": "%",
                "value_template": _val("accuracy.pct"),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    analysers="value_json.accuracy.analysers",
                    window_days="value_json.accuracy.window_days",
                ),
            },
        ),
        (
            "sensor",
            "last_visit",
            {
                "name": "Última visita",
                "value_template": "{{ " + _opt("last_visit", "auto_outcome") + " }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    **{k: _opt("last_visit", k) for k in last_visit_keys}
                ),
            },
        ),
        (
            "sensor",
            "analysis_calls_month",
            {
                "name": "Chamadas de análise no mês",
                "state_class": "total_increasing",
                "value_template": _val("analysis_calls.calls"),
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    tokens_in="value_json.analysis_calls.tokens_in",
                    tokens_out="value_json.analysis_calls.tokens_out",
                    estimated_cost_eur="value_json.analysis_calls.estimated_cost_eur",
                    estimated_cost_eur_total="value_json.analysis_calls.estimated_cost_eur_total",
                ),
            },
        ),
        (
            "binary_sensor",
            "at_tray",
            {
                "name": "No tabuleiro",
                "device_class": "occupancy",
                "payload_on": "ON",
                "payload_off": "OFF",
                "value_template": "{{ 'ON' if value_json.at_tray else 'OFF' }}",
            },
        ),
        (
            "number",
            "confidence_threshold",
            {
                "name": "Limiar de confiança",
                "min": lo_c,
                "max": hi_c,
                "step": 0.01,
                "mode": "box",
                "value_template": _val("settings.confidence_threshold"),
                **cmd("confidence_threshold"),
            },
        ),
        (
            "number",
            "merge_gap",
            {
                "name": "Intervalo para juntar visitas",
                "min": lo_m,
                "max": hi_m,
                "step": 5,
                "unit_of_measurement": "s",
                "value_template": _val("settings.merge_gap_s"),
                **cmd("merge_gap_s"),
            },
        ),
        (
            "select",
            "deciding_analyser",
            {
                "name": "Analisador que decide",
                "options": list(analysers),
                "value_template": _val("settings.deciding_analyser"),
                **cmd("deciding_analyser"),
            },
        ),
        (
            "switch",
            "validation_mode",
            {
                "name": "Modo de validação",
                "payload_on": "ON",
                "payload_off": "OFF",
                "state_on": "ON",
                "state_off": "OFF",
                "value_template": "{{ 'ON' if value_json.settings.validation_mode else 'OFF' }}",
                **cmd("validation_mode"),
            },
        ),
        (
            "sensor",
            "pad_changed_at",
            {
                "name": "Tapete trocado em",
                "device_class": "timestamp",
                "value_template": "{{ " + _opt("pad", "changed_at") + " }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(**{k: _opt("pad", k) for k in pad_keys}),
            },
        ),
        (
            "sensor",
            "pees_per_pad",
            {
                "name": "Xixis por tapete (média)",
                "state_class": "measurement",
                "icon": "mdi:counter",
                "value_template": "{{ " + _opt("pad", "avg_pees_per_pad") + " }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(pads_counted=_opt("pad", "pads_counted")),
            },
        ),
        (
            "sensor",
            "pads_last_30d",
            {
                "name": "Tapetes usados (30 dias)",
                "state_class": "measurement",
                "icon": "mdi:layers-triple",
                "value_template": "{{ " + _opt("pad", "pads_last_30d") + " }}",
                "json_attributes_topic": STATE_TOPIC,
                "json_attributes_template": _attrs(
                    pads_per_month=_opt("pad", "pads_per_month"),
                    avg_days_per_pad=_opt("pad", "avg_days_per_pad"),
                ),
            },
        ),
        (
            "sensor",
            "pad_change_due",
            {
                "name": "Próxima troca do tapete",
                "device_class": "timestamp",
                "value_template": "{{ " + _opt("pad", "due_at") + " }}",
            },
        ),
        (
            "number",
            "pad_change_days",
            {
                "name": "Dias entre trocas do tapete",
                "min": lo_p,
                "max": hi_p,
                "step": 1,
                "unit_of_measurement": "d",
                "value_template": _val("settings.pad_change_days"),
                **cmd("pad_change_days"),
            },
        ),
        *[
            (
                "image",
                obj,
                {"name": name, "image_topic": IMAGE_TOPICS[obj], "content_type": "image/jpeg"},
            )
            for obj, name in (
                ("last_pee_photo", "Foto do tapete"),
                ("review_before", "Revisão: foto antes"),
                ("review_after", "Revisão: foto depois"),
                ("review_before_pad", "Revisão: antes, tapete"),
                ("review_before_enh", "Revisão: antes, realçada"),
                ("review_before_yellow", "Revisão: antes, mapa de amarelo"),
                ("review_after_pad", "Revisão: depois, tapete"),
                ("review_after_enh", "Revisão: depois, realçada"),
                ("review_after_yellow", "Revisão: depois, mapa de amarelo"),
                ("pad_photo", "Foto da troca do tapete"),
                ("poop_photo", "Foto do cocô"),
            )
        ],
    ]


def _topic(component: str, unique_id: str) -> str:
    return f"{DISCOVERY_PREFIX}/{component}/ellie/{unique_id}/config"


def discovery_messages(version: str, analysers: Sequence[str]) -> list[tuple[str, dict]]:
    """Return one (topic, payload) per entity; the caller publishes them retained."""
    messages: list[tuple[str, dict]] = []
    for component, obj, extra in _specs(analysers):
        unique_id = f"ellie_v3_{obj}"
        payload: dict[str, Any] = {
            "name": extra["name"],
            "unique_id": unique_id,
            "default_entity_id": f"{component}.ellie_{obj}",
            "device": {**DEVICE, "sw_version": version} if version else DEVICE,
            "origin": {"name": "Ellie", "sw_version": version},
            "availability_topic": STATUS_TOPIC,
        }
        if component != "image":  # image entities read bytes from image_topic instead
            payload["state_topic"] = STATE_TOPIC
        payload.update({k: v for k, v in extra.items() if k != "name"})
        messages.append((_topic(component, unique_id), payload))
    return messages


def removal_messages() -> list[str]:
    """Discovery topics to clear (publish an empty retained payload to each)."""
    return [topic for topic, _ in discovery_messages("", [])]
