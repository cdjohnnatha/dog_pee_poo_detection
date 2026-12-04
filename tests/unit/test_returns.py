"""Spec 017 US1: returns to an uncleared poop (detect only)."""

import json
from datetime import UTC, datetime

from ellie.returns import Returns, is_night
from helpers import make_visit


def poop(vid: str, at: str) -> dict:
    return make_visit(id=vid, started_at=at, final_poop="poop", final_outcome="no_pee")


def back(vid: str = "v_20261201_050230", at: str = "2026-12-01T05:02:30Z", **kw) -> dict:
    return make_visit(id=vid, started_at=at, ended_at="2026-12-01T05:06:30Z", state="OPEN", **kw)


def test_return_recorded_for_poop_older_than_10_min(tmp_path):
    r = Returns(tmp_path / "returns.jsonl")
    row = r.open(back(), [poop("v_20261201_014726", "2026-12-01T01:47:26Z")], True)
    assert row["return_id"] == "r_v_20261201_050230"
    assert row["poops"][0]["age_min"] == 195
    assert row["night"] is True and row["nobody_home"] is True
    assert (tmp_path / "returns.jsonl").exists()


def test_young_poop_no_poop_or_person_give_no_return(tmp_path):
    r = Returns(tmp_path / "returns.jsonl")
    assert (
        r.open(back(at="2026-12-01T01:55:00Z"), [poop("v_p", "2026-12-01T01:47:26Z")], None) is None
    )
    assert r.open(back(), [], None) is None
    assert r.open(back(person_present=True), [poop("v_p", "2026-12-01T01:47:26Z")], None) is None


def test_the_visit_itself_or_a_later_poop_does_not_count(tmp_path):
    r = Returns(tmp_path / "returns.jsonl")
    visit = back()
    later = poop("v_later", "2026-12-01T06:00:00Z")
    assert r.open(visit, [{**visit, "final_poop": "poop"}, later], None) is None


def test_two_poops_oldest_first_and_one_return_per_visit(tmp_path):
    r = Returns(tmp_path / "returns.jsonl")
    poops = [poop("v_b", "2026-12-01T04:00:00Z"), poop("v_a", "2026-12-01T01:47:26Z")]
    row = r.open(back(), poops, None)
    assert [p["visit_id"] for p in row["poops"]] == ["v_a", "v_b"]
    assert r.open(back(), poops, None) is None


def test_complete_mark_and_reload(tmp_path):
    path = tmp_path / "returns.jsonl"
    r = Returns(path)
    r.open(back(), [poop("v_a", "2026-12-01T01:47:26Z")], False)
    done = r.complete(back(final_outcome="no_pee", final_poop="no_poop", coprophagy="suspected"))
    assert (
        done["stay_s"] == 240 and done["coprophagy"] == "suspected" and done["state"] == "complete"
    )
    assert r.view()["unmarked"] == 1
    marked = r.mark("r_v_20261201_050230", "ate", datetime(2026, 12, 1, 9, 0, tzinfo=UTC))
    assert marked["mark"] == "ate" and marked["marked_at"] == "2026-12-01T09:00:00Z"
    assert r.mark("r_v_20261201_050230", "bogus", datetime.now(UTC)) is None
    again = Returns(path)  # the last line per id wins
    assert again.view()["unmarked"] == 0 and again.view()["last"]["mark"] == "ate"
    assert len(path.read_text().splitlines()) == 3


def test_person_drops_the_return(tmp_path):
    r = Returns(tmp_path / "returns.jsonl")
    r.open(back(), [poop("v_a", "2026-12-01T01:47:26Z")], None)
    row = r.complete(back(person_present=True))
    assert row["state"] == "dropped"
    assert r.view()["total"] == 0


def test_restart_marks_open_returns_incomplete(tmp_path):
    path = tmp_path / "returns.jsonl"
    Returns(path).open(back(), [poop("v_a", "2026-12-01T01:47:26Z")], None)
    r = Returns(path)
    assert r.close_incomplete() == 1
    assert r.close_incomplete() == 0
    assert json.loads(path.read_text().splitlines()[-1])["incomplete"] is True


def test_night_window_is_local_time():
    assert is_night(datetime(2026, 12, 1, 0, 30, tzinfo=UTC))  # Lisbon = UTC in winter
    assert not is_night(datetime(2026, 12, 1, 7, 0, tzinfo=UTC))
    assert is_night(datetime(2026, 7, 1, 5, 30, tzinfo=UTC))  # 06:30 summer time
