"""Schema migrations and Garmin sync (with a fake Garmin client: no network, no credentials)."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from app import db, garmin
from tests.conftest import add_activity

UID = db.OWNER_ID  # the original single user


# ---- migrations ----------------------------------------------------------------------
def test_fresh_database_is_current_and_makes_no_backup(tmp_db):
    db.init_db()
    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert list(tmp_db.parent.glob("*backup*")) == []


def test_init_db_is_idempotent(tmp_db):
    db.init_db()
    db.init_db()


def test_v2_database_migrates_to_v3_keeping_data_and_backing_up(tmp_db):
    old = sqlite3.connect(tmp_db)
    old.executescript(
        """
        CREATE TABLE races (id INTEGER PRIMARY KEY, name TEXT NOT NULL, race_date TEXT NOT NULL, goal TEXT);
        INSERT INTO races(name, race_date) VALUES('Dublin Half Marathon', '2027-02-21'), ('Manchester Marathon', '2027-04-18');
        CREATE TABLE activities (
            id INTEGER PRIMARY KEY, start_local TEXT NOT NULL, day TEXT NOT NULL, type_key TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '', distance_m REAL NOT NULL DEFAULT 0, duration_s REAL NOT NULL DEFAULT 0,
            avg_hr REAL, category TEXT NOT NULL, category_override TEXT, strength_focus TEXT, raw_json TEXT NOT NULL
        );
        INSERT INTO activities(id, start_local, day, type_key, category, raw_json)
            VALUES(7, '2026-11-17 07:00:00', '2026-11-17', 'running', 'run', '{}');
        PRAGMA user_version = 2;
        """
    )
    old.commit()
    old.close()

    db.init_db()

    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        races = {r["name"]: r for r in conn.execute("SELECT * FROM races")}
        assert races["Manchester Marathon"]["priority"] == "A"  # latest race becomes the goal race
        assert races["Dublin Half Marathon"]["priority"] == "B"
        assert races["Dublin Half Marathon"]["distance_km"] == pytest.approx(21.0975)
        assert races["Manchester Marathon"]["distance_km"] == pytest.approx(42.195)
        act = conn.execute("SELECT * FROM activities WHERE id = 7").fetchone()
        assert act["source"] == "garmin" and act["day_override"] is None
    assert (tmp_db.parent / "dashboard.pre-v3-backup.db").exists()


V3_DATABASE = """
CREATE TABLE races (id INTEGER PRIMARY KEY, name TEXT NOT NULL, race_date TEXT NOT NULL, goal TEXT,
    distance_km REAL, priority TEXT NOT NULL DEFAULT 'B', goal_time TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '');
CREATE TABLE plan_weeks (week_start TEXT PRIMARY KEY, week_no INTEGER NOT NULL,
    phase TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '');
CREATE TABLE plan_days (week_start TEXT NOT NULL REFERENCES plan_weeks(week_start), dow INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'rest', distance_km REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    strength_focus TEXT NOT NULL DEFAULT '', PRIMARY KEY (week_start, dow));
CREATE TABLE activities (id INTEGER PRIMARY KEY, start_local TEXT NOT NULL, day TEXT NOT NULL, type_key TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '', distance_m REAL NOT NULL DEFAULT 0, duration_s REAL NOT NULL DEFAULT 0, avg_hr REAL,
    category TEXT NOT NULL, category_override TEXT, strength_focus TEXT, raw_json TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'garmin', day_override TEXT);
CREATE INDEX idx_activities_day ON activities(day);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

INSERT INTO races(id, name, race_date, distance_km, priority, goal_time, notes)
    VALUES(1, 'Manchester Marathon', '2027-04-18', 42.195, 'A', '3:30', 'goal race');
INSERT INTO plan_weeks VALUES('2026-11-16', 1, 'Base', 'a note'), ('2026-11-23', 2, 'Base', '');
INSERT INTO plan_days VALUES('2026-11-16', 0, 'easy', 8, 'jog', ''), ('2026-11-16', 1, 'rest', 0, '', 'upper'),
                            ('2026-11-23', 0, 'rest', 0, '', '');
