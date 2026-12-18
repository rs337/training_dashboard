# Beautify the dashboard

Make the app look finished without changing how it works. The dashboard gets a new layout. Every other page
picks up the shared look (top bar, cards, tables, buttons, badges, dark mode), but their layouts stay as they are.

## What you'll be able to do

- Open the dashboard and see **this week first**: one card with Monday to Sunday. Each day shows the planned
  session (colour-coded by kind), what Garmin recorded, and a done/short/missed mark. Today is highlighted and its
  note is shown in full. The race countdowns become a slim strip above it.
- See the whole build as **phases** (Base Building, Half Marathon Prep, ...). Each week has a small
  planned-vs-actual bar. Weeks before the last two finished ones are folded away behind "Show N earlier weeks".
- Read the charts more easily: short week labels, the current week highlighted, and the half and the marathon
  marked as vertical lines.
- Use it at night: the app follows the phone's or the Mac's light/dark setting automatically.

## Decisions (agreed 18 Dec 2026)

- **Scope:** dashboard redesign plus the shared look. Week, races, templates, activities, login, join, account and
  team pages are restyled only through shared CSS. Their markup changes only where an emoji is swapped for an icon.
- **Style:** same clean, light style, more polished: clearer hierarchy, more spacing, one accent colour (the
  existing blue), subtle card shadows, tabular numbers.
- **Dark mode:** follows the system setting (`prefers-color-scheme`). No toggle.
- **Dashboard top:** a "this week" hero with today's session; races as a slim strip.
- **Weeks table:** grouped by phase, with progress bars; past weeks collapsed apart from the last 2 finished ones.
- **Charts:** shorter axis labels, current week highlighted, race weeks marked. Status colours on bars: not wanted.
- **Assets:** system font. Inline SVG icons replace the emoji. No new downloads, no build step, no new
  dependencies.

## Built differently from the first draft

- `short_race_name` limit is 20 characters (the draft said 18, which cut its own example "Manchester Marathon").
- On a week page the desktop nav marks "Dashboard" as current (there is no "Week" link on desktop).
- Race labels on the charts stagger onto a second row when they would overlap (phone width).

## Schema

None. No migration, no new table, nothing to back up for this feature.

## Back end (small, pure functions in `app/stats.py`)

The hero needs no new data: `overview["current"]` already carries `days` (plan, runs, run km, day status,
`is_today`). Three additions:

- `overview()["chart"]` gains:
  - `current_index`: the index of the current week, or `None`.
  - `races`: `[{"index", "label", "priority"}]`, one per race whose week is in the plan.
  - `short_labels`: `"W1"`, `"W2"`, ... for the x axis. `labels` stays as it is (tooltips use `titles` anyway).
