# How to use, and laptop sync

A Help page and a short "Garmin is out of date" note for the phone, plus the laptop-to-cloud push that makes the
advice in them true. Builds on "Later: Garmin" in `cloud-hosting.md`.

## Why both together

The live app is on Railway. It has no Garmin login, so it cannot fetch runs. Refreshing on the laptop today only
updates the Mac's own `data/dashboard.db`, which the phone never sees. "Go to your laptop and refresh" would be
wrong advice until the laptop can send runs to Railway.

## What I'll be able to do

- On the laptop, double-click one file. My latest Garmin activities appear in the Railway app, so I see them on my phone.
- Optionally have the laptop do that by itself every 30 minutes while it is awake.
- On the phone, see a note when Garmin data is more than a day old: when it was last updated, that newer runs won't
  show until the laptop sends them, and a link to the steps.
- Open a Help page from any page. It covers missing runs, planning a week, and week templates.
- Create or withdraw the laptop's access on the Account page.

## Decisions (agreed 31 Dec 2026)

- The phone uses Railway, with the real plan already restored there.
- Plan the push and the help together.
- Help page plus a note on Dashboard, Week and Activities. The note shows only when Garmin data is over a day old.
- Topics: missing runs, planning a week, week templates.

Defaults I chose (say if you disagree):

- The push is owner-only, because the unofficial Garmin login is personal.
- A run logged by hand that also arrives from Garmin is flagged, never deleted automatically.

## Schema changes

None; the schema stays at v5. The token's SHA-256 hash and creation time go in `user_meta` as `push_token_hash` and
`push_token_created`. That table already has `user_id` in its key and is deleted with the user. One token per user:
creating a new one replaces the old one.

## Part 1: laptop sync

### Shared sync code (`app/garmin.py`)

Split today's `sync()` so the Mac and the cloud run the same code:

- `sync_window(conn, uid)`: the "since" date (last sync minus 7 days, or plan start minus 14).
- `store_activities(conn, uid, activities)`: the existing upsert, then `last_sync_date` and `last_sync_at`.
  `category_override`, `strength_focus`, `day_override` and manual activities still survive.
- `sync()` calls both and behaves as before.

### Cloud side

| Route | What it does |
| --- | --- |
| `GET /api/garmin/window` | Returns `{"since": "YYYY-MM-DD"}` for the token's user, so the laptop needs no database |
| `POST /api/garmin/import` | Takes `{"activities": [...]}` as Garmin returns them, stores them, returns `fetched` and `new` |
| `POST /account/push-token` | Owner only. Creates the token and shows it once, with `Cache-Control: no-store` |
| `POST /account/push-token/revoke` | Owner only. Withdraws it |

**Import rules.** All or nothing, in one transaction:

- At most 5 MB and 500 activities. Today's 56 activities total about 260 KB.
- Every `activityId` must be a positive whole number. A negative id could overwrite a manual activity.
- `startTimeLocal` must be a valid date and time; distance, duration and heart rate must be numbers or missing.
- Anything invalid returns 422 and stores nothing.
- Success clears `last_sync_error`.

**Auth (`app/auth.py`).** Paths under `/api/` are handled separately in `require_login`:

- They accept only `Authorization: Bearer <token>`. A session cookie is ignored there, and the token is ignored everywhere else.
- A missing or wrong token gets a plain 401, never a redirect to `/login`.
- The token is required even when login is off.
- `request.state.user_id` comes from the token's row, never from the request.
- `/api/` skips the Origin check. That is safe because cookies don't work there, so another site cannot use my session.
- No throttle: the token is 256 random bits, and an account-wide throttle would let a stranger block the laptop.

Changing my password does not withdraw the token. The Account page says so, next to the Withdraw button.

### Laptop side

- `uv run python -m app.garmin push`: ask the cloud for the window, fetch from Garmin with the cached login, send the
  activities, print "Sent 6 activities, 2 new". It never opens the Mac database.
- Settings in `.env`: `DASHBOARD_URL` (the Railway address) and `DASHBOARD_PUSH_TOKEN`. `PUBLIC_URL` in the Mac's `.env` is the
  Tailscale address, so it is not reused. `.env.example` documents both.
- Refuses a non-`https` address except localhost, and refuses redirects, so the token is never sent elsewhere.
- Railway sleeps when idle, so a 502, 503 or timeout is retried 3 times with a pause. Resending is harmless.
- Clear messages for an expired Garmin login (with the login command), a rejected token, and an unreachable app.
  The token is never printed. Failure exits non-zero.
- Uses the standard library for HTTP, so there is no new dependency.
- `scripts/push-garmin.command`: double-click in Finder to run it and read the result.
- `deploy/com.robertsparks.garmin-push.plist`: optional, runs at login and every 30 minutes while the Mac is awake.
  Log: `~/Library/Logs/garmin-push.log`. README gets the install and remove commands.

### Runs logged by hand and also sent by Garmin

Both would count, doubling the distance. A pure function in `stats.py` finds a manual run and a Garmin run on the same
effective day with distances within 10%. The manual row in the activity table gets a "Possible duplicate" badge beside
its existing delete button. Nothing is deleted or excluded automatically, and strength sessions are not checked.

## Part 2: help

### The note

One macro in `_macros.html`, used at the top of the Dashboard, Week and Activities pages:

> Garmin last updated Wed 23 Dec, 20:39. Newer runs won't show until your laptop sends them. **How to update**

