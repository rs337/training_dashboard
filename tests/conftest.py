"""Every test gets its own empty SQLite file; the real data/dashboard.db is never touched."""

from __future__ import annotations

import os

os.environ["SYNC_INTERVAL_MIN"] = "0"  # read at import time: no background Garmin sync in tests

import pytest
from fastapi.testclient import TestClient

from app import auth, db, garmin, main, planimport


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(planimport, "TEMPLATE", tmp_path / "no-template.xlsx")  # start with an empty plan
    monkeypatch.setattr(garmin, "TOKEN_DIR", tmp_path / "garmin-tokens")  # never the real ~/.garminconnect
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("OWNER_EMAIL", raising=False)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    monkeypatch.delenv("REQUIRE_LOGIN", raising=False)
    monkeypatch.delenv("ALLOW_RESTORE", raising=False)
    monkeypatch.delenv("DASHBOARD_URL", raising=False)  # never push to the real app
    monkeypatch.delenv("DASHBOARD_PUSH_TOKEN", raising=False)
    auth.reset_throttle()
    return tmp_path / "test.db"


@pytest.fixture
def conn(tmp_db):
    db.init_db()
    connection = db.connect()
    yield connection
    connection.close()


@pytest.fixture
def client(tmp_db):
    with TestClient(main.app, follow_redirects=False) as c:  # context manager runs startup (init_db)
        yield c


def add_activity(conn, uid, id, day, type_key="running", km=10.0, minutes=60.0, category=None, name=None, **extra):
    """Insert an activity row for user `uid` the way sync would."""
    from app.classify import category_for

    conn.execute(
        "INSERT INTO activities(user_id, id, start_local, day, type_key, name, distance_m, duration_s, category,"
        " raw_json, source) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (uid, id, f"{day} 07:00:00", day, type_key, name or f"act {id}", km * 1000, minutes * 60,
         category or category_for(type_key), "{}", "manual" if id < 0 else "garmin"),
    )
    for column, value in extra.items():
        conn.execute(f"UPDATE activities SET {column} = ? WHERE user_id = ? AND id = ?", (value, uid, id))
    conn.commit()


def connect_garmin(uid):
    """Pretend this user has a cached Garmin login (a token file in their token directory)."""
    path = garmin.token_dir(uid)
    path.mkdir(parents=True, exist_ok=True)
    (path / "tokens.json").write_text("{}")
