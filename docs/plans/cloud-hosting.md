# Cloud hosting (Railway Free)

Run the dashboard on Railway's free plan so the phone can reach it with the Mac switched off. The cloud copy becomes
the only live database; the Mac runs the app only for development, on a copy.

## What I'll be able to do

- Open `https://<name>.up.railway.app` on the phone (or any browser), log in with my email and password, and use the
  app exactly as today. No Tailscale, no Mac needed.
- Edit the plan, weeks, templates, races and notes on the go. That is the point of this step.
- No Garmin sync in the cloud yet. The Garmin controls stay hidden there (no cached tokens, so `garmin.has_login`
  is false). Activities from 23 Dec 2026 onwards only reach the cloud app when I log them by hand, until the laptop sync
  (see "Later: Garmin") is built.
- Download a backup of the whole database from the Account page whenever I want.
- The first open after a quiet spell takes a few seconds (the app sleeps when idle); occasionally that first request
  shows a 502 and a refresh fixes it.

## Decisions (agreed 23 Dec 2026)

- **Host: Railway Free.** Checked 23 Dec 2026: $0, no card, $5 of usage a month (raised from $1 on 4 Dec 2026), one
  service up to 0.5 GB RAM, one 0.5 GB volume (the DB is 434 KB), `*.up.railway.app` HTTPS domain, no custom domain,
  no cron, no region choice. Services sleep after 5-10 minutes without outbound traffic and wake on the next request.
  The app uses ~100 MB RAM, so even never sleeping it stays inside the $5. If the $5 ever runs out, the service stops
  until next month and the volume is kept. Always-on is Railway Hobby ($5/month): not now.
- **Garmin: later, not in this step.** No Garmin tokens go to the cloud. The likely route is a sync run from the
  laptop that pushes activities to the cloud app (see "Later: Garmin" below).
- **Public login page is fine**, and the missing CSRF protection (an Origin check) is added as part of this.
- **Backups: owner-only "Download backup" button** on the Account page. No automatic off-site copy yet.
- **The Mac copy retires** as a live copy at cut-over. Running both would make the two DBs drift apart.

## How it runs on Railway

- **Build:** a `Dockerfile` (python:3.12-slim + `tzdata` + `uv sync --frozen --no-dev`), so the build is the same
  locally and on Railway. `.dockerignore` excludes `data/`, `.env`, `.venv`, `tests/`. Railway builds from the
  private GitHub repo `rs337/training_dashboard`, branch `main`, and redeploys on every push.
- **Start command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips '*'`.
  The proxy flags make `request.url.scheme` `https` and `request.client.host` the real client IP (today's throttle
  keys on it; behind Railway's proxy it would otherwise be the proxy's IP, so one bad actor could lock me out).
  `'*'` is acceptable because only Railway's proxy can reach the container.
- **`railway.json`:** Dockerfile builder, health check `/healthz`, restart on failure.
- **Volume** mounted at `/data`. Everything that must survive a redeploy lives there: `dashboard.db`, the migration
  backups (`_backup` writes next to the DB).
- **Variables** (Railway dashboard, never in the repo):

  | Variable | Value |
  | --- | --- |
  | `DASHBOARD_DB` | `/data/dashboard.db` |
  | `TZ` | `Europe/Dublin` |
  | `SYNC_INTERVAL_MIN` | `0` (no Garmin in the cloud yet) |
  | `REQUIRE_LOGIN` | `1` (new, see below) |
  | `SESSION_SECRET` | long random string (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
  | `COOKIE_SECURE` | `1` |
  | `PUBLIC_URL` | `https://<name>.up.railway.app` (also switches the Origin check on) |
  | `OWNER_EMAIL` | my real email |
  | `ALLOW_RESTORE` | `1` only during cut-over; delete afterwards |

- **Why `TZ` matters:** "today" and the current week use the server clock (`date.today()` /
  `datetime.now()` in ~15 places). Railway runs UTC. Dublin equals UTC in winter, so the bug would only appear on
  28 Mar 2027 (summer time), three weeks before the marathon: late-evening runs would land on the wrong day.
  Setting `TZ` fixes all of them without touching that code; `tzdata` must be in the image for it to work.
- **Sleeping:** nothing runs in the background (sync is off), so the service sleeps whenever I'm not using it and
  barely touches the $5.

