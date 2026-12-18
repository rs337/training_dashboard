"""HTTP behaviour of the plan-editing and activity routes (auth off, throwaway DB)."""

from __future__ import annotations

from app import db
from tests.conftest import add_activity

UID = db.OWNER_ID

WEEK = "2026-11-16"


def rows(sql, *args):
    with db.connect() as conn:
        return conn.execute(sql, args).fetchall()


def day(week, dow):
    return rows("SELECT * FROM plan_days WHERE week_start = ? AND dow = ?", week, dow)[0]


def seed_plan(client, start=WEEK, race_date="2026-12-06"):
    """Start date + one A race -> a three-week plan."""
    client.post("/plan/settings", data={"plan_start": start})
    r = client.post("/races", data={"name": "Test Half", "race_date": race_date, "distance_km": "21.0975", "priority": "A"})
    assert r.status_code == 303


def test_empty_app_renders_every_page(client):
    for path in ("/", "/races", "/activities", "/templates"):
        assert client.get(path).status_code == 200, path


def test_adding_a_race_builds_the_plan_and_fills_race_day(client):
    seed_plan(client)
    assert [r["week_start"] for r in rows("SELECT week_start FROM plan_weeks ORDER BY week_start")] == [
        "2026-11-16", "2026-11-23", "2026-11-30"]
    race_day = day("2026-11-30", 6)
    assert (race_day["kind"], race_day["note"]) == ("race", "Test Half")
    assert client.get("/week/2026-11-30").status_code == 200
    assert client.get("/").status_code == 200


def test_race_validation(client):
    assert client.post("/races", data={"name": "x", "race_date": "not-a-date"}).status_code == 422
    assert client.post("/races/999", data={"name": "x", "race_date": "2027-01-01"}).status_code == 404
    assert client.post("/races/999/delete").status_code == 404


def test_blank_race_name_and_bad_priority_are_cleaned(client):
    client.post("/races", data={"name": "  ", "race_date": "2026-12-06", "priority": "Z"})
    race = rows("SELECT * FROM races")[0]
    assert (race["name"], race["priority"]) == ("Race", "B")


def test_moving_and_deleting_a_race_updates_the_plan(client):
    seed_plan(client)
    race_id = rows("SELECT id FROM races")[0]["id"]
    r = client.post(f"/races/{race_id}", data={"name": "Test Half", "race_date": "2026-12-05", "distance_km": "21.1", "priority": "A"})
    assert r.headers["HX-Refresh"] == "true"
    assert day("2026-11-30", 6)["kind"] == "rest"
    assert day("2026-11-30", 5)["kind"] == "race"
    client.post(f"/races/{race_id}/delete")
    assert day("2026-11-30", 5)["kind"] == "rest"


def test_editing_a_day(client):
    seed_plan(client)
    r = client.post(f"/week/{WEEK}/day/1", data={"kind": "tempo", "distance_km": "12.5", "note": " 3x3km ", "strength_focus": ""})
    assert r.status_code == 200
    d = day(WEEK, 1)
    assert (d["kind"], d["distance_km"], d["note"]) == ("tempo", 12.5, "3x3km")


def test_rest_and_cross_train_force_zero_distance(client):
    seed_plan(client)
    r = client.post(f"/week/{WEEK}/day/2", data={"kind": "rest", "distance_km": "8"})
    assert day(WEEK, 2)["distance_km"] == 0
    assert "distSet" in r.headers["HX-Trigger"]


def test_day_edit_rejects_bad_input(client):
    seed_plan(client)
    assert client.post(f"/week/{WEEK}/day/1", data={"kind": "teleport"}).status_code == 422
    assert client.post(f"/week/{WEEK}/day/9", data={"kind": "easy"}).status_code == 404
    assert client.post("/week/2020-01-06/day/1", data={"kind": "easy"}).status_code == 404


def test_negative_and_garbage_distances_are_sanitised(client):
    seed_plan(client)
    client.post(f"/week/{WEEK}/day/1", data={"kind": "easy", "distance_km": "-5"})
    assert day(WEEK, 1)["distance_km"] == 0
    client.post(f"/week/{WEEK}/day/1", data={"kind": "easy", "distance_km": "abc"})
    assert day(WEEK, 1)["distance_km"] == 0