- Shown when the account is the owner's, this server has no Garmin login, and `last_sync_at` is over 24 hours old or missing.
- With no sync ever: "Garmin hasn't sent anything yet."
- On a Week page, only if the week overlaps the days since the last update. Old synced weeks and future weeks stay clean.
- Never shown on the Mac's own copy, which refreshes itself.
- The link goes to `/help#runs`. It uses the existing `.banner` style, so dark mode works.

### The Help page

`GET /help` (login required), `app/templates/help.html`. Three cards, with jump links at the top.

1. **My runs aren't showing** (`#runs`). Depends on the account:
   - Owner on Railway: last update time; open the laptop, double-click `push-garmin.command`, reload the phone. If the
     30-minute job is installed, just leave the laptop open. If it says the Garmin login expired, the login command.
     Refresh on the Mac's own copy does not update this app. If no token exists, a link to Account to set it up.
   - Owner on a copy with a Garmin login: press Refresh.
   - Anyone else: Garmin isn't connected for this account.
2. **Plan a week.** Open Week, pick a workout and distance per day; changes save by themselves. Use "Swap with…" on the
   phone or drag on a computer. Copy last week, and Clear week.
3. **Week templates.** Create one, or use "Save as template" on a week. "Set" against "Keep as is". Fill several weeks from the
   Dashboard or one from its Week page: Preview, tick overwrite for days already planned, then Apply. Race days are never changed.

### Where it goes

- **Desktop:** "Help" in the top bar, after Activities.
- **Phone:** the bottom tab bar already has five items, so Help joins the Team and Account links at the bottom of every page.
  It moves outside the login check so it also shows when login is off.
- **Account page:** an owner-only "Laptop sync" card under Backup: whether a token exists, when it was created, the last
  update time, and Create/Replace and Withdraw buttons.
- **Wrong text fixed:** the empty messages on Week and Activities say "Click Refresh from Garmin" even where that button is
  hidden. They keep that wording only when the button is there.

## Tests

- **`tests/test_push.py`** (new):
  - Token: works after creation; rejected when wrong, missing, replaced or withdrawn; only the hash is in the database;
    shown only in the response that created it.
  - A session cookie alone gets 401 on `/api/`; the token alone does not open `/` or `/account`; it is required with login off.
  - With `PUBLIC_URL` set, a push without an `Origin` works, and other POSTs are still blocked.
  - Import: inserts and categorises; sending twice adds nothing; manual fields and manual activities survive; last sync time set.
  - Each bad input (negative id, bad date, text as distance, too many, too large, not JSON) is refused and stores nothing.
  - Laptop command against the test app with `FakeGarmin`: sends the right window, retries a 502, stops on 401, refuses
    `http://` and redirects, never prints the token, never opens the local database.
- **`tests/test_help.py`** (new):
  - Help page: all three sections, each version of the runs section, and the link in both layouts.
  - Note: hidden at 23 hours, shown at 25 hours and when never synced, hidden where a Garmin login exists.
  - Week page: shown for the current week, hidden for an older synced week and a future week.
  - Empty messages mention Refresh only when the button is present.
- **`tests/test_stats.py`:** duplicates flagged at 10%, not at 11%, on another day, for strength, or for two Garmin runs.
- **`tests/test_isolation.py`:**
  - Add `/help` to the pages checked for the other user's data.
  - An import with Alice's token changes only Alice's rows, including when Bob has the same activity id, and even if the body
    contains a `user_id`.
  - `GET /api/garmin/window` answers for the token's user.
  - Bob gets 403 creating or withdrawing a token, and Alice's still works. Bob never sees the laptop card or the note.
- Existing sync tests must pass unchanged after `sync()` is split. Break each new rule once to see its test fail.

## Manual check

On a copy first (`cp data/dashboard.db /tmp/dash-copy.db`, port 8001):

1. Create a token on Account, set `DASHBOARD_URL=http://localhost:8001`, and run the push. New runs appear.
2. Tag a session, push again: the tag is still there and nothing is duplicated.
3. Withdraw the token and push: a clear error, nothing changed.
4. Narrow the browser to phone width: the note, the Help page and the Help link read well in light and dark.

After deploying (pushing to GitHub redeploys Railway; download a backup from Account first):

5. On the phone, the note shows the last update date and its link opens the right section.
6. Create a token on Railway, put it and the Railway address in the Mac's `.env`, and double-click `push-garmin.command`.
7. Reload the phone: the runs since the last update are there and the note is gone.

## Fit with `mobile-friendly.md`

Both plans edit `_macros.html`, `week.html`, `activities.html`, `dashboard.html` and `style.css`, so build one at a time.
Suggested order: this one first, because missing runs is the bigger problem. Whichever is built second must check:

- The "Possible duplicate" badge shows on the closed activity row, not only after tapping it open.
- The Help sections become flat sections on the phone like every other card. The note stays a coloured banner.
- The Help text matches the phone: once days are folded, "Plan a week" must say to tap a day first.

## Docs

- `README.md`: laptop sync setup, the optional job, withdrawing the token. Remove "Garmin sync is Mac-only for now".
- `AGENTS.md`: the live DB is on Railway, how the push works, the two `.env` settings, the `/api/` auth rule, Help.

## Left out on purpose

- Starting a sync from the phone. Railway cannot reach the laptop, and the Garmin login stays off the cloud.
- Push for other accounts, or more than one laptop token.
- Telling the phone why a push failed. The note only says the data is old; the laptop shows the reason.
- Automatic merging or deleting of duplicates.
- Help on logging by hand, scoring, races and troubleshooting (not picked). The page has room for them later.
- Notifications, a first-visit tour, and search in Help.