## Code changes (no schema change)

There is no migration: the schema stays at v5. A v4 DB restored from the Mac is migrated to v5 on upload by the
existing `init_db()` (which writes `dashboard.pre-v5-backup.db` on the volume first).

1. **`app/auth.py`: refuse to start unprotected.** `REQUIRE_LOGIN=1` with neither `DASHBOARD_PASSWORD` nor
   `SESSION_SECRET` set raises at startup (in `lifespan`, next to `disabled_warning()`). Unset = today's behaviour,
   so local development is unchanged.
2. **`app/auth.py`: Origin check (CSRF).** Only when `PUBLIC_URL` is set. For every non-GET/HEAD/OPTIONS request,
   including `/login` and `/join/*`: allow if `Origin` equals `PUBLIC_URL`'s origin. If `Origin` is missing, check
   `Referer` instead. If neither matches, return 403 "Request from another site was blocked". HTMX `hx-post` requests and
   form posts both send `Origin` in current browsers. On the Mac (`PUBLIC_URL` unset, behind `tailscale serve`)
   it stays off, which was the November concern.
3. **`app/main.py`: `GET /account/backup` (owner only).** `conn.backup()` into a temp file, returned as
   `dashboard-YYYY-MM-DD.db` (`application/octet-stream`, `Content-Disposition: attachment`). The file holds every
   user's data, so any other user gets 403 even though today the owner is the only account. Temp file deleted after
   sending.
4. **`app/main.py`: `POST /account/restore` (owner only, and only when `ALLOW_RESTORE=1`; otherwise 404).**
   Used once, to bring the Mac's DB up at cut-over. Upload limit 50 MB. Saved to a temp file on the volume, then
   checked: it must open as SQLite, `PRAGMA integrity_check` returns `ok`, `user_version` is 2-5 (not newer than the
   code), and it has a `users` row with id 1. If all checks pass: back up the current DB to
   `dashboard.pre-restore-backup.db`, swap the file in with `os.replace`, remove any `-wal`/`-shm` siblings
   (check the journal mode while building), run `init_db()` to migrate. The restored DB has its own `users.session_epoch`
   and password, so I log in again with the Mac's credentials afterwards. Rejected uploads leave the DB untouched and say why.
5. **`app/templates/account.html`:** an owner-only "Backup" card (Download button, plus a line saying when the
   newest migration/restore backup on the volume was written). Below it, only while `ALLOW_RESTORE=1`, a
   "Restore from a backup file" form with a file input and a warning that it replaces everything. It uses the same
   card pattern as the password form, so the phone layout stacks it like the existing cards. No new nav item.
6. **Deploy files:** `Dockerfile`, `.dockerignore`, `railway.json`. `.env.example` gets the new variables
   (`REQUIRE_LOGIN`, `ALLOW_RESTORE`, `TZ`) with one-line explanations.
7. **Docs:** `README.md` (committed but empty) gets real startup notes: run locally, run tests, deploy to
   Railway, cut-over, backup/restore, and that Garmin sync is Mac-only for now. `AGENTS.md`: hosting status, new env vars,
   "the live DB is on Railway; `data/dashboard.db` on the Mac is a dev copy".

## Cut-over steps (done once, together)

1. Push this work to GitHub (Railway builds from `main`). GitHub was checked up to date on 23 Dec 2026.
2. Railway: sign up with GitHub, new project from the repo, add the volume at `/data`, set the variables above
   (with `ALLOW_RESTORE=1`). Generate the `*.up.railway.app` domain, then set `PUBLIC_URL` to it.
