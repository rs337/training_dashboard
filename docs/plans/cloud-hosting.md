# Cloud hosting (Railway Free)

Run the dashboard on Railway's free plan so the phone can reach it with the Mac switched off. The cloud copy becomes
the only live database; the Mac runs the app only for development, on a copy.

## What I'll be able to do

- Open `https://<name>.up.railway.app` on the phone (or any browser), log in with my email and password, and use the
  app exactly as today. No Tailscale, no Mac needed.
- Garmin keeps syncing from the cloud if Garmin allows it. If Garmin blocks cloud logins, the existing error banner
  says so and I log runs by hand until Strava is built.
- Download a backup of the whole database from the Account page whenever I want.
- The first open after a quiet spell takes a few seconds (the app sleeps when idle); occasionally that first request
  shows a 502 and a refresh fixes it.

## Decisions (agreed 23 Dec 2026)

- **Host: Railway Free.** Checked 23 Dec 2026: $0, no card, $5 of usage a month (raised from $1 on 4 Dec 2026), one
  service up to 0.5 GB RAM, one 0.5 GB volume (the DB is 434 KB), `*.up.railway.app` HTTPS domain, no custom domain,
  no cron, no region choice. Services sleep after 5-10 minutes without outbound traffic and wake on the next request.
  The app uses ~100 MB RAM, so even never sleeping it stays inside the $5. If the $5 ever runs out, the service stops
  until next month and the volume is kept. Always-on is Railway Hobby ($5/month): not now.
- **Garmin: try it.** Copy the owner's cached tokens to the host once. If Garmin rejects cloud IPs, nothing breaks:
  `last_sync_error` shows the banner and manual activities keep working. No Mac push sync.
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
  backups (`_backup` writes next to the DB), and the Garmin tokens.
- **Variables** (Railway dashboard, never in the repo):

  | Variable | Value |
  | --- | --- |
  | `DASHBOARD_DB` | `/data/dashboard.db` |
  | `GARMIN_TOKEN_DIR` | `/data/garminconnect` (new, see below) |
  | `TZ` | `Europe/Dublin` |
  | `REQUIRE_LOGIN` | `1` (new, see below) |
  | `SESSION_SECRET` | long random string (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
  | `COOKIE_SECURE` | `1` |
  | `PUBLIC_URL` | `https://<name>.up.railway.app` (also switches the Origin check on) |
  | `OWNER_EMAIL` | my real email |
  | `GARMIN_TOKENS` | one-off, output of `python -m app.garmin export-tokens`; delete after first start |
  | `ALLOW_RESTORE` | `1` only during cut-over; delete afterwards |

- **Why `TZ` matters:** "today", the current week and `last_sync_at` use the server clock (`date.today()` /
  `datetime.now()` in ~15 places). Railway runs UTC. Dublin equals UTC in winter, so the bug would only appear on
  28 Mar 2027 (summer time), three weeks before the marathon: late-evening runs would land on the wrong day.
  Setting `TZ` fixes all of them without touching that code; `tzdata` must be in the image for it to work.
- **Sleeping and sync:** while asleep the 30-minute background loop doesn't run. On wake the server starts fresh,
  `_sync_loop` sees a stale `last_sync_at` and syncs after 5 s, and opening a page triggers the existing quiet sync
  (older than 10 minutes). No change needed.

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
3. **`app/garmin.py`: token directory from env.** `TOKEN_DIR = Path(os.environ.get("GARMIN_TOKEN_DIR",
   ~/.garminconnect))`. Non-owner token dirs keep deriving from it, so they also land on the volume.
4. **`app/garmin.py`: move the token once.** `python -m app.garmin export-tokens` prints the files in the owner's
   token dir as one base64 string (a JSON map of filename to content, so it doesn't depend on the library's own dump
   format). At startup, if `GARMIN_TOKENS` is set and the owner's token dir is empty, write those files (dir 0700,
   files 0600). It never overwrites existing tokens, because refreshed tokens saved on the volume are newer. The value is
   a credential: the CLI prints a warning, and the README says to delete the variable after the first start.
5. **`app/main.py`: `GET /account/backup` (owner only).** `conn.backup()` into a temp file, returned as
   `dashboard-YYYY-MM-DD.db` (`application/octet-stream`, `Content-Disposition: attachment`). The file holds every
   user's data, so any other user gets 403 even though today the owner is the only account. Temp file deleted after
   sending.
