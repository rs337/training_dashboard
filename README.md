# Race training dashboard

Plan a marathon build in km and compare it with what you actually ran. Distances are kilometres everywhere.

## Run locally

```
uv run uvicorn app.main:app --port 8000
uv run --env-file .env uvicorn app.main:app --port 8000
./scripts/serve.sh
uv run pytest
```

Copy `.env.example` to `.env` (gitignored). Login is off unless `DASHBOARD_PASSWORD` or `SESSION_SECRET` is set. Point `DASHBOARD_DB` at a copy before trying anything destructive:

```
cp data/dashboard.db /tmp/dash-copy.db
DASHBOARD_DB=/tmp/dash-copy.db uv run uvicorn app.main:app --port 8001
```

The live database is on Railway. `data/dashboard.db` on the Mac is a development copy.

### Phone on the Mac (Tailscale)

The app listens on localhost. `tailscale serve --bg 8000` publishes an `https://<mac>.<tailnet>.ts.net` URL that only your devices can open. Set `COOKIE_SECURE=1` in `.env`. The Mac must be awake and the server running. Start-at-login is optional: see `AGENTS.md`.

Garmin sync (`uv run python -m app.garmin login`, then the Refresh button) uses cached tokens in `~/.garminconnect`. That login stays on the Mac. Refresh only updates the Mac's own copy: to update the app on Railway, use the laptop sync below.

## Tests

Every test uses its own temporary database. `uv run pytest` never touches `data/dashboard.db`.

## Deploy to Railway

The cloud copy is meant to be the only live database, so the phone can reach the app with the Mac switched off.

1. Push `main` to GitHub (`rs337/training_dashboard`). Railway builds from that branch.
2. Sign up at Railway with GitHub, new project from the repo.
3. Add a volume mounted at `/data`.
4. Set these variables (never commit them):

   | Variable | Value |
   | --- | --- |
   | `DASHBOARD_DB` | `/data/dashboard.db` |
   | `TZ` | `Europe/Dublin` |
   | `SYNC_INTERVAL_MIN` | `0` |
   | `REQUIRE_LOGIN` | `1` |
   | `SESSION_SECRET` | long random string (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
   | `COOKIE_SECURE` | `1` |
   | `PUBLIC_URL` | `https://<name>.up.railway.app` |
   | `OWNER_EMAIL` | your email |
   | `ALLOW_RESTORE` | `1` only during cut-over |

5. Generate the `*.up.railway.app` domain, then set `PUBLIC_URL` to it. `PUBLIC_URL` also turns on the Origin check for POST requests.

The image is the `Dockerfile` (Python 3.12, `tzdata`, `uv sync --frozen --no-dev`). The service sleeps when idle; the first open after a quiet spell can take a few seconds, and occasionally shows a 502 that a refresh fixes.

The cloud app has no Garmin login, so it hides the Refresh button. Runs arrive through the laptop sync below.

## Laptop sync (Garmin to Railway)

The laptop fetches from Garmin with its cached login and sends the activities to the cloud app. Set it up once:

1. If you have not logged in to Garmin on this Mac: `uv run python -m app.garmin login`.
2. In the Railway app, open Account, find **Laptop sync** and press **Create token**. It is shown once.
3. Add both to `.env` on the Mac:

   ```
   DASHBOARD_URL=https://<name>.up.railway.app
   DASHBOARD_PUSH_TOKEN=<the token>
   ```

Then double-click `scripts/push-garmin.command`, or run `uv run --env-file .env python -m app.garmin push`. It prints, for example, "Sent 6 activities, 2 new". Sending the same activities again is harmless, and your tags and manual activities are kept.

**Run it every 30 minutes** (optional, while the Mac is awake):

```
mkdir -p ~/Library/Logs ~/Library/LaunchAgents
cp deploy/com.robertsparks.garmin-push.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.robertsparks.garmin-push.plist
```

Log: `~/Library/Logs/garmin-push.log`. To remove it:

```
launchctl bootout gui/$(id -u)/com.robertsparks.garmin-push
rm ~/Library/LaunchAgents/com.robertsparks.garmin-push.plist
```

**Withdraw the laptop's access:** Account, Laptop sync, **Withdraw**. Do this if the laptop is lost. Changing your password does not withdraw the token. **Replace token** makes a new one and stops the old one. Restoring an older backup also brings back the token it held, so withdraw it again afterwards.

A run you logged by hand that also arrives from Garmin counts twice. It gets a "Possible duplicate" badge in the activity table; delete the manual one if they are the same run.

## Cut-over (once)

1. Finish the Railway setup above, with `ALLOW_RESTORE=1` and a temporary `DASHBOARD_PASSWORD`.
2. Stop the Mac server (`pgrep -f '[u]vicorn' | xargs kill`). From then on the Mac database is frozen.
3. Open the Railway URL, log in with `OWNER_EMAIL` and the temporary password, go to Account, and upload `data/dashboard.db`. Log in again with your normal password. Check plan, activities, races and templates.
4. Delete `ALLOW_RESTORE` and `DASHBOARD_PASSWORD` in Railway. Confirm there is no Garmin Refresh button.
5. Download a backup from the Account page.
6. On the Mac, rename `data/dashboard.db` to `data/dashboard.mac-final.db`. For local development, start from a downloaded backup with `DASHBOARD_DB=...`.

Do not invite friends onto the cloud app until the privacy items (policy, consent, export/delete) exist. Until then it holds only your data.

## Backup and restore

On the Account page, **Download backup** saves `dashboard-YYYY-MM-DD.db`. Download one weekly: there is no automatic off-site copy yet.

Restore is hidden unless `ALLOW_RESTORE=1`. It replaces the whole database. After a restore, log in with the credentials from the uploaded file.

## Environment

See `.env.example`. Cloud extras: `REQUIRE_LOGIN`, `ALLOW_RESTORE`, `TZ`, `PUBLIC_URL`, `SESSION_SECRET`, `COOKIE_SECURE`, `DASHBOARD_DB=/data/dashboard.db`, `SYNC_INTERVAL_MIN=0`. Laptop only: `DASHBOARD_URL`, `DASHBOARD_PUSH_TOKEN`.