INSERT INTO activities(id, start_local, day, type_key, name, distance_m, duration_s, category, category_override,
                       strength_focus, raw_json, source, day_override)
    VALUES(555, '2026-11-17 07:00:00', '2026-11-17', 'running', 'Tempo', 10000, 3000, 'run', 'extra', 'lower', '{"a":1}', 'garmin', '2026-11-18'),
          (-1, '2026-11-18 12:00:00', '2026-11-18', 'strength_training', 'Gym', 0, 2400, 'strength', NULL, NULL, '{}', 'manual', NULL);
INSERT INTO meta VALUES('plan_start', '2026-11-16'), ('last_sync_date', '2026-11-20'), ('last_sync_error', '');
PRAGMA user_version = 3;
"""


def test_v3_database_migrates_to_v4_as_user_1_keeping_every_row(tmp_db):
    old = sqlite3.connect(tmp_db)
    old.executescript(V3_DATABASE)
    old.close()

    db.init_db()

    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        assert [(r["id"], r["email"]) for r in conn.execute("SELECT * FROM users")] == [(db.OWNER_ID, "owner@localhost")]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        for table in ("races", "plan_weeks", "plan_days", "activities"):
            assert {r[0] for r in conn.execute(f"SELECT user_id FROM {table}")} == {db.OWNER_ID}, table
        assert conn.execute("SELECT COUNT(*) FROM plan_weeks").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM plan_days").fetchone()[0] == 3
        race = conn.execute("SELECT * FROM races").fetchone()
        assert (race["id"], race["name"], race["priority"], race["goal_time"]) == (1, "Manchester Marathon", "A", "3:30")
        act = conn.execute("SELECT * FROM activities WHERE id = 555").fetchone()  # manual fields survive the move
        assert (act["category_override"], act["strength_focus"], act["day_override"]) == ("extra", "lower", "2026-11-18")
        assert conn.execute("SELECT source FROM activities WHERE id = -1").fetchone()[0] == "manual"
        assert db.get_meta(conn, db.OWNER_ID, "plan_start") == "2026-11-16"
        assert db.get_meta(conn, db.OWNER_ID, "last_sync_date") == "2026-11-20"
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not tables & {"meta", "races_v3", "plan_weeks_v3", "plan_days_v3", "activities_v3", "meta_v3"}
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'idx_activities_day'").fetchone()[0] == 0

    backup = sqlite3.connect(tmp_db.parent / "dashboard.pre-v4-backup.db")  # untouched v3 copy to roll back to
    assert backup.execute("PRAGMA user_version").fetchone()[0] == 3
    assert backup.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 2
    assert backup.execute("SELECT COUNT(*) FROM meta").fetchone()[0] == 3
    backup.close()


def test_migrated_database_works_and_a_second_start_changes_nothing(tmp_db):
    old = sqlite3.connect(tmp_db)
    old.executescript(V3_DATABASE)
    old.close()
    db.init_db()
    with db.connect() as conn:
        snapshot = [tuple(r) for r in conn.execute("SELECT * FROM activities ORDER BY id")]
        bob = db.create_user(conn, "bob@example.com")
        conn.execute(  # the same week and the same Garmin id for a second user: only possible with per-user keys
            "INSERT INTO plan_weeks(user_id, week_start, week_no) VALUES(?, '2026-11-16', 1)", (bob,)
        )
        add_activity(conn, bob, 555, "2026-11-17")
    db.init_db()
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
        assert [tuple(r) for r in conn.execute("SELECT * FROM activities WHERE user_id = ? ORDER BY id", (db.OWNER_ID,))] == snapshot


V4_DATABASE = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '', is_coach INTEGER NOT NULL DEFAULT 0,
    session_epoch INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE coach_athlete (
    coach_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    athlete_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (coach_id, athlete_id), CHECK (coach_id <> athlete_id)
);
CREATE TABLE invites (
    id INTEGER PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'athlete' CHECK (kind IN ('athlete', 'solo', 'coach')),
    coach_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')), expires TEXT NOT NULL,
    used_by INTEGER REFERENCES users(id) ON DELETE SET NULL, used_at TEXT
);
CREATE TABLE user_meta (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE races (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL, race_date TEXT NOT NULL, goal TEXT, distance_km REAL,
    priority TEXT NOT NULL DEFAULT 'B', goal_time TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE plan_weeks (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, week_start TEXT NOT NULL,
    week_no INTEGER NOT NULL, phase TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, week_start)
);
CREATE TABLE plan_days (
    user_id INTEGER NOT NULL, week_start TEXT NOT NULL, dow INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'rest', distance_km REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    strength_focus TEXT NOT NULL DEFAULT '', PRIMARY KEY (user_id, week_start, dow),
    FOREIGN KEY (user_id, week_start) REFERENCES plan_weeks(user_id, week_start) ON DELETE CASCADE
);
CREATE TABLE activities (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, id INTEGER NOT NULL,
    start_local TEXT NOT NULL, day TEXT NOT NULL, type_key TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
    distance_m REAL NOT NULL DEFAULT 0, duration_s REAL NOT NULL DEFAULT 0, avg_hr REAL, category TEXT NOT NULL,
    category_override TEXT, strength_focus TEXT, raw_json TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'garmin',
    day_override TEXT, PRIMARY KEY (user_id, id)
);
INSERT INTO users(id, email, name, is_coach) VALUES(1, 'owner@localhost', 'Owner', 1);
INSERT INTO races(id, user_id, name, race_date, distance_km, priority, goal_time, notes)
    VALUES(1, 1, 'Manchester Marathon', '2027-04-18', 42.195, 'A', '3:30', 'goal race');
INSERT INTO plan_weeks VALUES(1, '2026-11-16', 1, 'Base', 'a note'), (1, '2026-11-23', 2, 'Base', '');
INSERT INTO plan_days VALUES(1, '2026-11-16', 0, 'easy', 8, 'jog', ''), (1, '2026-11-16', 1, 'rest', 0, '', 'upper'),
                            (1, '2026-11-23', 0, 'rest', 0, '', '');
INSERT INTO activities(user_id, id, start_local, day, type_key, name, distance_m, duration_s, category, category_override,
                       strength_focus, raw_json, source, day_override)
    VALUES(1, 555, '2026-11-17 07:00:00', '2026-11-17', 'running', 'Tempo', 10000, 3000, 'run', 'extra', 'lower', '{"a":1}', 'garmin', '2026-11-18'),
          (1, -1, '2026-11-18 12:00:00', '2026-11-18', 'strength_training', 'Gym', 0, 2400, 'strength', NULL, NULL, '{}', 'manual', NULL);
INSERT INTO user_meta VALUES(1, 'plan_start', '2026-11-16'), (1, 'last_sync_date', '2026-11-20');
PRAGMA user_version = 4;
"""


