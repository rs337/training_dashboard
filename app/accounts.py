"""Accounts: passwords, sign-in checks and invites. No web code in here (see main.py for the routes).

    uv run python -m app.accounts set-password --email you@example.com   # recovery: no email reset exists yet
    uv run python -m app.accounts set-email --email new@example.com      # change the owner's login email

Passwords are hashed with scrypt (standard library, salted, memory-hard). Invite links are random 256-bit tokens of
which only a SHA-256 hash is stored; a link works once, expires after INVITE_DAYS and can be revoked.

Who may invite whom (the rule that stops a coach you invite from becoming your athlete):
  * `athlete` invite: the new account becomes the sender's athlete. Any coach may send these.
  * `solo` invite:    an independent account with no coach link. Owner only.
  * `coach` invite:   an independent account that can send its own `athlete` invites. Owner only.
A coach link by itself grants no access to the athlete's data; that needs a permission check (not built yet).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from . import auth
from .db import OWNER_ID, connect, get_meta, init_db, set_meta, token_hash

INVITE_DAYS = 7
INVITE_KINDS = ("athlete", "solo", "coach")
MIN_PASSWORD, MAX_PASSWORD = 10, 200  # the cap stops absurdly long inputs being used to burn CPU
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AccountError(Exception):
    """A problem the person can fix; the message is safe to show them."""


class InviteError(Exception):
    """The link is unknown, used, expired or revoked. Deliberately never says which."""


# ---- passwords ---------------------------------------------------------------------------------------------
def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt" or len(password) > MAX_PASSWORD:
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


_dummy: str | None = None


def _burn_time(password: str) -> None:
    """Spend the same time as a real check, so unknown emails and wrong passwords look alike."""
    global _dummy
    _dummy = _dummy or hash_password("not-a-real-password")
    verify_password(password, _dummy)


def check_new_password(password: str, confirm: str | None = None) -> None:
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"Use at least {MIN_PASSWORD} characters.")
    if len(password) > MAX_PASSWORD:
        raise AccountError(f"Use at most {MAX_PASSWORD} characters.")
    if confirm is not None and password != confirm:
        raise AccountError("The two passwords don't match.")


def normalise_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not _EMAIL.match(email):
        raise AccountError("Enter a valid email address.")
    return email


# ---- signing in --------------------------------------------------------------------------------------------
def _password_matches(user: sqlite3.Row | None, password: str) -> bool:
    stored = user["password_hash"] if user else ""
    if stored:
        return verify_password(password, stored)
    _burn_time(password)
    # Bootstrap: the owner has no password of their own yet, so the old shared DASHBOARD_PASSWORD still works for
    # them (and only them) until they set one on the Account page. Nobody else can sign in without a password.
    return bool(user) and user["id"] == OWNER_ID and auth.password_ok(password)


def authenticate(conn: sqlite3.Connection, email: str, password: str) -> sqlite3.Row | None:
    """The user (id, session_epoch) if the email and password are right, else None."""
    user = conn.execute(
        "SELECT id, password_hash, session_epoch FROM users WHERE email = ?", (email.strip().lower()[:254],)
    ).fetchone()
    return user if _password_matches(user, password) else None


def set_password(conn: sqlite3.Connection, uid: int, new_password: str) -> int:
    """Store a new password and sign out every other device. Returns the new session epoch."""
    check_new_password(new_password)
    conn.execute(
        "UPDATE users SET password_hash = ?, session_epoch = session_epoch + 1 WHERE id = ?",
        (hash_password(new_password), uid),
    )
    return conn.execute("SELECT session_epoch FROM users WHERE id = ?", (uid,)).fetchone()[0]


def change_password(conn: sqlite3.Connection, uid: int, current: str, new: str, confirm: str) -> int:
    user = conn.execute("SELECT id, password_hash FROM users WHERE id = ?", (uid,)).fetchone()
    if not _password_matches(user, current):
        raise AccountError("Your current password is wrong.")
    check_new_password(new, confirm)
    return set_password(conn, uid, new)


# ---- invites -----------------------------------------------------------------------------------------------
def can_invite(conn: sqlite3.Connection, uid: int, kind: str) -> bool:
    if kind not in INVITE_KINDS:
        return False
    if kind == "athlete":
        row = conn.execute("SELECT is_coach FROM users WHERE id = ?", (uid,)).fetchone()
        return bool(row and row["is_coach"])
    return uid == OWNER_ID


def _utc(offset_days: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=offset_days)).strftime("%Y-%m-%d %H:%M:%S")


def create_invite(conn: sqlite3.Connection, uid: int, kind: str) -> str:
    """A new single-use link token. The only time the token exists in readable form is the return value."""
    if not can_invite(conn, uid, kind):
        raise PermissionError("not allowed to send this kind of invite")
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO invites(token_hash, kind, coach_id, expires) VALUES(?,?,?,?)",
        (token_hash(token), kind, uid, _utc(INVITE_DAYS)),
    )
    return token


def find_invite(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    """The invite, only while it is unused and unexpired."""
    return conn.execute(
        """
        SELECT i.*, u.name AS sender_name FROM invites i JOIN users u ON u.id = i.coach_id
        WHERE i.token_hash = ? AND i.used_by IS NULL AND i.expires > ?
        """,
        (token_hash(token), _utc()),
    ).fetchone()


def redeem_invite(conn: sqlite3.Connection, token: str, name: str, email: str, password: str, confirm: str) -> int:
    """Create the account an invite is for. Raises InviteError or AccountError; on any error nothing is written
    as long as the caller lets the exception leave its `with connect()` block (that rolls the transaction back)."""
    invite = find_invite(conn, token)
    if invite is None:
        raise InviteError
    email = normalise_email(email)
    check_new_password(password, confirm)
    name = name.strip()[:100] or email.split("@")[0]
    try:
        uid = conn.execute(
            "INSERT INTO users(email, name, password_hash, is_coach) VALUES(?,?,?,?)",
            (email, name, hash_password(password), 1 if invite["kind"] == "coach" else 0),
        ).lastrowid
    except sqlite3.IntegrityError:
        raise AccountError("An account with that email already exists. Try signing in instead.") from None
    claimed = conn.execute(  # re-checked in the UPDATE itself, so two people can never both use one link
        "UPDATE invites SET used_by = ?, used_at = ? WHERE id = ? AND used_by IS NULL AND expires > ?",
        (uid, _utc(), invite["id"], _utc()),
    ).rowcount
    if claimed != 1:
        raise InviteError
    if invite["kind"] == "athlete":
        conn.execute("INSERT INTO coach_athlete(coach_id, athlete_id) VALUES(?,?)", (invite["coach_id"], uid))
    return uid


def revoke_invite(conn: sqlite3.Connection, uid: int, invite_id: int) -> bool:
    """Only the sender can revoke, and only while it is unused."""
    return bool(
        conn.execute(
            "DELETE FROM invites WHERE id = ? AND coach_id = ? AND used_by IS NULL", (invite_id, uid)
        ).rowcount
    )


def invites_sent(conn: sqlite3.Connection, uid: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT i.id, i.kind, i.created_at, i.expires, i.used_at, u.name AS used_name
        FROM invites i LEFT JOIN users u ON u.id = i.used_by
        WHERE i.coach_id = ? ORDER BY i.id DESC LIMIT 50
        """,
        (uid,),
    )
    now = _utc()
    return [
        {**dict(r), "status": "used" if r["used_at"] else ("expired" if r["expires"] <= now else "open")} for r in rows
    ]