def test_invalid_strength_focus_is_dropped(client):
    seed_plan(client)
    client.post(f"/week/{WEEK}/day/3", data={"kind": "rest", "strength_focus": "legs"})
    assert day(WEEK, 3)["strength_focus"] == ""
    client.post(f"/week/{WEEK}/day/3", data={"kind": "rest", "strength_focus": "lower"})
    assert day(WEEK, 3)["strength_focus"] == "lower"


def test_week_meta_is_saved(client):
    seed_plan(client)
    assert client.post(f"/week/{WEEK}/meta", data={"phase": " Base ", "notes": "easy week"}).status_code == 204
    wk = rows("SELECT * FROM plan_weeks WHERE week_start = ?", WEEK)[0]
    assert (wk["phase"], wk["notes"]) == ("Base", "easy week")


def test_swap_days(client):
    seed_plan(client)
    client.post(f"/week/{WEEK}/day/0", data={"kind": "easy", "distance_km": "8", "note": "a"})
    client.post(f"/week/{WEEK}/day/4", data={"kind": "long", "distance_km": "20", "note": "b"})
    assert client.post(f"/week/{WEEK}/swap", data={"a": 0, "b": 4}).headers["HX-Refresh"] == "true"
    assert (day(WEEK, 0)["kind"], day(WEEK, 0)["distance_km"], day(WEEK, 0)["note"]) == ("long", 20, "b")
    assert (day(WEEK, 4)["kind"], day(WEEK, 4)["distance_km"], day(WEEK, 4)["note"]) == ("easy", 8, "a")


def test_swap_onto_a_rest_day_moves_the_workout(client):
    seed_plan(client)
    client.post(f"/week/{WEEK}/day/0", data={"kind": "easy", "distance_km": "8"})
    client.post(f"/week/{WEEK}/swap", data={"a": 0, "b": 2})
    assert day(WEEK, 0)["kind"] == "rest" and day(WEEK, 2)["distance_km"] == 8


def test_swap_validation(client):
    seed_plan(client)
    assert client.post(f"/week/{WEEK}/swap", data={"a": 1, "b": 1}).status_code == 422
    assert client.post(f"/week/{WEEK}/swap", data={"a": 1, "b": 7}).status_code == 422
    assert client.post("/week/2020-01-06/swap", data={"a": 1, "b": 2}).status_code == 404


def test_copy_previous_week(client):
    seed_plan(client)
    client.post(f"/week/{WEEK}/day/1", data={"kind": "tempo", "distance_km": "10", "note": "t"})
    client.post(f"/week/{WEEK}/day/5", data={"kind": "long", "distance_km": "18", "strength_focus": "full"})
    assert client.post("/week/2026-11-23/copy-previous").status_code == 200
    d = day("2026-11-23", 5)
    assert (d["kind"], d["distance_km"], d["strength_focus"]) == ("long", 18, "full")
    assert day("2026-11-23", 1)["note"] == "t"


def test_copy_previous_needs_a_previous_week(client):
    seed_plan(client)
    assert client.post(f"/week/{WEEK}/copy-previous").status_code == 404


def test_clear_week(client):
    seed_plan(client)
    client.post(f"/week/{WEEK}/day/1", data={"kind": "easy", "distance_km": "8", "note": "x"})
    client.post(f"/week/{WEEK}/clear")
    assert day(WEEK, 1)["kind"] == "rest" and day(WEEK, 1)["distance_km"] == 0 and day(WEEK, 1)["note"] == ""


# ---- manual activities and overrides ---------------------------------------------------
def test_manual_activity_lifecycle(client):
    seed_plan(client)
    r = client.post(f"/week/{WEEK}/manual", data={"day": "2026-11-18", "kind": "run", "distance_km": "6.5", "minutes": "40", "avg_hr": "150"})
    assert r.headers["HX-Refresh"] == "true"
    act = rows("SELECT * FROM activities")[0]
    assert act["id"] < 0 and act["source"] == "manual" and act["category"] == "run"
    assert act["distance_m"] == 6500 and act["duration_s"] == 2400 and act["avg_hr"] == 150
    client.post(f"/week/{WEEK}/manual", data={"day": "2026-11-19", "kind": "strength"})
    ids = [a["id"] for a in rows("SELECT id FROM activities ORDER BY id")]
    assert len(set(ids)) == 2 and all(i < 0 for i in ids)  # unique negative ids
    assert client.post(f"/activity/{act['id']}/delete").status_code == 200
    assert len(rows("SELECT id FROM activities")) == 1


