# Mobile friendly

Make the app feel like one app on the phone instead of a stack of separate tiles, and stop anything important
from being off the side of the screen. Phone layout only (≤ 700 px): the desktop version stays exactly as it is.

## What you'll be able to do

- Open the dashboard and see **all your races at once**, one line each, with no sliding.
- Scroll one continuous page. **"This week" is the only tile** and stays as it is; everything else sits directly
  on the background with matching headings and thin dividers.
- See one chart at a time, with a **Weekly / Cumulative** switch.
- See your current phase's weeks, and tap any other phase to open it.
- Read a whole week, or your activity list, as **compact rows, and tap a row to edit it**.

## Today, measured at 390 x 844 (copy of the real DB, 31 Dec 2026)

| Page | Height | Why |
|---|---|---|
| Dashboard | 3,173 px | race strip is 607 px wide in a 390 px screen; charts 667 px; weeks table 1,426 px |
| Week | 3,454 px | every day is a full edit form (about 310 px each), and the days only start 657 px down |
| Activities | 14,168 px | 56 cards, each with its edit fields showing |
| Races | 1,879 px | two race forms plus the add form |

The race chips are `flex: 0 0 78%`, so a second race can never fit. The templates list and the template preview
table also keep the 720 px desktop minimum width on phones, so they run off the side too.

## Decisions (agreed 31 Dec 2026)

- **Look:** one continuous page; "This week" is the only tile on the dashboard.
- **Races:** compact list at the top, one line per race.
- **Long parts:** one chart with a switch; only the current phase's weeks open.
- **Scope:** new look on every page, plus shorter Week and Activities pages (tap to edit).
- **Desktop:** no change.

- **Race lines:** priority, name, date and days to go. Distance and goal time move off the phone dashboard for now;
  they are on the Races page, one tap away. The list shows up to 4 upcoming races, as today.
- **Today starts open** on the Week page, because today's session is the one most likely to change. Every other day,
  and every activity, starts closed.

Defaults chosen for you (say if you disagree):

- Rows stay as you left them, open or closed, when the page reloads after a change.
- Several rows can be open at once.

## Schema

None. No migration, no new table, no backup needed.

## Routes

None added and none changed in what they accept. Small additions to what is rendered:

- `stats.phase_groups` gives each group `open`: true for the group holding the current week; before the plan starts,
  the first group with a future week; after it ends, the last group. Exactly one group is open.
- A `short_day` template filter in `app/main.py` ("Tue 22 Dec") for activity rows. It uses `eff_day`, so an activity
  you moved shows the day it counts on.
- `_day_update.html` (the reply to a day edit) also returns the day's one-line summary, so a row updates as soon as
  you change it.

## Shared look (`style.css`, phone block only)

- Every rule goes inside `@media (max-width: 700px)`. New elements carry `show-sm`, so desktop never shows them.
- `main:not(.login) .card:not(.hero)`: no background, border, shadow or side padding; a thin top divider and even
  vertical spacing instead. Login and join keep their tile (they are a single centred form).
- One heading style for every section. Today there are three (`h2`, card `h3`, uppercase `.label`).
- `table.stack` rows become flat rows with a divider instead of one card per row. This covers the week, races,
  activities, templates, team and template preview tables.
- The templates list and template preview tables get the `stack` class (it has no effect on desktop) and `data-label`s.
- Banners keep their colour: they are warnings and should stand out.
- All colours come from the existing variables, so dark mode needs nothing extra.

## The fold (one small pattern, used three times)

