"""Cloud-hosting guards: REQUIRE_LOGIN, the Origin check, and owner-only backup / restore."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import accounts, auth, db, main
from tests.test_db_and_sync import V4_DATABASE

PASSWORD = "hosting-test-password"
OWNER = "owner@localhost"
PUBLIC = "https://dash.example"
ORIGIN_OK = {"Origin": PUBLIC}
BLOCKED = "Request from another site was blocked"


@pytest.fixture
def secured(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", PASSWORD)


def sign_in(client, email=OWNER, password=PASSWORD, headers=None):
    return client.post("/login", data={"email": email, "password": password}, headers=headers or {})


def owner_client(client, headers=None):
    assert sign_in(client, headers=headers).status_code == 303
    return client


def make_user(conn, email, password=PASSWORD, name="") -> int:
    uid = db.create_user(conn, email, name or email.split("@")[0], accounts.hash_password(password))
    conn.commit()
    return uid


def logged_in(uid) -> TestClient:
    c = TestClient(main.app, follow_redirects=False)
    c.cookies.set(auth.COOKIE, auth.make_token(uid))
    return c


def table_counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    conn.close()
    return counts


def dump_db(path: Path) -> dict[str, list[tuple]]:
    conn = sqlite3.connect(path)
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    dumped = {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in tables}
    conn.close()
    return dumped


def write_sqlite(path: Path, script: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(script)
    conn.close()


# ---- REQUIRE_LOGIN -------------------------------------------------------------------
def test_require_login_without_password_or_secret_refuses_to_start(tmp_db, monkeypatch):
    monkeypatch.setenv("REQUIRE_LOGIN", "1")
    with pytest.raises(RuntimeError, match="REQUIRE_LOGIN"):
        with TestClient(main.app):
            pass


def test_require_login_starts_when_password_or_secret_is_set(tmp_db, monkeypatch):
    monkeypatch.setenv("REQUIRE_LOGIN", "1")
    monkeypatch.setenv("DASHBOARD_PASSWORD", PASSWORD)
    with TestClient(main.app) as client:
        assert client.get("/healthz").json() == {"ok": True}
    monkeypatch.delenv("DASHBOARD_PASSWORD")
    monkeypatch.setenv("SESSION_SECRET", "a-long-session-secret")
    with TestClient(main.app) as client:
        assert client.get("/healthz").json() == {"ok": True}


def test_without_require_login_the_app_still_starts_unprotected(client):
    assert client.get("/").status_code == 200


# ---- Origin check --------------------------------------------------------------------
@pytest.fixture
def public(secured, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", PUBLIC + "/")


def test_matching_origin_lets_a_post_through(client, public):
    r = sign_in(client, headers=ORIGIN_OK)
    assert r.status_code == 303
    r = client.post("/logout", headers=ORIGIN_OK)
    assert r.status_code == 303


def test_foreign_origin_is_blocked(client, public):
    r = sign_in(client, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and BLOCKED in r.text
    assert auth.COOKIE not in r.cookies


def test_missing_origin_with_matching_referer_passes(client, public):
    r = sign_in(client, headers={"Referer": PUBLIC + "/login"})
    assert r.status_code == 303


def test_missing_origin_and_referer_is_blocked(client, public):
    r = sign_in(client)
    assert r.status_code == 403 and BLOCKED in r.text


def test_get_is_never_blocked_by_origin(client, public):
    assert client.get("/login", headers={"Origin": "https://evil.example"}).status_code == 200
    assert client.get("/healthz", headers={"Origin": "https://evil.example"}).status_code == 200


def test_login_post_is_covered_by_the_origin_check(client, public):
    r = client.post("/login", data={"email": OWNER, "password": PASSWORD}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and BLOCKED in r.text


def test_join_post_is_covered_by_the_origin_check(client, public, conn):
    from app import accounts as acc

    token = acc.create_invite(conn, db.OWNER_ID, "solo")
    r = client.post(
        f"/join/{token}",
        data={"name": "Pat", "email": "pat@example.com", "password": "password-one-1", "confirm": "password-one-1"},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403 and BLOCKED in r.text
    assert conn.execute("SELECT 1 FROM users WHERE email = 'pat@example.com'").fetchone() is None


def test_without_public_url_a_foreign_origin_still_passes(client, secured):
    r = sign_in(client, headers={"Origin": "https://evil.example"})
    assert r.status_code == 303


# ---- backup download -----------------------------------------------------------------
def test_owner_downloads_a_sqlite_backup_with_the_same_row_counts(client, secured, tmp_db, conn):
    conn.execute(
        "INSERT INTO races(user_id, name, race_date, priority) VALUES(?, 'HOST-RACE', '2027-04-18', 'A')",
        (db.OWNER_ID,),
    )
    conn.commit()
    owner_client(client)
    r = client.get("/account/backup")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/octet-stream")
    disposition = r.headers["content-disposition"]
    assert "attachment" in disposition
    assert f"dashboard-{date.today().isoformat()}.db" in disposition
    downloaded = tmp_db.parent / "downloaded.db"
    downloaded.write_bytes(r.content)
    check = sqlite3.connect(downloaded)
    assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    check.close()
    assert table_counts(downloaded) == table_counts(tmp_db)
    leftovers = [p for p in tmp_db.parent.iterdir() if p.name not in {tmp_db.name, "downloaded.db"} and "backup-download" in p.name]
    assert leftovers == []


def test_non_owners_cannot_download_a_backup(client, secured, conn):
    athlete = make_user(conn, "athlete@example.com")
    solo = make_user(conn, "solo@example.com")
    conn.execute("INSERT INTO coach_athlete(coach_id, athlete_id) VALUES(?, ?)", (db.OWNER_ID, athlete))
    conn.commit()
    with logged_in(athlete) as a, logged_in(solo) as s:
        assert a.get("/account/backup").status_code == 403
        assert s.get("/account/backup").status_code == 403
        assert "Backup" not in a.get("/account").text
        assert "Backup" not in s.get("/account").text
    owner_client(client)
    assert "Download backup" in client.get("/account").text


def test_logged_out_backup_download_goes_to_login(client, secured):
    r = client.get("/account/backup")
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


# ---- restore -------------------------------------------------------------------------
def _live_marker(conn):
    conn.execute(
        "INSERT INTO races(user_id, name, race_date, priority) VALUES(?, 'LIVE-MARKER', '2027-01-01', 'B')",
        (db.OWNER_ID,),
    )
    conn.commit()


def _restore(client, path: Path, headers=None):
    return client.post(
        "/account/restore",
        files={"backup": (path.name, path.read_bytes(), "application/octet-stream")},
        headers=headers or {},
    )


def test_restore_is_404_without_allow_restore(client, secured, tmp_path):
    owner_client(client)
    upload = tmp_path / "ok.db"
    write_sqlite(upload, V4_DATABASE)
    assert _restore(client, upload).status_code == 404
    assert "Restore from a backup file" not in client.get("/account").text


def test_restore_refuses_non_owners(client, secured, conn, tmp_path, monkeypatch):
    monkeypatch.setenv("ALLOW_RESTORE", "1")
    athlete = make_user(conn, "athlete@example.com")
    solo = make_user(conn, "solo@example.com")
    upload = tmp_path / "ok.db"
    write_sqlite(upload, V4_DATABASE)
    with logged_in(athlete) as a, logged_in(solo) as s:
        assert _restore(a, upload).status_code == 403
        assert _restore(s, upload).status_code == 403
    owner_client(client)
    assert "Restore from a backup file" in client.get("/account").text


@pytest.mark.parametrize(
    "kind, builder",
    [
        ("not-sqlite", lambda p: p.write_bytes(b"this is not a database")),
        ("corrupt", lambda p: _corrupt_sqlite(p)),
        ("too-new", lambda p: _versioned_db(p, 6)),
        ("no-owner", lambda p: _db_without_owner(p)),
    ],
)
def test_bad_restore_uploads_leave_the_db_unchanged(client, secured, conn, tmp_db, tmp_path, monkeypatch, kind, builder):
    monkeypatch.setenv("ALLOW_RESTORE", "1")
    _live_marker(conn)
    before = dump_db(tmp_db)
    owner_client(client)
    upload = tmp_path / f"{kind}.db"
    builder(upload)
    r = _restore(client, upload)
    assert r.status_code in (400, 422)
    assert r.status_code != 500
    assert dump_db(tmp_db) == before
    assert not (tmp_db.parent / "dashboard.pre-restore-backup.db").exists()


def _corrupt_sqlite(path: Path) -> None:
    write_sqlite(path, V4_DATABASE)
    data = bytearray(path.read_bytes())
    data[100:200] = b"\x00" * 100
    path.write_bytes(data)


def _versioned_db(path: Path, version: int) -> None:
    db_conn = sqlite3.connect(path)
    db_conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT); INSERT INTO users VALUES(1, 'owner@localhost');"
        f"PRAGMA user_version = {version};"
    )
    db_conn.close()


def _db_without_owner(path: Path) -> None:
    db_conn = sqlite3.connect(path)
    db_conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL DEFAULT '', is_coach INTEGER NOT NULL DEFAULT 0,
            session_epoch INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO users(id, email, name) VALUES(2, 'other@example.com', 'Other');
        PRAGMA user_version = 5;
        """
    )
    db_conn.close()


def test_valid_v4_restore_migrates_to_v5_and_keeps_a_pre_restore_backup(
    client, secured, conn, tmp_db, tmp_path, monkeypatch
):
    monkeypatch.setenv("ALLOW_RESTORE", "1")
    _live_marker(conn)
    old = dump_db(tmp_db)
    owner_client(client)
    upload = tmp_path / "from-mac.db"
    write_sqlite(upload, V4_DATABASE)
    r = _restore(client, upload)
    assert r.status_code in (200, 303)
    with db.connect() as live:
        assert live.execute("PRAGMA user_version").fetchone()[0] == 5
        names = {row[0] for row in live.execute("SELECT name FROM races")}
        assert "Manchester Marathon" in names
        assert "LIVE-MARKER" not in names
        tables = {row[0] for row in live.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"week_templates", "week_template_days"} <= tables
    backup = tmp_db.parent / "dashboard.pre-restore-backup.db"
    assert backup.exists()
    restored_backup = dump_db(backup)
    for table, rows in old.items():
        assert restored_backup[table] == rows, table
