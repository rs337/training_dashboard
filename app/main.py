"""FastAPI app. Run with:  uv run uvicorn app.main:app --reload"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask

from . import accounts, auth, db, garmin, plan, planimport, stats, weektemplates
from .classify import CATEGORIES, KIND_LABEL, NO_DISTANCE_KINDS, PLAN_KINDS, STRENGTH_FOCUS, category_for
from .db import OWNER_ID, blank_days, connect, get_meta, init_db, set_meta

HERE = Path(__file__).resolve().parent

# Background Garmin sync every N minutes (0 disables). Override with SYNC_INTERVAL_MIN.
SYNC_INTERVAL_MIN = int(os.environ.get("SYNC_INTERVAL_MIN", "30"))
STALE_AFTER_MIN = 10  # opening a page triggers a quiet sync if the last one is older than this
NOTE_AFTER_MIN = 24 * 60  # in the cloud, a note says so when the laptop has sent nothing for this long

UserId = Annotated[int, Depends(auth.current_user_id)]  # whose data a route works on: from the session, never the request


def _minutes_since_sync(conn, uid: int) -> float | None:
    last = get_meta(conn, uid, "last_sync_at")
    if not last:
        return None
    return (datetime.now() - datetime.strptime(last, "%Y-%m-%d %H:%M")).total_seconds() / 60


async def _sync_loop() -> None:
    """Sync every user who has a Garmin login cached (today that is only the owner)."""
    with connect() as conn:
        ages = [_minutes_since_sync(conn, uid) for uid in garmin.connected_users()]
    age = None if not ages or None in ages else min(ages)
    wait = 5.0 if age is None else max(5.0, (SYNC_INTERVAL_MIN - age) * 60)
    while True:
        await asyncio.sleep(wait)
        for uid in await asyncio.to_thread(garmin.connected_users):
            with suppress(Exception):  # failures are recorded in meta and shown as a banner
                await asyncio.to_thread(garmin.run_sync, uid)
        wait = SYNC_INTERVAL_MIN * 60


@asynccontextmanager
async def lifespan(_: FastAPI):
    auth.disabled_warning()
    auth.enforce_require_login()
    init_db()
    with connect() as conn:
        planimport.maybe_import(conn)
    task = asyncio.create_task(_sync_loop()) if SYNC_INTERVAL_MIN > 0 else None
    yield
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Race training dashboard", lifespan=lifespan)
app.middleware("http")(auth.require_login)
app.middleware("http")(auth.check_origin)  # added last, so it runs first
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


# ---- template helpers --------------------------------------------------------
def _when(stamp: str) -> str:
    """'2026-12-23 20:39' (how sync times are stored) -> 'Wed 23 Dec, 20:39'."""
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M").strftime("%a %d %b, %H:%M")


def _km(value: float | None) -> str:
    if value is None:
        return "–"
    return f"{value:.1f}".removesuffix(".0")


def _pct(diff: float | None) -> str:
    return "–" if diff is None else f"{diff * 100:+.0f}%"


def _duration(seconds: float) -> str:
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _pace(sec_per_km: float | None) -> str:
    if not sec_per_km:
        return "–"
    return f"{int(sec_per_km // 60)}:{int(sec_per_km % 60):02d}/km"


def _static_version() -> int:
    """Changes whenever style.css does, so browsers never show a stale stylesheet."""
    return int((HERE / "static" / "style.css").stat().st_mtime)


templates.env.globals["static_v"] = _static_version
templates.env.globals["auth_enabled"] = auth.enabled
templates.env.filters.update(when=_when, km=_km, pct=_pct, duration=_duration, pace=_pace, short_race=stats.short_race_name)
templates.env.globals.update(
    STRENGTH_FOCUS=STRENGTH_FOCUS,
    CATEGORIES=CATEGORIES,
    PLAN_KINDS=PLAN_KINDS,
    KIND_LABEL=KIND_LABEL,
    STATUS_LABELS={"on_track": "On track", "ahead": "Ahead", "behind": "Behind", "none": "–"},
)


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    uid = request.state.user_id
    with connect() as conn:
        age = _minutes_since_sync(conn, uid)
        ctx.setdefault("last_sync_at", get_meta(conn, uid, "last_sync_at"))
        ctx.setdefault("sync_error", get_meta(conn, uid, "last_sync_error") or "")
        me = conn.execute("SELECT name, is_coach FROM users WHERE id = ?", (uid,)).fetchone()
        ctx.setdefault("user_name", me["name"] if me else "")
        ctx.setdefault("is_coach", bool(me and me["is_coach"]))
        this_week = plan.monday(date.today()).isoformat()  # the phone tab bar links straight to it
        if not conn.execute(
            "SELECT 1 FROM plan_weeks WHERE user_id = ? AND week_start = ?", (uid, this_week)
        ).fetchone():
            this_week = None
        ctx.setdefault("this_week", this_week)
        ctx.setdefault("week_templates", weektemplates.list_templates(conn, uid))
    ctx.setdefault("garmin_connected", garmin.has_login(uid))  # others get no Garmin button, banner or auto-sync
    ctx.setdefault("sync_stale", ctx["garmin_connected"] and (age is None or age > STALE_AFTER_MIN))
    ctx.setdefault("today", date.today())
    return templates.TemplateResponse(request, name, ctx)


def _garmin_note(conn, uid: int, week: dict | None = None) -> dict | None:
    """The "Garmin is out of date" note, or None. Only for the owner on a server without a Garmin login (the cloud):
    runs arrive there when the laptop sends them. On a week page, only if that week could be missing runs."""
    if uid != OWNER_ID or garmin.has_login(uid):
        return None
    age = _minutes_since_sync(conn, uid)
    if age is not None and age <= NOTE_AFTER_MIN:
        return None
    last = get_meta(conn, uid, "last_sync_at")
    if week and (week["start"] > date.today() or (last and week["end"].isoformat() < last[:10])):
        return None
    return {"last": last}


def _week_or_404(weeks: list[dict], week_start: str) -> dict:
    week = next((w for w in weeks if w["week_start"] == week_start), None)
    if week is None:
        raise HTTPException(404, "No such plan week")
    return week


def _refresh() -> Response:
    return Response(status_code=200, headers={"HX-Refresh": "true"})


def _redirect(request: Request, url: str) -> Response:
    if request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise HTTPException(422, "Dates must look like 2027-02-21") from None


def _parse_float(value: str) -> float | None:
    try:
        return max(0.0, float(value)) if value.strip() else None
    except ValueError:
        return None


# ---- login -------------------------------------------------------------------
def _login_page(request: Request, next_url: str, error: str = "", status_code: int = 200, email: str = "") -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "login.html",
        {"next": auth.safe_next(next_url), "error": error, "email": email},
        status_code=status_code,
    )


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/"):
    if not auth.enabled() or auth.resolve_session(request.cookies.get(auth.COOKIE)) is not None:
        return RedirectResponse(auth.safe_next(next), status_code=303)
    return _login_page(request, next)


@app.post("/login")
def login(request: Request, email: str = Form(""), password: str = Form(""), next: str = Form("/")):
    if not auth.enabled():
        return RedirectResponse("/", status_code=303)
    if auth.throttled(request, email=email):
        return _login_page(request, next, "Too many failed attempts. Wait a few minutes and try again.", 429, email)
    with connect() as conn:
        user = accounts.authenticate(conn, email, password)
    if user is None:  # the same message whether the email or the password was wrong
        auth.record_failure(request, email=email)
        return _login_page(request, next, "Wrong email or password.", 401, email)
    auth.clear_failures(request, email=email)
    return auth.login_redirect(request, next, user["id"], user["session_epoch"])


@app.post("/logout")
def logout():
    return auth.logged_out()


# ---- invite links: public sign-up page ---------------------------------------------------------------------
def _join_page(request: Request, token: str, *, invite=None, error: str = "", status_code: int = 200, form=None):
    response = templates.TemplateResponse(
        request, "join.html", {"invite": invite, "error": error, "form": form or {}, "token": token}, status_code=status_code
    )
    response.headers["Referrer-Policy"] = "no-referrer"  # the token is in the URL: never pass it to another site
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/join/{token}", response_class=HTMLResponse)
def join_form(request: Request, token: str):
    if not auth.enabled():
        raise HTTPException(404)
    with connect() as conn:
        invite = accounts.find_invite(conn, token)
    if invite is None:
        return _join_page(request, token, status_code=404)
    return _join_page(request, token, invite=invite)


@app.post("/join/{token}", response_class=HTMLResponse)
def join(
    request: Request,
    token: str,
    name: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    confirm: str = Form(""),
):
    if not auth.enabled():
        raise HTTPException(404)
    if auth.throttled(request, email="join"):
        return _join_page(request, token, error="Too many attempts. Wait a few minutes and try again.", status_code=429)
    form = {"name": name, "email": email}
    try:
        with connect() as conn:
            uid = accounts.redeem_invite(conn, token, name, email, password, confirm)
    except accounts.InviteError:
        auth.record_failure(request, email="join")
        return _join_page(request, token, status_code=404)
    except accounts.AccountError as exc:
        with connect() as conn:
            invite = accounts.find_invite(conn, token)
        return _join_page(request, token, invite=invite, error=str(exc), status_code=422, form=form)
    return auth.login_redirect(request, "/races", uid)  # straight to setting race goals


# ---- team (coaches) and account ----------------------------------------------------------------------------
def _public_base(request: Request) -> str:
    """The address to put in invite links: PUBLIC_URL if set, else what this browser used to reach us."""
    configured = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
    if configured:
        return configured
    https = request.url.scheme == "https" or os.environ.get("COOKIE_SECURE") == "1"
    return f"{'https' if https else 'http'}://{request.headers.get('host', request.url.netloc)}"


def _team_page(request: Request, uid: int, new_link: str = "", error: str = "", status_code: int = 200):
    with connect() as conn:
        athletes = accounts.athletes_of(conn, uid)
        invites = accounts.invites_sent(conn, uid)
    response = render(
        request, "team.html", athletes=athletes, invites=invites, new_link=new_link, error=error,
        is_owner=uid == OWNER_ID, login_on=auth.enabled(), invite_days=accounts.INVITE_DAYS,
    )
    response.status_code = status_code
    if new_link:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/team", response_class=HTMLResponse)
def team_page(request: Request, uid: UserId):
    with connect() as conn:
        if not accounts.can_invite(conn, uid, "athlete"):
            raise HTTPException(403, "Only coaches have a team page")
    return _team_page(request, uid)


@app.post("/invites", response_class=HTMLResponse)
def create_invite(request: Request, uid: UserId, kind: str = Form("athlete")):
    if not auth.enabled():
        return _team_page(request, uid, error="Turn login on (set DASHBOARD_PASSWORD) before inviting anyone.", status_code=409)
    with connect() as conn:
        if not accounts.can_invite(conn, uid, kind):
            raise HTTPException(403, "You can't send that kind of invite")
        token = accounts.create_invite(conn, uid, kind)
    return _team_page(request, uid, new_link=f"{_public_base(request)}/join/{token}")


@app.post("/invites/{invite_id}/revoke")
def revoke_invite(invite_id: int, uid: UserId):
    with connect() as conn:
        if not accounts.revoke_invite(conn, uid, invite_id):
            raise HTTPException(404)
    return RedirectResponse("/team", status_code=303)


def _newest_volume_backup() -> str:
    """When the newest migration/restore backup next to the DB was written, or '' if there is none."""
    files = list(db.DB_PATH.parent.glob("dashboard.pre-*-backup.db"))
    if not files:
        return ""
    newest = max(files, key=lambda p: p.stat().st_mtime)
    return datetime.fromtimestamp(newest.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


def _account_page(
    request: Request, uid: int, message: str = "", error: str = "", status_code: int = 200, new_token: str = ""
):
    with connect() as conn:
        user = conn.execute("SELECT name, email, password_hash FROM users WHERE id = ?", (uid,)).fetchone()
        coaches = accounts.coaches_of(conn, uid)
        token_created = accounts.push_token_created(conn, uid)
    response = render(
        request, "account.html", account=dict(user), coaches=coaches, message=message, error=error,
        has_password=bool(user["password_hash"]), min_password=accounts.MIN_PASSWORD,
        is_owner=uid == OWNER_ID, allow_restore=os.environ.get("ALLOW_RESTORE") == "1",
        newest_backup=_newest_volume_backup(), token_created=token_created, new_token=new_token,
    )
    response.status_code = status_code
    if new_token:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request, uid: UserId, changed: str = ""):
    return _account_page(request, uid, message="Password changed. Every other device has been signed out." if changed else "")


@app.post("/account/password", response_class=HTMLResponse)
def change_password(
    request: Request,
    uid: UserId,
    current: str = Form(""),
    new: str = Form(""),
    confirm: str = Form(""),
):
    if auth.throttled(request, email=f"user:{uid}"):
        return _account_page(request, uid, error="Too many attempts. Wait a few minutes and try again.", status_code=429)
    try:
        with connect() as conn:
            epoch = accounts.change_password(conn, uid, current, new, confirm)
    except accounts.AccountError as exc:
        auth.record_failure(request, email=f"user:{uid}")
        return _account_page(request, uid, error=str(exc), status_code=422)
    response = RedirectResponse("/account?changed=1", status_code=303)
    auth.set_session_cookie(request, response, uid, epoch)  # this device stays signed in; every other one is out
    return response


def _owner_only(uid: int) -> None:
    if uid != OWNER_ID:
        raise HTTPException(403, "Only the owner can do that")


@app.post("/account/push-token", response_class=HTMLResponse)
def create_push_token(request: Request, uid: UserId):
    """Create (or replace) the token the laptop uses to send Garmin activities. Shown once, in this response."""
    _owner_only(uid)
    with connect() as conn:
        token = accounts.create_push_token(conn, uid)
    return _account_page(request, uid, new_token=token)


@app.post("/account/push-token/revoke")
def revoke_push_token(uid: UserId):
    _owner_only(uid)
    with connect() as conn:
        accounts.revoke_push_token(conn, uid)
    return RedirectResponse("/account#laptop-sync", status_code=303)


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


@app.get("/account/backup")
def download_backup(uid: UserId):
    """A full copy of the SQLite file. Owner only: it holds every user's data."""
    _owner_only(uid)
    tmp = db.DB_PATH.parent / f"dashboard.backup-download-{os.getpid()}-{datetime.now().strftime('%H%M%S%f')}.db"
    with connect() as src, sqlite3.connect(tmp) as dest:
        src.backup(dest)
    filename = f"dashboard-{date.today().isoformat()}.db"
    return FileResponse(
        tmp,
        media_type="application/octet-stream",
        filename=filename,
        background=BackgroundTask(_unlink, tmp),
    )