def athletes_of(conn: sqlite3.Connection, coach_id: int) -> list[dict]:
    """Names and emails only. This is the link's own metadata, never the athlete's training data."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT u.id, u.name, u.email, ca.created_at FROM coach_athlete ca JOIN users u ON u.id = ca.athlete_id "
            "WHERE ca.coach_id = ? ORDER BY u.name, u.id",
            (coach_id,),
        )
    ]


def coaches_of(conn: sqlite3.Connection, athlete_id: int) -> list[dict]:
    """Who is linked to you as a coach, shown on your Account page so it is never a secret."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT u.id, u.name, u.email FROM coach_athlete ca JOIN users u ON u.id = ca.coach_id "
            "WHERE ca.athlete_id = ? ORDER BY u.name, u.id",
            (athlete_id,),
        )
    ]


# ---- the laptop's push token -------------------------------------------------------------------------------
def create_push_token(conn: sqlite3.Connection, uid: int) -> str:
    """A new token for the laptop's Garmin push, replacing any earlier one. Readable only in the return value."""
    token = secrets.token_urlsafe(32)
    set_meta(conn, uid, "push_token_hash", token_hash(token))
    set_meta(conn, uid, "push_token_created", datetime.now().strftime("%Y-%m-%d %H:%M"))
    return token


def revoke_push_token(conn: sqlite3.Connection, uid: int) -> None:
    conn.execute(
        "DELETE FROM user_meta WHERE user_id = ? AND key IN ('push_token_hash', 'push_token_created')", (uid,)
    )


def push_token_created(conn: sqlite3.Connection, uid: int) -> str | None:
    """When the current token was made ('YYYY-MM-DD HH:MM'), or None if there is no token."""
    return get_meta(conn, uid, "push_token_created")


# ---- command line (recovery) -------------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.accounts")
    parser.add_argument("command", choices=["set-password", "set-email"])
    parser.add_argument("--email", required=True, help="set-password: the account; set-email: the NEW owner email")
    args = parser.parse_args()
    init_db()
    with connect() as conn:
        if args.command == "set-email":
            conn.execute("UPDATE users SET email = ? WHERE id = ?", (normalise_email(args.email), OWNER_ID))
            print("Owner email updated.")
            return
        user = conn.execute("SELECT id FROM users WHERE email = ?", (args.email.strip().lower(),)).fetchone()
        if user is None:
            raise SystemExit("No account with that email.")
        password = getpass.getpass("New password: ")
        if password != getpass.getpass("Again: "):
            raise SystemExit("The two passwords don't match.")
        set_password(conn, user["id"], password)
        print("Password set. Every other session for this account is signed out.")


if __name__ == "__main__":
    main()