def test_manual_activity_validation(client):
    seed_plan(client)
    assert client.post(f"/week/{WEEK}/manual", data={"day": "2026-12-25", "kind": "run"}).status_code == 422  # outside week
    assert client.post(f"/week/{WEEK}/manual", data={"day": "2026-11-18", "kind": "swim"}).status_code == 422
    assert client.post(f"/week/{WEEK}/manual", data={"day": "nope", "kind": "run"}).status_code == 422
    assert rows("SELECT id FROM activities") == []


def test_only_manual_activities_can_be_deleted(client, conn):
    add_activity(conn, UID, 123, "2026-11-17")
    assert client.post("/activity/123/delete").status_code == 404
    assert client.post("/activity/-77/delete").status_code == 404
    assert len(rows("SELECT id FROM activities")) == 1


def test_category_override_and_reset(client, conn):
    add_activity(conn, UID, 5, "2026-11-17", "treadmill_running")
    client.post("/activity/5/category", data={"category": "extra"})
    assert rows("SELECT category_override FROM activities WHERE id = 5")[0][0] == "extra"
    client.post("/activity/5/category", data={"category": ""})
    assert rows("SELECT category_override FROM activities WHERE id = 5")[0][0] is None
    client.post("/activity/5/category", data={"category": "bogus"})
    assert rows("SELECT category_override FROM activities WHERE id = 5")[0][0] is None


def test_strength_focus_on_activity(client, conn):
    add_activity(conn, UID, 6, "2026-11-17", "strength_training", km=0)
    assert client.post("/activity/6/focus", data={"focus": "lower"}).status_code == 204
    assert rows("SELECT strength_focus FROM activities WHERE id = 6")[0][0] == "lower"
    client.post("/activity/6/focus", data={"focus": "nonsense"})
    assert rows("SELECT strength_focus FROM activities WHERE id = 6")[0][0] is None


def test_activity_day_override(client, conn):
    add_activity(conn, UID, 7, "2026-11-17")
    client.post("/activity/7/day", data={"day": "2026-11-18"})
    assert rows("SELECT day_override FROM activities WHERE id = 7")[0][0] == "2026-11-18"
    client.post("/activity/7/day", data={"day": "2026-11-17"})  # same as recorded -> no override
    assert rows("SELECT day_override FROM activities WHERE id = 7")[0][0] is None
    assert client.post("/activity/7/day", data={"day": "garbage"}).status_code == 422
    assert client.post("/activity/404/day", data={"day": "2026-11-18"}).status_code == 404


def test_activities_page_filters_by_category(client, conn):
    add_activity(conn, UID, 1, "2026-11-17", "running")
    add_activity(conn, UID, 2, "2026-11-17", "cycling")
    assert client.get("/activities?category=run").status_code == 200
    assert client.get("/activities?category=bogus").status_code == 200


def test_dashboard_and_week_pages_render_with_data(client, conn):
    seed_plan(client)
    client.post(f"/week/{WEEK}/day/1", data={"kind": "easy", "distance_km": "10"})
    add_activity(conn, UID, 1, "2026-11-17", km=10)
    assert client.get("/").status_code == 200
    assert client.get(f"/week/{WEEK}").status_code == 200
    assert client.get("/week/1999-01-04").status_code == 404
    assert client.get("/races").status_code == 200


# ---- dashboard layout ----------------------------------------------------------------------------
def _plan_around_today(client, weeks_before, weeks_after, race=True):
    """A plan that starts `weeks_before` Mondays ago and ends `weeks_after` weeks ahead. Returns this week's Monday."""
    from datetime import date, timedelta

    from app import plan

    this_monday = plan.monday(date.today())
    start = this_monday - timedelta(weeks=weeks_before)
    end_sunday = this_monday + timedelta(weeks=weeks_after, days=6)
    client.post("/plan/settings", data={"plan_start": start.isoformat()})
    if race:
        client.post("/races", data={"name": "Test Marathon (A-race)", "race_date": end_sunday.isoformat(),
                                    "distance_km": "42.2", "priority": "A", "goal_time": "3:29:00"})
    return this_monday


def _plan_today(client, this_monday, note="TODAYNOTE-xyz", kind="tempo", km="8"):
    from datetime import date

    client.post(f"/week/{this_monday.isoformat()}/day/{date.today().weekday()}", data={"kind": kind, "distance_km": km, "note": note})