MAX_RESTORE_BYTES = 50 * 1024 * 1024


class RestoreError(Exception):
    pass


def _inspect_restore_file(path: Path) -> None:
    header = path.read_bytes()[:16]
    if not header.startswith(b"SQLite format 3"):
        raise RestoreError("That file is not a SQLite database.")
    try:
        uploaded = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            result = uploaded.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise RestoreError("That database failed its integrity check.")
            version = uploaded.execute("PRAGMA user_version").fetchone()[0]
            if version > db.SCHEMA_VERSION:
                raise RestoreError("That backup is newer than this app, so it cannot be restored.")
            if version < 2:
                raise RestoreError("That backup is too old to restore.")
            tables = {r[0] for r in uploaded.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "users" not in tables or uploaded.execute("SELECT 1 FROM users WHERE id = 1").fetchone() is None:
                raise RestoreError("That backup has no owner account.")
        finally:
            uploaded.close()
    except RestoreError:
        raise
    except sqlite3.Error:
        raise RestoreError("That database could not be opened.") from None


def _swap_in_restored_db(upload_path: Path) -> None:
    with connect() as conn:
        conn.commit()
        db._backup(conn, "dashboard.pre-restore-backup.db")
    os.replace(upload_path, db.DB_PATH)
    for suffix in ("-wal", "-shm"):
        Path(str(db.DB_PATH) + suffix).unlink(missing_ok=True)
    init_db()


@app.post("/account/restore", response_class=HTMLResponse)
async def restore_backup(request: Request, uid: UserId, backup: UploadFile | None = File(None)):
    """Replace the live DB with an uploaded backup. Off unless ALLOW_RESTORE=1 (cut-over only)."""
    if os.environ.get("ALLOW_RESTORE") != "1":
        raise HTTPException(404)
    _owner_only(uid)
    if backup is None or not backup.filename:
        return _account_page(request, uid, error="Choose a backup file to restore.", status_code=422)
    upload_path = db.DB_PATH.parent / "dashboard.restore-upload.tmp"
    try:
        size = 0
        with upload_path.open("wb") as out:
            while True:
                chunk = await backup.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_RESTORE_BYTES:
                    raise RestoreError("That file is larger than 50 MB.")
                out.write(chunk)
        _inspect_restore_file(upload_path)
        _swap_in_restored_db(upload_path)
    except RestoreError as exc:
        _unlink(upload_path)
        return _account_page(request, uid, error=str(exc), status_code=422)
    except Exception:
        _unlink(upload_path)
        raise
    return RedirectResponse("/login", status_code=303)


@app.get("/healthz")
def healthz():
    """For hosting health checks. Public and reveals nothing."""
    return {"ok": True}


# ---- pages -------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, uid: UserId):
    today = date.today()
    with connect() as conn:
        note = _garmin_note(conn, uid)
        weeks = stats.build_weeks(conn, uid)
        races = [dict(r) for r in conn.execute("SELECT * FROM races WHERE user_id = ? ORDER BY race_date, id", (uid,))]
    for race in races:
        race["date"] = date.fromisoformat(race["race_date"])
        race["days_to_go"] = (race["date"] - today).days
    upcoming = [r for r in races if r["days_to_go"] >= 0][:4]
    overview = stats.overview(weeks)
    fill_from, fill_to = _default_fill_range(weeks)
    # The hero is this week, or the next plan week before the plan starts; none once the plan is over.
    future = [w for w in weeks if w["state"] == "future"]
    if overview["current"]:
        hero, hero_label, side_next, side_label = overview["current"], "This week", (future[0] if future else None), "Next week"
    elif future:
        hero, hero_label, side_next, side_label = future[0], "Next week", (future[1] if len(future) > 1 else None), "The week after"
    else:
        hero, hero_label, side_next, side_label = None, "", None, ""
    groups = stats.phase_groups(weeks)
    return render(
        request,
        "dashboard.html",
        weeks=weeks,
        races=upcoming,
        hero=hero,
        hero_label=hero_label,
        side_next=side_next,
        side_label=side_label,
        groups=groups,
        earlier_count=sum(1 for g in groups for w in g["weeks"] if w["earlier"]),
        overview=overview,
        chart_json=json.dumps(overview["chart"]),
        fill_from=fill_from,
        fill_to=fill_to,
        garmin_note=note,
    )


@app.get("/week/{week_start}", response_class=HTMLResponse)
def week_page(request: Request, week_start: str, uid: UserId):
    with connect() as conn:
        weeks = stats.build_weeks(conn, uid)
        week = _week_or_404(weeks, week_start)
        note = _garmin_note(conn, uid, week)
    idx = weeks.index(week)
    return render(
        request,
        "week.html",
        w=week,
        prev_week=weeks[idx - 1] if idx > 0 else None,
        next_week=weeks[idx + 1] if idx < len(weeks) - 1 else None,
        weeks=weeks,
        garmin_note=note,
        duplicates=stats.possible_duplicates(week["activities"]),
    )


@app.get("/activities", response_class=HTMLResponse)
def activities_page(request: Request, uid: UserId, category: str = ""):
    with connect() as conn:
        rows = [stats._enrich(r) for r in conn.execute(stats.ACTIVITIES_SQL + " ORDER BY start_local DESC", (uid,))]
        note = _garmin_note(conn, uid)
    duplicates = stats.possible_duplicates(rows)
    if category in CATEGORIES:
        rows = [r for r in rows if r["category"] == category]
    return render(request, "activities.html", activities=rows, category=category, garmin_note=note, duplicates=duplicates)


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request, uid: UserId):
    with connect() as conn:
        has_token = accounts.push_token_created(conn, uid) is not None
    return render(request, "help.html", is_owner=uid == OWNER_ID, has_token=has_token)