def _table_dump(conn, table):
    return [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def test_v4_database_migrates_to_v5_keeping_every_row_and_backing_up(tmp_db):
    old = sqlite3.connect(tmp_db)
    old.executescript(V4_DATABASE)
    old.close()
    before = sqlite3.connect(tmp_db)
    snapshot = {t: _table_dump(before, t) for t in
                ("users", "races", "plan_weeks", "plan_days", "activities", "user_meta")}
    before.close()

    db.init_db()

    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"week_templates", "week_template_days"} <= tables
        for table, rows in snapshot.items():
            assert _table_dump(conn, table) == rows, table
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    backup_path = tmp_db.parent / "dashboard.pre-v5-backup.db"
    assert backup_path.exists()
    backup = sqlite3.connect(backup_path)
    assert backup.execute("PRAGMA user_version").fetchone()[0] == 4
    assert backup.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 2
    names = {r[0] for r in backup.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "week_templates" not in names
    backup.close()

    db.init_db()  # second start is a no-op
    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        for table, rows in snapshot.items():
            assert _table_dump(conn, table) == rows, table
        assert conn.execute("SELECT COUNT(*) FROM week_templates").fetchone()[0] == 0


def test_a_failed_v4_migration_leaves_the_v3_database_untouched(tmp_db):
    old = sqlite3.connect(tmp_db)
    old.executescript(V3_DATABASE.replace("INSERT INTO meta", "CREATE TABLE users (x); INSERT INTO meta"))  # collides with v4
    old.close()
    with pytest.raises(sqlite3.Error):
        db.init_db()
    check = sqlite3.connect(tmp_db)
    assert check.execute("PRAGMA user_version").fetchone()[0] == 3
    names = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"races", "plan_weeks", "plan_days", "activities", "meta"} <= names
    assert check.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 2
    check.close()


