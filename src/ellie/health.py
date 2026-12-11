"""Vet health log (spec 019): the owner's answers about each poop, and free observations.

Pure functions over store rows. The service reads and writes the store and publishes what is built
here (`ellie/health/*`, contracts/mqtt.md). Nothing here is ever purged (FR-021, ADR-0005).
"""

from datetime import date, datetime, tzinfo
from typing import Any

from ellie.counting import LOCAL_TZ, day_bounds_utc
from ellie.visits import iso

# The record starts on 2026-12-10, local midnight (spec 019 FR-001, FR-002)
HEALTH_START_DAY = date(2026, 12, 10)
HEALTH_START_ISO = iso(datetime(2026, 12, 10, tzinfo=LOCAL_TZ))
# the feeder history is kept from the day the owner's data starts to be reliable (owner, 2026-12-11:
# import 25/11-09/12): meals, averages and charts may reach back to it, poop answers may not
FEEDER_START_DAY = date(2026, 11, 25)

YES_NO = ("yes", "no", "not_seen")
CONSISTENCY = ("hard", "normal", "soft", "diarrhoea", "not_seen")
NOTE_MAX = 200

# pt-BR (the dashboard) and stored forms are both accepted
_ALIASES = {
    "sim": "yes",
    "não": "no",
    "nao": "no",
    "não vi": "not_seen",
    "nao vi": "not_seen",
    "dura": "hard",
    "normal": "normal",
    "mole": "soft",
    "diarreia": "diarrhoea",
}
OK_ANSWERS = {"blood": "no", "prolapse": "no", "bum_blood": "no", "consistency": "normal"}
ANSWER_FIELDS = ("blood", "prolapse", "bum_blood", "consistency")
WHERE_TEXT = {"on_pad": "no tapete", "beside_tray": "ao lado do tapete", "walk": "no passeio"}


def normalise(field: str, value: Any) -> str | None:
    """A stored value for an answer field, or None when it is not a valid answer."""
    allowed = CONSISTENCY if field == "consistency" else YES_NO
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    text = _ALIASES.get(text, text)
    if field == "consistency" and text in ("yes", "no"):
        return None
    return text if text in allowed else None


def clean_answers(data: dict) -> dict:
    """Only the valid answer fields (and a trimmed note) of a command payload."""
    out: dict[str, Any] = {}
    for field in ANSWER_FIELDS:
        if field in data:
            value = normalise(field, data[field])
            if value is not None:
                out[field] = value
    note = data.get("note")
    if isinstance(note, str):
        out["note"] = note.strip()[:NOTE_MAX] or None
    return out


def poop_place(visit: dict) -> str | None:
    """Where the poop was: walk, on_pad, beside_tray (None when unknown)."""
    if visit.get("poop_walk"):
        return "walk"
    return (
        visit["poop_observed"] if visit.get("poop_observed") in ("on_pad", "beside_tray") else None
    )


def poop_item(visit: dict, answer: dict | None) -> dict:
    """One poop for the tab: when, where, the four answers (None = "sem resposta") and the note."""
    answer = answer or {}
    return {
        "visit_id": visit["id"],
        "kind": "poop",
        "at": visit["started_at"],
        "where": poop_place(visit),
        "answered": bool(answer),
        "blood": answer.get("blood"),
        "prolapse": answer.get("prolapse"),
        "bum_blood": answer.get("bum_blood"),
        "consistency": answer.get("consistency"),
        "note": answer.get("note"),
        "answered_via": answer.get("answered_via"),
        "coprophagy": visit.get("coprophagy"),
    }


def poop_items(poops: list[dict], answers: dict[str, dict]) -> list[dict]:
    """Every counted poop as an item, oldest first (FR-019: no answer stays None, never normal)."""
    return [poop_item(v, answers.get(v["id"])) for v in poops]


def pending(poops: list[dict], answers: dict[str, dict]) -> list[dict]:
    """Counted poops since the start of the record with no answer yet, oldest first."""
    return [
        poop_item(v, None)
        for v in poops
        if v["started_at"] >= HEALTH_START_ISO and v["id"] not in answers
    ]


def apply_answer(store: Any, visit_id: str, data: dict, via: str, now_iso: str) -> bool:
    """Save the owner's answers for a counted poop. False when it is not a counted poop."""
    visit = store.get_visit(visit_id)
    if visit is None or visit["final_poop"] != "poop":
        return False
    store.upsert_poop_health(visit_id, clean_answers(data), via, now_iso)
    return True


def apply_ok(store: Any, visit_id: str, now_iso: str) -> bool:
    """ "Tudo normal": blood no, prolapse no, blood on bum no, consistency normal (FR-004)."""
    visit = store.get_visit(visit_id)
    if visit is None or visit["final_poop"] != "poop":
        return False
    store.upsert_poop_health(visit_id, dict(OK_ANSWERS), "push", now_iso)
    return True


def new_observation_id(at: datetime, taken: Any, tz: tzinfo = LOCAL_TZ) -> str:
    """`o_YYYYMMDD_HHMMSS` from the local time, `_2`, `_3`... on a collision."""
    base = f"o_{at.astimezone(tz):%Y%m%d_%H%M%S}"
    obs_id, n = base, 1
    while taken(obs_id):
        n += 1
        obs_id = f"{base}_{n}"
    return obs_id


def observation_row(data: dict, at: datetime, obs_id: str) -> dict | None:
    """A storable observation, or None when it says nothing (no prolapse, blood or note)."""
    note = data.get("note")
    note = note.strip()[:NOTE_MAX] if isinstance(note, str) else None
    prolapse, bum_blood = _flag(data.get("prolapse")), _flag(data.get("bum_blood"))
    if not (prolapse or bum_blood or note):
        return None
    return {
        "id": obs_id,
        "at": iso(at),
        "prolapse": prolapse,
        "bum_blood": bum_blood,
        "note": note or None,
    }


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "sim", "on")
    return bool(value)


def observation_item(row: dict) -> dict:
    return {
        "id": row["id"],
        "kind": "observation",
        "at": row["at"],
        "prolapse": bool(row["prolapse"]),
        "bum_blood": bool(row["bum_blood"]),
        "note": row["note"],
    }


def today_payload(store: Any, day: date) -> dict:
    """The "Saúde: hoje" payload: today's poops and observations (meals come with spec 019 US3)."""
    start, end = day_bounds_utc(day)
    poops = store.health_poops(start, end)
    answers = store.poop_health_for([v["id"] for v in poops])
    items = poop_items(poops, answers)
    observations = [observation_item(r) for r in store.observations(start, end)]
    return {
        "state": len(items),
        "attrs": {
            "day": day.isoformat(),
            "poops": items,
            "observations": observations,
        },
    }
