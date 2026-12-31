"""Login and sessions.

Login is on when DASHBOARD_PASSWORD or SESSION_SECRET is set (leave both unset for local-only use: login is then
off, a warning is logged, and the app acts as the owner account). Everyone signs in with their own email and password
(see accounts.py). DASHBOARD_PASSWORD is also the owner's first password: it works for the owner's email until the
owner sets a real one on the Account page. SESSION_SECRET is the signing key (defaults to one derived from
DASHBOARD_PASSWORD); COOKIE_SECURE=1 forces the Secure flag when TLS is terminated by a proxy.

Sessions are a signed, expiring cookie `<user id>.<epoch>.<expires>.<signature>`. The signature covers all three, so a
cookie cannot be edited to become someone else. The epoch is bumped when a password changes, which signs out every
other device. Every request that gets past the middleware has `request.state.user_id`, and routes read it through
`current_user_id`: that, and nothing the client sends, decides whose data a route touches.

Paths under /api/ are for the laptop's Garmin push and work the other way round: only `Authorization: Bearer <token>`
counts there, a session cookie is ignored, and the token is ignored everywhere else (see `require_login`).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from contextlib import closing
from urllib.parse import quote, urlparse

from fastapi import Request
from fastapi.responses import RedirectResponse, Response

from . import db

log = logging.getLogger("dashboard.auth")

COOKIE = "session"
SESSION_DAYS = 30
API_PREFIX = "/api/"
PUBLIC_PREFIXES = ("/login", "/static/", "/healthz", "/join/")
MAX_FAILURES, FAILURE_WINDOW_S = 5, 300  # 5 wrong passwords per client and account per 5 minutes
MAX_FAILURES_PER_ACCOUNT = 20  # ...and 20 per account from anywhere, so guessing cannot just rotate addresses

_failures: dict[str, list[float]] = {}


def password() -> str:
    return os.environ.get("DASHBOARD_PASSWORD", "")


def enabled() -> bool:
    return bool(password() or os.environ.get("SESSION_SECRET"))


def require_login_enforced() -> bool:
    return os.environ.get("REQUIRE_LOGIN") == "1"


def enforce_require_login() -> None:
    """Cloud deploys set REQUIRE_LOGIN=1 so a missing password/secret cannot leave the app open."""
    if require_login_enforced() and not enabled():
        raise RuntimeError("REQUIRE_LOGIN=1 but neither DASHBOARD_PASSWORD nor SESSION_SECRET is set")


def _key() -> bytes:
    secret = os.environ.get("SESSION_SECRET") or ("derived:" + password())
    return hashlib.sha256(secret.encode()).digest()


def _sign(payload: str) -> str:
    return hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()


def make_token(user_id: int, epoch: int = 0, now: float | None = None) -> str:
    expires = int((now or time.time()) + SESSION_DAYS * 86400)
    return f"{user_id}.{epoch}.{expires}.{_sign(f'v3:{user_id}:{epoch}:{expires}')}"


def session_claims(token: str | None, now: float | None = None) -> tuple[int, int] | None:
    """(user id, epoch) a cookie vouches for, or None if it is missing, malformed, forged or expired.
    Says nothing about whether the account still exists or the epoch is current: see `resolve_session`."""
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 4 or not all(p.isascii() and p.isdigit() and len(p) <= 12 for p in parts[:3]):  # no int("²") or huge ints
        return None
    user_text, epoch_text, expires_text, signature = parts
    uid, epoch, expires = int(user_text), int(epoch_text), int(expires_text)
    if not hmac.compare_digest(signature, _sign(f"v3:{uid}:{epoch}:{expires}")):
        return None
    return (uid, epoch) if expires > (now or time.time()) else None


def session_user_id(token: str | None, now: float | None = None) -> int | None:
    claims = session_claims(token, now)
    return claims[0] if claims else None


def resolve_session(token: str | None) -> int | None:
    """The signed-in user's id, only if the cookie is genuine, the account still exists and the password has not
    been changed since the cookie was issued."""
    claims = session_claims(token)
    if claims is None:
        return None
    with closing(db.connect()) as conn:
        row = conn.execute("SELECT session_epoch FROM users WHERE id = ?", (claims[0],)).fetchone()
    return claims[0] if row is not None and row["session_epoch"] == claims[1] else None


def resolve_push_token(authorization: str | None) -> int | None:
    """The user whose laptop token this `Authorization` header carries, or None. Only a hash of it is stored."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    with closing(db.connect()) as conn:
        row = conn.execute(
            "SELECT user_id FROM user_meta WHERE key = 'push_token_hash' AND value = ?", (db.token_hash(token.strip()),)
        ).fetchone()
    return row["user_id"] if row else None


