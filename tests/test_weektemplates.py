"""Week templates: create, edit, preview and apply to a range of plan weeks."""

from __future__ import annotations

import sqlite3

import pytest

from app import db, weektemplates
from app.weektemplates import TemplateError

UID = db.OWNER_ID
WEEKS = ["2026-12-14", "2026-12-21", "2026-12-28", "2027-01-04"]


def make_plan(conn, uid=UID, weeks=WEEKS):
    db.set_meta(conn, uid, "plan_start", weeks[0])
    for number, week in enumerate(weeks, 1):
        conn.execute(
            "INSERT INTO plan_weeks(user_id, week_start, week_no, phase, notes) VALUES(?,?,?,?,?)",
            (uid, week, number, "", ""),
        )
        db.blank_days(conn, uid, week)
    conn.commit()


def set_plan_day(conn, week, dow, kind="rest", km=0, note="", focus="", uid=UID):
    conn.execute(
        "UPDATE plan_days SET kind=?, distance_km=?, note=?, strength_focus=? "
        "WHERE user_id=? AND week_start=? AND dow=?",
        (kind, km, note, focus, uid, week, dow),
    )
    conn.commit()


def plan_day(conn, week, dow, uid=UID):
    return dict(conn.execute(
        "SELECT kind, distance_km, note, strength_focus FROM plan_days "
        "WHERE user_id=? AND week_start=? AND dow=?",
        (uid, week, dow),
    ).fetchone())


def dump_plan(conn, uid=UID):
    return [tuple(r) for r in conn.execute(
        "SELECT * FROM plan_days WHERE user_id=? ORDER BY week_start, dow", (uid,)
    )]


def dump_all(conn):
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in tables}


def fill_standard(conn, tid, uid=UID):
    """The 'base week' from the plan: Sunday is keep so existing long runs survive."""
    days = [
        (0, "set", "easy", 8, "6-10 km", ""),
        (1, "set", "rest", 0, "Lower day 1", "lower"),
        (2, "set", "rest", 0, "Upper or rest", "upper"),
        (3, "set", "tempo", 10, "Tempo / speed session", ""),
        (4, "set", "rest", 0, "Lower day 2", "lower"),
        (5, "set", "rest", 0, "", ""),
        (6, "keep", "rest", 0, "", ""),
    ]
    for dow, mode, kind, km, note, focus in days:
        weektemplates.save_template_day(conn, uid, tid, dow, mode, kind, km, note, focus)
    conn.commit()


# ---- creating and editing templates ----------------------------------------------------------
def test_empty_template_has_seven_rest_days_in_set_mode(conn):
    tid = weektemplates.create_template(conn, UID, "Base week")
    days = weektemplates.template_days(conn, UID, tid)
    assert [d["dow"] for d in days] == list(range(7))
    assert all(d["mode"] == "set" and d["kind"] == "rest" and d["distance_km"] == 0 for d in days)
    assert weektemplates.get_template(conn, UID, tid)["name"] == "Base week"


def test_template_from_a_week_copies_days_and_turns_race_days_into_keep(conn):
    make_plan(conn)
    set_plan_day(conn, WEEKS[0], 0, "easy", 8, "6-10 km")
    set_plan_day(conn, WEEKS[0], 1, "rest", 0, "Lower day 1", "lower")
    set_plan_day(conn, WEEKS[0], 6, "race", 21.1, "Half")
    tid = weektemplates.create_template(conn, UID, "From week 1", from_week=WEEKS[0])
    days = {d["dow"]: d for d in weektemplates.template_days(conn, UID, tid)}
    assert (days[0]["kind"], days[0]["distance_km"], days[0]["note"], days[0]["mode"]) == ("easy", 8, "6-10 km", "set")
    assert (days[1]["kind"], days[1]["strength_focus"], days[1]["note"]) == ("rest", "lower", "Lower day 1")
    assert days[6]["mode"] == "keep"


def test_duplicate_rename_and_unique_names(conn):
    tid = weektemplates.create_template(conn, UID, "Base week")
    weektemplates.save_template_day(conn, UID, tid, 0, "set", "easy", 8, "6-10 km", "")
    copy_id = weektemplates.duplicate_template(conn, UID, tid)
    copy = weektemplates.get_template(conn, UID, copy_id)
    assert copy["name"] != "Base week"
    assert weektemplates.template_days(conn, UID, copy_id)[0]["distance_km"] == 8
    weektemplates.rename_template(conn, UID, copy_id, "Recovery week", notes="easy")
    assert weektemplates.get_template(conn, UID, copy_id)["name"] == "Recovery week"
    assert weektemplates.get_template(conn, UID, copy_id)["notes"] == "easy"
    with pytest.raises(TemplateError):
        weektemplates.rename_template(conn, UID, copy_id, "Base week")
    with pytest.raises(TemplateError):
        weektemplates.create_template(conn, UID, "Base week")
    bob = db.create_user(conn, "bob@example.com", "Bob")
    other = weektemplates.create_template(conn, bob, "Base week")  # same name, different user: allowed
    assert weektemplates.get_template(conn, bob, other)["name"] == "Base week"
    assert weektemplates.get_template(conn, UID, other) is None  # Bob's id is invisible to the owner
    assert weektemplates.get_template(conn, bob, tid) is None


