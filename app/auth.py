"""Login and sessions.

Set DASHBOARD_PASSWORD to turn it on (leave it unset for local-only use: auth is then off, a warning is logged, and
the app acts as the owner account). Optional: SESSION_SECRET (signing key; defaults to one derived from the password,
so changing the password logs every browser out) and COOKIE_SECURE=1 (force the Secure flag when TLS is terminated
by a proxy).

Sessions are a signed, expiring cookie `<user id>.<expires>.<signature>`; the signature covers the user id, so a
cookie cannot be edited to become someone else. Nothing is stored server-side. Every request that gets past the
middleware has `request.state.user_id`, and routes read it through `current_user_id`: that, and nothing the client
sends, decides whose data a route touches.

Temporary: for now the one shared password signs you in as the owner. Per-user passwords and invites replace it
(`users.password_hash` is already in the schema).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from contextlib import closing
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import RedirectResponse, Response

from . import db

log = logging.getLogger("dashboard.auth")

COOKIE = "session"
SESSION_DAYS = 30
PUBLIC_PREFIXES = ("/login", "/static/", "/healthz")
MAX_FAILURES, FAILURE_WINDOW_S = 5, 300  # 5 wrong passwords per client per 5 minutes

_failures: dict[str, list[float]] = {}


def password() -> str:
    return os.environ.get("DASHBOARD_PASSWORD", "")


def enabled() -> bool:
    return bool(password())


def _key() -> bytes:
    secret = os.environ.get("SESSION_SECRET") or ("derived:" + password())
    return hashlib.sha256(secret.encode()).digest()


def _sign(payload: str) -> str:
    return hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()


def make_token(user_id: int, now: float | None = None) -> str:
    expires = int((now or time.time()) + SESSION_DAYS * 86400)
    return f"{user_id}.{expires}.{_sign(f'v2:{user_id}:{expires}')}"


def session_user_id(token: str | None, now: float | None = None) -> int | None:
    """The user a cookie belongs to, or None if it is missing, malformed, forged or expired."""
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 3 or not all(p.isascii() and p.isdigit() for p in parts[:2]):  # int("²") would raise
        return None
    user_text, expires_text, signature = parts
    if not hmac.compare_digest(signature, _sign(f"v2:{int(user_text)}:{int(expires_text)}")):
        return None
    return int(user_text) if int(expires_text) > (now or time.time()) else None


def valid_token(token: str | None, now: float | None = None) -> bool:
    return session_user_id(token, now) is not None


def password_ok(candidate: str) -> bool:
    return enabled() and hmac.compare_digest(
        hashlib.sha256(candidate.encode()).digest(), hashlib.sha256(password().encode()).digest()
    )


def safe_next(target: str | None) -> str:
    """Only ever redirect to a path on this site (blocks //evil.com and https://evil.com)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return "/"


# ---- brute-force throttle ------------------------------------------------------------
def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def throttled(request: Request, now: float | None = None) -> bool:
    now = now or time.time()
    recent = [t for t in _failures.get(_client(request), []) if now - t < FAILURE_WINDOW_S]
    _failures[_client(request)] = recent
    return len(recent) >= MAX_FAILURES


def record_failure(request: Request, now: float | None = None) -> None:
    _failures.setdefault(_client(request), []).append(now or time.time())


def clear_failures(request: Request) -> None:
    _failures.pop(_client(request), None)


def reset_throttle() -> None:
    _failures.clear()


# ---- cookie + middleware ---------------------------------------------------------------
def set_session_cookie(request: Request, response: Response, user_id: int) -> None:
    response.set_cookie(
        COOKIE,
        make_token(user_id),
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",  # also stops other sites from making the browser POST to us
        secure=request.url.scheme == "https" or os.environ.get("COOKIE_SECURE") == "1",
    )


def is_public(path: str) -> bool:
    return path == "/login" or any(path.startswith(p) for p in PUBLIC_PREFIXES)


def _user_exists(uid: int) -> bool:
    with closing(db.connect()) as conn:
        return db.user_exists(conn, uid)


async def require_login(request: Request, call_next):
    if is_public(request.url.path):
        return await call_next(request)
    if not enabled():
        request.state.user_id = db.OWNER_ID
        return await call_next(request)
    uid = session_user_id(request.cookies.get(COOKIE))
    if uid is not None and _user_exists(uid):  # a valid cookie for a deleted account is no login
        request.state.user_id = uid
        return await call_next(request)
    if request.headers.get("HX-Request"):  # htmx: tell it to navigate the whole page
        return Response(status_code=401, headers={"HX-Redirect": "/login"})
    if request.method != "GET":
        return Response("Login required", status_code=401)
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)


def current_user_id(request: Request) -> int:
    """FastAPI dependency: whose data this request is about. Set by `require_login`, never taken from the request."""
    return request.state.user_id


def login_redirect(request: Request, next_url: str, user_id: int) -> RedirectResponse:
    response = RedirectResponse(safe_next(next_url), status_code=303)
    set_session_cookie(request, response, user_id)
    return response


def logged_out() -> RedirectResponse:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response


def disabled_warning() -> None:
    if not enabled():
        log.warning("DASHBOARD_PASSWORD is not set: the dashboard has NO login. Fine on localhost only.")

