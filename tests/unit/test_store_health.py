"""Spec 019: the vet health log tables (migration 14)."""

import sqlite3

import pytest

from ellie.store import MIGRATIONS, Store

NOW = "2026-12-10T12:00:00Z"
LATER = "2026-12-10T13:00:00Z"


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "ellie.db"))
    yield s
    s.close()


def poop(vid="v_20261210_100000", **over):
    base = {
        "id": vid,
        "source": "auto",
        "started_at": "2026-12-10T10:00:00Z",
        "state": "LABELLED",
        "entries": 1,
        "person_present": False,
        "frigate_event_ids": [],
        "final_poop": "poop",
    }
    return {**base, **over}


def test_migration_14_marks_existing_poops_so_no_push_flood(tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    for version in range(13):
        db.executescript(
            f"BEGIN;\n{MIGRATIONS[version]}\nPRAGMA user_version = {version + 1};\nCOMMIT;"
        )
    db.execute(
        "INSERT INTO visits (id, source, started_at, state, entries, person_present,"
        " frigate_event_ids, final_poop) VALUES ('v_old', 'auto', '2026-12-01T10:00:00Z',"
        " 'LABELLED', 1, 0, '[]', 'poop')"
    )
    db.execute(
        "INSERT INTO visits (id, source, started_at, state, entries, person_present,"
        " frigate_event_ids, final_poop) VALUES ('v_nopoop', 'auto', '2026-12-01T11:00:00Z',"
        " 'LABELLED', 1, 0, '[]', 'no_poop')"
    )
    db.commit()
    db.close()
    s = Store(path)
    assert s.schema_version() == len(MIGRATIONS)
    assert s.get_visit("v_old")["health_question_at"] == "migration"
    assert s.get_visit("v_nopoop")["health_question_at"] is None
    s.close()


def test_check_constraints_reject_bad_values(store):
    store.insert_visit(poop())
    with pytest.raises(sqlite3.IntegrityError):
        store.upsert_poop_health("v_20261210_100000", {"blood": "maybe"}, "tab", NOW)
    with pytest.raises(sqlite3.IntegrityError):
        store.upsert_poop_health("v_20261210_100000", {"consistency": "runny"}, "tab", NOW)
    with pytest.raises(sqlite3.IntegrityError):
        store.upsert_poop_health("v_20261210_100000", {"blood": "no"}, "email", NOW)


def test_feeder_event_repeat_is_ignored(store):
    row = {"kind": "serving", "at": "2026-12-10T12:31:08Z", "grams": 30, "source": "routine"}
    assert store.insert_feeder_event(row) is True
    assert store.insert_feeder_event(row) is False
    events = store.feeder_events("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z")
    assert len(events) == 1 and events[0]["grams"] == 30


def test_poop_health_keeps_first_answered_at_and_latest_answer_wins(store):
    store.insert_visit(poop())
    vid = "v_20261210_100000"
    store.upsert_poop_health(vid, {"blood": "no", "consistency": "normal"}, "push", NOW)
    store.upsert_poop_health(vid, {"consistency": "soft", "note": "x" * 300}, "tab", LATER)
    row = store.poop_health_for([vid])[vid]
    assert row["blood"] == "no"  # untouched field kept
    assert row["consistency"] == "soft"  # latest wins
    assert row["answered_at"] == NOW and row["changed_at"] == LATER
    assert row["answered_via"] == "push"
    assert len(row["note"]) == 200


def test_health_poops_lists_only_counted_poops_from_start(store):
    store.insert_visit(poop("v_a", started_at="2026-12-09T10:00:00Z"))
    store.insert_visit(poop("v_b"))
    store.insert_visit(poop("v_c", final_poop="no_poop"))
    ids = [v["id"] for v in store.health_poops("2026-12-10T00:00:00Z")]
    assert ids == ["v_b"]


def test_observation_edit_keeps_created_and_delete_hides_it(store):
    row = {"id": "o_20261210_093000", "at": "2026-12-10T09:30:00Z", "prolapse": True}
    store.upsert_observation(row, NOW)
    store.upsert_observation({**row, "bum_blood": True, "note": "n"}, LATER)
    got = store.get_observation("o_20261210_093000")
    assert got["created_at"] == NOW and got["changed_at"] == LATER
    assert got["prolapse"] == 1 and got["bum_blood"] == 1
    assert len(store.observations("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z")) == 1
    assert store.soft_delete_observation("o_20261210_093000", LATER) is True
    assert store.observations("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z") == []
    assert len(store.observations("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z", True)) == 1