A phone-only `<button class="fold-btn show-sm" aria-expanded="false">` toggles `open` on the nearest `[data-fold]`
element. The phone CSS hides the rest of a closed `[data-fold]`. One short script in `base.html` handles all of them
and remembers per page, in `sessionStorage`, which ones you opened **or closed**. That matters because swapping days,
"Counts as" and "Counts on" all reload the page, and a today row you closed must not spring open again. The server
renders the starting state (`open` and `aria-expanded="true"` on today's row); the remembered state wins over it.
Today's row is keyed by its date, so tomorrow the new today starts open.

- Fields stay in the same `<tr>` and are only hidden, so autosave (`hx-include="closest tr"`) is unaffected.
- The button goes **inside the existing first cell**, not in a new one: `table.plan td:nth-child(4)` sets a desktop
  column width, so an extra cell would shift the desktop layout.
- Buttons are at least 44 px high and work with a keyboard and screen reader.

## Page by page (phone)

### Dashboard

1. **Races:** the strip becomes a vertical list: `B  Half Marathon   Sun 21 Feb   52 days`. Long names shorten with
   "…". The whole line links to `/races` through a phone-only overlay link.
   - Race in the current week: line tinted with the race colours. Race day: "Today" instead of "0 days".
   - Past races drop off, as today. No races: "Add a race →", as today.
2. **This week:** unchanged. An unplanned week still shows "Not planned yet" with its two buttons. A race week still
   shows the flag colour on its day.
3. **Plan to date**, then **Next week**: full-width sections instead of two cramped half-width tiles.
4. **Chart:** a Weekly / Cumulative switch, starting on Weekly. The hidden chart is resized when it is shown, because
   Chart.js draws at zero size while hidden.
5. **Plan by phase:** each phase header is a tap target with a chevron. The "Show N earlier weeks" button is hidden on
   phones, because finished phases are simply closed; opening one shows all of its weeks.
6. **Fill weeks from a template:** same form, flat. The hero's "Fill from a template" link still jumps to it.

### Week

- Summary numbers go three across, to save height.
- "Phase, notes and actions" and "Apply a template" become folds. The template fold starts open when the week is
  empty, because the banner points to it.
- Each day is one row: `Thu 31 · Tempo · 8 km`, a gym icon if planned, the status badge on the right, and the note
  underneath, cut to one line. Rest days are muted. Today keeps its tint.
- Tap a day for the fields it has now: workout, km, note, gym, swap, and what was recorded. **Today is already open**
  in the current week, including when it is a rest day or the week is empty. Other weeks have no today, so all closed.
- An already-planned day behaves the same as an empty one; nothing is overwritten by opening or closing.

### Activities (and the activity list on the Week page)

- Row: name and km on top; date, time and pace underneath. Strength shows minutes and its tag, or "not tagged", so
  you can spot the ones that need tagging. Extras stay muted.
- Tap for "Counts as", "Counts on", strength focus, heart rate and (manual ones only) delete.

### Races, Templates, Team, Account

- Flat sections and rows. Forms stay open and work as they do now.

## Tests

### `tests/test_stats.py`

- `phase_groups` `open`: current week's group; first future group before the plan; last group after it; exactly one
  open; a phase name that comes back later opens only the right group; no weeks gives no groups.

### `tests/test_routes.py`

- Dashboard: every upcoming race (up to 4) has a line linking to `/races`; a race today says "Today"; a race this week
  is marked and one next week is not; past races are absent.
- Dashboard: the chart switch and both canvases are there; one phase group is open; "Show 3 earlier weeks" is still in
  the page for desktop.
- Week: seven day summaries; in the current week only today's row is open (also when the week is empty), and in any
  other week none are; a planned day shows kind, km and note; an empty week has the template fold
  open; a planned week has it closed.
- Editing a day returns `day-line-<dow>` with the new kind and km, and Rest returns no distance.
- Activities: summary shows name, km and the moved date when there is an override; untagged strength says "not
  tagged", tagged strength shows its tag.
- The week and template tables have the same number of cells per row as before (guards the desktop column rule).

### `tests/test_isolation.py`

No new routes or tables, so the "every route" and "every table" checks already apply. One new case, because the
day-edit reply now carries the day's note:

- Alice and Bob have the same week with different notes. Bob edits a day: the reply has Bob's note, never Alice's, and
  Alice's rows are unchanged. Break the scoping on purpose once and watch it fail.

### Not covered by pytest

Folding, the chart switch and the layout itself. See below.

## Manual check

The live data is on Railway now, so use the local development copy, copied again:
`cp data/dashboard.db /tmp/copy.db && DASHBOARD_DB=/tmp/copy.db SYNC_INTERVAL_MIN=0 uv run uvicorn app.main:app --port 8010`

1. **Before starting the build:** full-page screenshots of every page at 1280 px. Compare at the end: no difference.
2. At 390 px and 360 px, on every page: nothing slides sideways
   (`document.documentElement.scrollWidth === innerWidth`).
3. Dashboard: both races visible without sliding; tap one and Races opens. "This week" looks the same as before.
4. Switch the chart to Cumulative and back: right size, race markers in place. Open and close a phase.
5. Week: today is already open. Change its km and close it: the row and the summary show the new number. Open another
   day and swap it: the page reloads with that day open and today still closed.
6. Activities: tag an untagged strength session, then change "Counts as" on another: the row stays open after the
   reload.
7. Repeat 3 to 5 in dark mode.
8. After pushing `main` (Railway builds from it), the same quick pass on your phone.

Rough targets at 390 px with the same data: Dashboard about 2 to 2.5 screens (now nearly 4), Week about 1.5 to 2
(now 4), Activities about 4 to 5 (now 17).

## Deliberately left out

- Any desktop change.
- Goal time and distance on the phone's race lines.
- Folding the race forms on the Races page: there are only two.
- Dragging or swiping to swap days on the phone: "Swap with…" stays.
- Changes to the bottom tab bar, a home-screen icon or offline use.
- Getting Garmin data to Railway (the laptop push-sync is its own plan).
- New numbers on the dashboard (target paces, load warnings).