def test_dashboard_hero_shows_this_week_with_today_marked(client):
    monday = _plan_around_today(client, 1, 2)
    _plan_today(client, monday)
    page = client.get("/").text
    assert 'id="hero"' in page and "This week" in page
    assert page.count('<a class="day-tile') == 7
    assert page.count("day-tile today") == 1
    assert 'id="today-panel"' in page and "TODAYNOTE-xyz" in page  # today's note is shown in full
    assert "Plan this week" not in page  # it has a plan


def test_dashboard_hero_for_an_unplanned_current_week_offers_planning(client):
    _plan_around_today(client, 1, 2)
    page = client.get("/").text
    assert 'id="hero"' in page and "Plan this week" in page and 'href="#fill-weeks"' in page
    assert 'id="today-panel"' not in page


def test_dashboard_hero_says_next_week_before_the_plan_starts(client):
    from datetime import date, timedelta

    from app import plan

    nxt = plan.monday(date.today()) + timedelta(weeks=2)
    client.post("/plan/settings", data={"plan_start": nxt.isoformat()})
    client.post("/races", data={"name": "Later", "race_date": (nxt + timedelta(days=13)).isoformat(), "priority": "A"})
    page = client.get("/").text
    assert 'id="hero"' in page and "Next week" in page and 'id="today-panel"' not in page
    assert "This week" not in page.split('id="hero"')[1].split("</section>")[0]


def test_dashboard_without_a_current_or_future_week_has_no_hero_but_renders(client):
    from datetime import date, timedelta

    from app import plan

    old = plan.monday(date.today()) - timedelta(weeks=6)
    client.post("/plan/settings", data={"plan_start": old.isoformat()})
    client.post("/races", data={"name": "Done", "race_date": (old + timedelta(days=14)).isoformat(), "priority": "A"})
    response = client.get("/")
    assert response.status_code == 200 and 'id="hero"' not in response.text


def test_dashboard_race_strip(client):
    assert "Add a race" in client.get("/").text
    _plan_around_today(client, 0, 3)
    page = client.get("/").text
    assert "Add a race" not in page
    assert 'class="race-chip' in page and "Test Marathon" in page and "3:29:00" in page and "days" in page


def test_dashboard_folds_earlier_weeks_only_when_there_are_some(client):
    _plan_around_today(client, 5, 1)  # 5 finished weeks: 3 are folded
    page = client.get("/").text
    assert "Show 3 earlier weeks" in page and page.count('class="earlier') >= 3


def test_dashboard_does_not_fold_when_two_or_fewer_weeks_are_finished(client):
    _plan_around_today(client, 2, 1)
    page = client.get("/").text
    assert "earlier weeks" not in page and 'id="show-earlier"' not in page


def test_dashboard_groups_weeks_under_phase_headers(client):
    monday = _plan_around_today(client, 1, 2)
    from datetime import timedelta

    client.post(f"/week/{monday.isoformat()}/meta", data={"phase": "Peak block", "notes": ""})
    client.post(f"/week/{(monday + timedelta(weeks=1)).isoformat()}/meta", data={"phase": "Peak block", "notes": ""})
    page = client.get("/").text
    assert page.count('class="phase-head') >= 2
    assert "Peak block" in page


def test_base_layout_keeps_what_other_code_relies_on(client):
    _plan_around_today(client, 1, 2)
    page = client.get("/").text
    assert 'class="tabbar"' in page
    assert 'aria-current="page"' in page  # the active nav link is marked
    assert 'href="/races"' in page and 'href="/templates"' in page
    assert "prefers-color-scheme: dark" in client.get("/static/style.css").text
    assert page.count('name="theme-color"') == 2  # light and dark status bar colours
    monday = _plan_around_today(client, 1, 2)
    week = client.get(f"/week/{monday.isoformat()}").text
    assert 'aria-current="page"' in week


def test_every_page_renders_after_the_restyle(client):
    monday = _plan_around_today(client, 1, 2)
    client.post("/templates", data={"name": "Base week"})
    paths = ["/", "/races", "/activities", "/templates", f"/week/{monday.isoformat()}"]
    paths.append(f"/templates/{rows('SELECT id FROM week_templates')[0]['id']}")
    for path in paths:
        assert client.get(path).status_code == 200, path
    assert "icon" in client.get("/").text  # inline SVG icons replaced the emoji
    assert "🏃" not in client.get("/").text


# ---- week templates ------------------------------------------------------------------------------
def _template_id():
    return rows("SELECT id FROM week_templates")[0]["id"]


