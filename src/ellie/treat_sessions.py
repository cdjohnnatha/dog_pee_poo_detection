"""Treat sessions: clips of Ellie eating next to the tray, for the eating dataset (spec 017 US2).

The owner gives a treat on the floor next to the tray (never on the pad) and taps
"Ellie comendo aqui agora". The Frigate recording of [tap - CLIP_BEFORE, tap + CLIP_AFTER] is saved
the same day (Frigate keeps motion recordings 1 day) as `<YYYYMMDD_HHMMSS>.mp4` + `.json` sidecar.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CLIP_BEFORE = timedelta(seconds=10)
CLIP_AFTER = timedelta(seconds=60)
FETCH_DELAY_S = 90  # Frigate writes ~10 s segments: wait until the window is on disk
DEDUPE = timedelta(seconds=60)  # a second tap this close is the same session
GOAL = 25


def session_id(tap: datetime) -> str:
    return "t_" + tap.strftime("%Y%m%d_%H%M%S")


def window(tap: datetime) -> tuple[int, int]:
    """Unix seconds of the clip window around the tap."""
    return int((tap - CLIP_BEFORE).timestamp()), int((tap + CLIP_AFTER).timestamp())


class TreatSessions:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.items: dict[str, dict[str, Any]] = {}
        self._last_tap: datetime | None = None
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(row, dict) and row.get("session_id"):
                self.items[row["session_id"]] = row

    def accept(self, tap: datetime) -> bool:
        """False for a tap within DEDUPE of the previous accepted one."""
        if self._last_tap is not None and abs(tap - self._last_tap) < DEDUPE:
            return False
        self._last_tap = tap
        return True

    def save(
        self,
        tap: datetime,
        ir: bool | None,
        clip: bytes | None,
        status: str,
        note: str | None = None,
    ) -> dict[str, Any]:
        sid = session_id(tap)
        stem = sid.removeprefix("t_")
        start, end = window(tap)
        row: dict[str, Any] = {
            "session_id": sid,
            "tap_at": tap.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window": [start, end],
            "ir": ir,
            "clip": None,
            "status": status,
            "note": note,
        }
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if clip:
                (self.folder / f"{stem}.mp4").write_bytes(clip)
                row["clip"] = f"{stem}.mp4"
            (self.folder / f"{stem}.json").write_text(
                json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        except OSError:
            log.warning("could not write treat session %s", sid)
            row["status"] = "error"
        self.items[sid] = row
        return row

    def view(self) -> dict[str, Any]:
        saved = [r for r in self.items.values() if r["status"] == "saved"]
        last = max(self.items.values(), key=lambda r: r["tap_at"], default=None)
        return {
            "count": len(saved),
            "day": sum(1 for r in saved if r.get("ir") is False),
            "night": sum(1 for r in saved if r.get("ir") is True),
            "no_video": sum(1 for r in self.items.values() if r["status"] == "no_video"),
            "goal": GOAL,
            "last": last,
        }