3. Stop the Mac server (`pgrep -f '[u]vicorn' | xargs kill`; launchd job isn't installed). From now on the Mac DB is
   frozen.
4. Open the Railway URL. The fresh cloud DB has an owner account with no password, so log in with `OWNER_EMAIL` and
   a temporary `DASHBOARD_PASSWORD` set for this step only. Go to the Account page and upload `data/dashboard.db`.
   Log in again with my normal password. Check plan, activities, races, templates are there.
5. Delete `ALLOW_RESTORE` and `DASHBOARD_PASSWORD` in Railway (redeploys). Check there's no Garmin Refresh button
   or Garmin error banner.
6. Download a backup from the Account page to the Mac to prove the button works.
7. On the Mac: rename `data/dashboard.db` to `data/dashboard.mac-final.db` (kept, not deleted). If the Tailscale
   phone link is no longer wanted, remove it with `tailscale serve --https=443 off`. For local development, start from a downloaded backup via
   `DASHBOARD_DB=...`.

## Tests

- `tests/test_hosting.py` (new):
  - `REQUIRE_LOGIN=1` without password or secret: app startup raises. With either set, or with `REQUIRE_LOGIN`
    unset: it starts.
  - Origin check, with `PUBLIC_URL` set. Matching `Origin` passes. Foreign `Origin` gets 403. Missing `Origin` with a
    matching `Referer` passes. Both missing gets 403. GET is never blocked. `/login` POST is covered. With
    `PUBLIC_URL` unset, a foreign Origin still passes (feature off).
  - Backup download: the owner gets a file that opens as SQLite with the same row counts as the live DB. A
    non-owner (athlete and solo accounts) gets 403. Logged-out requests are redirected to `/login`.
  - Restore: 404 without `ALLOW_RESTORE`. With it, non-owners get 403. Each kind of bad upload is rejected and leaves
    the DB unchanged: not SQLite, corrupt, `user_version` too new, no owner row. A valid v4 file is migrated to v5;
    a `pre-restore` backup exists and its contents equal the old DB.
- `tests/test_isolation.py`: add `/account/backup` and `/account/restore` to the route coverage and assert both
  refuse every non-owner user.
- Break each rule on purpose once (as with earlier features) to see the test fail.
- Not automatable here: the real Railway deploy, proxy headers, `TZ`. Those go in the manual check.

## Manual check (browser + phone)

1. Locally: `docker build -t dash . && docker run -e TZ=Europe/Dublin ... dash`, then
   `docker run ... python -c "import datetime; print(datetime.datetime.now().astimezone())"` shows Dublin time.
2. After cut-over, on the phone over mobile data with Wi-Fi off: open the URL, log in, see this week's tiles with
   the right "today", edit a planned day, reload, and check the change stuck.
3. Open the URL from a laptop, enter a wrong password 5 times there, then log in from the phone: it still works
   (the throttle sees two different clients, so proxy headers work).
4. Railway: redeploy (or restart) the service, then check the edit from step 2 is still there (the volume works).
5. Leave it idle 15 minutes, open it again: it wakes (maybe one 502, then fine).
6. Account page: Download backup works on the phone and on the laptop. The Restore form is gone once
   `ALLOW_RESTORE` is removed.
7. Railway usage page after a few days: projected monthly usage well under $5.

## Left out on purpose

- Always-on service and custom domain (Railway Hobby, $5/month).
- Automatic nightly / off-site backups (Railway bucket or a Mac pull script): the manual download only works if
  I remember to use it. A short README reminder to download one weekly suffices for now.
- Any Garmin sync in the cloud, Strava OAuth, Garmin Developer Program.
- PWA manifest / home-screen icon (Safari's "Add to Home Screen" works without it).
- Postgres, Litestream, multiple replicas.
- **Inviting friends.** Invite links now work from a public address, but storing friends' health data needs the
  GDPR items (privacy policy, consent, export/delete) first. Until then the cloud app holds only my data.
- Moving the Tailscale/launchd setup out of the README: it stays documented for local use.

## Later: Garmin (sketch, its own plan)

The working Garmin login stays on the laptop, where it works today. A command run on the laptop (by hand, or by
launchd while the laptop is awake) does the same fetch as today's sync. It then sends the activities to the cloud app
instead of the local DB, e.g. `uv run python -m app.garmin push --to https://<name>.up.railway.app`.
- Cloud side: an owner-only `POST /api/activities/import` taking the JSON the sync already builds. It uses the same
  upsert as `sync()`, so `category_override`, `strength_focus`, `day_override` and manual activities survive. It
  records `last_sync_at` so the dashboard shows when the laptop last synced.
- Auth: a per-user API token made on the Account page (only a hash stored, like invite links), sent as a bearer
  header. Bearer requests are exempt from the browser Origin check. The token can only import activities.
- Garmin tokens never leave the laptop, and the plan stays editable from the phone in between syncs.
- Tests: import scoped to the token's user (isolation), bad/revoked token rejected, re-import is idempotent,
  manual fields preserved.