def test_templates_pages_render_and_creating_redirects(client):
    seed_plan(client)
    assert client.get("/templates").status_code == 200
    r = client.post("/templates", data={"name": "Base week"})
    assert r.status_code == 303
    tid = _template_id()
    assert r.headers["location"] == f"/templates/{tid}"
    page = client.get(f"/templates/{tid}")
    assert page.status_code == 200 and "Base week" in page.text
    assert client.get("/templates/999").status_code == 404


def test_template_day_autosave_persists_and_rest_forces_zero(client):
    seed_plan(client)
    client.post("/templates", data={"name": "Base week"})
    tid = _template_id()
    r = client.post(f"/templates/{tid}/day/0", data={
        "mode": "set", "kind": "easy", "distance_km": "8", "note": "6-10 km", "strength_focus": "",
    })
    assert r.status_code == 204
    day = rows("SELECT * FROM week_template_days WHERE template_id = ? AND dow = 0", tid)[0]
    assert (day["kind"], day["distance_km"], day["note"]) == ("easy", 8, "6-10 km")
    r = client.post(f"/templates/{tid}/day/1", data={"mode": "set", "kind": "rest", "distance_km": "8"})
    assert r.status_code == 204
    assert rows("SELECT distance_km FROM week_template_days WHERE template_id = ? AND dow = 1", tid)[0][0] == 0
    assert "distSet" in r.headers["HX-Trigger"]
    assert client.post(f"/templates/{tid}/day/0", data={"mode": "set", "kind": "race"}).status_code == 422
    assert client.post("/templates/999/day/0", data={"mode": "set", "kind": "easy"}).status_code == 404


def test_template_preview_and_apply(client):
    seed_plan(client)
    client.post("/templates", data={"name": "Base week"})
    tid = _template_id()
    client.post(f"/templates/{tid}/day/0", data={"mode": "set", "kind": "easy", "distance_km": "8", "note": "6-10 km"})
    client.post(f"/templates/{tid}/day/6", data={"mode": "keep", "kind": "rest", "distance_km": "0"})
    preview = client.get(f"/templates/{tid}/preview", params={"from_week": WEEK, "to_week": WEEK, "scale_pct": "0"})
    assert preview.status_code == 200
    assert "2026-11-16" in preview.text or "16 Nov" in preview.text
    r = client.post(f"/templates/{tid}/apply", data={"from_week": WEEK, "to_week": WEEK, "scale_pct": "0"})
    assert r.headers["HX-Refresh"] == "true"
    monday = day(WEEK, 0)
    assert (monday["kind"], monday["distance_km"], monday["note"]) == ("easy", 8, "6-10 km")


def test_template_preview_rejects_bad_ranges_and_pcts(client):
    seed_plan(client)
    client.post("/templates", data={"name": "Base week"})
    tid = _template_id()
    assert client.get(f"/templates/{tid}/preview", params={
        "from_week": "2026-11-23", "to_week": WEEK, "scale_pct": "0"}).status_code == 422
    assert client.get(f"/templates/{tid}/preview", params={
        "from_week": "2026-11-17", "to_week": WEEK, "scale_pct": "0"}).status_code == 422  # not a Monday
    assert client.get(f"/templates/{tid}/preview", params={
        "from_week": WEEK, "to_week": WEEK, "scale_pct": "80"}).status_code == 422
    assert client.post(f"/templates/{tid}/apply", data={
        "from_week": WEEK, "to_week": WEEK, "scale_pct": "-51"}).status_code == 422


def test_week_page_offers_apply_and_save_as_template(client):
    seed_plan(client)
    client.post("/templates", data={"name": "Base week"})
    text = client.get(f"/week/{WEEK}").text
    assert "Apply template" in text
    assert "Save as template" in text
    r = client.post(f"/week/{WEEK}/save-as-template", data={"name": "From this week"})
    assert r.status_code == 303
    assert r.headers["location"].startswith("/templates/")


def test_duplicate_template_name_is_rejected(client):
    client.post("/templates", data={"name": "Base week"})
    tid = _template_id()
    assert client.post("/templates", data={"name": "Base week"}).status_code == 422
    assert client.post(f"/templates/{tid}/meta", data={"name": "Base week", "notes": ""}).status_code == 204
    client.post("/templates", data={"name": "Other"})
    other = rows("SELECT id FROM week_templates WHERE name = 'Other'")[0]["id"]
    assert client.post(f"/templates/{other}/meta", data={"name": "Base week", "notes": ""}).status_code == 422
