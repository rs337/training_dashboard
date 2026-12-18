"""SQLite storage. One file at data/dashboard.db; plain sqlite3, no ORM.

Multi-user (schema v4) plus week templates (v5): every row of user data carries a `user_id`, and it is part of
every primary key. There is deliberately no DEFAULT for it, so a query or insert that forgets the user fails
loudly instead of quietly using user 1. Tables that belong to no single user are `users`, `coach_athlete` and `invites`.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("DASHBOARD_DB", ROOT / "data" / "dashboard.db"))  # override to test on a copy
SCHEMA_VERSION = 5
OWNER_ID = 1  # the original single user. Owns the cached Garmin login; is who the app acts as when login is off.

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name          TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',        -- '' = no password set yet (cannot log in with one)
    is_coach      INTEGER NOT NULL DEFAULT 0,      -- may invite their own athletes (the owner always may)
    session_epoch INTEGER NOT NULL DEFAULT 0,      -- bumped on password change: signs out every other device
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- A coach is simply a user with rows here; one athlete can have several coaches and a coach several athletes.
-- The link alone grants nothing yet: coach access needs an explicit permission check (not built).
CREATE TABLE IF NOT EXISTS coach_athlete (
    coach_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    athlete_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (coach_id, athlete_id),
    CHECK (coach_id <> athlete_id)
);

-- Invite-only sign-up. Only a hash of the link's token is stored, so a copy of the database cannot be used to sign up.
-- kind: 'athlete' = the new account becomes coach_id's athlete (any coach may send these);
--       'solo'    = an independent account, no coach link (owner only);
--       'coach'   = an independent account that may invite its own athletes (owner only).
CREATE TABLE IF NOT EXISTS invites (
    id         INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    kind       TEXT NOT NULL DEFAULT 'athlete' CHECK (kind IN ('athlete', 'solo', 'coach')),
    coach_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,   -- who sent it
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    expires    TEXT NOT NULL,                      -- 'YYYY-MM-DD HH:MM:SS' UTC
    used_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    used_at    TEXT
);

-- Per-user settings and sync state (plan_start, last_sync_at, last_sync_error, ...). Replaces the old global `meta`.
CREATE TABLE IF NOT EXISTS user_meta (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS races (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    race_date   TEXT NOT NULL,
    goal        TEXT,                          -- unused (v1)
    distance_km REAL,
    priority    TEXT NOT NULL DEFAULT 'B',     -- A = the goal race the plan builds to; B/C = tune-ups
    goal_time   TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_races_user ON races(user_id, race_date);

CREATE TABLE IF NOT EXISTS plan_weeks (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    week_start TEXT NOT NULL,             -- Monday, ISO date
    week_no    INTEGER NOT NULL,
    phase      TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, week_start)
);

CREATE TABLE IF NOT EXISTS plan_days (
    user_id        INTEGER NOT NULL,
    week_start     TEXT NOT NULL,
    dow            INTEGER NOT NULL,         -- 0 = Mon .. 6 = Sun
    kind           TEXT NOT NULL DEFAULT 'rest',
    distance_km    REAL NOT NULL DEFAULT 0,
    note           TEXT NOT NULL DEFAULT '',
    strength_focus TEXT NOT NULL DEFAULT '', -- planned gym session: upper | lower | full | ''
    PRIMARY KEY (user_id, week_start, dow),
    FOREIGN KEY (user_id, week_start) REFERENCES plan_weeks(user_id, week_start) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS activities (
    user_id           INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    id                INTEGER NOT NULL,          -- Garmin activityId; negative = added manually (counted per user)
    start_local       TEXT NOT NULL,             -- 'YYYY-MM-DD HH:MM:SS' local time
    day               TEXT NOT NULL,             -- 'YYYY-MM-DD' as recorded
    type_key          TEXT NOT NULL,
    name              TEXT NOT NULL DEFAULT '',
    distance_m        REAL NOT NULL DEFAULT 0,
    duration_s        REAL NOT NULL DEFAULT 0,
    avg_hr            REAL,
    category          TEXT NOT NULL,             -- automatic: run | strength | extra
    category_override TEXT,                      -- manual, survives refreshes
    strength_focus    TEXT,                      -- manual: upper | lower | full
    raw_json          TEXT NOT NULL,
    source            TEXT NOT NULL DEFAULT 'garmin',   -- garmin | manual
    day_override      TEXT,                      -- manual: count it on a different day
    PRIMARY KEY (user_id, id)
);
CREATE INDEX IF NOT EXISTS idx_activities_user_day ON activities(user_id, day);

CREATE TABLE IF NOT EXISTS week_templates (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, name),
    UNIQUE (user_id, id)          -- target of the days' composite foreign key
);

CREATE TABLE IF NOT EXISTS week_template_days (
    user_id        INTEGER NOT NULL,
    template_id    INTEGER NOT NULL,
    dow            INTEGER NOT NULL CHECK (dow BETWEEN 0 AND 6),
    mode           TEXT NOT NULL DEFAULT 'set' CHECK (mode IN ('set', 'keep')),
    kind           TEXT NOT NULL DEFAULT 'rest',
    distance_km    REAL NOT NULL DEFAULT 0,
    note           TEXT NOT NULL DEFAULT '',
    strength_focus TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, template_id, dow),
    FOREIGN KEY (user_id, template_id) REFERENCES week_templates(user_id, id) ON DELETE CASCADE
);
"""

