"""Garmin Connect access: cached-token login and activity sync.

    uv run python -m app.garmin login            # one-off, prompts for password / MFA
    uv run python -m app.garmin sync             # same thing the Refresh button does
    uv run python -m app.garmin list --since 2026-11-16
    uv run --env-file .env python -m app.garmin push    # laptop only: send activities to the cloud app (push.py)
"""

from __future__ import annotations

import argparse
import getpass
import json
import sqlite3
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from garminconnect import Garmin

from .classify import category_for
from .db import OWNER_ID, connect, get_meta, init_db, set_meta

TOKEN_DIR = Path.home() / ".garminconnect"  # outside the repo on purpose. This is the OWNER's Garmin login.
OVERLAP_DAYS = 7  # re-fetch recent days so edits made in Garmin Connect are picked up
MAX_IMPORT_ACTIVITIES = 500  # per push from the laptop
_SYNC_LOCK = threading.Lock()  # the button, page-open check and background loop share one sync at a time


class GarminAuthError(Exception):
    """No usable cached login. Fix: run `uv run python -m app.garmin login`."""


def token_dir(uid: int) -> Path:
    """Where a user's cached Garmin login lives. The original ~/.garminconnect is the owner's; nobody else shares it."""
    if uid == OWNER_ID:
        return TOKEN_DIR
    return TOKEN_DIR.with_name(TOKEN_DIR.name + "-users") / str(uid)


def connected_users() -> list[int]:
    """Users with a cached Garmin login: the only ones the background sync visits."""
    with connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM users ORDER BY id")]
    return [uid for uid in ids if _has_tokens(token_dir(uid))]


def _has_tokens(path: Path) -> bool:
    return path.is_dir() and any(path.iterdir())


def has_login(uid: int) -> bool:
    """Does this user have a cached Garmin login (so the sync controls make sense for them)?"""
    return _has_tokens(token_dir(uid))


def client_from_cache(uid: int) -> Garmin:
    path = token_dir(uid)
    if not _has_tokens(path):  # never fall back to someone else's login, and never try a password login here
        raise GarminAuthError(
            "Garmin login expired or missing. In a terminal run: uv run python -m app.garmin login"
            if uid == OWNER_ID
            else "Garmin is not connected for this account."
        )
    api = Garmin()
    try:
        api.login(str(path))
    except Exception as exc:  # noqa: BLE001 - library raises several types
        raise GarminAuthError(
            "Garmin login expired or missing. In a terminal run: uv run python -m app.garmin login"
            if uid == OWNER_ID
            else "Garmin login expired for this account."
        ) from exc
    return api


def login_interactive() -> Garmin:
    """One-off command-line login. Caches tokens for the OWNER only (the unofficial login is personal)."""
    TOKEN_DIR.mkdir(mode=0o700, exist_ok=True)
    email = input("Garmin email: ").strip()
    password = getpass.getpass("Garmin password: ")
    api = Garmin(
        email=email,
        password=password,
        prompt_mfa=lambda: input("Garmin MFA code: ").strip(),
    )
    api.login(str(TOKEN_DIR))
    print(f"Logged in. Tokens cached in {TOKEN_DIR}")
    return api


def _plan_start(conn: sqlite3.Connection, uid: int) -> date:
    row = conn.execute("SELECT MIN(week_start) AS d FROM plan_weeks WHERE user_id = ?", (uid,)).fetchone()
    return date.fromisoformat(row["d"]) if row and row["d"] else date.today() - timedelta(days=28)


def sync_window(conn: sqlite3.Connection, uid: int) -> date:
    """The first day the next sync should ask Garmin for."""
    last = get_meta(conn, uid, "last_sync_date")
    if last:
        since = min(date.fromisoformat(last) - timedelta(days=OVERLAP_DAYS), date.today())
    else:
        since = _plan_start(conn, uid) - timedelta(days=14)  # a little history before the plan
    return max(since, date(2000, 1, 1))


def store_activities(conn: sqlite3.Connection, uid: int, activities: list[dict]) -> dict:
    """Upsert activities as Garmin returns them and record the sync time. Manual fields are never overwritten."""
    before = conn.execute("SELECT COUNT(*) FROM activities WHERE user_id = ?", (uid,)).fetchone()[0]
    for a in activities:
        type_key = (a.get("activityType") or {}).get("typeKey") or "other"
        start_local = a["startTimeLocal"]
        conn.execute(
            """
            INSERT INTO activities(user_id, id, start_local, day, type_key, name, distance_m,
                                   duration_s, avg_hr, category, raw_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(user_id, id) DO UPDATE SET
                start_local = excluded.start_local, day = excluded.day,
                type_key = excluded.type_key, name = excluded.name,
                distance_m = excluded.distance_m, duration_s = excluded.duration_s,
                avg_hr = excluded.avg_hr, category = excluded.category,
                raw_json = excluded.raw_json
            """,
            (
                uid,
                a["activityId"],
                start_local,
                start_local[:10],
                type_key,
                a.get("activityName") or "",
                a.get("distance") or 0.0,
                a.get("duration") or 0.0,
                a.get("averageHR"),
                category_for(type_key),
                json.dumps(a),
            ),
        )
    after = conn.execute("SELECT COUNT(*) FROM activities WHERE user_id = ?", (uid,)).fetchone()[0]
    set_meta(conn, uid, "last_sync_date", date.today().isoformat())
    set_meta(conn, uid, "last_sync_at", datetime.now().strftime("%Y-%m-%d %H:%M"))
    return {"fetched": len(activities), "new": after - before}


