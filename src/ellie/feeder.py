"""Meals of the Xiaomi feeder (spec 019 US3/US4): what dropped, what she ate, what the owner took.

Pure functions over `feeder_event` rows (kind serving | bout | weight, `at` UTC ISO) and the feeder
schedule. A meal is one serving; its window runs until the next serving. Nothing here guesses
silently: a big abrupt drop of the bowl that cannot be told from "she ate it all" is a question for
the owner (`removal`), and an unanswered one counts as eaten but stays flagged `unconfirmed`.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from ellie.counting import LOCAL_TZ, day_bounds_utc
from ellie.health import HEALTH_START_DAY

SOURCES = {2: "routine", 1: "ha", 0: "app"}
SLOT_TOLERANCE = timedelta(minutes=10)  # a serving this close to a slot is that slot
SLOT_GRACE = timedelta(minutes=30)  # a slot with no serving this long after it "did not drop"
PEAK_BEFORE = timedelta(seconds=90)  # the bowl fills while the food drops
PEAK_AFTER = timedelta(minutes=3)
EAT_DROP_G = 2.0  # the bowl is this much below the peak: she started eating
WAIT_FOR_EATING = timedelta(hours=3)  # no eating this long after serving: "não comeu"
REMOVAL_FRACTION = 0.9  # a bout this much of the serving ...
REMOVAL_STEP = 0.8  # ... that left the bowl in one step (the reading before "empty" was this full)
MAX_WEIGHT_G = 200.0  # a bowl reading above this is a sensor glitch (301 g seen on 2026-12-01)
REMOVAL_ANSWER_WINDOW = timedelta(hours=24)  # after this an open question counts as eaten
EMPTY_G = 2.0
REMOVAL_LOOKBACK = timedelta(minutes=4)
HORIZON = timedelta(hours=12)  # a serving is the last of the day: its window ends here
BOUT_PAIR_SECONDS = 5
MERGE_GAP = timedelta(minutes=10)


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class BoutPairer:
    """The feeder reports each eating bout as two events about 1 s apart: the day total
    (`Status` 1) then the bout grams (`Status` 0). Stored is one row per bout, with the total."""

    def __init__(self) -> None:
        self._total: tuple[datetime, float] | None = None

    def row(self, payload: dict) -> dict | None:
        """A store row for a payload of `ellie/cmd/feeder_event`, or None (total / invalid)."""
        kind = payload.get("kind")
        at, grams = payload.get("at"), payload.get("grams")
        if kind not in ("serving", "bout", "weight") or not isinstance(at, str):
            return None
        try:
            moment = parse(at)
        except ValueError:
            return None
        if kind == "weight":
            ok = isinstance(grams, int | float) and not isinstance(grams, bool)
            return {"kind": "weight", "at": _iso(moment), "grams": float(grams) if ok else None}
        if not isinstance(grams, int | float) or isinstance(grams, bool):
            return None
        if kind == "serving":
            source = SOURCES.get(payload.get("feeding_type"))
            return {"kind": "serving", "at": _iso(moment), "grams": float(grams), "source": source}
        if payload.get("status") == 1:
            self._total = (moment, float(grams))
            return None
        total = None
        if self._total and abs((moment - self._total[0]).total_seconds()) <= BOUT_PAIR_SECONDS:
            total = self._total[1]
        return {"kind": "bout", "at": _iso(moment), "grams": float(grams), "day_total": total}


def parse_schedule(raw: Any) -> list[tuple[int, float]]:
    """`[1,07300401,12300300,...]` -> [(minute of day, grams)]: HHMM then a 4-digit quantity whose
    tens are the grams (`0401` -> 40 g). Anything else yields no slot."""
    if not isinstance(raw, str):
        return []
    text = raw.strip().strip("[]")
    slots = []
    for part in text.split(",")[1:]:
        part = part.strip()
        if len(part) != 8 or not part.isdigit():
            continue
        hour, minute, qty = int(part[:2]), int(part[2:4]), int(part[4:])
        if hour > 23 or minute > 59:
            continue
        slots.append((hour * 60 + minute, float(qty // 10)))
    return sorted(slots)


def _slot_for(serving_at: datetime, slots: list[tuple[int, float]]) -> tuple[int, float] | None:
    local = serving_at.astimezone(LOCAL_TZ)
    minute = local.hour * 60 + local.minute
    best = min(slots, key=lambda s: abs(s[0] - minute), default=None)
    if best and abs(best[0] - minute) <= SLOT_TOLERANCE.total_seconds() / 60:
        return best
    return None


def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def build_meals(
    events: list[dict],
    slots: list[tuple[int, float]],
    labels: dict[str, dict],
    now: datetime,
) -> list[dict]:
    """One dict per serving, oldest first (see the module docstring). `events` must cover the
    servings of interest and the hours after them."""
    servings = _grouped([e for e in events if e["kind"] == "serving"])
    bouts = [e for e in events if e["kind"] == "bout"]
    weights = [
        e
        for e in events
        if e["kind"] == "weight" and e["grams"] is not None and e["grams"] <= MAX_WEIGHT_G
    ]
    meals = []
    for index, serving in enumerate(servings):
        at = parse(serving["at"])
        end = at + HORIZON
        if index + 1 < len(servings):
            end = min(end, parse(servings[index + 1]["at"]))
        meals.append(_meal(serving, at, end, slots, bouts, weights, labels, now))
    return meals


def _grouped(servings: list[dict]) -> list[dict]:
    """Servings less than MERGE_GAP apart are one meal (a few 10 g presses in a row): one row at
    the first time with the grams added up."""
    out: list[dict] = []
    last: datetime | None = None
    for serving in servings:
        at = parse(serving["at"])
        if out and last is not None and at - last < MERGE_GAP:
            merged = {**out[-1], "grams": (out[-1]["grams"] or 0) + (serving["grams"] or 0)}
            merged["parts"] = [*out[-1]["parts"], serving["at"]]
            out[-1] = merged
        else:
            out.append({**serving, "parts": [serving["at"]]})
        last = at
    return out


def _meal(serving, at, end, slots, bouts, weights, labels, now) -> dict:
    served_g = float(serving["grams"] or 0)
    source = serving.get("source")
    slot = _slot_for(at, slots) if source == "routine" else None
    window_w = [w for w in weights if at - PEAK_BEFORE <= parse(w["at"]) < end]
    peak_w = [w for w in window_w if parse(w["at"]) <= at + PEAK_AFTER]
    peak = max(peak_w, key=lambda w: w["grams"], default=None)
    level = peak["grams"] if peak else served_g
    peak_at = parse(peak["at"]) if peak else at
    started = next(
        (parse(w["at"]) for w in window_w if parse(w["at"]) > peak_at and w["grams"] <= level - EAT_DROP_G),
        None,
    )  # fmt: skip
    meal_bouts = [b for b in bouts if at <= parse(b["at"]) < end]
    # what the bowl really received: the feeder reports what it meant to drop (a press may add 10 g that
    # never arrives), so the peak of the bowl weight after each serving is the better number
    measured = _measured(serving["parts"], weights, end)
    if started is None and meal_bouts:
        started = parse(meal_bouts[0]["at"])  # no bowl data: the first bout is the best we have
    eaten = removed = 0.0
    removal = question = None
    for bout in meal_bouts:
        grams, bout_at = float(bout["grams"] or 0), parse(bout["at"])
        label = labels.get(bout["at"])
        info = _removal(bout, at, weights, by="unconfirmed")
        base_g = measured if measured is not None else served_g
        looks_removed = base_g > 0 and grams >= REMOVAL_FRACTION * base_g and info["abrupt"]
        if label and label["answer"] == "removed":
            removed += grams
            removal = {**info, "by": "owner"}
        elif label:
            eaten += grams
        elif looks_removed and now - bout_at < REMOVAL_ANSWER_WINDOW:
            eaten += grams  # provisional until the owner answers
            question = bout["at"]
            removal = info
        elif looks_removed:
            eaten += grams
            removal = info
        else:
            eaten += grams
    if not meal_bouts and started is None:
        status = "waiting" if now - at < WAIT_FOR_EATING else "not_eaten"
    elif removed and not eaten:
        status = "removed"
    else:
        status = "ate"
    expected = slot[1] if slot else None
    return {
        "served_at": serving["at"],
        "slot": _hhmm(slot[0]) if slot else None,
        "source": source,
        "expected_g": expected,
        "served_g": served_g,
        "dropped_g": round(max(measured if measured is not None else served_g, eaten + removed), 1),
        "level_g": level,
        "started_at": _iso(started) if started else None,
        "minutes_to_eat": round((started - at).total_seconds() / 60) if started else None,
        "eaten_g": round(eaten, 1),
        "removed_g": round(removed, 1),
        "status": status,
        "removal": removal,
        "question": question,
    }


def _measured(parts: list[str], weights: list[dict], end: datetime) -> float | None:
    """Sum of the bowl peaks after each serving of the meal; None without any bowl reading."""
    total, seen = 0.0, False
    for part in parts:
        at = parse(part)
        near = [
            w["grams"]
            for w in weights
            if at - PEAK_BEFORE <= parse(w["at"]) <= min(at + PEAK_AFTER, end)
        ]
        if near:
            total, seen = total + max(near), True
    return total if seen else None


def _removal(bout: dict, served_at: datetime, weights: list[dict], by: str) -> dict:
    """When the food left the bowl in one go: the first empty reading just before the bout."""
    bout_at = parse(bout["at"])
    near = [w for w in weights if bout_at - REMOVAL_LOOKBACK <= parse(w["at"]) <= bout_at]
    empty = next((w for w in near if w["grams"] <= EMPTY_G), None)
    when = parse(empty["at"]) if empty else bout_at
    before = [w for w in weights if empty and served_at <= parse(w["at"]) < parse(empty["at"])]
    grams = float(bout["grams"] or 0)
    # abrupt: the reading just before "empty" was (nearly) the whole bout, nothing in between
    abrupt = bool(before) and before[-1]["grams"] >= REMOVAL_STEP * grams > 0
    return {
        "abrupt": abrupt,
        "by": by,
        "bout_at": bout["at"],
        "at": _iso(when),
        "minutes_after_serving": round((when - served_at).total_seconds() / 60),
        "grams": float(bout["grams"] or 0),
    }


def not_dropped(day: date, slots, meals: list[dict], now: datetime) -> list[dict]:
    """Slots of `day` whose time passed (plus the grace) with no routine serving near them."""
    out = []
    for minute, grams in slots:
        slot_at = datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=LOCAL_TZ)
        if now < slot_at + SLOT_GRACE:
            continue
        if any(m["slot"] == _hhmm(minute) and local_day(m["served_at"]) == day for m in meals):
            continue
        out.append({
            "served_at": None, "slot": _hhmm(minute), "source": "routine", "expected_g": grams,
            "served_g": 0.0, "dropped_g": 0.0, "level_g": None, "started_at": None, "minutes_to_eat": None,
            "eaten_g": 0.0, "removed_g": 0.0, "status": "not_served", "removal": None,
            "question": None,
        })  # fmt: skip
    return out


def local_day(iso_text: str) -> date:
    return parse(iso_text).astimezone(LOCAL_TZ).date()


def day_meals(store: Any, day: date, slots: list[tuple[int, float]], now: datetime) -> list[dict]:
    """Meals served on a local day (plus dropped-nothing slots), oldest first."""
    start, end = day_bounds_utc(day)
    horizon = _iso(parse(end) + HORIZON)
    events = store.feeder_events(start, horizon)
    meals = build_meals(events, slots, store.bout_labels(), now)
    meals = [m for m in meals if local_day(m["served_at"]) == day]
    meals += not_dropped(day, slots, meals, now)
    return sorted(meals, key=_clock)


def _clock(meal: dict) -> str:
    """HH:MM of the serving (or of the slot that did not drop), to order a day."""
    if meal["served_at"]:
        return parse(meal["served_at"]).astimezone(LOCAL_TZ).strftime("%H:%M:%S")
    return f"{meal['slot']}:00"


def day_totals(meals: list[dict]) -> dict:
    """The day in numbers: expected, served, eaten, taken by the owner and meal counts."""
    return {
        "expected_g": sum(m["expected_g"] or 0 for m in meals if m["source"] == "routine"),
        "served_g": round(sum(m["dropped_g"] for m in meals), 1),  # what really fell
        "eaten_g": round(sum(m["eaten_g"] for m in meals), 1),
        "removed_g": round(sum(m["removed_g"] for m in meals), 1),
        "meals": sum(1 for m in meals if m["status"] != "not_served"),
        "meals_eaten": sum(1 for m in meals if m["status"] == "ate"),
        "meals_not_eaten": sum(1 for m in meals if m["status"] == "not_eaten"),
        "meals_removed": sum(1 for m in meals if m["status"] == "removed"),
    }


def removal_items(meals: list[dict]) -> list[dict]:
    """Open "did she eat it or did you take it?" questions, as `pending` items (kind removal)."""
    return [
        {
            "kind": "removal",
            "bout_at": m["question"],
            "served_at": m["served_at"],
            "slot": m["slot"],
            "grams": m["removal"]["grams"],
            "minutes_after_serving": m["removal"]["minutes_after_serving"],
            "at": m["removal"]["at"],
        }
        for m in meals
        if m["question"] and m["removal"]
    ]


def recent_days(store: Any, today: date, slots: list, now: datetime, count: int = 7) -> list[dict]:
    """`count` days ending today, newest first: the meals, the day in numbers, its closing record."""
    days = [today - timedelta(days=i) for i in range(count)]
    closed = store.meal_days(days[-1].isoformat(), today.isoformat())
    out = []
    for day in days:
        if day < HEALTH_START_DAY:
            break
        meals = day_meals(store, day, slots, now)
        record = closed.get(day.isoformat())
        out.append(
            {
                "day": day.isoformat(),
                "totals": day_totals(meals),
                "closed_at": record["recorded_at"] if record else None,
                "meals": meals,
            }
        )
    return out


CLOSE_AT = (23, 30)  # local time of the daily "how much did she eat" record


def close_days(store: Any, slots: list, now: datetime, only: date | None = None) -> list[date]:
    """Record the closing numbers of every finished day that has none (and of today from 23:30).

    `only` refreshes one already closed day (an answer changed its meals). Days without a single
    feeder event are skipped. Returns the days written.
    """
    local = now.astimezone(LOCAL_TZ)
    last = (
        local.date() if (local.hour, local.minute) >= CLOSE_AT else local.date() - timedelta(days=1)
    )
    closed = store.meal_days(HEALTH_START_DAY.isoformat())
    if only is not None:
        days = [only] if only.isoformat() in closed else []
    else:
        days, day = [], HEALTH_START_DAY
        while day <= last:
            if day.isoformat() not in closed:
                days.append(day)
            day += timedelta(days=1)
    written = []
    for day in days:
        meals = day_meals(store, day, slots, now)
        if not meals:
            continue
        store.upsert_meal_day(day.isoformat(), day_totals(meals), _iso(now))
        written.append(day)
    return written