# ---- schemas before v4, kept only so old databases can still be migrated step by step -------------------
_V2_PLAN_DAYS_SQL = """
CREATE TABLE IF NOT EXISTS plan_days (
    week_start     TEXT NOT NULL REFERENCES plan_weeks(week_start),
    dow            INTEGER NOT NULL,
    kind           TEXT NOT NULL DEFAULT 'rest',
    distance_km    REAL NOT NULL DEFAULT 0,
    note           TEXT NOT NULL DEFAULT '',
    strength_focus TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (week_start, dow)
)
"""

_V3_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS races (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, race_date TEXT NOT NULL, goal TEXT,
    distance_km REAL, priority TEXT NOT NULL DEFAULT 'B', goal_time TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS plan_weeks (
    week_start TEXT PRIMARY KEY, week_no INTEGER NOT NULL,
    phase TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT ''
);
{_V2_PLAN_DAYS_SQL};
CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY, start_local TEXT NOT NULL, day TEXT NOT NULL, type_key TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '', distance_m REAL NOT NULL DEFAULT 0, duration_s REAL NOT NULL DEFAULT 0,
    avg_hr REAL, category TEXT NOT NULL, category_override TEXT, strength_focus TEXT, raw_json TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'garmin', day_override TEXT
);
CREATE INDEX IF NOT EXISTS idx_activities_day ON activities(day);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def blank_days(conn: sqlite3.Connection, uid: int, week_start: str) -> None:
    for dow in range(7):
        conn.execute(
            "INSERT OR IGNORE INTO plan_days(user_id, week_start, dow) VALUES(?, ?, ?)", (uid, week_start, dow)
        )


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]


def _backup(conn: sqlite3.Connection, name: str) -> None:
    with sqlite3.connect(DB_PATH.with_name(name)) as dest:
        conn.backup(dest)


# ---- users ----------------------------------------------------------------------------------------------
def create_user(conn: sqlite3.Connection, email: str, name: str = "", password_hash: str = "") -> int:
    return conn.execute(
        "INSERT INTO users(email, name, password_hash) VALUES(?,?,?)", (email.strip().lower(), name.strip(), password_hash)
    ).lastrowid


def ensure_owner(conn: sqlite3.Connection) -> None:
    """The original single user is account 1. Created on first run (or by the v4 migration) if nobody exists."""
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return
    conn.execute(
        "INSERT INTO users(id, email, name, is_coach) VALUES(?,?,?,1)",
        (OWNER_ID, os.environ.get("OWNER_EMAIL", "owner@localhost").strip().lower(), os.environ.get("OWNER_NAME", "Owner")),
    )