@app.get("/races", response_class=HTMLResponse)
def races_page(request: Request, uid: UserId):
    today = date.today()
    with connect() as conn:
        rows = plan.races(conn, uid)
        start, end = plan.plan_range(conn, uid)
        info = {
            "start": start,
            "end": end,
            "weeks": (end - start).days // 7 + 1,
            "outside_with_plan": plan.outside_range_with_plan(conn, uid),
        }
        target = plan.end_race(rows)
    for race in rows:
        race["date"] = date.fromisoformat(race["race_date"])
        race["days_to_go"] = (race["date"] - today).days
        race["is_end"] = bool(target and race["id"] == target["id"])
    return render(request, "races.html", races=rows, info=info, target=target)


# ---- sync --------------------------------------------------------------------
@app.post("/refresh")
def refresh(uid: UserId):
    """The Refresh button: pull the latest activities from Garmin Connect (for the signed-in user only)."""
    try:
        result = garmin.run_sync(uid)
    except garmin.GarminAuthError as exc:
        return HTMLResponse(f'<span class="sync-msg error">{exc}</span>')
    except Exception as exc:  # noqa: BLE001 - surface anything else to the user
        return HTMLResponse(f'<span class="sync-msg error">Sync failed: {type(exc).__name__}: {exc}</span>')
    if result.get("skipped"):
        return HTMLResponse('<span class="muted">A sync is already running…</span>')
    return Response(headers={"HX-Refresh": "true"}, content=json.dumps(result))