# ---- sync --------------------------------------------------------------------------------
def garmin_activity(id, day, type_key="running", km=10.0, seconds=3000, hr=150):
    return {
        "activityId": id,
        "startTimeLocal": f"{day} 07:30:00",
        "activityType": {"typeKey": type_key},
        "activityName": f"Run {id}",
        "distance": km * 1000,
        "duration": seconds,
        "averageHR": hr,
    }


class FakeGarmin:
    def __init__(self, activities):
        self.activities = activities
        self.calls = []

    def get_activities_by_date(self, start, end):
        self.calls.append((start, end))
        return self.activities


def count(conn):
    return conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0]


def test_sync_inserts_and_categorises(conn):
    api = FakeGarmin([garmin_activity(1, "2026-11-17"), garmin_activity(2, "2026-11-18", "strength_training", 0),
                      garmin_activity(3, "2026-11-19", "cycling", 20)])
    result = garmin.sync(conn, UID, api)
    assert result["fetched"] == 3 and result["new"] == 3
    cats = {r["id"]: r["category"] for r in conn.execute("SELECT id, category FROM activities")}
    assert cats == {1: "run", 2: "strength", 3: "extra"}
    assert conn.execute("SELECT day FROM activities WHERE id = 1").fetchone()["day"] == "2026-11-17"


def test_resync_updates_without_duplicating_and_keeps_manual_fields(conn):
    garmin.sync(conn, UID, FakeGarmin([garmin_activity(1, "2026-11-17", km=10)]))
    conn.execute(
        "UPDATE activities SET category_override='extra', strength_focus='upper', day_override='2026-11-18' WHERE id=1"
    )
    conn.commit()
    result = garmin.sync(conn, UID, FakeGarmin([garmin_activity(1, "2026-11-17", km=12.5)]))  # edited in Garmin Connect
    assert result["new"] == 0 and count(conn) == 1
    row = conn.execute("SELECT * FROM activities WHERE id = 1").fetchone()
    assert row["distance_m"] == 12500  # Garmin's values refreshed...
    assert (row["category_override"], row["strength_focus"], row["day_override"]) == ("extra", "upper", "2026-11-18")


def test_sync_never_touches_manual_activities(conn):
    add_activity(conn, UID, -1, "2026-11-17", km=7)
    garmin.sync(conn, UID, FakeGarmin([garmin_activity(5, "2026-11-17")]))
    assert conn.execute("SELECT distance_m, source FROM activities WHERE id = -1").fetchone()[:] == (7000, "manual")


def test_sync_window_overlaps_recent_days(conn):
    db.set_meta(conn, UID, "last_sync_date", "2026-11-10")
    api = FakeGarmin([])
    garmin.sync(conn, UID, api)
    assert api.calls[0][0] == "2026-11-03"  # last sync minus the 7-day overlap
    assert api.calls[0][1] == date.today().isoformat()


def test_first_sync_starts_before_the_plan(conn):
    conn.execute("INSERT INTO plan_weeks(user_id, week_start, week_no) VALUES(?, '2026-11-16', 1)", (UID,))
    api = FakeGarmin([])
    garmin.sync(conn, UID, api)
    assert api.calls[0][0] == "2026-11-02"  # plan start minus 14 days of history


def test_sync_records_when_it_ran(conn):
    garmin.sync(conn, UID, FakeGarmin([]))
    assert db.get_meta(conn, UID, "last_sync_date") == date.today().isoformat()
    assert db.get_meta(conn, UID, "last_sync_at")


def test_run_sync_records_login_failure_for_the_banner(tmp_db, monkeypatch):
    db.init_db()

    def no_login(uid):
        raise garmin.GarminAuthError("Garmin login expired or missing.")

    monkeypatch.setattr(garmin, "client_from_cache", no_login)
    with pytest.raises(garmin.GarminAuthError):
        garmin.run_sync(UID)
    with db.connect() as conn:
        assert "expired" in db.get_meta(conn, UID, "last_sync_error")

    monkeypatch.setattr(garmin, "client_from_cache", lambda uid: FakeGarmin([]))
    garmin.run_sync(UID)
    with db.connect() as conn:
        assert db.get_meta(conn, UID, "last_sync_error") == ""  # cleared after a good sync


def test_run_sync_skips_when_one_is_already_running(tmp_db):
    db.init_db()
    assert garmin._SYNC_LOCK.acquire(blocking=False)
    try:
        assert garmin.run_sync(UID) == {"skipped": "busy"}
    finally:
        garmin._SYNC_LOCK.release()