def user_exists(conn: sqlite3.Connection, uid: int) -> bool:
    return conn.execute("SELECT 1 FROM users WHERE id = ?", (uid,)).fetchone() is not None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---- migrations -----------------------------------------------------------------------------------------
def _migrate_to_v2(conn: sqlite3.Connection) -> None:
    """v1 stored free-text miles workouts (filler data). Back up, then start the daily plan blank in km."""
    if "text" not in _columns(conn, "plan_days"):
        return  # fresh database, already in the new shape
    _backup(conn, "dashboard.pre-v2-backup.db")
    conn.execute("DROP TABLE plan_days")
    conn.execute(_V2_PLAN_DAYS_SQL)
    conn.execute("UPDATE plan_weeks SET notes = ''")
    for row in conn.execute("SELECT week_start FROM plan_weeks").fetchall():
        for dow in range(7):
            conn.execute("INSERT OR IGNORE INTO plan_days(week_start, dow) VALUES(?, ?)", (row["week_start"], dow))


def _migrate_to_v3(conn: sqlite3.Connection) -> None:
    """v3: race details (distance/priority/goal), manual activities and per-activity day override. Additive only."""
    race_cols, act_cols = _columns(conn, "races"), _columns(conn, "activities")
    if "priority" in race_cols and "source" in act_cols:
        return  # fresh database or already migrated
    _backup(conn, "dashboard.pre-v3-backup.db")

    fresh_races = "priority" not in race_cols
    for column, ddl in (
        ("distance_km", "REAL"),
        ("priority", "TEXT NOT NULL DEFAULT 'B'"),
        ("goal_time", "TEXT NOT NULL DEFAULT ''"),
        ("notes", "TEXT NOT NULL DEFAULT ''"),
    ):
        if column not in race_cols:
            conn.execute(f"ALTER TABLE races ADD COLUMN {column} {ddl}")
    if fresh_races:
        # Existing races came from the spreadsheet: the latest is the goal race, the rest are tune-ups.
        conn.execute("UPDATE races SET priority = 'A' WHERE race_date = (SELECT MAX(race_date) FROM races)")
        conn.execute("UPDATE races SET distance_km = 21.0975 WHERE lower(name) LIKE '%half%'")
        conn.execute(
            "UPDATE races SET distance_km = 42.195 WHERE distance_km IS NULL AND lower(name) LIKE '%marathon%'"
        )

    if "source" not in act_cols:
        conn.execute("ALTER TABLE activities ADD COLUMN source TEXT NOT NULL DEFAULT 'garmin'")
    if "day_override" not in act_cols:
        conn.execute("ALTER TABLE activities ADD COLUMN day_override TEXT")