def sync(conn: sqlite3.Connection, uid: int, api: Garmin | None = None) -> dict:
    """Pull one user's activities from Garmin and store them."""
    api = api or client_from_cache(uid)
    since = sync_window(conn, uid).isoformat()
    activities = api.get_activities_by_date(since, date.today().isoformat())
    return {**store_activities(conn, uid, activities), "since": since}


# ---- activities sent by the laptop ---------------------------------------------------------------------
class BadActivities(ValueError):
    """The pushed activities cannot be stored. The message says which one and why."""


def _is_text(value) -> bool:
    try:
        return isinstance(value, str) and value.encode() is not None
    except UnicodeEncodeError:  # half of a surrogate pair: valid JSON, but SQLite cannot store it
        return False


def _is_number(value) -> bool:
    """A real, finite number of a sane size. (True is an int in Python; NaN and infinity fail the comparison.)"""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 1e12


def _activity_problem(a) -> str | None:
    if not isinstance(a, dict):
        return "not an activity"
    aid = a.get("activityId")
    if not isinstance(aid, int) or isinstance(aid, bool) or not 0 < aid < 2**63:  # negative ids are manual activities
        return "activityId must be a positive whole number"
    start = a.get("startTimeLocal")
    try:
        if len(start) != 19:  # strptime alone also accepts 2026-1-5, which would not sort or slice correctly
            raise ValueError
        datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return "startTimeLocal must look like 2026-12-23 07:30:00"
    for field in ("distance", "duration", "averageHR"):
        if a.get(field) is not None and not _is_number(a[field]):
            return f"{field} must be a number"
    if a.get("activityName") is not None and not _is_text(a["activityName"]):
        return "activityName must be text"
    kind = a.get("activityType")
    if kind is not None and not isinstance(kind, dict):
        return "activityType must be an object"
    if kind and kind.get("typeKey") is not None and not _is_text(kind["typeKey"]):
        return "typeKey must be text"
    return None


def parse_import(body: bytes) -> list[dict]:
    """The activities in a pushed `{"activities": [...]}`. Raises BadActivities unless every one can be stored."""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise BadActivities("The body is not valid JSON") from None
    activities = payload.get("activities") if isinstance(payload, dict) else None
    if not isinstance(activities, list):
        raise BadActivities('Expected {"activities": [...]}')
    if len(activities) > MAX_IMPORT_ACTIVITIES:
        raise BadActivities(f"At most {MAX_IMPORT_ACTIVITIES} activities at a time")
    for number, activity in enumerate(activities, 1):
        problem = _activity_problem(activity)
        if problem:
            raise BadActivities(f"Activity {number}: {problem}")
    return activities


def run_sync(uid: int) -> dict:
    """Sync one user with its own connection, one at a time. Used by the button, page-open check and background loop.

    Records the outcome in that user's meta ('last_sync_error') so the UI can show a banner when the login has expired.
    Returns {"skipped": "busy"} if another sync is already running.
    """
    if not _SYNC_LOCK.acquire(blocking=False):
        return {"skipped": "busy"}
    conn = connect()
    try:
        try:
            result = sync(conn, uid)
            set_meta(conn, uid, "last_sync_error", "")
            conn.commit()
            return result
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            message = str(exc) if isinstance(exc, GarminAuthError) else f"Sync failed: {type(exc).__name__}: {exc}"
            set_meta(conn, uid, "last_sync_error", message)
            conn.commit()
            raise
    finally:
        conn.close()
        _SYNC_LOCK.release()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.garmin")
    parser.add_argument("command", choices=["login", "sync", "list", "push"])
    parser.add_argument("--since", help="YYYY-MM-DD (list only; default 14 days ago)")
    args = parser.parse_args()

    if args.command == "login":
        login_interactive()
        return
    if args.command == "push":  # before init_db: the push never opens this computer's database
        from . import push

        push.main()
        return

    init_db()
    if args.command == "sync":
        with connect() as conn:
            print(sync(conn, OWNER_ID))
        return

    since = args.since or (date.today() - timedelta(days=14)).isoformat()
    api = client_from_cache(OWNER_ID)
    for a in sorted(api.get_activities_by_date(since, date.today().isoformat()), key=lambda x: x["startTimeLocal"]):
        km = (a.get("distance") or 0) / 1000
        print(f"{a['startTimeLocal'][:16]}  {a['activityType']['typeKey']:<24}{km:6.2f} km  {a.get('activityName', '')}")


if __name__ == "__main__":
    main()