@app.post("/sync")
def sync_quietly(uid: UserId):
    """Called by the page itself when data looks stale. JSON so the page can decide whether to reload."""
    try:
        result = garmin.run_sync(uid)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **result}


# ---- laptop push (/api/: bearer token only, see auth.require_login) ------------------------------
MAX_IMPORT_BYTES = 5 * 1024 * 1024


async def _import_body(request: Request) -> bytes:
    """The request body, refused as soon as it passes the limit instead of being read whole into memory."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_IMPORT_BYTES:
            raise HTTPException(422, "At most 5 MB at a time")
    return bytes(body)


@app.get("/api/garmin/window")
def garmin_window(uid: UserId):
    """How far back the laptop should fetch, so it needs no database of its own."""
    with connect() as conn:
        return {"since": garmin.sync_window(conn, uid).isoformat()}


@app.post("/api/garmin/import")
def garmin_import(uid: UserId, body: Annotated[bytes, Depends(_import_body)]):
    """Store activities the laptop fetched. All or nothing: one bad activity and nothing is written."""
    try:
        activities = garmin.parse_import(body)
    except garmin.BadActivities as exc:
        raise HTTPException(422, str(exc)) from None
    with connect() as conn:  # one transaction
        result = garmin.store_activities(conn, uid, activities)
        set_meta(conn, uid, "last_sync_error", "")
    return result


# ---- races & plan range --------------------------------------------------------
def _clean_priority(value: str) -> str:
    return value if value in ("A", "B", "C") else "B"


@app.post("/races")
def add_race(
    uid: UserId,
    name: str = Form(...),
    race_date: str = Form(...),
    distance_km: str = Form(""),
    priority: str = Form("B"),
    goal_time: str = Form(""),
    notes: str = Form(""),
):
    day = _parse_date(race_date)
    with connect() as conn:
        race_id = conn.execute(
            "INSERT INTO races(user_id, name, race_date, distance_km, priority, goal_time, notes) VALUES(?,?,?,?,?,?,?)",
            (uid, name.strip() or "Race", day.isoformat(), _parse_float(distance_km), _clean_priority(priority),
             goal_time.strip(), notes.strip()),
        ).lastrowid
        plan.sync_weeks(conn, uid)
        plan.apply_race_day(conn, uid, race_id)
    return RedirectResponse("/races", status_code=303)


@app.post("/races/{race_id}")
def update_race(
    race_id: int,
    uid: UserId,
    name: str = Form(...),
    race_date: str = Form(...),
    distance_km: str = Form(""),
    priority: str = Form("B"),
    goal_time: str = Form(""),
    notes: str = Form(""),
):
    day = _parse_date(race_date)
    with connect() as conn:
        old = conn.execute("SELECT * FROM races WHERE id = ? AND user_id = ?", (race_id, uid)).fetchone()
        if old is None:
            raise HTTPException(404)
        conn.execute(
            "UPDATE races SET name = ?, race_date = ?, distance_km = ?, priority = ?, goal_time = ?, notes = ? "
            "WHERE id = ? AND user_id = ?",
            (name.strip() or "Race", day.isoformat(), _parse_float(distance_km), _clean_priority(priority),
             goal_time.strip(), notes.strip(), race_id, uid),
        )
        if old["race_date"] != day.isoformat():
            plan.clear_race_day(conn, uid, old["race_date"])
        plan.sync_weeks(conn, uid)
        plan.apply_race_day(conn, uid, race_id, old_distance=old["distance_km"])
    return _refresh()


@app.post("/races/{race_id}/delete")
def delete_race(race_id: int, uid: UserId):
    with connect() as conn:
        old = conn.execute("SELECT * FROM races WHERE id = ? AND user_id = ?", (race_id, uid)).fetchone()
        if old is None:
            raise HTTPException(404)
        conn.execute("DELETE FROM races WHERE id = ? AND user_id = ?", (race_id, uid))
        plan.clear_race_day(conn, uid, old["race_date"])
        plan.sync_weeks(conn, uid)
    return _refresh()


@app.post("/plan/settings")
def plan_settings(uid: UserId, plan_start: str = Form(...)):
    start = plan.monday(_parse_date(plan_start))
    with connect() as conn:
        set_meta(conn, uid, "plan_start", start.isoformat())
        plan.sync_weeks(conn, uid)
        for race in plan.races(conn, uid):  # races that just came into range get their day filled in
            plan.apply_race_day(conn, uid, race["id"])
    return _refresh()


# ---- weekly plan editing --------------------------------------------------------
@app.post("/week/{week_start}/meta")
def save_week_meta(week_start: str, uid: UserId, phase: str = Form(""), notes: str = Form("")):
    with connect() as conn:
        conn.execute(
            "UPDATE plan_weeks SET phase = ?, notes = ? WHERE user_id = ? AND week_start = ?",
            (phase.strip(), notes.strip(), uid, week_start),
        )
    return Response(status_code=204)


@app.post("/week/{week_start}/day/{dow}", response_class=HTMLResponse)
def save_day(
    request: Request,
    week_start: str,
    dow: int,
    uid: UserId,
    kind: str = Form("rest"),
    distance_km: str = Form(""),
    note: str = Form(""),
    strength_focus: str = Form(""),
):
    if kind not in KIND_LABEL:
        raise HTTPException(422, "Unknown workout type")
    distance = _parse_float(distance_km) or 0.0
    forced_zero = kind in NO_DISTANCE_KINDS
    if forced_zero:
        distance = 0.0

    with connect() as conn:
        updated = conn.execute(
            "UPDATE plan_days SET kind = ?, distance_km = ?, note = ?, strength_focus = ? "
            "WHERE user_id = ? AND week_start = ? AND dow = ?",
            (kind, distance, note.strip(), strength_focus if strength_focus in STRENGTH_FOCUS else "", uid, week_start, dow),
        ).rowcount
        if not updated:
            raise HTTPException(404)
        weeks = stats.build_weeks(conn, uid)
    week = _week_or_404(weeks, week_start)
    response = templates.TemplateResponse(
        request, "_day_update.html", {"w": week, "day": week["days"][dow], "today": date.today()}
    )
    if forced_zero:  # keep the distance box honest when switching to Rest / Cross-train
        response.headers["HX-Trigger"] = json.dumps({"distSet": {"dow": dow, "value": 0}})
    return response


@app.post("/week/{week_start}/swap")
def swap_days(week_start: str, uid: UserId, a: int = Form(...), b: int = Form(...)):
    """Drag one planned day onto another: their workouts trade places (or the workout moves to a rest day)."""
    if not (0 <= a <= 6 and 0 <= b <= 6) or a == b:
        raise HTTPException(422, "Pick two different days")
    fields = ("kind", "distance_km", "note", "strength_focus")
    with connect() as conn:
        rows = {
            r["dow"]: r
            for r in conn.execute(
                "SELECT * FROM plan_days WHERE user_id = ? AND week_start = ? AND dow IN (?, ?)", (uid, week_start, a, b)
            )
        }
        if len(rows) != 2:
            raise HTTPException(404)
        for target, source in ((a, b), (b, a)):
            conn.execute(
                "UPDATE plan_days SET kind = ?, distance_km = ?, note = ?, strength_focus = ? "
                "WHERE user_id = ? AND week_start = ? AND dow = ?",
                (*(rows[source][f] for f in fields), uid, week_start, target),
            )
    return _refresh()


@app.post("/week/{week_start}/copy-previous")
def copy_previous(week_start: str, uid: UserId):
    """Fill this week with last week's plan (types, distances, notes, strength)."""
    previous = (date.fromisoformat(week_start) - timedelta(days=7)).isoformat()
    with connect() as conn:
        def has(week: str) -> bool:
            return bool(conn.execute(
                "SELECT 1 FROM plan_weeks WHERE user_id = ? AND week_start = ?", (uid, week)
            ).fetchone())

        if not has(week_start):
            raise HTTPException(404, "No such plan week")
        if not has(previous):
            raise HTTPException(404, "There is no previous week to copy")
        blank_days(conn, uid, week_start)
        conn.execute(
            """
            UPDATE plan_days SET
              kind           = (SELECT p.kind           FROM plan_days p WHERE p.user_id = :u AND p.week_start = :prev AND p.dow = plan_days.dow),
              distance_km    = (SELECT p.distance_km    FROM plan_days p WHERE p.user_id = :u AND p.week_start = :prev AND p.dow = plan_days.dow),
              note           = (SELECT p.note           FROM plan_days p WHERE p.user_id = :u AND p.week_start = :prev AND p.dow = plan_days.dow),
              strength_focus = (SELECT p.strength_focus FROM plan_days p WHERE p.user_id = :u AND p.week_start = :prev AND p.dow = plan_days.dow)
            WHERE user_id = :u AND week_start = :week
            """,
            {"u": uid, "prev": previous, "week": week_start},
        )
    return _refresh()


