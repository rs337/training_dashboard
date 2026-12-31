"""Laptop side of the Garmin sync: fetch with the login cached here, send to the cloud app.

    uv run --env-file .env python -m app.garmin push      # or double-click scripts/push-garmin.command

Needs DASHBOARD_URL (the cloud app) and DASHBOARD_PUSH_TOKEN (made on its Account page). The Garmin login never leaves
this computer, the local database is never opened, and the token is never printed or sent to any other address.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date
from urllib.parse import urlparse

from . import garmin
from .db import OWNER_ID

TIMEOUT_S = 30
RETRIES, PAUSE_S = 3, 5  # the cloud app sleeps when idle and can answer 502/503 while it wakes
_LOCAL = {"localhost", "127.0.0.1", "::1"}


class PushError(Exception):
    """Why nothing was sent, in words the person running it can act on."""


def settings() -> tuple[str, str]:
    """(address, token) from the environment, refusing anything that could send the token in the clear."""
    url = os.environ.get("DASHBOARD_URL", "").strip()
    token = os.environ.get("DASHBOARD_PUSH_TOKEN", "").strip()
    for name, value in (("DASHBOARD_URL", url), ("DASHBOARD_PUSH_TOKEN", token)):
        if not value:
            raise PushError(f"{name} is not set. Add it to .env and run this with --env-file .env (see README.md).")
    parsed = urlparse(url)
    if not parsed.hostname or not (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in _LOCAL)):
        raise PushError("DASHBOARD_URL must start with https:// (plain http:// only works for localhost).")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise PushError("DASHBOARD_PUSH_TOKEN doesn't look like a token. Copy it again from the Account page.")
    return f"{parsed.scheme}://{parsed.netloc.rpartition('@')[2]}", token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib then raises the 3xx as an HTTPError, so the token never follows a redirect


_opener = urllib.request.build_opener(_NoRedirect)


def _send(request: urllib.request.Request) -> bytes:
    with _opener.open(request, timeout=TIMEOUT_S) as response:
        return response.read()


def _is_timeout(exc: Exception) -> bool:
    return isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)


def _refusal(exc: urllib.error.HTTPError) -> str:
    if exc.code == 401:
        return "The token was rejected. Create a new one on the Account page and put it in .env as DASHBOARD_PUSH_TOKEN."
    if 300 <= exc.code < 400:
        return "The dashboard answered with a redirect, which is never followed. Check DASHBOARD_URL, and that the latest version is deployed."
    try:
        detail = str(json.loads(exc.read())["detail"])[:200]
    except (ValueError, KeyError, TypeError, OSError):
        detail = "no reason given"
    return f"The dashboard refused the request ({exc.code}): {detail}"


def _call(base: str, token: str, path: str, payload: dict | None = None) -> dict:
    """GET, or POST if there is a payload. Sending the same activities twice is harmless, so retrying is safe."""
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    for attempt in range(RETRIES + 1):
        if attempt:
            time.sleep(PAUSE_S)
        try:
            answer = _send(urllib.request.Request(base + path, data=data, headers=headers))
            break
        except urllib.error.HTTPError as exc:
            if exc.code not in (502, 503):
                raise PushError(_refusal(exc)) from None
        except (OSError, http.client.HTTPException) as exc:
            if not _is_timeout(exc):
                raise PushError(f"Couldn't reach {base}. Check the internet connection and DASHBOARD_URL.") from None
    else:
        raise PushError(f"{base} didn't answer after {RETRIES + 1} tries. It may still be waking up: try again in a minute.")
    try:
        result = json.loads(answer)
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise PushError(f"{base} didn't answer like the dashboard. Check DASHBOARD_URL.")
    return result


def push() -> str:
    """Send recent Garmin activities to the cloud app. Returns the line to show."""
    base, token = settings()
    try:
        since = date.fromisoformat(_call(base, token, "/api/garmin/window")["since"]).isoformat()
    except (KeyError, TypeError, ValueError):
        raise PushError(f"{base} didn't answer like the dashboard. Check DASHBOARD_URL.") from None
    try:
        activities = garmin.client_from_cache(OWNER_ID).get_activities_by_date(since, date.today().isoformat())
    except garmin.GarminAuthError as exc:
        raise PushError(str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - the library raises several types
        raise PushError(f"Couldn't get activities from Garmin: {type(exc).__name__}: {exc}") from None
    result = _call(base, token, "/api/garmin/import", {"activities": activities})
    count = len(activities)
    return f"Sent {count} {'activity' if count == 1 else 'activities'}, {result.get('new', 0)} new"


def main() -> None:
    try:
        print(push())
    except PushError as exc:
        token = os.environ.get("DASHBOARD_PUSH_TOKEN", "").strip()
        raise SystemExit(str(exc).replace(token, "(token)") if token else str(exc)) from None
