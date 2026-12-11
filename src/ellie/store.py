"""SQLite persistence for visits, analyses and settings.

All SQL lives here. Times are UTC ISO-8601 text; JSON columns are encoded and
decoded at this boundary so callers only see Python lists, dicts and bools.
"""

import json
import sqlite3
from typing import Any

MIGRATIONS: list[str] = [
    # 1: visits, analyses, settings
    """
    CREATE TABLE visits (
        id TEXT PRIMARY KEY,
        source TEXT NOT NULL CHECK (source IN ('auto', 'manual')),
        started_at TEXT NOT NULL,
        ended_at TEXT,
        entries INTEGER NOT NULL DEFAULT 1 CHECK (entries >= 1),
        person_present INTEGER NOT NULL DEFAULT 0,
        frigate_event_ids TEXT NOT NULL DEFAULT '[]',
        before_age_s INTEGER,
        state TEXT NOT NULL CHECK (state IN
            ('IDLE', 'OPEN', 'CLOSING', 'CAPTURING', 'ANALYSING', 'DECIDED', 'LABELLED')),
        auto_outcome TEXT CHECK (auto_outcome IN ('pee', 'no_pee', 'uncertain', 'unknown')),
        final_outcome TEXT CHECK (final_outcome IN ('pee', 'no_pee', 'unknown')),
        poop_observed TEXT NOT NULL DEFAULT 'none'
            CHECK (poop_observed IN ('none', 'on_pad', 'beside_tray', 'unsure')),
        reason TEXT,
        needs_review INTEGER NOT NULL DEFAULT 0,
        deciding_analyser TEXT
    );
    CREATE INDEX idx_visits_started_at ON visits(started_at);
    CREATE INDEX idx_visits_needs_review ON visits(needs_review);
    CREATE TABLE analyses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        visit_id TEXT NOT NULL REFERENCES visits(id),
        analyser TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('deciding', 'shadow')),
        result TEXT,
        outcome TEXT,
        latency_ms INTEGER,
        error TEXT,
        cost_units TEXT,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    CREATE INDEX idx_analyses_visit ON analyses(visit_id);
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # 2: seconds she stood on the pad itself (zone tray_pad), kept as evidence
    "ALTER TABLE visits ADD COLUMN on_pad_s REAL;",
    # 3: the owner's answers; the latest label of a visit decides its final outcome
    """
    CREATE TABLE labels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        visit_id TEXT NOT NULL REFERENCES visits(id),
        label TEXT NOT NULL CHECK (label IN ('pee', 'no_pee')),
        channel TEXT NOT NULL
            CHECK (channel IN ('notification', 'dashboard', 'manual_add', 'reject_last')),
        labelled_by TEXT,
        at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        previous_final_outcome TEXT
            CHECK (previous_final_outcome IN ('pee', 'no_pee', 'unknown'))
    );
    CREATE INDEX idx_labels_visit ON labels(visit_id);
    """,
    # 4: person presences at the tray and the pad changes derived from them (US7)
    """
    CREATE TABLE presences (
        id TEXT PRIMARY KEY,
        started_at TEXT NOT NULL,
        ended_at TEXT,
        state TEXT NOT NULL CHECK (state IN ('PRESENT', 'ANALYSING', 'DECIDED')),
        auto_outcome TEXT
            CHECK (auto_outcome IN ('replaced', 'not_replaced', 'uncertain', 'unknown')),
        final_outcome TEXT CHECK (final_outcome IN ('replaced', 'not_replaced', 'unknown')),
        poop_removed INTEGER,
        reason TEXT,
        analysis TEXT,
        cost_units TEXT,
        needs_review INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE pad_changes (
        id TEXT PRIMARY KEY,
        at TEXT NOT NULL,
        source TEXT NOT NULL CHECK (source IN ('detected', 'confirmed', 'visit', 'manual')),
        presence_id TEXT REFERENCES presences(id),
        visit_id TEXT REFERENCES visits(id),
        pad_color TEXT,
        undone_at TEXT
    );
    CREATE INDEX idx_pad_changes_at ON pad_changes(at);
    """,
    # 5: a "person" presence whose pee/poop check (promotion) has not finished survives a restart
    """
    ALTER TABLE presences ADD COLUMN promotion_pending INTEGER NOT NULL DEFAULT 0;
    """,
    # 6: the poop outcome next to the pee one (ADR-0014), "poop present" bookkeeping and labels
    # that carry a kind. SQLite cannot widen a CHECK, so the labels table is rebuilt.
    """
    ALTER TABLE visits ADD COLUMN auto_poop TEXT
        CHECK (auto_poop IN ('poop', 'no_poop', 'uncertain', 'unknown'));
    ALTER TABLE visits ADD COLUMN final_poop TEXT
        CHECK (final_poop IN ('poop', 'no_poop', 'unknown'));
    ALTER TABLE visits ADD COLUMN poop_cleared_at TEXT;
    ALTER TABLE visits ADD COLUMN poop_cleared_by TEXT
        CHECK (poop_cleared_by IN ('watch', 'pad_change', 'owner', 'timeout', 'migration'));
    UPDATE visits SET
        auto_poop = CASE poop_observed
            WHEN 'on_pad' THEN 'poop' WHEN 'beside_tray' THEN 'poop'
            WHEN 'none' THEN 'no_poop' ELSE 'uncertain' END,
        final_poop = CASE poop_observed
            WHEN 'on_pad' THEN 'poop' WHEN 'beside_tray' THEN 'poop'
            WHEN 'none' THEN 'no_poop' ELSE 'unknown' END
        WHERE source = 'auto' AND state IN ('DECIDED', 'LABELLED')
            AND auto_outcome IN ('pee', 'no_pee', 'uncertain');
    UPDATE visits SET poop_cleared_at = COALESCE(ended_at, started_at),
        poop_cleared_by = 'migration' WHERE final_poop = 'poop';
    CREATE TABLE labels_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        visit_id TEXT NOT NULL REFERENCES visits(id),
        label TEXT NOT NULL CHECK (label IN ('pee', 'no_pee', 'poop', 'no_poop')),
        channel TEXT NOT NULL
            CHECK (channel IN ('notification', 'dashboard', 'manual_add', 'reject_last')),
        labelled_by TEXT,
        at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        previous_final_outcome TEXT
            CHECK (previous_final_outcome IN ('pee', 'no_pee', 'unknown', 'poop', 'no_poop')),
        kind TEXT NOT NULL DEFAULT 'pee' CHECK (kind IN ('pee', 'poop'))
    );
    INSERT INTO labels_new (id, visit_id, label, channel, labelled_by, at, previous_final_outcome)
        SELECT id, visit_id, label, channel, labelled_by, at, previous_final_outcome FROM labels;
    DROP TABLE labels;
    ALTER TABLE labels_new RENAME TO labels;
    CREATE INDEX idx_labels_visit ON labels(visit_id);
    """,
    # 7: where the pee was (prompt pee_v4); a pee outside the pad means the pad is full
    """
    ALTER TABLE visits ADD COLUMN pee_where TEXT
        CHECK (pee_where IN ('none', 'on_pad', 'off_pad', 'both'));
    """,
    # 8: a pee found by the stain census (ADR-0020): the visit whose census added it, and the
    # start of the window it must have happened in (the window ends when that visit started)
    """
    ALTER TABLE visits ADD COLUMN found_by TEXT;
    ALTER TABLE visits ADD COLUMN found_from TEXT;
    """,
    # 9: a poop the owner saw on a walk (manual, ADR-0021): counted like any other, never at home
    """
    ALTER TABLE visits ADD COLUMN poop_walk INTEGER NOT NULL DEFAULT 0;
    """,
    # 10: the owner answered in doubt (2026-11-20): which photos were bad and why. Doubtful
    # answers stay out of the accuracy and are reviewed apart
    """
    ALTER TABLE labels ADD COLUMN doubt_photos TEXT
        CHECK (doubt_photos IN ('before', 'after', 'both', 'none'));
    ALTER TABLE labels ADD COLUMN doubt_reason TEXT
        CHECK (doubt_reason IN ('glare', 'old_stain', 'other'));
    """,
    # 11: a pee on the floor (2026-11-23, ADR-0029): who said so (the analyser's pee_where or the
    # owner's "Ela fez xixi no chão") and when the floor was cleaned (owner, pad change, timeout)
    """
    ALTER TABLE visits ADD COLUMN pee_where_by TEXT CHECK (pee_where_by IN ('analyser', 'owner'));
    ALTER TABLE visits ADD COLUMN floor_cleared_at TEXT;
    ALTER TABLE visits ADD COLUMN floor_cleared_by TEXT
        CHECK (floor_cleared_by IN ('owner', 'pad_change', 'timeout', 'migration'));
    UPDATE visits SET pee_where_by = 'analyser' WHERE pee_where IS NOT NULL;
    UPDATE visits SET floor_cleared_at = COALESCE(ended_at, started_at), floor_cleared_by = 'migration'
        WHERE pee_where IN ('off_pad', 'both');
    """,
    # 12: "Movi a bandeja" (2026-11-30, ADR-0034): a question that came from the owner moving the
    # tray, not from Ellie. SQLite cannot change a CHECK, so the labels table is rebuilt.
    """
    CREATE TABLE labels_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        visit_id TEXT NOT NULL REFERENCES visits(id),
        label TEXT NOT NULL CHECK (label IN ('pee', 'no_pee', 'poop', 'no_poop')),
        channel TEXT NOT NULL
            CHECK (channel IN ('notification', 'dashboard', 'manual_add', 'reject_last')),
        labelled_by TEXT,
        at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        previous_final_outcome TEXT
            CHECK (previous_final_outcome IN ('pee', 'no_pee', 'unknown', 'poop', 'no_poop')),
        kind TEXT NOT NULL DEFAULT 'pee' CHECK (kind IN ('pee', 'poop')),
        doubt_photos TEXT CHECK (doubt_photos IN ('before', 'after', 'both', 'none')),
        doubt_reason TEXT CHECK (doubt_reason IN ('glare', 'old_stain', 'other', 'tray_moved'))
    );
    INSERT INTO labels_new (id, visit_id, label, channel, labelled_by, at, previous_final_outcome,
                            kind, doubt_photos, doubt_reason)
        SELECT id, visit_id, label, channel, labelled_by, at, previous_final_outcome, kind,
               doubt_photos, doubt_reason FROM labels;
    DROP TABLE labels;
    ALTER TABLE labels_new RENAME TO labels;
    CREATE INDEX idx_labels_visit ON labels(visit_id);
    """,
    # 13: coprophagy (2026-12-01, ADR-0035): an earlier poop gone during this visit. `coprophagy`
    # is suspected (the app asks), eaten or not_eaten (the owner's answer); `coprophagy_of` is the
    # visit of the poop that went.
    """
    ALTER TABLE visits ADD COLUMN coprophagy TEXT
        CHECK (coprophagy IN ('suspected', 'eaten', 'not_eaten'));
    ALTER TABLE visits ADD COLUMN coprophagy_of TEXT;
    """,
    # 14: vet health log (spec 019, ADR-0001/0005): the owner's answers per poop, free observations,
    # raw feeder events and the owner's "ate / removed" answers. Kept until the owner asks to delete
    # (FR-021): nothing here is ever purged. `health_question_at`: when the push question was sent
    # for a poop ('migration' = older than this feature, 'manual' = no push), so it goes out once.
    """
    CREATE TABLE poop_health (
        visit_id TEXT PRIMARY KEY REFERENCES visits(id),
        blood TEXT CHECK (blood IN ('yes', 'no', 'not_seen')),
        prolapse TEXT CHECK (prolapse IN ('yes', 'no', 'not_seen')),
        bum_blood TEXT CHECK (bum_blood IN ('yes', 'no', 'not_seen')),
        consistency TEXT
            CHECK (consistency IN ('hard', 'normal', 'soft', 'diarrhoea', 'not_seen')),
        note TEXT CHECK (note IS NULL OR length(note) <= 200),
        answered_via TEXT NOT NULL CHECK (answered_via IN ('push', 'tab')),
        answered_at TEXT NOT NULL,
        changed_at TEXT NOT NULL
    );
    CREATE TABLE health_observation (
        id TEXT PRIMARY KEY,
        at TEXT NOT NULL,
        prolapse INTEGER NOT NULL DEFAULT 0 CHECK (prolapse IN (0, 1)),
        bum_blood INTEGER NOT NULL DEFAULT 0 CHECK (bum_blood IN (0, 1)),
        note TEXT CHECK (note IS NULL OR length(note) <= 200),
        created_at TEXT NOT NULL,
        changed_at TEXT NOT NULL,
        deleted_at TEXT
    );
    CREATE INDEX idx_health_observation_at ON health_observation(at);
    CREATE TABLE feeder_event (
        kind TEXT NOT NULL CHECK (kind IN ('serving', 'bout', 'weight')),
        at TEXT NOT NULL,
        grams REAL,
        source TEXT CHECK (source IN ('routine', 'ha', 'app')),
        day_total REAL,
        PRIMARY KEY (kind, at)
    );
    CREATE TABLE bout_label (
        bout_at TEXT PRIMARY KEY,
        answer TEXT NOT NULL CHECK (answer IN ('ate', 'removed')),
        answered_at TEXT NOT NULL
    );
    ALTER TABLE visits ADD COLUMN health_question_at TEXT;
    UPDATE visits SET health_question_at = 'migration' WHERE final_poop = 'poop';
    """,
    # 15: one closing record per day of food (spec 019, nothing here is purged)
    """
    CREATE TABLE meal_day (
        day TEXT PRIMARY KEY,
        expected_g REAL NOT NULL,
        served_g REAL NOT NULL,  -- what really fell (measured), not what the feeder reported
        eaten_g REAL NOT NULL,
        removed_g REAL NOT NULL,
        meals INTEGER NOT NULL,
        meals_eaten INTEGER NOT NULL,
        meals_not_eaten INTEGER NOT NULL,
        meals_removed INTEGER NOT NULL,
        recorded_at TEXT NOT NULL
    );
    """,
]

# a visit is in the review list for a pee it could not decide, a poop it was unsure about, or a
# poop that went while she was there (ADR-0035)
_NEEDS_REVIEW = (
    "(needs_review = 1 OR (auto_poop = 'uncertain' AND final_poop IS NULL)"
    " OR coprophagy = 'suspected')"
)
_VISIT_COLUMNS = (
    "id",
    "source",
    "started_at",
    "ended_at",
    "entries",
    "person_present",
    "frigate_event_ids",
    "before_age_s",
    "state",
    "auto_outcome",
    "final_outcome",
    "poop_observed",
    "reason",
    "needs_review",
    "deciding_analyser",
    "on_pad_s",
    "auto_poop",
    "final_poop",
    "poop_cleared_at",
    "poop_cleared_by",
    "pee_where",
    "found_by",
    "found_from",
    "poop_walk",
    "pee_where_by",
    "floor_cleared_at",
    "floor_cleared_by",
    "coprophagy",
    "coprophagy_of",
    "health_question_at",
)
_PRESENCE_COLUMNS = (
    "id",
    "started_at",
    "ended_at",
    "state",
    "auto_outcome",
    "final_outcome",
    "poop_removed",
    "reason",
    "analysis",
    "cost_units",
    "needs_review",
    "promotion_pending",
)
_PAD_CHANGE_COLUMNS = ("id", "at", "source", "presence_id", "visit_id", "pad_color", "undone_at")
_BOOL_FIELDS = (
    "person_present",
    "needs_review",
    "poop_removed",
    "promotion_pending",
    "poop_walk",
)
_JSON_FIELDS = ("frigate_event_ids", "analysis", "cost_units")


def _encode(field: str, value: Any) -> Any:
    if field in _JSON_FIELDS:
        return json.dumps(value)
    if field in _BOOL_FIELDS and value is not None:
        return int(bool(value))
    return value


def _visit_from_row(row: sqlite3.Row) -> dict:
    visit = dict(row)
    for field in ("person_present", "needs_review", "poop_walk"):
        if visit[field] is not None:
            visit[field] = bool(visit[field])
    if visit["frigate_event_ids"] is not None:
        visit["frigate_event_ids"] = json.loads(visit["frigate_event_ids"])
    return visit


def _loads(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def _dumps(value: Any) -> str | None:
    return None if value is None else json.dumps(value)


class Store:
    """Single-connection SQLite store; migrations run on open."""

    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def close(self) -> None:
        self._db.close()

    def schema_version(self) -> int:
        return self._db.execute("PRAGMA user_version").fetchone()[0]

    def _migrate(self) -> None:
        for version in range(self.schema_version(), len(MIGRATIONS)):
            # One transaction per migration (SQLite DDL is transactional): a crash or an error
            # half way rolls everything back, so the retry on the next start starts clean
            # instead of failing on "duplicate column name" for ever.
            try:
                self._db.executescript(
                    f"BEGIN;\n{MIGRATIONS[version]}\nPRAGMA user_version = {version + 1};\nCOMMIT;"
                )
            except sqlite3.Error:
                if self._db.in_transaction:
                    self._db.rollback()
                raise

    def insert_visit(self, visit: dict) -> None:
        unknown = set(visit) - set(_VISIT_COLUMNS)
        if unknown:
            raise ValueError(f"unknown visit fields: {sorted(unknown)}")
        columns = list(visit)
        sql = (
            f"INSERT INTO visits ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"
        )
        with self._db:
            self._db.execute(sql, [_encode(c, visit[c]) for c in columns])

    def update_visit(self, visit_id: str, **fields: Any) -> None:
        unknown = set(fields) - set(_VISIT_COLUMNS)
        if unknown or "id" in fields:
            raise ValueError(
                f"unknown or immutable visit fields: {sorted(unknown | {'id'} & set(fields))}"
            )
        if not fields:
            if self.get_visit(visit_id) is None:
                raise KeyError(visit_id)
            return
        assignments = ", ".join(f"{c} = ?" for c in fields)
        sql = f"UPDATE visits SET {assignments} WHERE id = ?"
        with self._db:
            cur = self._db.execute(sql, [*(_encode(c, v) for c, v in fields.items()), visit_id])
        if cur.rowcount == 0:
            raise KeyError(visit_id)

    def get_visit(self, visit_id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM visits WHERE id = ?", (visit_id,)).fetchone()
        return None if row is None else _visit_from_row(row)

    def activity_between(
        self, start_iso: str, end_iso: str, tables: tuple[str, ...] = ("visits", "presences")
    ) -> bool:
        """True if a visit or a presence overlaps [start, end] (ISO-8601 UTC strings)."""
        for table in tables:
            if table not in ("visits", "presences"):
                raise ValueError(f"unknown table {table!r}")
            sql = (
                f"SELECT 1 FROM {table} "
                "WHERE started_at <= ? AND COALESCE(ended_at, started_at) >= ? LIMIT 1"
            )
            row = self._db.execute(sql, (end_iso, start_iso)).fetchone()
            if row is not None:
                return True
        return False

    def _visits(self, where: str, params: tuple = ()) -> list[dict]:
        sql = f"SELECT * FROM visits WHERE {where} ORDER BY started_at"
        return [_visit_from_row(r) for r in self._db.execute(sql, params)]

    def visits_started_between(self, start_iso: str, end_iso: str) -> list[dict]:
        """Visits with start <= started_at < end, oldest first."""
        return self._visits("started_at >= ? AND started_at < ?", (start_iso, end_iso))

    def open_visits(self) -> list[dict]:
        return self._visits("state IN ('OPEN', 'CLOSING', 'CAPTURING')")

    def analysing_visits(self) -> list[dict]:
        return self._visits("state = 'ANALYSING'")

    def review_queue(self, limit: int = 20) -> list[dict]:
        """Visits flagged for review, oldest first: the owner compares them in the order they
        happened, so the head is the earliest pending visit (owner, 2026-11-19)."""
        sql = f"SELECT * FROM visits WHERE {_NEEDS_REVIEW} ORDER BY started_at ASC, id ASC LIMIT ?"
        return [_visit_from_row(r) for r in self._db.execute(sql, (limit,))]

    def review_count(self) -> int:
        sql = f"SELECT COUNT(*) FROM visits WHERE {_NEEDS_REVIEW}"
        return int(self._db.execute(sql).fetchone()[0])

    def open_poops(self) -> list[dict]:
        """Counted poops that nobody has cleared yet, newest first."""
        sql = (
            "SELECT * FROM visits WHERE final_poop = 'poop' AND poop_cleared_at IS NULL"
            " ORDER BY started_at DESC"
        )
        return [_visit_from_row(r) for r in self._db.execute(sql)]

    def open_floor_pees(self) -> list[dict]:
        """Counted pees outside the pad whose floor nobody has cleaned yet, newest first."""
        sql = (
            "SELECT * FROM visits WHERE final_outcome = 'pee' AND pee_where IN ('off_pad', 'both')"
            " AND floor_cleared_at IS NULL ORDER BY started_at DESC"
        )
        return [_visit_from_row(r) for r in self._db.execute(sql)]

    def counted_poop_times(self) -> list[str]:
        """Start time (ISO UTC) of every counted poop, oldest first (manual ones included)."""
        sql = "SELECT started_at FROM visits WHERE final_poop = 'poop' ORDER BY started_at"
        return [r[0] for r in self._db.execute(sql)]

    def poop_review_open(self) -> list[dict]:
        """Decided visits whose poop answer waits for the owner."""
        return self._visits("auto_poop = 'uncertain' AND final_poop IS NULL")

    def latest_visit(self) -> dict | None:
        row = self._db.execute("SELECT * FROM visits ORDER BY started_at DESC LIMIT 1").fetchone()
        return None if row is None else _visit_from_row(row)

    def usage_since(self, start_iso: str) -> dict:
        """Billed analysis calls (visits and presences) and tokens since `start_iso`."""
        row = self._db.execute(
            "SELECT COUNT(*) AS calls,"
            " COALESCE(SUM(json_extract(cu, '$.in')), 0) AS tokens_in,"
            " COALESCE(SUM(json_extract(cu, '$.out')), 0) AS tokens_out FROM ("
            " SELECT created_at AS at, cost_units AS cu FROM analyses WHERE cost_units IS NOT NULL"
            " UNION ALL"
            " SELECT started_at AS at, cost_units AS cu FROM presences WHERE cost_units IS NOT NULL"
            ") WHERE at >= ?",
            (start_iso,),
        ).fetchone()
        return {k: int(row[k]) for k in ("calls", "tokens_in", "tokens_out")}

    def _insert(self, table: str, columns: tuple[str, ...], row: dict) -> None:
        unknown = set(row) - set(columns)
        if unknown:
            raise ValueError(f"unknown {table} fields: {sorted(unknown)}")
        names = list(row)
        sql = f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})"
        with self._db:
            self._db.execute(sql, [_encode(c, row[c]) for c in names])

    def _update(self, table: str, columns: tuple[str, ...], key: str, fields: dict) -> None:
        unknown = set(fields) - set(columns) | ({"id"} & set(fields))
        if unknown or not fields:
            raise ValueError(f"unknown or immutable {table} fields: {sorted(unknown)}")
        assignments = ", ".join(f"{c} = ?" for c in fields)
        sql = f"UPDATE {table} SET {assignments} WHERE id = ?"
        with self._db:
            cur = self._db.execute(sql, [*(_encode(c, v) for c, v in fields.items()), key])
        if cur.rowcount == 0:
            raise KeyError(key)

    @staticmethod
    def _decoded(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        item = dict(row)
        for field in _BOOL_FIELDS:
            if item.get(field) is not None:
                item[field] = bool(item[field])
        for field in _JSON_FIELDS:
            if item.get(field) is not None:
                item[field] = json.loads(item[field])
        return item

    def insert_presence(self, presence: dict) -> None:
        self._insert("presences", _PRESENCE_COLUMNS, presence)

    def update_presence(self, presence_id: str, **fields: Any) -> None:
        self._update("presences", _PRESENCE_COLUMNS, presence_id, fields)

    def get_presence(self, presence_id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM presences WHERE id = ?", (presence_id,)).fetchone()
        return self._decoded(row)

    def analysing_presences(self) -> list[dict]:
        rows = self._db.execute("SELECT * FROM presences WHERE state IN ('PRESENT', 'ANALYSING')")
        return [self._decoded(r) for r in rows]

    def last_presence(self, since_iso: str) -> dict | None:
        """The newest finished presence that started after `since_iso` (a person at the tray)."""
        row = self._db.execute(
            "SELECT * FROM presences WHERE started_at > ? AND ended_at IS NOT NULL"
            " AND state = 'DECIDED' ORDER BY started_at DESC LIMIT 1",
            (since_iso,),
        ).fetchone()
        return self._decoded(row)

    def pending_promotions(self) -> list[dict]:
        rows = self._db.execute("SELECT * FROM presences WHERE promotion_pending = 1")
        return [self._decoded(r) for r in rows]

    def presences_between(self, start_iso: str, end_iso: str) -> list[dict]:
        """Finished presences (a person at the tray) started in [start, end), oldest first."""
        rows = self._db.execute(
            "SELECT * FROM presences WHERE started_at >= ? AND started_at < ?"
            " AND ended_at IS NOT NULL ORDER BY started_at",
            (start_iso, end_iso),
        )
        return [dict(r) for r in rows]

    def insert_pad_change(self, change: dict) -> None:
        self._insert("pad_changes", _PAD_CHANGE_COLUMNS, change)

    def pad_changes(self, limit: int = 10) -> list[dict]:
        """Newest first, undone ones included (the history keeps both, US7-6)."""
        rows = self._db.execute("SELECT * FROM pad_changes ORDER BY at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def current_pad_change(self) -> dict | None:
        row = self._db.execute(
            "SELECT * FROM pad_changes WHERE undone_at IS NULL ORDER BY at DESC LIMIT 1"
        ).fetchone()
        return None if row is None else dict(row)

    def undo_current_pad_change(self, undone_at: str) -> dict | None:
        current = self.current_pad_change()
        if current is None:
            return None
        self._update("pad_changes", _PAD_CHANGE_COLUMNS, current["id"], {"undone_at": undone_at})
        return {**current, "undone_at": undone_at}

    def pees_since(self, start_iso: str) -> int:
        return self.pees_between(start_iso, None)

    def pees_between(self, start_iso: str, end_iso: str | None) -> int:
        """Counted pees from `start_iso` (included) to `end_iso` (excluded; None = until now)."""
        row = self._db.execute(
            "SELECT COUNT(*) AS n FROM visits WHERE final_outcome = 'pee' AND started_at >= ?"
            " AND (? IS NULL OR started_at < ?)",
            (start_iso, end_iso, end_iso),
        ).fetchone()
        return int(row["n"])

    def pees_list_between(self, start_iso: str, end_iso: str | None) -> list[dict]:
        """Counted pee visits from `start_iso` (included) to `end_iso` (excluded), oldest first."""
        return self._visits(
            "final_outcome = 'pee' AND started_at >= ? AND (? IS NULL OR started_at < ?)",
            (start_iso, end_iso, end_iso),
        )

    def pad_changes_since(self, start_iso: str) -> list[dict]:
        """Pad changes (undone ones too) at or after `start_iso`, newest first."""
        rows = self._db.execute(
            "SELECT * FROM pad_changes WHERE at >= ? ORDER BY at DESC", (start_iso,)
        )
        return [dict(r) for r in rows]

    def poops_between(self, start_iso: str, end_iso: str | None) -> int:
        """Counted poops from `start_iso` (included) to `end_iso` (excluded; None = until now)."""
        row = self._db.execute(
            "SELECT COUNT(*) AS n FROM visits WHERE final_poop = 'poop' AND started_at >= ?"
            " AND (? IS NULL OR started_at < ?)",
            (start_iso, end_iso, end_iso),
        ).fetchone()
        return int(row["n"])

    def insert_label(
        self,
        visit_id: str,
        label: str,
        channel: str,
        by: str | None = None,
        previous_final_outcome: str | None = None,
        kind: str = "pee",
        doubt: dict | None = None,
    ) -> int:
        doubt = doubt or {}
        with self._db:
            cur = self._db.execute(
                "INSERT INTO labels (visit_id, label, channel, labelled_by,"
                " previous_final_outcome, kind, doubt_photos, doubt_reason)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (visit_id, label, channel, by, previous_final_outcome, kind,
                 doubt.get("photos"), doubt.get("reason")),
            )  # fmt: skip
        return int(cur.lastrowid)

    def labels_for(self, visit_id: str, kind: str = "pee") -> list[dict]:
        """The owner's answers for one question (pee or poop) of a visit, oldest first."""
        rows = self._db.execute(
            "SELECT * FROM labels WHERE visit_id = ? AND kind = ? ORDER BY id", (visit_id, kind)
        )
        return [dict(r) for r in rows]

    def corrected_ids(self, start_iso: str) -> set[str]:
        """Visits since `start_iso` whose latest label differs from the automatic outcome."""
        rows = self._db.execute(
            "SELECT v.id FROM visits v JOIN labels l ON l.visit_id = v.id"
            " AND l.id = (SELECT MAX(id) FROM labels WHERE visit_id = v.id AND kind = 'pee')"
            " WHERE v.started_at >= ? AND (v.auto_outcome IS NULL OR"
            " (v.auto_outcome NOT IN ('uncertain', 'unknown') AND v.auto_outcome != l.label))",
            (start_iso,),
        )
        return {r["id"] for r in rows}

    def analysis_label_pairs(self, since_iso: str) -> list[dict]:
        """One row per (labelled visit, analyser): the analyser's latest outcome and the owner's
        latest label. Labelled visits without any analysis (manual entries) have analyser None.
        A label given in doubt is not ground truth: such visits are left out."""
        rows = self._db.execute(
            "SELECT v.id AS visit_id, v.source, v.auto_outcome, l.label,"
            " a.analyser, a.role, a.outcome"
            " FROM visits v"
            " JOIN labels l ON l.visit_id = v.id"
            "  AND l.id = (SELECT MAX(id) FROM labels WHERE visit_id = v.id AND kind = 'pee')"
            " LEFT JOIN analyses a ON a.visit_id = v.id"
            "  AND a.error IS NULL"
            "  AND a.id = (SELECT MAX(id) FROM analyses WHERE visit_id = v.id"
            "              AND analyser = a.analyser AND error IS NULL)"
            " WHERE v.started_at >= ? AND l.doubt_reason IS NULL ORDER BY v.started_at",
            (since_iso,),
        )
        return [dict(r) for r in rows]

    def insert_analysis(
        self,
        visit_id: str,
        analyser: str,
        role: str,
        result: dict | None,
        outcome: str,
        latency_ms: int | None,
        error: str | None,
        cost_units: dict | None,
    ) -> int:
        with self._db:
            cur = self._db.execute(
                "INSERT INTO analyses (visit_id, analyser, role, result, outcome, latency_ms,"
                " error, cost_units) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    visit_id,
                    analyser,
                    role,
                    _dumps(result),
                    outcome,
                    latency_ms,
                    error,
                    _dumps(cost_units),
                ),
            )
        return int(cur.lastrowid)

    def analyses_for(self, visit_id: str) -> list[dict]:
        rows = self._db.execute(
            "SELECT * FROM analyses WHERE visit_id = ? ORDER BY id", (visit_id,)
        )
        out = []
        for row in rows:
            item = dict(row)
            item["result"] = _loads(item["result"])
            item["cost_units"] = _loads(item["cost_units"])
            out.append(item)
        return out

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return default if row is None else json.loads(row["value"])

    def set_setting(self, key: str, value: Any) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )

    # --- vet health log (spec 019) ---------------------------------------------------------

    def insert_feeder_event(self, row: dict) -> bool:
        """Insert a feeder event; a repeated (kind, at) is ignored (FR-013). True when added."""
        with self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO feeder_event (kind, at, grams, source, day_total)"
                " VALUES (?, ?, ?, ?, ?)",
                (row["kind"], row["at"], row.get("grams"), row.get("source"), row.get("day_total")),
            )
        return cur.rowcount == 1

    def feeder_events(self, start_iso: str, end_iso: str) -> list[dict]:
        """Feeder events with start <= at < end, oldest first."""
        rows = self._db.execute(
            "SELECT * FROM feeder_event WHERE at >= ? AND at < ? ORDER BY at, kind",
            (start_iso, end_iso),
        )
        return [dict(r) for r in rows]

    def upsert_meal_day(self, day: str, totals: dict, now_iso: str) -> None:
        """Record (or refresh) the closing numbers of a day of food."""
        cols = (
            "expected_g", "served_g", "eaten_g", "removed_g",
            "meals", "meals_eaten", "meals_not_eaten", "meals_removed",
        )  # fmt: skip
        with self._db:
            self._db.execute(
                f"INSERT INTO meal_day (day, {', '.join(cols)}, recorded_at)"
                f" VALUES (?, {', '.join('?' * len(cols))}, ?)"
                " ON CONFLICT(day) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in (*cols, "recorded_at")),
                (day, *(totals[c] for c in cols), now_iso),
            )

    def meal_days(self, first: str | None = None, last: str | None = None) -> dict[str, dict]:
        """Closing records by local day, `first` <= day <= `last` (both YYYY-MM-DD, optional)."""
        rows = self._db.execute(
            "SELECT * FROM meal_day WHERE day >= ? AND day <= ? ORDER BY day",
            (first or "0000-00-00", last or "9999-99-99"),
        )
        return {r["day"]: dict(r) for r in rows}

    def upsert_poop_health(self, visit_id: str, fields: dict, via: str, now_iso: str) -> None:
        """Set the owner's answers for a poop. The first `answered_at` is kept (FR-007)."""
        allowed = ("blood", "prolapse", "bum_blood", "consistency", "note")
        values = {k: fields[k] for k in allowed if k in fields}
        if isinstance(values.get("note"), str):
            values["note"] = values["note"][:200]
        with self._db:
            if self._db.execute(
                "SELECT 1 FROM poop_health WHERE visit_id = ?", (visit_id,)
            ).fetchone():
                if values:
                    sets = ", ".join(f"{k} = ?" for k in values)
                    self._db.execute(
                        f"UPDATE poop_health SET {sets}, changed_at = ? WHERE visit_id = ?",
                        [*values.values(), now_iso, visit_id],
                    )
                else:
                    self._db.execute(
                        "UPDATE poop_health SET changed_at = ? WHERE visit_id = ?",
                        (now_iso, visit_id),
                    )
            else:
                names = ["visit_id", *values, "answered_via", "answered_at", "changed_at"]
                self._db.execute(
                    f"INSERT INTO poop_health ({', '.join(names)})"
                    f" VALUES ({', '.join('?' for _ in names)})",
                    [visit_id, *values.values(), via, now_iso, now_iso],
                )

    def poop_health_for(self, visit_ids: list[str]) -> dict[str, dict]:
        if not visit_ids:
            return {}
        marks = ", ".join("?" for _ in visit_ids)
        rows = self._db.execute(f"SELECT * FROM poop_health WHERE visit_id IN ({marks})", visit_ids)
        return {r["visit_id"]: dict(r) for r in rows}

    def health_poops(self, start_iso: str, end_iso: str | None = None) -> list[dict]:
        """Counted poops (final_poop = 'poop') from `start_iso`, oldest first."""
        rows = self._db.execute(
            "SELECT * FROM visits WHERE final_poop = 'poop' AND started_at >= ?"
            " AND (? IS NULL OR started_at < ?) ORDER BY started_at",
            (start_iso, end_iso, end_iso),
        )
        return [_visit_from_row(r) for r in rows]

    def mark_health_question(self, visit_id: str, value: str) -> None:
        with self._db:
            self._db.execute(
                "UPDATE visits SET health_question_at = ? WHERE id = ?", (value, visit_id)
            )

    def upsert_observation(self, row: dict, now_iso: str) -> None:
        """Create an observation or edit one (keeps `created_at`, clears a soft delete)."""
        note = row.get("note")
        note = note[:200] if isinstance(note, str) else None
        with self._db:
            self._db.execute(
                "INSERT INTO health_observation"
                " (id, at, prolapse, bum_blood, note, created_at, changed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET at = excluded.at, prolapse = excluded.prolapse,"
                " bum_blood = excluded.bum_blood, note = excluded.note,"
                " changed_at = excluded.changed_at, deleted_at = NULL",
                (
                    row["id"],
                    row["at"],
                    int(bool(row.get("prolapse"))),
                    int(bool(row.get("bum_blood"))),
                    note,
                    now_iso,
                    now_iso,
                ),
            )

    def get_observation(self, obs_id: str) -> dict | None:
        row = self._db.execute(
            "SELECT * FROM health_observation WHERE id = ?", (obs_id,)
        ).fetchone()
        return None if row is None else dict(row)

    def soft_delete_observation(self, obs_id: str, now_iso: str) -> bool:
        with self._db:
            cur = self._db.execute(
                "UPDATE health_observation SET deleted_at = ?, changed_at = ?"
                " WHERE id = ? AND deleted_at IS NULL",
                (now_iso, now_iso, obs_id),
            )
        return cur.rowcount == 1

    def observations(
        self, start_iso: str, end_iso: str, include_deleted: bool = False
    ) -> list[dict]:
        where = "" if include_deleted else " AND deleted_at IS NULL"
        rows = self._db.execute(
            f"SELECT * FROM health_observation WHERE at >= ? AND at < ?{where} ORDER BY at",
            (start_iso, end_iso),
        )
        return [dict(r) for r in rows]

    def upsert_bout_label(self, bout_at: str, answer: str, now_iso: str) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO bout_label (bout_at, answer, answered_at) VALUES (?, ?, ?)"
                " ON CONFLICT(bout_at) DO UPDATE SET answer = excluded.answer,"
                " answered_at = excluded.answered_at",
                (bout_at, answer, now_iso),
            )

    def bout_labels(self) -> dict[str, dict]:
        return {r["bout_at"]: dict(r) for r in self._db.execute("SELECT * FROM bout_label")}