@app.post("/week/{week_start}/clear")
def clear_week(week_start: str, uid: UserId):
    with connect() as conn:
        conn.execute(
            "UPDATE plan_days SET kind = 'rest', distance_km = 0, note = '', strength_focus = '' "
            "WHERE user_id = ? AND week_start = ?",
            (uid, week_start),
        )
    return _refresh()


# ---- week templates ------------------------------------------------------------
def _default_fill_range(weeks: list[dict]) -> tuple[str | None, str | None]:
    if not weeks:
        return None, None
    starts = [w["week_start"] for w in weeks]
    nxt = (plan.monday(date.today()) + timedelta(days=7)).isoformat()
    fill_from = nxt if nxt in starts else next((s for s in starts if s >= nxt), starts[-1])
    return fill_from, starts[-1]


def _template_or_404(conn, uid: int, template_id: int) -> dict:
    tpl = weektemplates.get_template(conn, uid, template_id)
    if tpl is None:
        raise HTTPException(404, "No such template")
    return tpl


def _template_http_error(exc: weektemplates.TemplateError) -> HTTPException:
    status = 404 if str(exc) == "No such plan week" else 422
    return HTTPException(status, str(exc))


@app.get("/templates", response_class=HTMLResponse)
def templates_page(request: Request, uid: UserId):
    with connect() as conn:
        items = weektemplates.list_templates(conn, uid)
        weeks = [dict(r) for r in conn.execute(
            "SELECT week_start, week_no FROM plan_weeks WHERE user_id = ? ORDER BY week_start", (uid,)
        )]
    return render(request, "templates.html", items=items, plan_weeks=weeks, editing=None)


