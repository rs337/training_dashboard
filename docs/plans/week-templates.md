# Week templates

Define a standard training week once, apply it to a range of plan weeks, then tweak single weeks by hand.
Templates are per user (`user_id`, like every other data table) so a coach can use the same feature for athletes later.

## Decisions (agreed 18 Dec 2026)

- **Several named templates** per user (e.g. "Base week", "Recovery week", "Taper"). New ones can be made empty,
  from an existing plan week ("save this week as a template") or by duplicating another template.
- **A template day is either "set" or "keep".** "Set" writes kind, km, note and gym focus. "Keep" leaves that day
  untouched. Sunday is "keep" in the standard week, so the existing 19 -> 35 km long runs survive.
- **Race days are never written**, whatever is ticked (`plan_days.kind = 'race'`).
- **Conflicts get a preview first.** Before applying, a preview lists each week in the range. Weeks where a day would
  change something you already planned get a checkbox, unticked by default:
  - unticked: fill only the empty days of that week (empty = `rest`, 0 km, no note, no gym focus);
  - ticked: overwrite every "set" day of that week (still never race days or "keep" days).
- **Scaling: one % per apply** (e.g. +10, -30), integer from -50 to +50, applied to run distances > 0 and rounded to
  the nearest 0.5 km. Notes are copied as they are (a "6-10 km" note is not rescaled).
- **Ranges such as "6-10 km"** are stored as one planned km (scoring needs one number) plus the range in the note.

## How applying works

```mermaid
flowchart TD
    start["Template day dow"] --> keepCheck{"Template day is keep?"}
    keepCheck -->|yes| skip["Leave plan day as is"]
    keepCheck -->|no| raceCheck{"Plan day kind is race?"}
    raceCheck -->|yes| skip
    raceCheck -->|no| emptyCheck{"Plan day empty?"}
    emptyCheck -->|yes| write["Write template day, scaled km"]
    emptyCheck -->|no| tickCheck{"Week ticked to overwrite?"}
    tickCheck -->|yes| write
    tickCheck -->|no| skip
```

Preview and apply call the same function (`plan_changes`), so the preview always shows exactly what apply will do.
Apply recomputes it from the form values. It never trusts the preview's HTML, and ignores overwrite ticks for weeks
outside the range or weeks the user does not own. Only weeks that already exist in `plan_weeks` are touched; the
range is chosen from the user's own plan weeks.

## Schema: v5 migration

In [app/db.py](app/db.py), `SCHEMA_VERSION = 5`, add to `SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS week_templates (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, name),
    UNIQUE (user_id, id)          -- target of the days' composite foreign key
);

CREATE TABLE IF NOT EXISTS week_template_days (
    user_id        INTEGER NOT NULL,
    template_id    INTEGER NOT NULL,
    dow            INTEGER NOT NULL CHECK (dow BETWEEN 0 AND 6),
    mode           TEXT NOT NULL DEFAULT 'set' CHECK (mode IN ('set', 'keep')),
    kind           TEXT NOT NULL DEFAULT 'rest',
    distance_km    REAL NOT NULL DEFAULT 0,
    note           TEXT NOT NULL DEFAULT '',
    strength_focus TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, template_id, dow),
    FOREIGN KEY (user_id, template_id) REFERENCES week_templates(user_id, id) ON DELETE CASCADE
);
```

- No DEFAULT on `user_id` (same rule as v4). The composite foreign key means a day row can never point at
  another user's template.
- `_migrate_to_v5(conn)`: additive only. If `week_templates` is missing: `conn.commit()`, then
  `_backup(conn, "dashboard.pre-v5-backup.db")`, then `executescript` of the two `CREATE TABLE` statements.
- `init_db()`: keep the existing `< 4` branch, then add `if has_data_tables and version < 5: _migrate_to_v5(conn)`
  (roll back on error like v4). A fresh DB just runs `SCHEMA` and is stamped as v5.
- Before the first start on the real DB: also make a manual copy (`data/dashboard.pre-templates-manual-backup.db`)
  and do a dry run with `DASHBOARD_DB=` pointing at a copy.

## Logic module: new `app/weektemplates.py`

This holds the data logic only, no web code (like `accounts.py`). Every function takes `(conn, uid, ...)` and
scopes every query by `user_id`.

