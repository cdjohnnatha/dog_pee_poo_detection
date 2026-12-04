"""Spec 017 US2: treat sessions (clips of Ellie eating next to the tray)."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from ellie.frames import FrameError
from ellie.treat_sessions import TreatSessions, session_id, window
from helpers import build_rig, make_visit

TAP = datetime(2026, 12, 5, 21, 30, 0, tzinfo=UTC)


def test_window_and_id():
    start, end = window(TAP)
    assert end - start == 70 and start == int(TAP.timestamp()) - 10
    assert session_id(TAP) == "t_20261205_213000"


def test_dedupe_60_s(tmp_path):
    t = TreatSessions(tmp_path / "eating")
    assert t.accept(TAP)
    assert not t.accept(TAP + timedelta(seconds=59))
    assert t.accept(TAP + timedelta(seconds=61))


def test_save_sidecar_and_view(tmp_path):
    folder = tmp_path / "eating"
    t = TreatSessions(folder)
    t.save(TAP, True, b"mp4", "saved")
    t.save(TAP + timedelta(minutes=5), False, None, "no_video")
    side = json.loads((folder / "20261205_213000.json").read_text())
    assert (
        side["clip"] == "20261205_213000.mp4" and side["ir"] is True and side["status"] == "saved"
    )
    assert (folder / "20261205_213000.mp4").read_bytes() == b"mp4"
    view = TreatSessions(folder).view()  # reloaded from the sidecars
    assert view == {**view, "count": 1, "night": 1, "day": 0, "no_video": 1, "goal": 25}


def _rig(tmp_path, clock, fetch):
    rig = build_rig(tmp_path, clock, fetch_clip=fetch)
    rig.service.treat_fetch_delay_s = 0
    return rig


@pytest.mark.asyncio
async def test_command_saves_clip_once(tmp_path, clock):
    calls = []

    async def fetch(start, end):
        calls.append((start, end))
        return b"clip"

    rig = _rig(tmp_path, clock, fetch)
    await rig.service.on_command("treat_session", b"{}")
    await rig.service.on_command("treat_session", b"{}")  # second tap: same session
    await rig.service.wait_idle()
    assert len(calls) == 1 and calls[0][1] - calls[0][0] == 70
    done = [b for t, b, _ in rig.published if t == "ellie/treat_session"]
    assert done[-1]["status"] == "saved" and done[-1]["count"] == 1
    assert list((tmp_path / "media" / "dataset" / "eating").glob("*.mp4"))


@pytest.mark.asyncio
async def test_no_recording_and_errors(tmp_path, clock):
    async def none(start, end):
        return None

    rig = _rig(tmp_path, clock, none)
    await rig.service.on_command(
        "treat_session", json.dumps({"at": "2026-12-05 21:30:00"}).encode()
    )
    await rig.service.wait_idle()
    assert [b for t, b, _ in rig.published if t == "ellie/treat_session"][-1][
        "status"
    ] == "no_video"

    async def boom(start, end):
        raise FrameError("HTTP 500")

    (tmp_path / "b").mkdir()
    rig2 = _rig(tmp_path / "b", clock, boom)
    await rig2.service.on_command("treat_session", b"{}")
    await rig2.service.wait_idle()
    assert [b for t, b, _ in rig2.published if t == "ellie/treat_session"][-1]["status"] == "error"


@pytest.mark.asyncio
async def test_return_published_and_marked(tmp_path, clock):
    rig = build_rig(tmp_path, clock)
    rig.store.insert_visit(make_visit(id="v_20261201_014726", started_at="2026-12-01T01:47:26Z",
                                      final_poop="poop", final_outcome="no_pee"))  # fmt: skip
    await rig.service.on_command("home", b'{"count": 0}')
    await rig.service._open_return(make_visit(id="v_20261201_050230",
                                              started_at="2026-12-01T05:02:30Z", state="OPEN"))  # fmt: skip
    start = [b for t, b, _ in rig.published if t == "ellie/coprophagy/return"][-1]
    assert (
        start["event"] == "start" and start["poop_age_min"] == 195 and start["nobody_home"] is True
    )
    await rig.service.on_command(
        "return_mark", b'{"return_id": "r_v_20261201_050230", "mark": "ate"}'
    )
    state = [b for t, b, _ in rig.published if t.endswith("/state")][-1]
    assert state["poop_returns"]["unmarked"] == 0 and state["poop_returns"]["last"]["mark"] == "ate"
