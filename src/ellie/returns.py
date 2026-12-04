"""Returns to an uncleared poop (spec 017 US1, ADR-0001 of spec 017; detect only, spec 003 ADR-0037).

A return is a visit that starts while a counted poop nobody cleared is at least RETURN_MIN_AGE old.
It is recorded, never acted on. One JSON line per change in `returns.jsonl`; the last line per
`return_id` wins, so the file is an append-only history that survives restarts.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

from ellie.counting import LOCAL_TZ

log = logging.getLogger(__name__)

RETURN_MIN_AGE = timedelta(minutes=10)  # younger: she is still around the poop she just made
NIGHT_FROM, NIGHT_TO = time(0, 30), time(7, 0)
MARKS = ("ate", "sniffed", "peed", "passed", "unknown")
RECENT = 10


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_night(moment: datetime) -> bool:
    local = moment.astimezone(LOCAL_TZ).time()
    return NIGHT_FROM <= local < NIGHT_TO


class Returns:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: dict[str, dict[str, Any]] = {}
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            lines = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("return_id"):
                self.items[row["return_id"]] = row

    def _write(self, row: dict[str, Any]) -> dict[str, Any]:
        self.items[row["return_id"]] = row
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            log.warning("could not write %s", self.path)
        return row

    def open(
        self,
        visit: dict,
        open_poops: list[dict],
        nobody_home: bool | None,
    ) -> dict[str, Any] | None:
        """A return when the visit starts with an uncleared poop >= RETURN_MIN_AGE; else None."""
        return_id = f"r_{visit['id']}"
        if return_id in self.items or visit.get("person_present"):
            return None
        started = _parse(visit["started_at"])
        poops = sorted(
            (
                {
                    "visit_id": p["id"],
                    "at": p["started_at"],
                    "age_min": int((started - _parse(p["started_at"])).total_seconds() // 60),
                }
                for p in open_poops
                if p["id"] != visit["id"] and _parse(p["started_at"]) < started
            ),
            key=lambda p: p["at"],
        )
        if not poops or poops[0]["age_min"] < RETURN_MIN_AGE.total_seconds() // 60:
            return None
        return self._write({
            "return_id": return_id,
            "visit_id": visit["id"],
            "state": "open",
            "started_at": visit["started_at"],
            "ended_at": None,
            "stay_s": None,
            "poops": poops,
            "night": is_night(started),
            "nobody_home": nobody_home,
            "outcome": None,
            "poop": None,
            "coprophagy": None,
            "mark": None,
            "marked_at": None,
            "incomplete": False,
        })  # fmt: skip

    def complete(self, visit: dict) -> dict[str, Any] | None:
        """Fill in the end of the return once the visit is decided; a person drops it (ADR-0035)."""
        row = self.items.get(f"r_{visit['id']}")
        if row is None or row["state"] == "dropped":
            return None
        if visit.get("person_present"):
            return self._write({**row, "state": "dropped", "dropped": "person"})
        stay = None
        if visit.get("ended_at"):
            stay = int((_parse(visit["ended_at"]) - _parse(visit["started_at"])).total_seconds())
        return self._write({
            **row,
            "state": "marked" if row.get("mark") else "complete",
            "ended_at": visit.get("ended_at"),
            "stay_s": stay,
            "outcome": visit.get("final_outcome"),
            "poop": visit.get("final_poop"),
            "coprophagy": visit.get("coprophagy"),
            "incomplete": False,
        })  # fmt: skip

    def mark(self, return_id: str, mark: str, now: datetime) -> dict[str, Any] | None:
        row = self.items.get(return_id)
        if row is None or mark not in MARKS or row["state"] == "dropped":
            return None
        return self._write({**row, "state": "marked", "mark": mark, "marked_at": _iso(now)})

    def close_incomplete(self) -> int:
        """After a restart: open returns lost their end; they stay, marked incomplete."""
        stale = [r for r in self.items.values() if r["state"] == "open" and not r["incomplete"]]
        for row in stale:
            self._write({**row, "incomplete": True})
        return len(stale)

    def view(self) -> dict[str, Any]:
        rows = sorted(
            (r for r in self.items.values() if r["state"] != "dropped"),
            key=lambda r: r["started_at"],
            reverse=True,
        )
        return {
            "unmarked": sum(1 for r in rows if not r.get("mark")),
            "total": len(rows),
            "last": rows[0] if rows else None,
            "recent": rows[:RECENT],
        }