def test_save_template_day_validation(conn):
    tid = weektemplates.create_template(conn, UID, "Base week")
    with pytest.raises(TemplateError):
        weektemplates.save_template_day(conn, UID, tid, 0, "set", "teleport", 8, "", "")
    with pytest.raises(TemplateError):
        weektemplates.save_template_day(conn, UID, tid, 0, "set", "race", 21, "", "")
    weektemplates.save_template_day(conn, UID, tid, 1, "set", "rest", 8, "gym", "legs")
    day = weektemplates.template_days(conn, UID, tid)[1]
    assert day["distance_km"] == 0 and day["strength_focus"] == ""  # rest forces 0 km; invalid gym focus cleared
    weektemplates.save_template_day(conn, UID, tid, 2, "set", "cross", 5, "", "upper")
    assert weektemplates.template_days(conn, UID, tid)[2]["distance_km"] == 0
    weektemplates.save_template_day(conn, UID, tid, 3, "keep", "easy", 8, "x", "lower")
    kept = weektemplates.template_days(conn, UID, tid)[3]
    assert kept["mode"] == "keep"


def test_delete_template_removes_its_days(conn):
    tid = weektemplates.create_template(conn, UID, "Base week")
    weektemplates.delete_template(conn, UID, tid)
    assert weektemplates.get_template(conn, UID, tid) is None
    assert conn.execute("SELECT COUNT(*) FROM week_template_days WHERE template_id=?", (tid,)).fetchone()[0] == 0


# ---- scaling ---------------------------------------------------------------------------------
@pytest.mark.parametrize("km, pct, expected", [
    (8, 10, 9.0),
    (8, -30, 5.5),
    (0, 10, 0),
    (0, -50, 0),
    (10, 0, 10.0),
])
def test_scale_km(km, pct, expected):
    assert weektemplates.scale_km(km, pct) == expected


def test_out_of_range_pct_is_rejected(conn):
    make_plan(conn)
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    for pct in (-51, 51, 10.5, "nope"):
        with pytest.raises(TemplateError):
            weektemplates.plan_changes(conn, UID, tid, WEEKS[0], WEEKS[1], pct, set())


# ---- applying --------------------------------------------------------------------------------
def test_apply_to_empty_weeks_writes_set_days_and_leaves_keep_days_alone(conn):
    make_plan(conn)
    set_plan_day(conn, WEEKS[0], 6, "long", 19, "long run")  # existing Sunday long run
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    result = weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[0], 0, set())
    assert result["weeks_touched"] == 1 and result["days_written"] == 6
    monday = plan_day(conn, WEEKS[0], 0)
    assert monday == {"kind": "easy", "distance_km": 8, "note": "6-10 km", "strength_focus": ""}
    tuesday = plan_day(conn, WEEKS[0], 1)
    assert tuesday == {"kind": "rest", "distance_km": 0, "note": "Lower day 1", "strength_focus": "lower"}
    sunday = plan_day(conn, WEEKS[0], 6)
    assert sunday == {"kind": "long", "distance_km": 19, "note": "long run", "strength_focus": ""}


def test_race_days_are_never_written_even_when_the_week_is_ticked(conn):
    make_plan(conn)
    set_plan_day(conn, WEEKS[0], 6, "race", 21.1, "Half")
    tid = weektemplates.create_template(conn, UID, "Race week")
    weektemplates.save_template_day(conn, UID, tid, 6, "set", "easy", 8, "should not land", "")
    weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[0], 0, {WEEKS[0]})
    assert plan_day(conn, WEEKS[0], 6) == {"kind": "race", "distance_km": 21.1, "note": "Half", "strength_focus": ""}


def test_unticked_weeks_fill_only_empty_days_and_gym_only_counts_as_planned(conn):
    make_plan(conn)
    set_plan_day(conn, WEEKS[0], 0, "easy", 5, "already planned")
    set_plan_day(conn, WEEKS[0], 1, "rest", 0, "", "lower")  # gym-only rest day is planned, not empty
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[0], 0, set())
    assert plan_day(conn, WEEKS[0], 0)["note"] == "already planned"
    assert plan_day(conn, WEEKS[0], 0)["distance_km"] == 5
    assert plan_day(conn, WEEKS[0], 1)["strength_focus"] == "lower"
    assert plan_day(conn, WEEKS[0], 1)["note"] == ""  # not overwritten
    assert plan_day(conn, WEEKS[0], 3)["kind"] == "tempo"  # empty day was filled