@app.post("/templates")
def create_template(uid: UserId, name: str = Form(""), from_week: str = Form("")):
    try:
        with connect() as conn:
            tid = weektemplates.create_template(conn, uid, name, from_week=from_week or None)
    except weektemplates.TemplateError as exc:
        raise _template_http_error(exc) from None
    return RedirectResponse(f"/templates/{tid}", status_code=303)


@app.get("/templates/{template_id}", response_class=HTMLResponse)
def template_editor(request: Request, template_id: int, uid: UserId):
    with connect() as conn:
        tpl = _template_or_404(conn, uid, template_id)
        days = weektemplates.template_days(conn, uid, template_id)
        items = weektemplates.list_templates(conn, uid)
        weeks = [dict(r) for r in conn.execute(
            "SELECT week_start, week_no FROM plan_weeks WHERE user_id = ? ORDER BY week_start", (uid,)
        )]
    return render(
        request, "templates.html", items=items, plan_weeks=weeks, editing=tpl, days=days,
        template_kinds=weektemplates.TEMPLATE_KINDS, dow_labels=weektemplates.DOW_LABELS,
    )


@app.post("/templates/{template_id}/meta")
def save_template_meta(template_id: int, uid: UserId, name: str = Form(""), notes: str = Form("")):
    try:
        with connect() as conn:
            if not weektemplates.rename_template(conn, uid, template_id, name, notes):
                raise HTTPException(404, "No such template")
    except weektemplates.TemplateError as exc:
        raise HTTPException(422, str(exc)) from None
    return Response(status_code=204)


