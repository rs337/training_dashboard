# Race training dashboard

Single-user web app to plan a marathon + half-marathon build (Manchester Marathon 18 Apr 2027, half 21 Feb 2027)
and compare the plan with what Garmin Connect actually recorded. Distances are **km** everywhere.

## Where we are (31 Dec 2026)

- **The live app and DB are on Railway** (cut-over done, real plan restored there). `data/dashboard.db` on the Mac is a
  development copy. Pushing `main` to GitHub redeploys Railway: download a backup from Account first.
- **Laptop sync is built** (`docs/plans/how-to-use-and-laptop-sync.md`). Railway has no Garmin login, so the laptop fetches
  and sends: `uv run --env-file .env python -m app.garmin push`, or double-click `scripts/push-garmin.command`, or the
  optional 30-minute launchd job (`deploy/com.robertsparks.garmin-push.plist`). Set-up steps are in `README.md`.
- **Help page** (`/help`) and a "Garmin last updated ..." note on Dashboard, Week and Activities. The note shows only for the
  owner, on a server without a Garmin login, when the last update is over 24 hours old.
- **Week templates are built** (schema v5, `app/weektemplates.py`, `/templates`). Fill the empty weeks from a
 template (see `docs/plans/week-templates.md`). Garmin auto-sync works (49 activities). 8-15 Dec has no
 activities: real (no training), not a sync bug.
