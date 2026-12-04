"""Frame capture, cropping and the clear-area reference frame."""

import asyncio
import io
import json
import logging
import os
import tempfile
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import httpx
from PIL import Image, UnidentifiedImageError

log = logging.getLogger(__name__)


HISTORY_SIZE = 5  # about five minutes of references (one per minute while the area is clear)
REFERENCE_LAG_S = 10.0


class FrameError(Exception):
    """A frame could not be fetched or cropped."""


async def fetch_frame(
    client: httpx.AsyncClient,
    go2rtc_url: str,
    camera: str,
    timeout: float = 10.0,
    retry_delay_s: float = 1.0,
) -> bytes:
    """Fetch a full-resolution JPEG frame from go2rtc.

    go2rtc answers 500 or takes several seconds now and then (2026-11-03: the frame of the minute
    after a pee failed), so one failed attempt is retried once before giving up.
    """
    url = f"{go2rtc_url}/api/frame.jpeg"
    error = "no attempt"
    for attempt in range(2):
        if attempt:
            await asyncio.sleep(retry_delay_s)
        try:
            resp = await client.get(url, params={"src": camera}, timeout=timeout)
        except httpx.HTTPError as exc:
            error = f"go2rtc request failed: {exc!r}"
            continue
        if resp.status_code != 200:
            error = f"go2rtc returned HTTP {resp.status_code}"
            continue
        if not resp.content:
            error = "go2rtc returned an empty body"
            continue
        return resp.content
    raise FrameError(error)


async def fetch_latest(
    client: httpx.AsyncClient, frigate_url: str, camera: str, timeout: float = 10.0
) -> bytes:
    """Frigate's latest frame of the camera (its detect stream, lower resolution).

    The fallback when go2rtc fails (2026-11-13 17:55-21:07, after a router restart: go2rtc answered
    500 or timed out for hours while Frigate still detected her at 19:37, ADR-0020).
    """
    url = f"{frigate_url}/api/{camera}/latest.jpg"
    try:
        resp = await client.get(url, params={"quality": 95}, timeout=timeout)
    except httpx.HTTPError as exc:
        raise FrameError(f"Frigate latest frame failed: {exc!r}") from exc
    if resp.status_code != 200 or not resp.content:
        raise FrameError(f"Frigate latest frame returned HTTP {resp.status_code}")
    return resp.content


async def fetch_range_clip(
    client: httpx.AsyncClient,
    frigate_url: str,
    camera: str,
    start: int,
    end: int,
    timeout: float = 60.0,
) -> bytes | None:
    """Frigate's recording of [start, end] (unix seconds) as mp4 (spec 017 treat sessions).

    None when Frigate has no recording there (HTTP 400 "No recordings found", motion retention);
    FrameError on any other failure.
    """
    url = f"{frigate_url}/api/{camera}/start/{start}/end/{end}/clip.mp4"
    try:
        resp = await client.get(url, timeout=timeout)
    except httpx.HTTPError as exc:
        raise FrameError(f"Frigate clip failed: {exc!r}") from exc
    if resp.status_code == 400 and b"No recordings" in resp.content:
        return None
    if resp.status_code != 200 or not resp.content:
        raise FrameError(f"Frigate clip returned HTTP {resp.status_code}")
    return resp.content


async def fetch_snapshot(
    client: httpx.AsyncClient, frigate_url: str, event_id: str, timeout: float = 10.0
) -> bytes | None:
    """Fetch the Frigate event snapshot; best effort, None on any failure."""
    url = f"{frigate_url}/api/events/{event_id}/snapshot.jpg"
    try:
        resp = await client.get(url, params={"crop": 0}, timeout=timeout)
    except httpx.HTTPError:
        return None
    if resp.status_code != 200 or not resp.content:
        return None
    return resp.content


def crop(jpeg: bytes, area: tuple[float, float, float, float], quality: int = 90) -> bytes:
    """Crop a JPEG to a normalised (x1, y1, x2, y2) area, without resizing."""
    try:
        img = Image.open(io.BytesIO(jpeg))
        img.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise FrameError(f"not a valid image: {exc!r}") from exc
    w, h = img.size
    x1, y1, x2, y2 = area
    box = (
        max(0, min(w, round(x1 * w))),
        max(0, min(h, round(y1 * h))),
        max(0, min(w, round(x2 * w))),
        max(0, min(h, round(y2 * h))),
    )
    if box[2] <= box[0] or box[3] <= box[1]:
        raise FrameError(f"empty crop box {area}")
    out = io.BytesIO()
    img.convert("RGB").crop(box).save(out, format="JPEG", quality=quality)
    return out.getvalue()


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ReferenceKeeper:
    """Holds the latest clear-area crop and when it was taken, persisted on disk."""

    def __init__(self, directory: Path, clock: Callable[[], datetime]) -> None:
        self._dir = directory
        self._clock = clock
        self._cache: tuple[bytes, datetime] | None = None
        self._history: deque[tuple[bytes, datetime]] = deque(maxlen=HISTORY_SIZE)

    def update(self, jpeg_crop: bytes) -> None:
        """Store a new reference crop stamped with the current time."""
        now = self._clock()
        self._dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(self._dir / "latest.jpg", jpeg_crop)
        _atomic_write(self._dir / "latest.json", json.dumps({"at": now.isoformat()}).encode())
        self._cache = (jpeg_crop, now)
        self._history.append(self._cache)

    def discard(self, jpeg_crop: bytes) -> None:
        """Forget a frame that turned out to show someone (2026-11-09 13:08: an occluded after
        frame became the "before" of the next presence). The newest remaining one is kept."""
        self._history = deque((h for h in self._history if h[0] != jpeg_crop),
                              maxlen=HISTORY_SIZE)  # fmt: skip
        if self._cache is not None and self._cache[0] == jpeg_crop:
            self._cache = self._history[-1] if self._history else None
            if self._cache is not None:
                _atomic_write(self._dir / "latest.jpg", self._cache[0])
                meta = json.dumps({"at": self._cache[1].isoformat()}).encode()
                _atomic_write(self._dir / "latest.json", meta)

    def before(
        self, moment: datetime, lag_s: float = REFERENCE_LAG_S
    ) -> tuple[bytes, datetime] | None:
        """The reference to use as "before" for something that started at `moment`.

        Frigate counts a person or dog 1-3 s after they appear in the frame, so the newest
        reference may already show someone entering. Prefer one taken at least `lag_s` earlier;
        fall back to the newest (or the one on disk after a restart) when none is old enough.
        """
        for jpeg, at in reversed(self._history):
            if (moment - at).total_seconds() >= lag_s:
                return jpeg, at
        return self.latest()

    def latest(self) -> tuple[bytes, datetime] | None:
        """Return the reference and its time, from memory or disk, else None."""
        if self._cache is not None:
            return self._cache
        try:
            data = (self._dir / "latest.jpg").read_bytes()
            meta = json.loads((self._dir / "latest.json").read_text())
            at = datetime.fromisoformat(meta["at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not data or at.tzinfo is None:
            return None
        self._cache = (data, at)
        return self._cache

    def age_s(self) -> int | None:
        """Seconds since the reference was stored, or None if there is none."""
        ref = self.latest()
        if ref is None:
            return None
        return int((self._clock() - ref[1]).total_seconds())