@app.post("/templates/{template_id}/day/{dow}")
def save_template_day(
    template_id: int,
    dow: int,
    uid: UserId,
    mode: str = Form("set"),
    kind: str = Form("rest"),
    distance_km: str = Form(""),
    note: str = Form(""),
    strength_focus: str = Form(""),
):
    try:
        with connect() as conn:
            result = weektemplates.save_template_day(
                conn, uid, template_id, dow, mode, kind, distance_km, note, strength_focus
            )
    except weektemplates.TemplateError as exc:
        raise HTTPException(422, str(exc)) from None
    if result is None:
        raise HTTPException(404)
    response = Response(status_code=204)
    if result:
        response.headers["HX-Trigger"] = json.dumps({"distSet": {"dow": dow, "value": 0}})
    return response


@app.post("/templates/{template_id}/duplicate")
def duplicate_template(request: Request, template_id: int, uid: UserId):
    with connect() as conn:
        new_id = weektemplates.duplicate_template(conn, uid, template_id)
    if new_id is None:
        raise HTTPException(404, "No such template")
    return _redirect(request, f"/templates/{new_id}")


@app.post("/templates/{template_id}/delete")
def delete_template(request: Request, template_id: int, uid: UserId):
    with connect() as conn:
        if not weektemplates.delete_template(conn, uid, template_id):
            raise HTTPException(404, "No such template")
    return _redirect(request, "/templates")


@app.post("/week/{week_start}/save-as-template")
def save_week_as_template(request: Request, week_start: str, uid: UserId, name: str = Form("")):
    name = name.strip() or request.headers.get("HX-Prompt", "").strip()
    with connect() as conn:
        if not conn.execute(
            "SELECT 1 FROM plan_weeks WHERE user_id = ? AND week_start = ?", (uid, week_start)
        ).fetchone():
            raise HTTPException(404, "No such plan week")
        try:
            tid = weektemplates.create_template(conn, uid, name, from_week=week_start)
        except weektemplates.TemplateError as exc:
            raise _template_http_error(exc) from None
    return _redirect(request, f"/templates/{tid}")