- **The plan is the weak spot:** 7 Dec - 3 Jan has no sessions; Jan-Apr weeks only hold the long run (19 -> 35 km).
 Half goal fixed to 1:40:00 (was a copy of the marathon's 3:29:00; backup `data/dashboard.pre-halfgoal-backup.db`).
- **Decisions (18 Dec):**
 - Priority is **phase one** (the user's own race build) before more multi-user work.
 - Next feature: **week templates** (built), then fill the plan with it.
 - Who plans: athletes plan their own weeks; a linked coach may also edit, marked "edited by coach".
 - Friends' data source: **Strava OAuth** first (10 athletes, no review). If Strava falls through, uploading files
 exported from Garmin Connect (FIT/GPX/CSV) is an acceptable fallback. No Garmin Developer Program application
 or Strava API app exists yet.
 - Order: week templates (done) -> README startup notes -> target paces -> load/ramp warnings -> phase two.
 - Owner email is set to the user's real address (DB and `.env`).
 - Hosting: Railway Free for the owner's own use (see `docs/plans/cloud-hosting.md`). Friends wait on GDPR items.
- `README.md` has startup, Railway, cut-over and backup notes.

## Earlier status (20 Nov 2026)

- Works today: plan builder, plan-vs-actual scoring, Garmin sync, races, manual activities, **per-user email + password login,
  invite links**, **phone-friendly layout**, **242 pytest tests**. Code is on GitHub (private): `rs337/training_dashboard`, branch `main`.
- Reachable from the phone over Tailscale: `https://roberts-macbook-pro.tail8f1a2a.ts.net/` (only the user's own
  devices, anywhere). The app runs on the Mac, so the Mac must be awake and the server running.
- **21 Nov 2026, multi-user step 1 done (committed locally, `059084a`):** schema v4 (`users`, `coach_athlete`, `invites`,
  `user_meta`; `user_id` in every table and primary key, no DEFAULT), every query/route scoped by the session's user
  id, session cookie carries a signed user id, Garmin tokens are the owner's only, **140 tests** then, incl.
  `tests/test_isolation.py` (checked by deliberately breaking each query's scoping). The live DB is still v3: the
  migration (with `data/dashboard.pre-v4-backup.db`) runs on the first start of the new code. A manual backup is at
  `data/dashboard.pre-multiuser-manual-backup.db`.
- **21 Nov 2026, multi-user step 2 done (committed `0feea64`): login and invites.** `app/accounts.py`: scrypt password
  hashes, `authenticate`, invite links, team/coach lookups; routes `/login` (email + password), `/join/<token>`
  (public sign-up), `/team` (coaches), `/invites`, `/invites/<id>/revoke`, `/account`, `/account/password`.
  Session cookie is `<uid>.<epoch>.<expires>.<sig>`; changing a password bumps `users.session_epoch`, signing out every
  other device. Throttle: 5 misses per client+account and 20 per account per 5 minutes. **Invite kinds** (the rule that
  stops a coach you invite becoming your athlete): `athlete` = new account becomes the sender's athlete (any coach may
  send); `solo` = independent account, no link (owner only); `coach` = independent account with `is_coach=1` that may
  send `athlete` invites (owner only). Links work once, expire after 7 days, can be withdrawn, and only a SHA-256 hash of
  the token is stored. **Owner bootstrap:** the owner's account has no password of its own at first, so the old
  `DASHBOARD_PASSWORD` works for the owner's email (default `owner@localhost`, set `OWNER_EMAIL` before the first start of the
  new code, or `python -m app.accounts set-email --email x`) until they set their own on `/account`; after that the shared
  one stops working. Recovery (no email reset yet): `uv run python -m app.accounts set-password --email x`.
  Login is on when `DASHBOARD_PASSWORD` or `SESSION_SECRET` is set; invites and `/join` are disabled when it is off.
  **209 tests** (`tests/test_accounts.py`, plus new-route cases in `test_isolation.py`); each new rule was checked by
  breaking it on purpose. Checked once in a real browser (login, invite, join, account pages). Garmin controls (Refresh
  button, error banner, quiet auto-sync) only show for accounts with a Garmin login (`garmin.has_login`), i.e. the owner.
  Tests never touch the real `~/.garminconnect` (`conftest.py` points `TOKEN_DIR` at a temp dir; use `connect_garmin(uid)`).
  Small follow-ups: let people edit their own name (the join page says "<name> invited you", default name "Owner").
- Not built yet for multi-user: CSRF on POSTs (today only `SameSite=Lax`; an Origin check was left out because it
  could lock the phone out behind `tailscale serve` without a way to test it here), password reset links (coach-made),
  a permission helper for coach access (a `coach_athlete` row alone grants nothing, tested), coach UI, "edited by coach" marks,
  manual/FIT upload, privacy/GDPR items. Extend `test_isolation.py` for every new route.
- Garmin/Strava reading (Nov 2026): Garmin Personal API key may not be given to a third party, even if the athlete
  pastes their own into the app. Strava's API agreement says a user's data may only be displayed to that user, so a
  coach seeing an athlete's Strava data needs Strava's written OK (email developers@strava.com). Plan: athlete-entered
  data first, apply for Garmin Developer Program (Starter), ask Strava about the coach view.
- Still one real user, one SQLite file, one Garmin login. The data source is the blocker for friends/clients (the
  unofficial Garmin login is personal and breaks from cloud IPs; Garmin's Personal API key is personal-use only and may
  not be shared with other users; Strava allows 10 athletes without review).
- **Next (superseded 18 Dec, see above: phase one and week templates first):** coach permission helper + coach UI (view/edit an athlete's plan, "edited by coach"), then manual/FIT upload
  and Strava as data sources. Pitch for the trainer friend does not need Garmin: coach sets sessions, client logs them.
- Not pushed yet / local only: check `git status` and `git log origin/main..` before assuming GitHub is current.

## Next up: multi-user brief (start of the next session)

**Goal (user's words):** a friend signs up, sets their own race goal(s); the user (acting as coach) edits their weekly
plan for them, or tells them what to put in; the friend connects their own Garmin Connect. Later the same for a
personal-trainer friend and his clients. Garmin is "nice to have": a coach setting sessions and a client logging
them must work without it.

**Decide first (ask the user, these shape the schema):**
1. Who may edit what? Proposal: coach edits the plan, athlete edits actuals/notes; athlete can also edit own plan if
   they have no coach. Show "edited by coach" so changes are never silent.
2. Invite-only (coach sends a link) or open sign-up? Invite-only is much safer for health data and needs no spam
   defences. Password reset can be a coach-generated link until email is set up.
3. Is the user one coach with a few friends, or does the trainer need his own client list too (a coach is then just a
   user who may be linked to several athletes)?
4. Where does it live for other people? See hosting below.
5. Which Garmin route? See below. This is the only item with a real external dependency.

**Data model sketch (schema v4, back the DB up first, as every migration does):**
- `users(id, email, name, password_hash, role)`, `coach_athlete(coach_id, athlete_id)`, `invites(token, coach_id, expires)`.
- `user_id` on `races`, `plan_weeks`, `plan_days`, `activities`. Current primary keys are single-user:
  `plan_weeks(week_start)` and `plan_days(week_start, dow)` must become `(user_id, week_start...)`. `meta` is a global
  key/value table holding per-user things (`plan_start`, `last_sync_date`, `last_sync_error`): split into a per-user table.
- Manual activities use a global negative id counter; fine, but scope every query by `user_id`.
- Every function in `plan.py`/`stats.py`/`garmin.py` and every route takes a bare connection today; thread a
  `user_id` through them (or a small per-user context object) rather than sprinkling `WHERE user_id` ad hoc.
- Auth: replace `app/auth.py` (single shared password) with per-user login, hashed passwords (argon2 or bcrypt),
  signed sessions, CSRF protection for POSTs, and a permission check helper ("may X view/edit Y's data?").
- **Highest-risk bug class: one user seeing another's data.** Write cross-user isolation tests for every route
  before anything is exposed to anyone else. The tests (incl. test_isolation.py) are the base to extend.
- Coach UI: client list, "view as client", edit that client's plan, day/week comments for feedback.

**Garmin: what the research found (Nov 2026):**
- Garmin's *Personal API key* is free and official, but its terms say it is "for your personal use only" and may not
  be shared with or given to a third party; Garmin's FAQ says it is not for apps serving multiple users. So friends
  pasting their key into this app is against Garmin's terms. It is fine for the user's own data in his own copy.
- Official route for other users is the Garmin Connect Developer Program, *Starter* tier: apply via Garmin's form
  (typically 1-4 weeks, approval at Garmin's discretion; marketed as open to "individual developers and startups" but
  the access form says businesses/organisations: ask). Push-only (data arrives after the user connects, no
  history), user-capacity "limited" (reportedly 1,000). Its Training API can also push planned workouts to the
  user's watch, which fits "coach edits the plan" later.
- Strava: new apps can connect 10 athletes with no review (self-upgrade in the API settings); beyond that, Strava
  reviews the app. The user's Garmin already syncs to Strava, so this works for the friends circle right now.
- Unofficial `garminconnect` login needs each user's real Garmin password and is rate-limited from cloud IPs: do not
  offer it to other people.
- Recommended order: manual logging + FIT/GPX upload (no approvals) -> Strava OAuth -> apply for Garmin Starter in
  parallel (it has lead time, so apply early) -> Garmin official API when approved.

**Hosting (free first, decide with the user):**
- Today: Mac + Tailscale. Friends can be invited to the tailnet (free plan has a small user cap) as a stopgap, but
  the Mac must stay on, and Tailscale Funnel would expose the Mac publicly (not recommended).
- Railway Free has one 0.5 GB volume (fits SQLite) and sleeps when idle; Render Free loses its disk on restart;
  Fly.io and Koyeb have no free tier for new accounts; Neon gives free Postgres. Moving to Postgres is worth
  considering once there are many users: SQLite plus Litestream/backups also works at this scale.
- Whatever is chosen needs: HTTPS, `DASHBOARD_PASSWORD` replaced by per-user login, backups tested by restoring,
  and secrets only in env vars (never in the repo).

**Privacy and business (cannot be skipped once other people's data is stored):**
- Heart rate and training data count as health data under GDPR (the user is in Dublin): privacy policy, consent,
  export and delete-my-data, and the coach's own obligations if the trainer uses it with paying clients.
- A trainer charging clients makes it commercial: Garmin Business tier and Strava review both apply.

**Smaller items worth folding in:** PWA manifest so it installs on the phone's home screen; swap "Refresh from Garmin"
for a generic "Sync" once there are several sources; week templates and bulk edits (a coach will want
"copy this block to every client"); target paces and ramp-rate warnings (see Not built yet).

## Run it

```
uv run uvicorn app.main:app --port 8000        # http://localhost:8000 (no login unless DASHBOARD_PASSWORD is set)
uv run --env-file .env uvicorn app.main:app --port 8000   # same, with the password etc. from .env
./scripts/serve.sh                             # same as above, localhost only (what start-at-login runs)
uv run pytest                                  # ~10s; every test uses its own temp DB, never data/dashboard.db
uv run python -m app.garmin login              # one-off Garmin login (prompts for password/MFA); tokens -> ~/.garminconnect
uv run python -m app.garmin sync               # same as the Refresh button
```

### Start / stop (user's Mac)

- **Start by hand**: `cd ~/Projects/race-training-dashboard && ./scripts/serve.sh`, leave that terminal open. Stop with
  Ctrl+C in that terminal. Check the phone URL works. If you get "address already in use", an old server is still
  running: `pgrep -f '[u]vicorn' | xargs kill`, then start again.
- **Phone link**: `tailscale serve --bg 8000` is set once and survives restarts. Check with `tailscale serve status`.
  Remove it with `tailscale serve --https=443 off`. Tailscale itself must be running on both devices (Mac menu bar
  icon: "Connected"; Tailscale settings: enable "Launch at login").
- **Start automatically when you log in to the Mac** (not installed yet; opt in once):
  ```
  mkdir -p ~/Library/Logs ~/Library/LaunchAgents
  cp deploy/com.robertsparks.training-dashboard.plist ~/Library/LaunchAgents/
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.robertsparks.training-dashboard.plist
  ```
  Stop any hand-started server first (they both want port 8000). Logs: `~/Library/Logs/training-dashboard.log`.
  **Stop it** (it restarts itself if you only kill the process): `launchctl bootout gui/$(id -u)/com.robertsparks.training-dashboard`.
  **Remove it for good**: bootout, then delete the plist from `~/Library/LaunchAgents/`. Restart after a code change:
  `launchctl kickstart -k gui/$(id -u)/com.robertsparks.training-dashboard`.
  The job has the repo path and `uv` path written into it; edit the plist if either moves.
- **Sleep**: a sleeping Mac is unreachable. On a laptop, keep it plugged in with the lid open, or run
  `caffeinate -i` in a terminal while you need it. System Settings > Battery/Energy has "prevent sleeping on power".
- Garmin sync runs inside the server every `SYNC_INTERVAL_MIN` minutes, so it only syncs while the server is up.

- **Phone access (private, free, works away from home)**: install Tailscale on the Mac and the phone, sign in to the same
  account, keep the app on `127.0.0.1` and run `tailscale serve --bg 8000`. It prints an `https://<mac>.<tailnet>.ts.net`
  URL that only your devices can open. Set `COOKIE_SECURE=1` in `.env` when using it. The Mac must be awake and the
  server running. Same-Wi-Fi quick test only: `uvicorn ... --host 0.0.0.0` then `http://<mac-lan-ip>:8000` (plain HTTP,
  anyone on that network can reach the login page; do not leave it like this).
- Env `DASHBOARD_PASSWORD`: turns login on (`app/auth.py`) and is the owner's first password. `SESSION_SECRET` also
  turns login on and is the signing key. Both unset = no login, the app acts as the owner (localhost only; a warning
  is logged). `REQUIRE_LOGIN=1`: refuse to start if neither password nor secret is set (cloud). `OWNER_EMAIL`/`OWNER_NAME`:
  the owner account's email/name when it is first created or migrated. `PUBLIC_URL`: the base address for invite links
  (default: the address you opened the page with); when set, POST requests whose Origin/Referer is not that origin
  get 403. Copy `.env.example` to `.env` (gitignored). Also `COOKIE_SECURE=1`. `ALLOW_RESTORE=1`: owner can upload a
  backup on the Account page (cut-over only). `TZ`: server timezone (`Europe/Dublin` in the cloud).
- Env `SYNC_INTERVAL_MIN` (default 30, `0` = off): background Garmin sync while the server runs.
- Env `DASHBOARD_DB=/path/to/copy.db`: point the app at a different SQLite file. **Use this to test anything
  destructive on a copy**; never experiment on the real DB.
- Stop servers with `pgrep -f '[u]vicorn' | xargs kill`. Plain `pkill -f "uvicorn app.main"` also kills the shell
  running it, because the command line contains the pattern.
- Python deps via `uv` (`uv add <pkg>`); no Node. Front end is server-rendered Jinja + HTMX + Chart.js (both from CDNs).

## Layout

- `app/main.py`: all routes, template filters, background sync loop. HTMX pattern: inputs autosave via `hx-post`
  with `hx-swap="none"`; actions that change totals return `HX-Refresh: true` (see `_refresh()`).
- `app/auth.py`: signed-cookie sessions (30 days, `<uid>.<epoch>.<expires>.<sig>`), login middleware, throttle,
  `REQUIRE_LOGIN` startup check, Origin check when `PUBLIC_URL` is set.
  Sets `request.state.user_id`; routes take `uid: UserId` (dependency `current_user_id`). Never read a user id from
  the request body/URL. Public paths: `/login`, `/join/*`, `/static/*`, `/healthz`.
- **`/api/` auth rule:** paths under `/api/` accept only `Authorization: Bearer <push token>`, even when login is off. Session
  cookies are ignored there, the token is ignored everywhere else, and `/api/` skips the Origin check. The user id comes
  from the token's row. One token per user, owner only; its SHA-256 hash and creation time are in `user_meta`
  (`push_token_hash`, `push_token_created`). A password change does not withdraw it.
- `app/push.py`: the laptop side of the push (standard-library HTTP). Never opens the local DB, never prints the token,
  refuses redirects and non-https addresses except localhost. Needs `DASHBOARD_URL` and `DASHBOARD_PUSH_TOKEN` in `.env`
  (not `PUBLIC_URL`, which on the Mac is the Tailscale address).
- `app/accounts.py`: passwords (scrypt), `authenticate`, invites (`create_invite`, `redeem_invite`, `can_invite`),
  `athletes_of`/`coaches_of`, and a recovery CLI. No web code; the routes are in `main.py`.
- `tests/`: pytest. `conftest.py` gives each test a temp DB and an empty plan (the xlsx seed is disabled).
- `app/weektemplates.py`: named week templates (create / duplicate / apply). A day is "set" or "keep"; race days
  and keep days are never written. Preview and apply share `plan_changes`. Routes live in `main.py`.
- `app/db.py`: SQLite schema + versioned migrations (`PRAGMA user_version`, now 5). Each migration backs the DB
  up to `data/dashboard.pre-vN-backup.db` first. Every data table has `user_id`; `get_meta/set_meta(conn, uid, ...)`
  use `user_meta`; `OWNER_ID = 1`. `test_isolation.py` fails if a new table lacks `user_id` and isn't whitelisted. Data file `data/dashboard.db` is gitignored.
- `app/plan.py`: plan builder (which weeks exist, race-day auto-fill).
- `app/stats.py`: plan-vs-actual scoring (`build_weeks`, `overview`), pure functions over the DB.
- `app/garmin.py`: cached-token login (`token_dir(uid)`: `~/.garminconnect` is the owner's, nobody else may use it),
  `sync(conn, uid)` = `sync_window` + fetch + `store_activities` (the cloud import uses the same two), `parse_import` (checks a
  push, all or nothing), `run_sync(uid)` (lock + records `last_sync_error` in that user's meta).
- `app/classify.py`: Garmin type -> category (run / strength / extra), planned workout kinds.
- `app/planimport.py`: seeds weeks/phases/races from `plan-template.xlsx` on an empty DB only. The
  spreadsheet's daily workouts were filler and are deliberately NOT imported.
- `app/templates/`, `app/static/style.css` (served with a `?v=mtime` cache-buster). **All colours are CSS variables in `:root`**; dark mode
  (`prefers-color-scheme`, no toggle) only overrides them, so never hard-code a colour in CSS or a template. Icons are inline SVG via
  `{% import "_icons.html" as i %}` then `i.icon("flag", 16)` (no emoji). The dashboard is a hero (this week's 7 day tiles + today),
  race strip, charts and a phase-grouped weeks table; `stats.phase_groups`, `stats.short_race_name` and the chart `short_labels /
  current_index / races` feed it.

## Rules the user agreed (keep them unless told otherwise)

- Only **runs** are scored on distance. **Strength** is counted and tagged upper/lower/full (manual). Everything
  else (warm-up bikes, rowing, walks) is stored as "extra" and never scored.
- Weekly headline status = actual / planned within **±10%** is "on track". The current week is compared
  **to date** (finished days, plus today only if a run is logged). Weeks with no plan are not scored.
- Plan range = start date (Monday) to the week of the **latest A-race** (else latest race). Weeks that contain
  planned workouts/notes are never auto-deleted. A race fills its day with a "Race" workout but never overwrites
  a day the user already planned.
- Manual activities have **negative ids** and `source='manual'`; sync never touches them. `category_override`,
  `strength_focus` and `day_override` on Garmin activities survive re-syncs (upsert doesn't write them).
- Weeks are Mon-Sun, local time (Garmin `startTimeLocal`, user is in Dublin).

## Gotchas

- Garmin access uses the **unofficial** `garminconnect` library. It can break when Garmin changes login. The
  user's Garmin also syncs to Strava, so Strava's official API is the planned fallback. Sync only needs cached
  tokens (no password); never log or commit credentials. Tokens live in `~/.garminconnect`, outside the repo.
- The real plan lives in `data/dashboard.db`. Back it up before schema changes.
- Run `uv run pytest` before committing. UI behaviour (HTMX, drag-to-swap, charts) is still only checked by hand.
- Status uses a 1e-9 epsilon on the ±10% rule: `110/100 - 1` is 0.10000000000000009 in floating point.

## Not built yet (rough priority)

1. Target paces (easy/tempo/HM/MP) + lap-level checks of tempo/interval sessions (needs Garmin splits).
2. Weekly load / ramp-rate warnings (>~10% jumps, long-run share).
3. Bulk edits beyond templates ("add 2 km to every easy run in weeks 9-12").
4. Calendar (.ics) export; pushing planned workouts to the watch (fragile).
5. `docs/plans/mobile-friendly.md` (its Help and duplicate-badge checks are listed in the laptop sync plan).
6. Race readiness / finish-time predictions; race result linking to a Garmin activity.
7. More tests (UI/browser level; the data layer and routes are covered).