- `list_templates(conn, uid)`, `get_template(conn, uid, tid)` (returns `None` for someone else's id), `template_days`.
- `create_template(conn, uid, name, from_week=None)`: with no `from_week`, 7 rest days in "set" mode. With a
  `from_week`, copies that plan week; race days in it become "keep".
- `duplicate_template`, `rename_template` (unique name per user, so a clash returns a clear 422), `delete_template`.
- `save_template_day(conn, uid, tid, dow, mode, kind, km, note, focus)`: same validation as `save_day` in
  `main.py` (`KIND_LABEL`, `NO_DISTANCE_KINDS` forces 0 km, `STRENGTH_FOCUS`). Do not allow `race` in templates.
- `scale_km(km, pct)`: `round(km * (1 + pct/100) * 2) / 2`, 0 stays 0.
- `plan_changes(conn, uid, tid, from_week, to_week, pct, overwrite: set[str])`: for each week, returns its
  per-day actions (fill, overwrite, skip-keep, skip-race, skip-planned), whether it has conflicts, and planned km
  before and after.
- `apply_template(...)`: `blank_days` on each week, then runs `plan_changes` and writes it. Returns counts
  (weeks touched, days written) for the confirmation message.

## Routes ([app/main.py](app/main.py))

All take `uid: UserId`. Someone else's template id gives 404, exactly like an id that doesn't exist.

- `GET /templates`: list of templates and a "new template" form.
- `POST /templates`: create (`name`, optional `from_week`), then redirect to `/templates/{id}`.
- `GET /templates/{id}`: editor, a 7-row grid like the week page (mode, kind, km, note, gym), autosaving.
- `POST /templates/{id}/meta`: rename / notes (204; 422 on a duplicate name).
- `POST /templates/{id}/day/{dow}`: autosave one day (204; `HX-Trigger distSet` when km is forced to 0, as on
  the week page).
- `POST /templates/{id}/duplicate`: create a copy, then redirect to it.
- `POST /templates/{id}/delete`: delete, then redirect to `/templates`.
- `POST /week/{week_start}/save-as-template`: (`name`) create from this week, then redirect to the editor.
- `GET /templates/{id}/preview?from_week&to_week&scale_pct`: read-only HTML fragment, `_template_preview.html`.
  Returns 422 if `from > to`, the dates are not Mondays, or the pct is out of range.
- `POST /templates/{id}/apply`: (`from_week`, `to_week`, `scale_pct`, `overwrite` list) then `_refresh()`.

## UI

- **Nav** ([app/templates/base.html](app/templates/base.html)): add a "Templates" link.
- **`templates.html`** (new): list with "Edit / Duplicate / Delete" per template and "New template" (name, optional
  "start from week N" select). The editor reuses the week grid's markup and CSS. Mode is a select, "Set" or
  "Keep as is"; picking "Keep" greys out the row's other inputs.
- **Dashboard** ([app/templates/dashboard.html](app/templates/dashboard.html)): a "Fill weeks from a template"
  card below the weeks table. It has a template select, "from week" and "to week" selects (your plan weeks, defaulting
  to next week through the last week) and a scale % box (default 0). "Preview" does an `hx-get` into a div.
  - The preview fragment is a table with one row per week: week no/date, what will happen ("all 6 days filled",
    "2 of 6 days already planned: tick to overwrite", "race on Sun: kept"), planned km before -> after, and an
    `overwrite` checkbox on rows with conflicts. Below it is an "Apply" button (`hx-post` to `/apply`, then a
    refresh).
- **Week page** ([app/templates/week.html](app/templates/week.html)):
  - In the "Nothing planned" banner and the actions bar: an "Apply template..." select. It opens the same preview
    fragment with `from = to = this week`.
  - A "Save as template" button (`hx-prompt` for the name), next to "Copy last week".

## Tests

### `tests/test_weektemplates.py` (new, logic)

- Creating a template: empty (7 rest days), from a week (copies kind/km/note/gym; race day becomes "keep"), duplicate,
  rename, and a duplicate name per user rejected while the same name for another user is allowed.
- `save_template_day`: an unknown kind or `race` is rejected; rest and cross force 0 km; an invalid gym focus is
  cleared.
- Apply to empty weeks writes every "set" day (kind, km, note, gym focus) and leaves "keep" days alone (an existing
  Sunday long run survives).
- Race days are never written, even with the week ticked.
- Unticked weeks fill only empty days; a gym-only rest day counts as planned, not empty.
- Ticked weeks overwrite every "set" day.
- Weeks outside the range are untouched. Range ends that are not plan weeks are skipped. `from > to` raises an
  error.
- Scaling: +10% on 8 km gives 9.0, -30% on 8 km gives 5.5, 0 km stays 0, notes unchanged, out-of-range pct
  rejected.
- Preview matches apply: `plan_changes` followed by `apply_template` gives exactly the predicted rows. Preview
  writes nothing (DB dump unchanged).
- Overwrite ticks for weeks outside the range are ignored.

### `tests/test_db_and_sync.py` (or a migration test file)

- A v4 database (built with the v4 schema plus data) migrates to v5: the backup file exists, both tables exist, and
  existing rows are byte-identical. Running `init_db` twice is a no-op. A fresh DB is v5.
- A day row whose `user_id` doesn't match its template's owner fails the foreign key.

### `tests/test_routes.py`

- `/templates` and `/templates/{id}` render; creating redirects; the day autosave persists; rest forces 0 km with
  `distSet`.
- Preview returns the fragment; apply changes the plan and returns `HX-Refresh`.
- Bad ranges and pcts return 422; the week page shows "Apply template..." and "Save as template".

### `tests/test_auth.py`

- Add every new route to the "needs login" list.

### `tests/test_isolation.py` (every new route and table)

- `DATA_TABLES` gets `week_templates` and `week_template_days`. `seed()` gives each user a template named
  `{who}-TPL` with a day note `{who}-TPLNOTE`. That extends `dump()`, the user-delete cascade test and the "every
  table has `user_id`" test automatically.
- `test_primary_keys_include_the_user`: add `week_template_days` (`week_templates` uses an `id` key like `races`).
- Composite FK: inserting a day for Bob that points at Alice's template raises `IntegrityError`.
- Reading: `/templates` is added to the pages list. `GET /templates/{alice_tpl}` and
  `GET /templates/{alice_tpl}/preview` return 404 for Bob. A preview of Bob's own template over Alice's week dates
  lists no Alice data.
- `write_routes()` adds `/templates` (create), `/templates/{id}/meta`, `/templates/{id}/day/0`,
  `/templates/{id}/duplicate`, `/templates/{id}/delete`, `/templates/{id}/apply` (Alice's weeks, overwrite ticked) and
  `/week/{week}/save-as-template`. This makes `test_bob_cannot_change_alices_data_through_any_route` and the twin-world
  test cover them.
- `test_foreign_ids_are_not_found_not_silently_ignored`: Bob's meta/day/duplicate/delete/apply on Alice's template
  return 404, and save-as-template from Alice's week returns 404.
- Twin world: Bob applies **his** template to the shared week dates, so only Bob's `plan_days` change. Bob applying
  **Alice's** template id to his own weeks returns 404, and his weeks are unchanged.
- Bob's template edits take effect on Bob's rows (guard against scoping meaning "does nothing").
- Coach link grants nothing: with a `coach_athlete` row, Bob still gets 404 on Alice's templates.
- As with v4, check each new scoping rule by breaking it on purpose once and watching a test fail.

## After it ships (data, not code)

1. Back up `data/dashboard.db`, start the app, check the DB is v5 and `dashboard.pre-v5-backup.db` exists.
2. Create "Base week" on `/templates`:
   - Mon: easy 8 km, note "6-10 km"
   - Tue: rest + gym lower, note "Lower day 1"
   - Wed: rest + gym upper, note "Upper or rest"
   - Thu: tempo, km to choose, note "Tempo / speed session"
   - Fri: rest + gym lower, note "Lower day 2"
   - Sat: rest
   - Sun: keep
3. Duplicate it to "Recovery week" (apply with -30%) and "Taper" as needed.
4. Preview and apply to the empty weeks (14 Dec through to race week). Tick weeks to overwrite only where you mean it.
5. Update `AGENTS.md` (schema v5, new module and routes, test count) and the README startup notes (the next item).

## Out of scope (later)

- "Edited by coach" marks and coach access to an athlete's templates (needs the coach permission helper first).
- Progressive scaling across weeks and ramp warnings (the load/ramp item).
- Bulk edits beyond templates ("+2 km to every easy run in weeks 9-12").