def _migrate_to_v4(conn: sqlite3.Connection) -> None:
    """v4: accounts. Everything that exists today becomes user 1's, and every key gains the user.

    SQLite cannot change a primary key in place, so each table is renamed aside, recreated in its v4 shape, copied
    across with user_id = 1, and the old one dropped. All of it is one transaction: if anything fails the database
    is left exactly as it was (and the backup is there regardless).
    """
    conn.commit()  # so the backup is a complete, consistent copy of the v3 database
    _backup(conn, "dashboard.pre-v4-backup.db")
    conn.executescript(
        f"""
        PRAGMA foreign_keys = OFF;
        PRAGMA legacy_alter_table = ON;
        BEGIN;
        DROP INDEX IF EXISTS idx_activities_day;
        ALTER TABLE races RENAME TO races_v3;
        ALTER TABLE plan_weeks RENAME TO plan_weeks_v3;
        ALTER TABLE plan_days RENAME TO plan_days_v3;
        ALTER TABLE activities RENAME TO activities_v3;
        ALTER TABLE meta RENAME TO meta_v3;
        {SCHEMA}
        INSERT INTO users(id, email, name, is_coach) VALUES({OWNER_ID}, '__owner__', 'Owner', 1);
        INSERT INTO races(id, user_id, name, race_date, goal, distance_km, priority, goal_time, notes)
            SELECT id, {OWNER_ID}, name, race_date, goal, distance_km, priority, goal_time, notes FROM races_v3;
        INSERT INTO plan_weeks(user_id, week_start, week_no, phase, notes)
            SELECT {OWNER_ID}, week_start, week_no, phase, notes FROM plan_weeks_v3;
        INSERT INTO plan_days(user_id, week_start, dow, kind, distance_km, note, strength_focus)
            SELECT {OWNER_ID}, week_start, dow, kind, distance_km, note, strength_focus FROM plan_days_v3;
        INSERT INTO activities(user_id, id, start_local, day, type_key, name, distance_m, duration_s, avg_hr, category,
                               category_override, strength_focus, raw_json, source, day_override)
            SELECT {OWNER_ID}, id, start_local, day, type_key, name, distance_m, duration_s, avg_hr, category,
                   category_override, strength_focus, raw_json, source, day_override FROM activities_v3;
        INSERT INTO user_meta(user_id, key, value) SELECT {OWNER_ID}, key, value FROM meta_v3;
        DROP TABLE plan_days_v3;
        DROP TABLE plan_weeks_v3;
        DROP TABLE races_v3;
        DROP TABLE activities_v3;
        DROP TABLE meta_v3;
        COMMIT;
        PRAGMA legacy_alter_table = OFF;
        PRAGMA foreign_keys = ON;
        """
    )
    conn.execute(
        "UPDATE users SET email = ? WHERE id = ?",
        (os.environ.get("OWNER_EMAIL", "owner@localhost").strip().lower(), OWNER_ID),
    )
    problems = conn.execute("PRAGMA foreign_key_check").fetchall()
    if problems:
        raise RuntimeError(f"v4 migration left {len(problems)} broken references; restore dashboard.pre-v4-backup.db")


_V5_TABLES = """
CREATE TABLE IF NOT EXISTS week_templates (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, name),
    UNIQUE (user_id, id)
);

CREATE TABLE IF NOT EXISTS week_template_days (
    user_id        INTEGER NOT NULL,
    template_id    INTEGER NOT NULL,
    dow            INTEGER NOT NULL CHECK (dow BETWEEN 0 AND 6),
    mode           TEXT NOT NULL DEFAULT 'set' CHECK (mode IN ('set', 'keep')),
    kind           TEXT NOT NULL DEFAULT 'rest',
    distance_km    REAL NOT NULL DEFAULT 0,
    note           TEXT NOT NULL DEFAULT '',
    strength_focus TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, template_id, dow),
    FOREIGN KEY (user_id, template_id) REFERENCES week_templates(user_id, id) ON DELETE CASCADE
);
"""


def _migrate_to_v5(conn: sqlite3.Connection) -> None:
    """v5: week templates. Additive only: existing rows are left exactly as they are."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'week_templates'").fetchone():
        return
    conn.commit()  # so the backup is a complete, consistent copy of the v4 database
    _backup(conn, "dashboard.pre-v5-backup.db")
    conn.executescript(_V5_TABLES)


def init_db() -> None:
    with connect() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        has_data_tables = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'races'").fetchone()
        if has_data_tables and version < 4:
            conn.executescript(_V3_SCHEMA)  # fill in any table a very old database never had
            if version < 2:
                _migrate_to_v2(conn)
            if version < 3:
                _migrate_to_v3(conn)
            try:
                _migrate_to_v4(conn)
            except Exception:
                conn.rollback()
                raise
        elif not has_data_tables or version >= 5:
            conn.executescript(SCHEMA)
        # else: a v4 database. SCHEMA now includes the v5 tables, and creating those before the
        # backup would skip dashboard.pre-v5-backup.db. _migrate_to_v5 creates them after backing up.
        if has_data_tables and version < 5:
            try:
                _migrate_to_v5(conn)
            except Exception:
                conn.rollback()
                raise
        ensure_owner(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


# ---- per-user settings ------------------------------------------------------------------------------------
def get_meta(conn: sqlite3.Connection, uid: int, key: str) -> str | None:
    row = conn.execute("SELECT value FROM user_meta WHERE user_id = ? AND key = ?", (uid, key)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, uid: int, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO user_meta(user_id, key, value) VALUES(?, ?, ?) "
        "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value",
        (uid, key, value),
    )
