#!/usr/bin/env python3
"""Backfill the feeder history of spec 019 from the Home Assistant history API.

Reads the serving events, the eating-bout events and the live bowl weight of the Xiaomi feeder and
writes one JSON per line in the payload schema of `ellie/cmd/feeder_event` (contracts/mqtt.md):

    {"kind": "serving", "at": "...Z", "grams": 30, "feeding_type": 2}
    {"kind": "bout",    "at": "...Z", "grams": 29, "status": 0}      (status 1 = day total, merged by the app)
    {"kind": "weight",  "at": "...Z", "grams": 4.0}                   (grams null = unknown/unavailable)

Then publish `ellie/cmd/feeder_import {"file": "<out>"}`. The app ignores repeats, so it can run twice.
Standard library only; the token comes from a file and is never printed.

    python3 -I tools/import_feeder_history.py --since 2026-12-10 --token-file /root/tmp/claude-token
"""

import argparse
import json
import ssl
import sys
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

SERVING = "event.xiaomi_de_644499076_iv2001_food_out_complete_e_2_5"
BOUT = "event.xiaomi_de_644499076_iv2001_day_eaten_food_e_2_1"
WEIGHT = "sensor.xiaomi_de_644499076_iv2001_eaten_food_measure_p_2_22"
BAD = {"unknown", "unavailable", "none", ""}


def utc_text(value: str) -> str | None:
    """`2026-12-10T12:34:19.286+00:00` / `...Z` -> `2026-12-10T12:34:19Z` (None when not a time)."""
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(base: str, token: str, entity: str, since: str, until: str) -> list[dict]:
    query = urllib.parse.urlencode({"filter_entity_id": entity, "end_time": until})
    url = f"{base}/api/history/period/{since}?{query}"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = (
        False,
        ssl.CERT_NONE,
    )  # own certificate (like curl -k)
    with urllib.request.urlopen(request, context=context, timeout=120) as response:
        data = json.load(response)
    return data[0] if data else []


def events(rows: list[dict], kind: str) -> list[dict]:
    """Event rows; a restart repeats the last event state, so each event time counts once."""
    seen: set[str] = set()
    out = []
    for row in rows:
        state, attrs = str(row["state"]), row.get("attributes") or {}
        at = None if state.lower() in BAD else utc_text(state)
        if at is None or at in seen or attrs.get("event_type") is None:
            continue
        seen.add(at)
        if kind == "serving":
            out.append({"kind": "serving", "at": at, "grams": attrs.get("Feeding Measure"),
                        "feeding_type": attrs.get("Feeding Type")})  # fmt: skip
        else:
            out.append({"kind": "bout", "at": at, "grams": attrs.get("Eaten Food Measure"),
                        "status": attrs.get("Status")})  # fmt: skip
    return out


def weights(rows: list[dict]) -> list[dict]:
    out, seen = [], set()
    for row in rows:
        at = utc_text(str(row.get("last_changed", "")))
        if at is None or at in seen:
            continue
        seen.add(at)
        try:
            grams = float(row["state"])
        except (TypeError, ValueError):
            grams = None  # unknown / unavailable: a gap in the data (FR-012)
        out.append({"kind": "weight", "at": at, "grams": grams})
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--since", required=True, help="first day, YYYY-MM-DD (UTC midnight)")
    parser.add_argument("--until", default=None, help="end, ISO time (default: now)")
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--url", default="https://homeassistant.local")
    parser.add_argument("--out", default="/media/ellie/import/feeder_history.jsonl")
    args = parser.parse_args()
    token = Path(args.token_file).read_text().strip()
    since = f"{args.since}T00:00:00Z"
    until = args.until or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = (
        events(fetch(args.url, token, SERVING, since, until), "serving")
        + events(fetch(args.url, token, BOUT, since, until), "bout")
        + weights(fetch(args.url, token, WEIGHT, since, until))
    )
    rows.sort(key=lambda r: (r["at"], r["kind"]))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    counts = {k: sum(1 for r in rows if r["kind"] == k) for k in ("serving", "bout", "weight")}
    print(f"{out}: {counts}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