def test_ticked_weeks_overwrite_every_set_day(conn):
    make_plan(conn)
    set_plan_day(conn, WEEKS[0], 0, "easy", 5, "already planned")
    set_plan_day(conn, WEEKS[0], 6, "long", 19, "long run")
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[0], 0, {WEEKS[0]})
    assert plan_day(conn, WEEKS[0], 0) == {"kind": "easy", "distance_km": 8, "note": "6-10 km", "strength_focus": ""}
    assert plan_day(conn, WEEKS[0], 6)["distance_km"] == 19  # keep day still untouched


def test_weeks_outside_the_range_are_untouched_and_missing_ends_are_skipped(conn):
    make_plan(conn)
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    weektemplates.apply_template(conn, UID, tid, WEEKS[1], WEEKS[2], 0, set())
    assert plan_day(conn, WEEKS[0], 0)["kind"] == "rest"
    assert plan_day(conn, WEEKS[1], 0)["kind"] == "easy"
    assert plan_day(conn, WEEKS[2], 0)["kind"] == "easy"
    assert plan_day(conn, WEEKS[3], 0)["kind"] == "rest"
    # A Monday that is not a plan week at the start of the range is skipped; existing weeks in range still apply.
    weektemplates.apply_template(conn, UID, tid, "2026-12-07", WEEKS[0], 0, set())
    assert plan_day(conn, WEEKS[0], 0)["kind"] == "easy"


def test_from_after_to_raises(conn):
    make_plan(conn)
    tid = weektemplates.create_template(conn, UID, "Base week")
    with pytest.raises(TemplateError):
        weektemplates.plan_changes(conn, UID, tid, WEEKS[2], WEEKS[0], 0, set())


def test_scaling_on_apply_changes_run_km_and_leaves_notes(conn):
    make_plan(conn)
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[0], 10, set())
    monday = plan_day(conn, WEEKS[0], 0)
    assert monday["distance_km"] == 9.0
    assert monday["note"] == "6-10 km"
    weektemplates.apply_template(conn, UID, tid, WEEKS[1], WEEKS[1], -30, set())
    assert plan_day(conn, WEEKS[1], 0)["distance_km"] == 5.5
    assert plan_day(conn, WEEKS[1], 1)["distance_km"] == 0  # rest stays 0


def test_preview_matches_apply_and_writes_nothing(conn):
    make_plan(conn)
    set_plan_day(conn, WEEKS[0], 0, "easy", 5, "already planned")
    set_plan_day(conn, WEEKS[0], 6, "long", 22, "long")
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    before = dump_all(conn)
    preview = weektemplates.plan_changes(conn, UID, tid, WEEKS[0], WEEKS[1], 0, {WEEKS[0]})
    assert dump_all(conn) == before  # preview is read-only
    weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[1], 0, {WEEKS[0]})
    for week in preview:
        for day in week["days"]:
            actual = plan_day(conn, week["week_start"], day["dow"])
            if day["action"] in ("fill", "overwrite"):
                assert actual["kind"] == day["kind"]
                assert actual["distance_km"] == day["distance_km"]
                assert actual["note"] == day["note"]
                assert actual["strength_focus"] == day["strength_focus"]
            else:
                # skipped days keep whatever they had; compare to the pre-apply dump via the preview's 'before'
                assert actual["kind"] == day["before"]["kind"]
                assert actual["distance_km"] == day["before"]["distance_km"]
                assert actual["note"] == day["before"]["note"]


def test_overwrite_ticks_for_weeks_outside_the_range_are_ignored(conn):
    make_plan(conn)
    set_plan_day(conn, WEEKS[0], 0, "easy", 5, "keep me")
    set_plan_day(conn, WEEKS[2], 0, "easy", 5, "outside")
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[1], 0, {WEEKS[2], "2026-01-05"})
    assert plan_day(conn, WEEKS[0], 0)["note"] == "keep me"  # WEEKS[0] was not ticked
    assert plan_day(conn, WEEKS[2], 0)["note"] == "outside"


def test_apply_does_not_touch_another_users_weeks(conn):
    make_plan(conn)
    bob = db.create_user(conn, "bob@example.com", "Bob")
    make_plan(conn, bob)
    set_plan_day(conn, WEEKS[0], 0, "tempo", 12, "BOB-DAY", uid=bob)
    tid = weektemplates.create_template(conn, UID, "Base week")
    fill_standard(conn, tid)
    weektemplates.apply_template(conn, UID, tid, WEEKS[0], WEEKS[0], 0, {WEEKS[0]})
    assert plan_day(conn, WEEKS[0], 0, uid=bob)["note"] == "BOB-DAY"
    assert plan_day(conn, WEEKS[0], 0)["kind"] == "easy"


def test_day_row_cannot_point_at_another_users_template(conn):
    tid = weektemplates.create_template(conn, UID, "Base week")
    bob = db.create_user(conn, "bob@example.com", "Bob")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO week_template_days(user_id, template_id, dow) VALUES(?,?,0)",
            (bob, tid),
        )