- `short_race_name(name)`: the name up to the first `" ("`, trimmed, at most 20 characters ("Manchester Marathon
  (A-race)" becomes "Manchester Marathon"). Used for the chart markers and the race strip on phones.
- `phase_groups(weeks, keep_recent=2)`: groups **consecutive** weeks with the same phase. A phase that comes back
  later (Build, Recovery, Build) gives separate groups. Each group has `phase`, `first_no`, `last_no`, `weeks`,
  `planned` (sum of planned km), `actual` (sum of actual km over past and current weeks) and `earlier`
  (true when every week in it is earlier). It also marks each past week with `earlier = True`, except the last
  `keep_recent` finished weeks. Current and future weeks are never earlier. An empty phase name groups as "No
  phase".

`dashboard()` in `app/main.py` passes `groups=stats.phase_groups(weeks)` and `hero` (the current week, else the
next week, else `None`) with a `hero_label` ("This week" / "Next week"). Nothing else changes in `main.py` apart
from the active-nav helper below.

## Shared look (`app/static/style.css`, `app/templates/base.html`)

- **Design tokens** in `:root`: surface, card, line, text, muted, accent, the status colours **and their tinted
  backgrounds** (`--ok-bg`, `--warn-bg`, ...), kind colours (`--k-long`, `--k-race`, `--k-tempo`, `--k-easy`,
  `--k-cross`, `--k-rest`), radius, shadow and a spacing scale. Every hard-coded colour in the stylesheet today
  (`#f1f5f9`, `#eff6ff`, `#dcfce7`, `#fffbeb`, `#fff` on inputs and secondary buttons, the banner colours, the
  kind colours, `#dbeafe` on drag-over) moves onto a token. This is most of the CSS diff, and it is what makes
  dark mode possible.
- **Dark mode:** one `@media (prefers-color-scheme: dark)` block that overrides only the tokens, plus
  `color-scheme: light dark` so native inputs, selects and date pickers turn dark too. Two
  `<meta name="theme-color">` tags (light and dark, with `media=`) so the phone's status bar matches.
- **Top bar:** SVG logo and "Training". Desktop nav links become pills with an **active state** (there is none
  today; the phone tab bar has one). The `path` logic moves to the top of `base.html` so both navs share it.
  Sign out becomes a quiet text button.
- **Controls:** one height for inputs, selects and buttons. Primary, secondary and ghost buttons. A visible
  `:focus-visible` ring for keyboard use. The kind stripe on workout selects stays and uses the kind tokens.
- **Cards and tables:** 12 px radius, soft shadow, roomier padding. Table headers in sentence-case muted text,
  hover on rows, `font-variant-numeric: tabular-nums` on numbers so columns line up. The current week's row is
  tinted (like today's row on the week page).
- **Badges and banners:** same shapes, colours from the tokens, readable in both modes.
- **Icons:** new `app/templates/_icons.html` with an `icon(name, size=20)` macro emitting inline SVG
  (`stroke="currentColor"`, `aria-hidden="true"`). The paths are taken from Lucide, which is ISC-licensed: keep the
  licence line at the top of the file. Names: `logo`, `dashboard`, `calendar`, `templates`, `flag`, `activity`,
  `refresh`, `dumbbell`, `alert`. They replace the tab-bar emoji, the brand 🏃, the ⟳ on the refresh button, the
  🏁 race tags and the ⚠ in the sync banner. The drag handle ⠿, "✓ Done", ✕ and ＋ stay (they're text and they work).
- **Week page fix that comes for free:** the day column no longer wraps "06 Dec" onto two lines (`white-space:
  nowrap` on `td.day` and the date on its own line).

Must keep working (tests rely on these): the text "Refresh from Garmin" (now the button's label and
`aria-label`), `id="sync-status"`, the quiet `fetch("/sync")`, the `/week/<this week>` link in the tab bar, and
`action="/logout"`.

## Dashboard (`app/templates/dashboard.html`)

Desktop order, top to bottom:

1. **Race strip:** one chip per upcoming race (up to 4, as today): priority badge, name, "65 days", date, goal.
   The A-race chip is accented. No races: one chip, "Add a race →".
2. **Hero + side column** (grid: hero about two-thirds, side column one-third):
   - **Hero card** ("This week · W5 · Half Marathon Prep · 14–20 Dec", "Open week →"):
     - A progress line: "7 / 12 km so far" with a bar (`basis_actual / basis_planned`), the status badge, and
       "week plan 30 km". Unplanned week: "7 km run this week · not planned yet" with **Plan this week** and
       **Fill from a template** (links to `#fill-weeks`).
     - **7 day tiles**, Mon to Sun, each a link to the week page: day and date, a kind-coloured top stripe, the kind
       label, planned km, then actual km with the existing day status (done / short / over / missed / extra run).
       Rest days are quiet. A planned or logged gym session shows the dumbbell icon. A race day shows the flag and
       the race colour. Future days are slightly faded. Today has an accent outline.
     - **Today panel** under the tiles: kind, planned km, the full note, gym focus, and any runs logged today
       (km · time · pace). Hidden when the hero is "Next week".
     - Before the plan starts: the hero shows next week, labelled "Next week". After the last plan week (race
       over): no hero; the race strip and the side column move up.
   - **Side column:** "Plan to date" (km to date over planned, a bar, the status badge) and "Next week" (planned km,
     long run, or "Not planned yet · Plan it →"). When the hero is already showing next week, the second card shows
     the week after.
3. **Charts:** the same two charts, side by side.
   - X axis uses `short_labels`, no rotation, Chart.js auto-skip. Tooltip titles stay the long form.
   - Current week: the planned bar gets an accent outline, and a light band is drawn behind the whole column.
   - Race weeks: a dashed vertical line in the priority colour, with the short race name at the top.
   - Both are drawn by one small inline Chart.js plugin (`beforeDatasetsDraw` / `afterDatasetsDraw`) in the page
     script. No plugin download.
   - Colours (bars, lines, grid, ticks) are read from the CSS tokens with `getComputedStyle`. A
     `matchMedia("(prefers-color-scheme: dark)")` change listener destroys and redraws both charts.
4. **Weeks by phase:** one table with one `<tbody>` per phase group. A group header row shows "Base Building · W1–3
   · 48.8 / 59 km". Week rows have Wk, Week of (with the race flag tags as today), a **progress bar** (actual over
   planned, filled in the status colour, capped at the track with a small overflow tick when ahead; future weeks
   show an empty track; unplanned weeks show "not planned · Plan →" instead), planned, actual, vs plan, status,
   long run (act / plan) and gym. Earlier weeks (and fully-earlier group headers) carry `class="earlier"` and are
   hidden until a **"Show N earlier weeks"** button above the table toggles `show-all` on the table (5 lines of
   inline JS). The button only renders when N > 0.
5. **Fill weeks from a template:** the same card and markup (it has tests and HTMX wiring), restyled, keeping
   `id="fill-weeks"`.

Phone (≤ 700 px):

- The race strip scrolls sideways (chips don't wrap). Names use `short_race_name`.
- The hero takes the full width. The 7 tiles become 7 narrow columns (day letter, kind colour dot, planned km,
  status tick) that fit 390 px without scrolling. The today panel carries the detail.
- The side column becomes two half-width cards under the hero (no orphaned card like today).
- Charts stack, with the shorter aspect ratio already used.
- Weeks table: group headers stay. Rows show Wk, week of, bar, "actual / planned", badge. Phase, long run and gym
  are hidden, as today.

## Tests

No new routes and no new tables, so `tests/test_isolation.py` needs no new route cases. The "every route" and
"every table" checks are unaffected. It does get one new case because the hero shows day notes that no page
showed on `/` before.

### `tests/test_stats.py`

- `phase_groups`: consecutive grouping; a phase that comes back later forms a new group; sums of planned and
  actual (future weeks add nothing to actual); `earlier` marks past weeks except the last 2 finished ones; current
  and future weeks never earlier; a group is `earlier` only when all its weeks are; `keep_recent=0` and a plan with
  no past weeks; empty phase name.
- `overview()["chart"]`: `current_index` points at the current week and is `None` before and after the plan;
  `races` has the right index, label and priority, and a race outside the plan weeks is left out; `short_labels`
  are `W<n>`.
- `short_race_name`: with and without brackets, long names truncated, empty string.

### `tests/test_routes.py`

- The dashboard renders the hero with today's tile marked, and today's note, for a planned current week.
- Unplanned current week: "Plan this week" and the `#fill-weeks` link show.
- Before the plan starts the hero says "Next week". After the last week there's no hero, and the page still
  renders (200).
- No races: "Add a race" chip. Races: chip with days to go.
- "Show 3 earlier weeks" appears when there are 5 finished weeks, and not when there are 2.
- Group header text for a two-phase plan.
- The base layout still has "Refresh from Garmin", `sync-status`, the tab bar link to this week, and the active
  nav class on the current page (desktop and tab bar).
- Every page still renders (dashboard, week, races, templates, a template, activities, login, join, account, team)
  after the icon swap. The existing "all pages 200" test covers most of these; extend it if one is missing.

### `tests/test_isolation.py`

- New `test_the_dashboard_hero_only_shows_your_own_week`: give Alice a plan week for today's Monday with a day note
  `ALICE-TODAYNOTE` on today's weekday (same pattern as
  `test_the_phone_tab_bar_only_links_to_your_own_current_week`). Alice's `/` contains it. Bob's `/` does not, and
  Bob's hero is the "not planned" state, not Alice's week.
- Break it on purpose once (e.g. build the hero from an unscoped query in a scratch edit) and watch it fail, as with
  earlier scoping rules.

### By hand

UI behaviour (charts, collapse toggle, dark mode) isn't covered by pytest. See the manual check.

## Manual check (browser, on a copy of the DB)

Run on a copy: `cp data/dashboard.db /tmp/copy.db && DASHBOARD_DB=/tmp/copy.db SYNC_INTERVAL_MIN=0 uv run uvicorn
app.main:app --port 8010`.

1. Desktop, light mode: the race strip shows the half (65 days) and Manchester (A, accented). The hero shows W5 with
   7 km run and "not planned yet", plus both buttons. "Fill from a template" jumps to the card.
2. Charts: labels W1...W22 are readable without rotation, W5 is highlighted, and dashed lines mark the half (W14)
   and the marathon (W22). Hovering still shows the long title; clicking still opens the week.
3. Weeks table: grouped by phase, "Show 2 earlier weeks" (W1–2 hidden, W3–4 visible). Clicking it shows them.
   Bars look right for W1–3 (on track, on track, behind).
4. Switch macOS to dark mode (System Settings > Appearance) without reloading: the page and both charts turn dark,
   and inputs and date pickers are dark too. Check the week, races, templates and activities pages and the login
   page in both modes: nothing unreadable, no white boxes.
5. Phone (or the browser's 390 px device mode): race chips scroll sideways, 7 day tiles fit on one row, two cards
   sit side by side under the hero, the tab bar shows SVG icons with the active one blue. Then on the real phone
   over Tailscale, in both light and dark mode.
6. Week page: the day column no longer wraps; autosave, drag-to-swap and the template buttons still work.

## Deliberately left out

- Layout redesigns of the week, races, templates and activities pages (restyled only). They can follow once this
  look is settled.
- A manual light/dark toggle, a web font, status colours on chart bars.
- New data on the dashboard (target paces, load/ramp warnings, readiness): those are the next features in
  `AGENTS.md` and will slot into the hero and side column later.
- PWA manifest / home-screen icon (the new logo makes this easy later).
- Browser-level automated UI tests.
- Touch drag-to-swap.