def valid_token(token: str | None, now: float | None = None) -> bool:
    return session_user_id(token, now) is not None


def password_ok(candidate: str) -> bool:
    """The shared DASHBOARD_PASSWORD (the owner's first password). Never true when it is unset."""
    return bool(password()) and hmac.compare_digest(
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


def _keys(request: Request, email: str) -> tuple[str, str]:
    """Two buckets: this client trying this account, and anyone trying this account."""
    account = email.strip().lower()[:254]
    return f"{_client(request)}|{account}", f"account|{account}"


def throttled(request: Request, now: float | None = None, email: str = "") -> bool:
    now = now or time.time()
    pair, account = _keys(request, email)
    for key, limit in ((pair, MAX_FAILURES), (account, MAX_FAILURES_PER_ACCOUNT)):
        recent = [t for t in _failures.get(key, []) if now - t < FAILURE_WINDOW_S]
        _failures[key] = recent
        if len(recent) >= limit:
            return True
    return False


def record_failure(request: Request, now: float | None = None, email: str = "") -> None:
    for key in _keys(request, email):
        _failures.setdefault(key, []).append(now or time.time())


def clear_failures(request: Request, email: str = "") -> None:
    """After a good sign-in: forget this client's misses for this account (the account-wide count keeps ageing)."""
    _failures.pop(_keys(request, email)[0], None)


def reset_throttle() -> None:
    _failures.clear()


# ---- cookie + middleware ---------------------------------------------------------------
def set_session_cookie(request: Request, response: Response, user_id: int, epoch: int = 0) -> None:
    response.set_cookie(
        COOKIE,
        make_token(user_id, epoch),
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",  # also stops other sites from making the browser POST to us
        secure=request.url.scheme == "https" or os.environ.get("COOKIE_SECURE") == "1",
    )


def is_public(path: str) -> bool:
    return path == "/login" or any(path.startswith(p) for p in PUBLIC_PREFIXES)


def is_api(request: Request) -> bool:
    return request.url.path.startswith(API_PREFIX)


async def require_login(request: Request, call_next):
    if is_api(request):  # token only, even when login is off. No throttle: the token is 256 random bits, and a
        uid = resolve_push_token(request.headers.get("authorization"))  # limit would let a stranger block the laptop
        if uid is None:
            return Response("A valid token is required", status_code=401, headers={"WWW-Authenticate": "Bearer"})
        request.state.user_id = uid
        return await call_next(request)
    if is_public(request.url.path):
        return await call_next(request)
    if not enabled():
        request.state.user_id = db.OWNER_ID
        return await call_next(request)
    uid = resolve_session(request.cookies.get(COOKIE))  # a cookie for a deleted account, or from before a password change, is no login
    if uid is not None:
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


def login_redirect(request: Request, next_url: str, user_id: int, epoch: int = 0) -> RedirectResponse:
    response = RedirectResponse(safe_next(next_url), status_code=303)
    set_session_cookie(request, response, user_id, epoch)
    return response


def logged_out() -> RedirectResponse:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response


def disabled_warning() -> None:
    if not enabled():
        log.warning("DASHBOARD_PASSWORD is not set: the dashboard has NO login. Fine on localhost only.")


# ---- Origin check (CSRF) ---------------------------------------------------------------
ORIGIN_BLOCKED = "Request from another site was blocked"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _origin_of(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def public_origin() -> str:
    return _origin_of(os.environ.get("PUBLIC_URL", ""))


async def check_origin(request: Request, call_next):
    """When PUBLIC_URL is set, refuse state-changing requests that did not come from this site."""
    expected = public_origin()
    # /api/ ignores cookies, so another site cannot use anyone's session there, and the laptop sends no Origin.
    if not expected or request.method in _SAFE_METHODS or is_api(request):
        return await call_next(request)
    origin = request.headers.get("origin")
    if origin:
        if _origin_of(origin) == expected:
            return await call_next(request)
        return Response(ORIGIN_BLOCKED, status_code=403)
    referer = request.headers.get("referer")
    if referer and _origin_of(referer) == expected:
        return await call_next(request)
    return Response(ORIGIN_BLOCKED, status_code=403)