def _preview_changes(uid: int, template_id: int, from_week: str, to_week: str, scale_pct: str, overwrite=None):
    with connect() as conn:
        _template_or_404(conn, uid, template_id)
        try:
            changes = weektemplates.plan_changes(conn, uid, template_id, from_week, to_week, scale_pct, overwrite)
        except weektemplates.TemplateError as exc:
            raise HTTPException(422, str(exc)) from None
    return changes


@app.get("/templates/{template_id}/preview", response_class=HTMLResponse)
def template_preview(
    request: Request, template_id: int, uid: UserId,
    from_week: str = "", to_week: str = "", scale_pct: str = "0",
):
    changes = _preview_changes(uid, template_id, from_week, to_week, scale_pct)
    return templates.TemplateResponse(
        request, "_template_preview.html",
        {
            "changes": changes, "template_id": template_id,
            "from_week": from_week, "to_week": to_week, "scale_pct": scale_pct,
        },
    )


@app.post("/templates/{template_id}/apply")
async def apply_week_template(request: Request, template_id: int, uid: UserId):
    form = await request.form()
    from_week = str(form.get("from_week") or "")
    to_week = str(form.get("to_week") or "")
    scale_pct = str(form.get("scale_pct") or "0")
    overwrite = {str(v) for v in form.getlist("overwrite")}
    with connect() as conn:
        _template_or_404(conn, uid, template_id)
        try:
            result = weektemplates.apply_template(conn, uid, template_id, from_week, to_week, scale_pct, overwrite)
        except weektemplates.TemplateError as exc:
            raise HTTPException(422, str(exc)) from None
    if result is None:
        raise HTTPException(404, "No such template")
    return _refresh()


# ---- activities --------------------------------------------------------------------
MANUAL_TYPES = {"run": "running", "strength": "strength_training", "other": "other"}


@app.post("/week/{week_start}/manual")
def add_manual_activity(
    week_start: str,
    uid: UserId,
    day: str = Form(...),
    kind: str = Form("run"),
    distance_km: str = Form(""),
    minutes: str = Form(""),
    name: str = Form(""),
    avg_hr: str = Form(""),
):
    """Log something Garmin didn't record. Manual activities get negative ids and are never touched by sync."""
    when = _parse_date(day)
    start = date.fromisoformat(week_start)
    if not start <= when <= start + timedelta(days=6):
        raise HTTPException(422, "Pick a day inside this week")
    if kind not in MANUAL_TYPES:
        raise HTTPException(422, "Unknown activity type")
    type_key = MANUAL_TYPES[kind]
    km, mins, hr = _parse_float(distance_km) or 0.0, _parse_float(minutes) or 0.0, _parse_float(avg_hr)
    with connect() as conn:
        lowest = conn.execute("SELECT COALESCE(MIN(id), 0) AS m FROM activities WHERE user_id = ?", (uid,)).fetchone()["m"]
        conn.execute(
            """
            INSERT INTO activities(user_id, id, start_local, day, type_key, name, distance_m, duration_s, avg_hr,
                                   category, raw_json, source)
            VALUES(?,?,?,?,?,?,?,?,?,?,?, 'manual')
            """,
            (
                uid,
                min(-1, lowest - 1),
                f"{when.isoformat()} 12:00:00",
                when.isoformat(),
                type_key,
                name.strip() or f"Manual {kind}",
                km * 1000,
                mins * 60,
                hr,
                category_for(type_key),
                "{}",
            ),
        )
    return _refresh()


@app.post("/activity/{activity_id}/focus")
def set_focus(activity_id: int, uid: UserId, focus: str = Form("")):
    value = focus if focus in STRENGTH_FOCUS else None
    with connect() as conn:
        conn.execute(
            "UPDATE activities SET strength_focus = ? WHERE user_id = ? AND id = ?", (value, uid, activity_id)
        )
    return Response(status_code=204)


@app.post("/activity/{activity_id}/category")
def set_category(activity_id: int, uid: UserId, category: str = Form("")):
    value = category if category in CATEGORIES else None  # '' = back to automatic
    with connect() as conn:
        conn.execute(
            "UPDATE activities SET category_override = ? WHERE user_id = ? AND id = ?", (value, uid, activity_id)
        )
    return _refresh()


@app.post("/activity/{activity_id}/day")
def set_activity_day(activity_id: int, uid: UserId, day: str = Form("")):
    """Count an activity on a different day (empty = back to the day Garmin recorded)."""
    with connect() as conn:
        row = conn.execute("SELECT day FROM activities WHERE user_id = ? AND id = ?", (uid, activity_id)).fetchone()
        if row is None:
            raise HTTPException(404)
        value = _parse_date(day).isoformat() if day.strip() else None
        if value == row["day"]:
            value = None
        conn.execute("UPDATE activities SET day_override = ? WHERE user_id = ? AND id = ?", (value, uid, activity_id))
    return _refresh()


@app.post("/activity/{activity_id}/delete")
def delete_manual_activity(activity_id: int, uid: UserId):
    with connect() as conn:
        deleted = conn.execute(
            "DELETE FROM activities WHERE user_id = ? AND id = ? AND source = 'manual'", (uid, activity_id)
        ).rowcount
    if not deleted:
        raise HTTPException(404, "Only manually added activities can be deleted")
    return _refresh()