6. **`app/main.py`: `POST /account/restore` (owner only, and only when `ALLOW_RESTORE=1`; otherwise 404).**
   Used once, to bring the Mac's DB up at cut-over. Upload limit 50 MB. Saved to a temp file on the volume, then
   checked: it must open as SQLite, `PRAGMA integrity_check` returns `ok`, `user_version` is 2-5 (not newer than the
   code), and it has a `users` row with id 1. If all checks pass: back up the current DB to
   `dashboard.pre-restore-backup.db`, swap the file in with `os.replace`, remove any `-wal`/`-shm` siblings
   (check the journal mode while building), run `init_db()` to migrate. The restored DB has its own `users.session_epoch`
   and password, so I log in again with the Mac's credentials afterwards. Rejected uploads leave the DB untouched and say why.
7. **`app/templates/account.html`:** an owner-only "Backup" card (Download button, plus a line saying when the
   newest migration/restore backup on the volume was written). Below it, only while `ALLOW_RESTORE=1`, a
   "Restore from a backup file" form with a file input and a warning that it replaces everything. It uses the same
   card pattern as the password form, so the phone layout stacks it like the existing cards. No new nav item.
8. **Deploy files:** `Dockerfile`, `.dockerignore`, `railway.json`. `.env.example` gets the new variables
   (`REQUIRE_LOGIN`, `GARMIN_TOKEN_DIR`, `GARMIN_TOKENS`, `ALLOW_RESTORE`, `TZ`) with one-line explanations.
9. **Docs:** `README.md` (empty and untracked today) gets real startup notes: run locally, run tests, deploy to
   Railway, cut-over, backup/restore, what to do when Garmin fails. `AGENTS.md`: hosting status, new env vars,
   "the live DB is on Railway; `data/dashboard.db` on the Mac is a dev copy".

## Cut-over steps (done once, together)

1. Push the 6 unpushed commits plus this work to GitHub (Railway builds from `main`).
2. Railway: sign up with GitHub, new project from the repo, add the volume at `/data`, set the variables above
   (with `ALLOW_RESTORE=1` and `GARMIN_TOKENS`). Generate the `*.up.railway.app` domain, then set `PUBLIC_URL` to it.
3. Stop the Mac server (`pgrep -f '[u]vicorn' | xargs kill`; launchd job isn't installed). From now on the Mac DB is
   frozen.
4. Open the Railway URL. The fresh cloud DB has an owner account with no password, so log in with `OWNER_EMAIL` and
   a temporary `DASHBOARD_PASSWORD` set for this step only. Go to the Account page and upload `data/dashboard.db`.
   Log in again with my normal password. Check plan, activities, races, templates are there.
5. Delete `ALLOW_RESTORE`, `GARMIN_TOKENS` and `DASHBOARD_PASSWORD` in Railway (redeploys). Press Refresh: either
   new activities arrive or the banner shows Garmin's error (expected risk; note it in AGENTS.md).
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
  - `GARMIN_TOKEN_DIR` is respected by `token_dir(OWNER_ID)` and by non-owner dirs.
  - Token seeding writes the files with 0600/0700 when the dir is empty and doesn't overwrite existing files.
    Round-trip `export-tokens` and seeding gives identical files. Tests only use temp dirs (`conftest.py` already
    redirects `TOKEN_DIR`; extend it to unset `GARMIN_TOKENS`).
  - Backup download: the owner gets a file that opens as SQLite with the same row counts as the live DB. A
    non-owner (athlete and solo accounts) gets 403. Logged-out requests are redirected to `/login`.
  - Restore: 404 without `ALLOW_RESTORE`. With it, non-owners get 403. Each kind of bad upload is rejected and leaves
    the DB unchanged: not SQLite, corrupt, `user_version` too new, no owner row. A valid v4 file is migrated to v5;
    a `pre-restore` backup exists and its contents equal the old DB.
- `tests/test_isolation.py`: add `/account/backup` and `/account/restore` to the route coverage and assert both
  refuse every non-owner user.
- Break each rule on purpose once (as with earlier features) to see the test fail.
- Not automatable here: the real Railway deploy, proxy headers, `TZ`, Garmin from a cloud IP. Those go in the manual
  check.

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
- Strava OAuth, Garmin push from the Mac, Garmin Developer Program.
- PWA manifest / home-screen icon (Safari's "Add to Home Screen" works without it).
- Postgres, Litestream, multiple replicas.
- **Inviting friends.** Invite links now work from a public address, but storing friends' health data needs the
  GDPR items (privacy policy, consent, export/delete) first. Until then the cloud app holds only my data.
- Moving the Tailscale/launchd setup out of the README: it stays documented for local use.
