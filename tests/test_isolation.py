"""Cross-user isolation: one user must never see or change another user's data.

Written before the multi-user code. Alice is the original account (user 1); Bob is a second user. Every row of
Alice's carries the text ALICE-..., every row of Bob's BOB-..., so a leak shows up as a string in a page.

Bob's weeks and Alice's weeks overlap on purpose in `twin_world` (same week dates, same Garmin activity id, same
manual-activity id) to prove the keys really are per-user.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import auth, db, garmin, main, stats
from tests.conftest import add_activity, connect_garmin
from tests.test_db_and_sync import FakeGarmin, garmin_activity

PASSWORD = "isolation-test-password"
DATA_TABLES = ("races", "plan_weeks", "plan_days", "activities", "user_meta", "week_templates", "week_template_days")
GLOBAL_TABLES = {"users", "coach_athlete", "invites"}  # not owned by one user (their access rules are tested below)

ALICE_WEEKS = ["2026-11-16", "2026-11-23", "2026-11-30"]
BOB_WEEKS = ["2026-12-07", "2026-12-14", "2026-12-21"]


# ---- helpers ----------------------------------------------------------------------------
def seed(conn, uid, who, weeks, race_date, activity_id, shared_id=None):
    """Give a user a race, three planned weeks, a week note, two activities and a manual one, all tagged `who`."""
    race_id = conn.execute(
        "INSERT INTO races(user_id, name, race_date, distance_km, priority, notes) VALUES(?,?,?,?,?,?)",
        (uid, f"{who}-RACE", race_date, 21.0975, "A", f"{who}-RACE-NOTES"),
    ).lastrowid
    db.set_meta(conn, uid, "plan_start", weeks[0])
    for number, week in enumerate(weeks, 1):
        conn.execute(
            "INSERT INTO plan_weeks(user_id, week_start, week_no, phase, notes) VALUES(?,?,?,?,?)",
            (uid, week, number, f"{who}-PHASE", f"{who}-WEEKNOTE"),
        )
        db.blank_days(conn, uid, week)
    conn.execute(
        "UPDATE plan_days SET kind='easy', distance_km=8, note=? WHERE user_id=? AND week_start=? AND dow=1",
        (f"{who}-DAYNOTE", uid, weeks[0]),
    )
    add_activity(conn, uid, activity_id, weeks[0], km=10, name=f"{who}-RUN")
    add_activity(conn, uid, activity_id + 1, weeks[0], "strength_training", km=0, name=f"{who}-GYM")
    add_activity(conn, uid, -1, weeks[0], km=5, name=f"{who}-MANUAL")
    if shared_id:
        add_activity(conn, uid, shared_id, weeks[0], km=6, name=f"{who}-SHARED")
    db.set_meta(conn, uid, "last_sync_at", "2026-11-21 08:00")
    tid = conn.execute(
        "INSERT INTO week_templates(user_id, name, notes) VALUES(?,?,?)",
        (uid, f"{who}-TPL", f"{who}-TPLNOTE"),
    ).lastrowid
    for dow in range(7):
        conn.execute(
            "INSERT INTO week_template_days(user_id, template_id, dow, mode, kind, distance_km, note, strength_focus) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (uid, tid, dow, "keep" if dow == 6 else "set", "easy" if dow == 0 else "rest",
             8 if dow == 0 else 0, f"{who}-TPLNOTE" if dow == 0 else "", ""),
        )
    conn.commit()
    return race_id


def dump(conn, uid) -> dict:
    """Everything one user owns, as plain tuples, to compare before and after."""
    return {
        t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} WHERE user_id = ? ORDER BY rowid", (uid,))]
        for t in DATA_TABLES
    }


def client_for(uid) -> TestClient:
    c = TestClient(main.app, follow_redirects=False)
    c.cookies.set(auth.COOKIE, auth.make_token(uid))
    return c


@pytest.fixture
def secured(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", PASSWORD)


@pytest.fixture
def world(tmp_db, secured):
    """Alice (user 1) and Bob (user 2) with separate data, plus a logged-in client for each."""
    with TestClient(main.app):  # runs startup: creates the schema and the owner account
        pass
    with db.connect() as conn:
        alice = db.OWNER_ID
        bob = db.create_user(conn, "bob@example.com", "Bob")
        a_race = seed(conn, alice, "ALICE", ALICE_WEEKS, "2026-12-06", 1001)
        b_race = seed(conn, bob, "BOB", BOB_WEEKS, "2026-12-27", 2001)
    with client_for(alice) as a_client, client_for(bob) as b_client:
        yield SimpleNamespace(
            alice=alice, bob=bob, a_race=a_race, b_race=b_race,
            clients={"ALICE": a_client, "BOB": b_client}, a_client=a_client, b_client=b_client,
        )


@pytest.fixture
def twin_world(tmp_db, secured):
    """Both users own the same week dates, the same Garmin activity id (5000) and the same manual id (-1)."""
    with TestClient(main.app):
        pass
    with db.connect() as conn:
        alice = db.OWNER_ID
        bob = db.create_user(conn, "bob@example.com", "Bob")
        a_race = seed(conn, alice, "ALICE", ALICE_WEEKS, "2026-12-06", 1001, shared_id=5000)
        b_race = seed(conn, bob, "BOB", ALICE_WEEKS, "2026-12-06", 2001, shared_id=5000)
    with client_for(alice) as a_client, client_for(bob) as b_client:
        yield SimpleNamespace(
            alice=alice, bob=bob, a_race=a_race, b_race=b_race, a_client=a_client, b_client=b_client,
        )


def template_id(uid):
    with db.connect() as conn:
        return conn.execute("SELECT id FROM week_templates WHERE user_id = ?", (uid,)).fetchone()[0]


def write_routes(week, race_id, activity_id, manual_id, template_id_):
    """Every state-changing route, aimed at the given objects."""
    return [
        (f"/races/{race_id}", {"name": "HACKED", "race_date": "2027-03-01", "priority": "A"}),
        (f"/races/{race_id}/delete", {}),
        (f"/week/{week}/meta", {"phase": "HACKED", "notes": "HACKED"}),
        (f"/week/{week}/day/1", {"kind": "long", "distance_km": "30", "note": "HACKED"}),
        (f"/week/{week}/day/0", {"kind": "tempo", "distance_km": "9", "note": "HACKED"}),
        (f"/week/{week}/swap", {"a": 0, "b": 1}),
        (f"/week/{week}/copy-previous", {}),
        (f"/week/{week}/clear", {}),
        (f"/week/{week}/manual", {"day": week, "kind": "run", "distance_km": "99", "name": "HACKED"}),
        (f"/activity/{activity_id}/focus", {"focus": "upper"}),
        (f"/activity/{activity_id}/category", {"category": "extra"}),
        (f"/activity/{activity_id}/day", {"day": "2026-11-20"}),
        (f"/activity/{activity_id}/delete", {}),
        (f"/activity/{manual_id}/delete", {}),
        (f"/activity/{manual_id}/category", {"category": "extra"}),
        ("/templates", {"name": "HACKED-TPL"}),
        (f"/templates/{template_id_}/meta", {"name": "HACKED", "notes": "HACKED"}),
        (f"/templates/{template_id_}/day/0", {"mode": "set", "kind": "long", "distance_km": "30", "note": "HACKED"}),
        (f"/templates/{template_id_}/duplicate", {}),
        (f"/templates/{template_id_}/delete", {}),
        (f"/templates/{template_id_}/apply", {
            "from_week": week, "to_week": week, "scale_pct": "0", "overwrite": week,
        }),
        (f"/week/{week}/save-as-template", {"name": "HACKED-FROM-WEEK"}),
    ]


# ---- the schema itself ----------------------------------------------------------------------
def test_every_table_belongs_to_a_user_or_is_explicitly_global(conn):
    """A table added later without user_id fails here instead of silently leaking."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    assert set(DATA_TABLES) <= set(tables)
    for table in tables:
        if table not in GLOBAL_TABLES:
            assert "user_id" in db._columns(conn, table), f"{table} has no user_id column"


@pytest.mark.parametrize("table", ["plan_weeks", "plan_days", "activities", "user_meta", "week_template_days"])
def test_primary_keys_include_the_user(conn, table):
    keys = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})") if r["pk"]]
    assert "user_id" in keys


def test_a_template_day_cannot_point_at_another_users_template(conn):
    import sqlite3

    bob = db.create_user(conn, "bob@example.com", "Bob")
    alice_tpl = conn.execute(
        "INSERT INTO week_templates(user_id, name) VALUES(?, 'ALICE-TPL')", (db.OWNER_ID,)
    ).lastrowid
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO week_template_days(user_id, template_id, dow) VALUES(?,?,0)", (bob, alice_tpl)
        )


def test_data_rows_cannot_exist_without_a_user(conn):
    """No DEFAULT user_id: forgetting it is an error, never 'it went to user 1'."""
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO races(name, race_date) VALUES('x', '2027-01-01')")
    with pytest.raises(sqlite3.IntegrityError):  # and the user has to exist
        conn.execute("INSERT INTO races(user_id, name, race_date) VALUES(99, 'x', '2027-01-01')")


def test_deleting_a_user_deletes_all_their_data_and_nobody_elses(conn):
    bob = db.create_user(conn, "bob@example.com", "Bob")
    seed(conn, db.OWNER_ID, "ALICE", ALICE_WEEKS, "2026-12-06", 1001)
    seed(conn, bob, "BOB", BOB_WEEKS, "2026-12-27", 2001)
    alice_before = dump(conn, db.OWNER_ID)
    conn.execute("DELETE FROM users WHERE id = ?", (bob,))
    conn.commit()
    assert all(rows == [] for rows in dump(conn, bob).values())
    assert dump(conn, db.OWNER_ID) == alice_before


# ---- reading ---------------------------------------------------------------------------------
@pytest.mark.parametrize("viewer, other", [("ALICE", "BOB"), ("BOB", "ALICE")])
def test_pages_never_contain_the_other_users_data(world, viewer, other):
    client = world.clients[viewer]
    own_weeks = ALICE_WEEKS if viewer == "ALICE" else BOB_WEEKS
    other_weeks = BOB_WEEKS if viewer == "ALICE" else ALICE_WEEKS
    paths = ["/", "/races", "/activities", "/activities?category=run", "/activities?category=strength", "/templates", "/help", "/account"]
    paths += [f"/week/{w}" for w in own_weeks]
    own_tpl = template_id(world.alice if viewer == "ALICE" else world.bob)
    paths.append(f"/templates/{own_tpl}")
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, path
        assert other not in r.text, f"{viewer} saw {other}'s data on {path}"
    assert viewer in client.get("/races").text and viewer in client.get(f"/week/{own_weeks[0]}").text
    assert viewer in client.get("/templates").text
    for week in other_weeks:  # a week that only the other user has does not exist for you
        assert client.get(f"/week/{week}").status_code == 404
    other_tpl = template_id(world.bob if viewer == "ALICE" else world.alice)
    assert client.get(f"/templates/{other_tpl}").status_code == 404
    assert client.get(
        f"/templates/{other_tpl}/preview",
        params={"from_week": own_weeks[0], "to_week": own_weeks[-1], "scale_pct": "0"},
    ).status_code == 404


def test_overlapping_weeks_show_only_your_own_rows(twin_world):
    for client, mine, theirs in ((twin_world.a_client, "ALICE", "BOB"), (twin_world.b_client, "BOB", "ALICE")):
        for path in ("/", f"/week/{ALICE_WEEKS[0]}", "/activities", "/races", "/templates"):
            text = client.get(path).text
            assert mine in text and theirs not in text, path


def test_stats_are_computed_from_one_users_rows_only(world):
    with db.connect() as conn:
        for uid, who, other, weeks in ((world.alice, "ALICE", "BOB", ALICE_WEEKS), (world.bob, "BOB", "ALICE", BOB_WEEKS)):
            built = stats.build_weeks(conn, uid)
            assert [w["week_start"] for w in built] == weeks
            names = [a["name"] for w in built for a in w["activities"]]
            assert names and all(n.startswith(who) for n in names), names
            assert not any(other in str(w["races"]) + w["phase"] + w["notes"] for w in built)


def test_preview_of_your_template_over_someone_elses_weeks_lists_none_of_their_data(world):
    bob_tpl = template_id(world.bob)
    r = world.b_client.get(
        f"/templates/{bob_tpl}/preview",
        params={"from_week": ALICE_WEEKS[0], "to_week": ALICE_WEEKS[-1], "scale_pct": "0"},
    )
    assert r.status_code == 200
    assert "ALICE" not in r.text


def test_a_linked_coach_gets_nothing_from_the_link_alone(world):
    """Coach access comes later, behind an explicit permission check. A coach_athlete row alone grants nothing."""
    with db.connect() as conn:
        conn.execute("INSERT INTO coach_athlete(coach_id, athlete_id) VALUES(?, ?)", (world.bob, world.alice))
    for path in ("/", "/races", "/activities", f"/week/{ALICE_WEEKS[0]}", "/templates"):
        r = world.b_client.get(path)
        assert "ALICE" not in r.text, path
    alice_tpl = template_id(world.alice)
    assert world.b_client.get(f"/templates/{alice_tpl}").status_code == 404
    assert world.b_client.get(
        f"/templates/{alice_tpl}/preview",
        params={"from_week": ALICE_WEEKS[0], "to_week": ALICE_WEEKS[0], "scale_pct": "0"},
    ).status_code == 404


def test_with_login_off_the_app_belongs_to_the_owner_only(tmp_db, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    with TestClient(main.app):
        pass
    with db.connect() as conn:
        bob = db.create_user(conn, "bob@example.com", "Bob")
        seed(conn, db.OWNER_ID, "ALICE", ALICE_WEEKS, "2026-12-06", 1001)
        seed(conn, bob, "BOB", BOB_WEEKS, "2026-12-27", 2001)
    with TestClient(main.app) as client:
        text = client.get("/races").text + client.get("/activities").text
        assert "ALICE" in text and "BOB" not in text


# ---- writing ----------------------------------------------------------------------------------
def test_bob_cannot_change_alices_data_through_any_route(world):
    manual_only_alice = -2
    with db.connect() as conn:
        add_activity(conn, world.alice, manual_only_alice, ALICE_WEEKS[0], km=3, name="ALICE-MANUAL-2")
        before = dump(conn, world.alice)
    for path, data in write_routes(ALICE_WEEKS[0], world.a_race, 1001, manual_only_alice, template_id(world.alice)):
        r = world.b_client.post(path, data=data)
        assert r.status_code < 500, (path, r.status_code)
    with db.connect() as conn:
        assert dump(conn, world.alice) == before


def test_foreign_ids_are_not_found_not_silently_ignored(world):
    """Where the route looks something up, someone else's id is a 404, exactly like an id that doesn't exist."""
    c = world.b_client
    assert c.post(f"/races/{world.a_race}", data={"name": "x", "race_date": "2027-01-01"}).status_code == 404
    assert c.post(f"/races/{world.a_race}/delete").status_code == 404
    assert c.post(f"/week/{ALICE_WEEKS[0]}/day/1", data={"kind": "easy"}).status_code == 404
    assert c.post(f"/week/{ALICE_WEEKS[0]}/swap", data={"a": 0, "b": 1}).status_code == 404
    assert c.post(f"/week/{ALICE_WEEKS[1]}/copy-previous").status_code == 404
    assert c.post("/activity/1001/day", data={"day": "2026-11-20"}).status_code == 404
    assert c.post("/activity/1001/delete").status_code == 404
    alice_tpl = template_id(world.alice)
    assert c.get(f"/templates/{alice_tpl}").status_code == 404
    assert c.get(
        f"/templates/{alice_tpl}/preview",
        params={"from_week": ALICE_WEEKS[0], "to_week": ALICE_WEEKS[-1], "scale_pct": "0"},
    ).status_code == 404
    assert c.post(f"/templates/{alice_tpl}/meta", data={"name": "x", "notes": ""}).status_code == 404
    assert c.post(f"/templates/{alice_tpl}/day/0", data={"mode": "set", "kind": "easy"}).status_code == 404
    assert c.post(f"/templates/{alice_tpl}/duplicate").status_code == 404
    assert c.post(f"/templates/{alice_tpl}/delete").status_code == 404
    assert c.post(
        f"/templates/{alice_tpl}/apply",
        data={"from_week": BOB_WEEKS[0], "to_week": BOB_WEEKS[0], "scale_pct": "0"},
    ).status_code == 404
    assert c.post(f"/week/{ALICE_WEEKS[0]}/save-as-template", data={"name": "stolen"}).status_code == 404


def test_bob_editing_the_same_weeks_and_ids_never_touches_alice(twin_world):
    """Same week dates, same Garmin id 5000, same manual id -1: Bob's edits land on Bob's rows only."""
    with db.connect() as conn:
        before = dump(conn, twin_world.alice)
    for path, data in write_routes(ALICE_WEEKS[0], twin_world.b_race, 5000, -1, template_id(twin_world.bob)):
        r = twin_world.b_client.post(path, data=data)
        assert r.status_code < 500, (path, r.status_code)
    with db.connect() as conn:
        assert dump(conn, twin_world.alice) == before
        assert dump(conn, twin_world.bob) != {t: [] for t in DATA_TABLES}  # Bob still has (his own, edited) data


def test_bobs_edits_do_take_effect_on_bobs_rows(twin_world):
    """Guard against 'scoped' meaning 'does nothing': the same edits must work for the owner of the row."""
    with db.connect() as conn:
        before = dump(conn, twin_world.bob)
    twin_world.b_client.post(f"/week/{ALICE_WEEKS[0]}/day/0", data={"kind": "tempo", "distance_km": "9", "note": "mine"})
    twin_world.b_client.post("/activity/5000/category", data={"category": "extra"})
    twin_world.b_client.post("/activity/-1/delete")
    with db.connect() as conn:
        after = dump(conn, twin_world.bob)
        assert after != before
        assert conn.execute(
            "SELECT note FROM plan_days WHERE user_id=? AND week_start=? AND dow=0", (twin_world.bob, ALICE_WEEKS[0])
        ).fetchone()[0] == "mine"
        assert conn.execute("SELECT category_override FROM activities WHERE user_id=? AND id=5000", (twin_world.bob,)).fetchone()[0] == "extra"
        assert conn.execute("SELECT COUNT(*) FROM activities WHERE user_id=? AND id=-1", (twin_world.bob,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM activities WHERE user_id=? AND id=-1", (twin_world.alice,)).fetchone()[0] == 1
    bob_tpl = template_id(twin_world.bob)
    twin_world.b_client.post(f"/templates/{bob_tpl}/day/0", data={
        "mode": "set", "kind": "tempo", "distance_km": "11", "note": "BOB-EDIT",
    })
    with db.connect() as conn:
        assert conn.execute(
            "SELECT note FROM week_template_days WHERE user_id=? AND template_id=? AND dow=0",
            (twin_world.bob, bob_tpl),
        ).fetchone()[0] == "BOB-EDIT"
        assert conn.execute(
            "SELECT note FROM week_template_days WHERE user_id=? AND dow=0", (twin_world.alice,)
        ).fetchone()[0] == "ALICE-TPLNOTE"


def test_creating_races_and_plans_belongs_to_the_creator(world):
    with db.connect() as conn:
        before = dump(conn, world.alice)
    world.b_client.post("/plan/settings", data={"plan_start": "2026-11-16"})  # Alice's start date, Bob's account
    world.b_client.post("/races", data={"name": "BOB-NEW", "race_date": "2026-12-06", "distance_km": "10", "priority": "A"})
    world.b_client.post(f"/week/{BOB_WEEKS[0]}/manual", data={"day": BOB_WEEKS[0], "kind": "run", "distance_km": "4"})
    with db.connect() as conn:
        assert dump(conn, world.alice) == before
        assert conn.execute("SELECT COUNT(*) FROM races WHERE name = 'BOB-NEW' AND user_id = ?", (world.bob,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM races WHERE name = 'BOB-NEW' AND user_id = ?", (world.alice,)).fetchone()[0] == 0


def test_manual_activity_ids_are_per_user(twin_world):
    with db.connect() as conn:
        add_activity(conn, twin_world.alice, -5, ALICE_WEEKS[0], km=1, name="ALICE-MANUAL-5")  # Alice's counter is ahead
    twin_world.b_client.post(f"/week/{ALICE_WEEKS[0]}/manual", data={"day": ALICE_WEEKS[0], "kind": "run"})
    with db.connect() as conn:
        ids = lambda uid: sorted(r[0] for r in conn.execute("SELECT id FROM activities WHERE user_id=? AND id<0", (uid,)))
        assert ids(twin_world.alice) == [-5, -1]
        assert ids(twin_world.bob) == [-2, -1]  # continues from Bob's own -1, not from Alice's -5


def test_copy_previous_week_copies_your_own_days_and_changes_only_your_week(twin_world):
    """Both users have the same weeks with different workouts: Bob's copy must use Bob's rows and write Bob's rows."""
    with db.connect() as conn:
        for uid in (twin_world.alice, twin_world.bob):  # week 2 starts empty for both
            conn.execute("UPDATE plan_days SET kind='rest', distance_km=0, note='' WHERE user_id=? AND week_start=?", (uid, ALICE_WEEKS[1]))
        conn.execute(  # Bob's Tuesday differs from Alice's in every copied field
            "UPDATE plan_days SET kind='tempo', distance_km=12, strength_focus='lower' "
            "WHERE user_id=? AND week_start=? AND dow=1",
            (twin_world.bob, ALICE_WEEKS[0]),
        )
        before = dump(conn, twin_world.alice)
    assert twin_world.b_client.post(f"/week/{ALICE_WEEKS[1]}/copy-previous").status_code == 200
    with db.connect() as conn:
        assert dump(conn, twin_world.alice) == before
        tuesday = lambda uid: tuple(conn.execute(
            "SELECT kind, distance_km, note, strength_focus FROM plan_days WHERE user_id=? AND week_start=? AND dow=1",
            (uid, ALICE_WEEKS[1]),
        ).fetchone())
        assert tuesday(twin_world.bob) == ("tempo", 12, "BOB-DAYNOTE", "lower")
        assert tuesday(twin_world.alice) == ("rest", 0, "", "")


def test_bob_applying_his_template_changes_only_bobs_plan_days(twin_world):
    bob_tpl = template_id(twin_world.bob)
    with db.connect() as conn:
        before = dump(conn, twin_world.alice)
        bob_before = dump(conn, twin_world.bob)
    r = twin_world.b_client.post(
        f"/templates/{bob_tpl}/apply",
        data={"from_week": ALICE_WEEKS[0], "to_week": ALICE_WEEKS[0], "scale_pct": "0", "overwrite": ALICE_WEEKS[0]},
    )
    assert r.status_code == 200
    with db.connect() as conn:
        assert dump(conn, twin_world.alice) == before
        assert dump(conn, twin_world.bob) != bob_before
    alice_tpl = template_id(twin_world.alice)
    with db.connect() as conn:
        bob_mid = dump(conn, twin_world.bob)
    r = twin_world.b_client.post(
        f"/templates/{alice_tpl}/apply",
        data={"from_week": ALICE_WEEKS[0], "to_week": ALICE_WEEKS[0], "scale_pct": "0", "overwrite": ALICE_WEEKS[0]},
    )
    assert r.status_code == 404
    with db.connect() as conn:
        assert dump(conn, twin_world.bob) == bob_mid
        assert dump(conn, twin_world.alice) == before


def test_the_phone_tab_bar_only_links_to_your_own_current_week(world):
    """Alice has a plan for this week and Bob has none: Bob's pages must not link to a week that isn't his."""
    from datetime import date

    from app import plan

    this_week = plan.monday(date.today()).isoformat()
    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO plan_weeks(user_id, week_start, week_no) VALUES(?, ?, 9)", (world.alice, this_week))
        conn.execute("DELETE FROM plan_days WHERE user_id = ? AND week_start = ?", (world.bob, this_week))  # whatever today is
        conn.execute("DELETE FROM plan_weeks WHERE user_id = ? AND week_start = ?", (world.bob, this_week))
    assert f"/week/{this_week}" in world.a_client.get("/").text
    assert f"/week/{this_week}" not in world.b_client.get("/").text


def test_the_dashboard_hero_only_shows_your_own_week(world):
    """The hero prints today's session note. Alice's note must never appear in Bob's hero, and the reverse."""
    from datetime import date

    from app import plan

    this_week = plan.monday(date.today()).isoformat()
    today_dow = date.today().weekday()
    with db.connect() as conn:
        for uid in (world.alice, world.bob):
            conn.execute("DELETE FROM plan_days WHERE user_id = ? AND week_start = ?", (uid, this_week))
            conn.execute("DELETE FROM plan_weeks WHERE user_id = ? AND week_start = ?", (uid, this_week))
        conn.execute("INSERT INTO plan_weeks(user_id, week_start, week_no, phase) VALUES(?, ?, 9, 'ALICE-HERO-PHASE')", (world.alice, this_week))
        db.blank_days(conn, world.alice, this_week)
        conn.execute(
            "UPDATE plan_days SET kind = 'tempo', distance_km = 8, note = 'ALICE-TODAYNOTE' WHERE user_id = ? AND week_start = ? AND dow = ?",
            (world.alice, this_week, today_dow),
        )
        conn.commit()
    alice, bob = world.a_client.get("/").text, world.b_client.get("/").text
    assert "ALICE-TODAYNOTE" in alice and "ALICE-HERO-PHASE" in alice and 'id="today-panel"' in alice
    assert "ALICE-TODAYNOTE" not in bob and "ALICE-HERO-PHASE" not in bob
    assert f'href="/week/{this_week}"' not in bob  # Bob has no plan for this week: no hero tile links to it
    # and Bob's own plan shows up for Bob only
    with db.connect() as conn:
        conn.execute("INSERT INTO plan_weeks(user_id, week_start, week_no, phase) VALUES(?, ?, 4, 'BOB-HERO-PHASE')", (world.bob, this_week))
        db.blank_days(conn, world.bob, this_week)
        conn.execute(
            "UPDATE plan_days SET kind = 'easy', distance_km = 5, note = 'BOB-TODAYNOTE' WHERE user_id = ? AND week_start = ? AND dow = ?",
            (world.bob, this_week, today_dow),
        )
        conn.commit()
    alice, bob = world.a_client.get("/").text, world.b_client.get("/").text
    assert "BOB-TODAYNOTE" in bob and "BOB-TODAYNOTE" not in alice and "BOB-HERO-PHASE" not in alice
    assert "ALICE-TODAYNOTE" not in bob


# ---- Garmin sync -------------------------------------------------------------------------------
def test_syncing_one_user_writes_only_that_users_rows(world):
    with db.connect() as conn:
        before = dump(conn, world.alice)
        garmin.sync(conn, world.bob, FakeGarmin([garmin_activity(7777, BOB_WEEKS[0])]))
        conn.commit()
        assert dump(conn, world.alice) == before
        assert conn.execute("SELECT COUNT(*) FROM activities WHERE id = 7777 AND user_id = ?", (world.bob,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM activities WHERE id = 7777 AND user_id = ?", (world.alice,)).fetchone()[0] == 0
        assert db.get_meta(conn, world.alice, "last_sync_at") == "2026-11-21 08:00"  # Bob's sync did not touch it


def test_the_same_garmin_activity_id_can_exist_for_two_users(world):
    with db.connect() as conn:
        garmin.sync(conn, world.alice, FakeGarmin([garmin_activity(9, ALICE_WEEKS[0], km=10)]))
        garmin.sync(conn, world.bob, FakeGarmin([garmin_activity(9, ALICE_WEEKS[0], km=3)]))
        rows = {r["user_id"]: r["distance_m"] for r in conn.execute("SELECT * FROM activities WHERE id = 9")}
    assert rows == {world.alice: 10000, world.bob: 3000}


def test_sync_window_is_tracked_per_user(world):
    with db.connect() as conn:
        db.set_meta(conn, world.alice, "last_sync_date", "2026-11-10")
        api = FakeGarmin([])
        garmin.sync(conn, world.bob, api)  # Bob has never synced: must not inherit Alice's window
    assert api.calls[0][0] != "2026-11-03"


def test_only_the_owner_has_the_cached_garmin_login(tmp_path, monkeypatch, conn):
    """The cached tokens are the owner's Garmin account. Nobody else's sync may ever use them."""
    monkeypatch.setattr(garmin, "TOKEN_DIR", tmp_path / "garmin")
    (tmp_path / "garmin").mkdir()
    (tmp_path / "garmin" / "tokens.json").write_text("{}")
    used = []

    class FakeLogin:
        def login(self, path):
            used.append(path)

    monkeypatch.setattr(garmin, "Garmin", FakeLogin)
    bob = db.create_user(conn, "bob@example.com", "Bob")
    garmin.client_from_cache(db.OWNER_ID)
    assert used == [str(tmp_path / "garmin")]
    with pytest.raises(garmin.GarminAuthError):
        garmin.client_from_cache(bob)
    assert used == [str(tmp_path / "garmin")]  # no login attempt was made for Bob at all
    assert garmin.token_dir(bob) != garmin.token_dir(db.OWNER_ID)


def test_bobs_refresh_button_cannot_pull_alices_garmin_data(world, monkeypatch):
    seen = []

    def fake_client(uid):
        seen.append(uid)
        if uid != world.alice:
            raise garmin.GarminAuthError("Garmin is not connected for this account.")
        return FakeGarmin([garmin_activity(31337, ALICE_WEEKS[0])])

    monkeypatch.setattr(garmin, "client_from_cache", fake_client)
    r = world.b_client.post("/refresh")
    assert "not connected" in r.text
    r = world.b_client.post("/sync")
    assert r.json()["ok"] is False
    assert seen == [world.bob, world.bob]  # the route used Bob's id, not the owner's
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM activities WHERE id = 31337").fetchone()[0] == 0
        assert "not connected" in db.get_meta(conn, world.bob, "last_sync_error")
        assert db.get_meta(conn, world.alice, "last_sync_error") in (None, "")  # Alice's banner is not Bob's problem


def test_sync_banner_and_last_sync_time_are_per_user(world):
    connect_garmin(world.alice)
    connect_garmin(world.bob)
    with db.connect() as conn:
        db.set_meta(conn, world.alice, "last_sync_error", "ALICE-GARMIN-BROKEN")
    assert "ALICE-GARMIN-BROKEN" in world.a_client.get("/").text
    assert "ALICE-GARMIN-BROKEN" not in world.b_client.get("/").text


# ---- laptop sync (push token) ----------------------------------------------------------------------
def push_as(uid):
    """A client with no cookie, plus the header the laptop would send for this user's token."""
    from app import accounts

    with db.connect() as conn:
        token = accounts.create_push_token(conn, uid)
    return TestClient(main.app, follow_redirects=False), {"Authorization": f"Bearer {token}"}


def test_an_import_changes_only_the_token_owners_rows(twin_world):
    """Both users have Garmin id 5000 and manual id -1. The body claims to be for Bob; the token decides."""
    client, headers = push_as(twin_world.alice)
    with db.connect() as conn:
        before = dump(conn, twin_world.bob)
    r = client.post("/api/garmin/import", headers=headers, json={
        "user_id": twin_world.bob,
        "activities": [
            {**garmin_activity(5000, ALICE_WEEKS[0], km=21), "user_id": twin_world.bob},
            {**garmin_activity(8888, ALICE_WEEKS[0]), "user_id": twin_world.bob},
        ],
    })
    assert r.status_code == 200 and r.json() == {"fetched": 2, "new": 1}
    with db.connect() as conn:
        assert dump(conn, twin_world.bob) == before
        km = dict(conn.execute("SELECT user_id, distance_m FROM activities WHERE id = 5000").fetchall())
        assert km == {twin_world.alice: 21000, twin_world.bob: 6000}
        assert [r[0] for r in conn.execute("SELECT user_id FROM activities WHERE id = 8888")] == [twin_world.alice]


def test_a_session_cookie_cannot_redirect_an_import_to_its_own_account(twin_world):
    _, headers = push_as(twin_world.alice)
    with db.connect() as conn:
        before = dump(conn, twin_world.bob)
    r = twin_world.b_client.post(  # Bob's cookie and Alice's token together: the token decides
        "/api/garmin/import", headers=headers, json={"activities": [garmin_activity(8888, ALICE_WEEKS[0])]}
    )
    assert r.status_code == 200
    with db.connect() as conn:
        assert dump(conn, twin_world.bob) == before


def test_the_window_answers_for_the_tokens_user(world):
    with db.connect() as conn:
        db.set_meta(conn, world.alice, "last_sync_date", "2026-12-20")
        db.set_meta(conn, world.bob, "last_sync_date", "2026-11-20")
    client, headers = push_as(world.alice)
    assert client.get("/api/garmin/window", headers=headers).json() == {"since": "2026-12-13"}
    r = client.get("/api/garmin/window", headers=headers, params={"user_id": world.bob, "uid": world.bob})
    assert r.json() == {"since": "2026-12-13"}


def test_only_the_owner_can_create_or_withdraw_a_push_token(world):
    client, headers = push_as(world.alice)
    with db.connect() as conn:
        conn.execute("UPDATE users SET is_coach = 1 WHERE id = ?", (world.bob,))
        conn.execute("INSERT INTO coach_athlete(coach_id, athlete_id) VALUES(?, ?)", (world.bob, world.alice))
    for path in ("/account/push-token", "/account/push-token/revoke"):
        assert world.b_client.post(path).status_code == 403
    assert client.get("/api/garmin/window", headers=headers).status_code == 200  # Alice's still works
    with db.connect() as conn:
        assert db.get_meta(conn, world.bob, "push_token_hash") is None


def test_bob_never_sees_the_laptop_card_or_the_garmin_note(world):
    from datetime import date

    from app import plan

    this_week = plan.monday(date.today()).isoformat()
    with db.connect() as conn:  # both users were last synced long ago, and both have this week in their plan
        for uid in (world.alice, world.bob):
            conn.execute("INSERT OR IGNORE INTO plan_weeks(user_id, week_start, week_no) VALUES(?, ?, 9)", (uid, this_week))
    for path in ("/", "/activities", f"/week/{this_week}"):
        assert "garmin-note" in world.a_client.get(path).text, path
        assert "garmin-note" not in world.b_client.get(path).text, path
    assert "laptop-sync" in world.a_client.get("/account").text
    assert "laptop-sync" not in world.b_client.get("/account").text


# ---- sessions ------------------------------------------------------------------------------------
def test_a_session_cannot_be_edited_to_become_another_user(world):
    token = auth.make_token(world.bob)
    uid, epoch, expires, signature = token.split(".")
    for forged in (
        f"{world.alice}.{epoch}.{expires}.{signature}",
        f"{uid}.{epoch}.{int(expires) + 99999}.{signature}",
        f"{uid}.{int(epoch) + 1}.{expires}.{signature}",
    ):
        c = TestClient(main.app, follow_redirects=False)
        c.cookies.set(auth.COOKIE, forged)
        assert c.get("/races").status_code == 303, forged
        assert auth.session_user_id(forged) is None


def test_each_token_opens_only_its_own_account(world):
    assert auth.session_user_id(auth.make_token(world.alice)) == world.alice
    assert auth.session_user_id(auth.make_token(world.bob)) == world.bob


def test_a_valid_session_for_a_deleted_user_is_logged_out(world):
    token = auth.make_token(world.bob)
    with db.connect() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (world.bob,))
    c = TestClient(main.app, follow_redirects=False)
    c.cookies.set(auth.COOKIE, token)
    assert c.get("/races").status_code == 303
    assert c.post("/races", data={"name": "x", "race_date": "2027-01-01"}).status_code == 401


def test_the_old_single_password_session_format_is_rejected(world):
    """Pre-multi-user cookies had no user id; they must not be accepted as anyone."""
    import time

    import hashlib
    import hmac

    expires = int(time.time()) + 1000
    signature = hmac.new(auth._key(), f"v1:{expires}".encode(), hashlib.sha256).hexdigest()
    assert auth.session_user_id(f"{expires}.{signature}") is None


# ---- team, invites and the account page ------------------------------------------------------------------------
@pytest.fixture
def teams(tmp_db, secured):
    """Alice (owner) and Bob are both coaches. Each has one invited athlete and one open invite."""
    from app import accounts

    with TestClient(main.app):
        pass
    with db.connect() as conn:
        alice = db.OWNER_ID
        bob = db.create_user(conn, "bob@example.com", "COACH-BOB")
        conn.execute("UPDATE users SET is_coach = 1 WHERE id IN (?, ?)", (alice, bob))
        conn.execute("UPDATE users SET name = 'COACH-ALICE' WHERE id = ?", (alice,))
        a_athlete = accounts.redeem_invite(conn, accounts.create_invite(conn, alice, "athlete"), "ATHLETE-OF-ALICE", "a1@example.com", "password-one-1", "password-one-1")
        b_athlete = accounts.redeem_invite(conn, accounts.create_invite(conn, bob, "athlete"), "ATHLETE-OF-BOB", "b1@example.com", "password-two-2", "password-two-2")
        accounts.create_invite(conn, alice, "athlete")
        accounts.create_invite(conn, bob, "athlete")
        ids = {
            "alice": [r[0] for r in conn.execute("SELECT id FROM invites WHERE coach_id = ?", (alice,))],
            "bob": [r[0] for r in conn.execute("SELECT id FROM invites WHERE coach_id = ?", (bob,))],
        }
    with client_for(alice) as a_client, client_for(bob) as b_client, client_for(a_athlete) as aa_client:
        yield SimpleNamespace(
            alice=alice, bob=bob, a_athlete=a_athlete, b_athlete=b_athlete, ids=ids,
            a_client=a_client, b_client=b_client, aa_client=aa_client,
        )


def test_a_coach_only_sees_their_own_athletes_and_invites(teams):
    alice_page, bob_page = teams.a_client.get("/team").text, teams.b_client.get("/team").text
    assert "ATHLETE-OF-ALICE" in alice_page and "ATHLETE-OF-BOB" not in alice_page
    assert "ATHLETE-OF-BOB" in bob_page and "ATHLETE-OF-ALICE" not in bob_page
    assert "a1@example.com" not in bob_page and "b1@example.com" not in alice_page
    assert alice_page.count("Withdraw") == 1 and bob_page.count("Withdraw") == 1  # one open invite each


def test_a_coach_cannot_withdraw_another_coachs_invite(teams):
    from app import accounts

    for invite_id in teams.ids["alice"]:
        assert teams.b_client.post(f"/invites/{invite_id}/revoke").status_code == 404
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM invites WHERE coach_id = ? AND used_by IS NULL", (teams.alice,)).fetchone()[0] == 1
        assert accounts.athletes_of(conn, teams.alice)  # nothing was undone


def test_the_new_invite_link_is_shown_only_in_the_response_to_the_person_who_made_it(teams):
    link = teams.a_client.post("/invites", data={"kind": "athlete"}).text.split("/join/")[1].split('"')[0]
    assert link not in teams.a_client.get("/team").text  # not shown again, even to its sender
    assert link not in teams.b_client.get("/team").text
    with db.connect() as conn:  # the readable token is nowhere in the database
        dump_all = str([tuple(r) for r in conn.execute("SELECT * FROM invites")])
    assert link not in dump_all


def test_an_invite_links_the_new_account_to_whoever_sent_it(teams):
    link = teams.b_client.post("/invites", data={"kind": "athlete"}).text.split("/join/")[1].split('"')[0]
    joiner = TestClient(main.app, follow_redirects=False)
    joiner.post(f"/join/{link}", data={"name": "New", "email": "new@example.com", "password": "password-three-3", "confirm": "password-three-3"})
    with db.connect() as conn:
        new = conn.execute("SELECT id FROM users WHERE email = 'new@example.com'").fetchone()[0]
        coaches = [r[0] for r in conn.execute("SELECT coach_id FROM coach_athlete WHERE athlete_id = ?", (new,))]
    assert coaches == [teams.bob]  # Bob's link, so Bob's athlete; never Alice's


def test_account_page_lists_only_your_own_coaches(teams):
    assert "COACH-ALICE" in teams.aa_client.get("/account").text
    assert "COACH-BOB" not in teams.aa_client.get("/account").text
    assert "COACH-ALICE" not in teams.b_client.get("/account").text  # Bob has no coach at all
    assert "ATHLETE-OF-" not in teams.a_client.get("/account").text  # a coach's account page lists coaches, not athletes


def test_changing_your_password_never_touches_anyone_elses(teams):
    from app import accounts

    with db.connect() as conn:
        before = [tuple(r) for r in conn.execute("SELECT id, password_hash, session_epoch FROM users WHERE id != ?", (teams.bob,))]
    r = teams.b_client.post("/account/password", data={"current": "wrong-wrong-wrong", "new": "new-password-123", "confirm": "new-password-123"})
    assert r.status_code == 422
    with db.connect() as conn:  # Bob's POST carried no user id; nothing about it could aim at another account
        assert before == [tuple(r) for r in conn.execute("SELECT id, password_hash, session_epoch FROM users WHERE id != ?", (teams.bob,))]
        assert accounts.authenticate(conn, "a1@example.com", "password-one-1")


def test_an_athlete_cannot_reach_the_team_page_or_the_invite_routes(teams):
    assert teams.aa_client.get("/team").status_code == 403
    assert teams.aa_client.post("/invites", data={"kind": "athlete"}).status_code == 403
    assert teams.aa_client.post(f"/invites/{teams.ids['alice'][0]}/revoke").status_code == 404


def test_signing_out_other_devices_is_per_account(teams):
    r = teams.b_client.post("/account/password", data={"current": "COACH-BOB", "new": "irrelevant", "confirm": "irrelevant"})
    assert r.status_code == 422  # wrong current password and too short
    assert teams.a_client.get("/team").status_code == 200 and teams.aa_client.get("/account").status_code == 200


def test_only_the_owner_can_download_or_restore_the_database(world, monkeypatch, tmp_path):
    """The backup file holds every user's data. Athletes, coaches and solo accounts are refused."""
    monkeypatch.setenv("ALLOW_RESTORE", "1")
    with db.connect() as conn:
        solo = db.create_user(conn, "solo@example.com", "SOLO")
        conn.execute("UPDATE users SET is_coach = 1 WHERE id = ?", (world.bob,))
        athlete = db.create_user(conn, "athlete@example.com", "ATHLETE")
        conn.execute("INSERT INTO coach_athlete(coach_id, athlete_id) VALUES(?, ?)", (world.alice, athlete))
        conn.commit()
        before = dump(conn, world.alice)
    upload = tmp_path / "upload.db"
    upload.write_bytes(b"not a database")
    for uid in (world.bob, solo, athlete):
        with client_for(uid) as other:
            assert other.get("/account/backup").status_code == 403
            r = other.post(
                "/account/restore",
                files={"backup": ("upload.db", upload.read_bytes(), "application/octet-stream")},
            )
            assert r.status_code == 403
            assert "Download backup" not in other.get("/account").text
    assert world.a_client.get("/account/backup").status_code == 200
    with db.connect() as conn:
        assert dump(conn, world.alice) == before


def test_garmin_controls_only_appear_for_accounts_with_a_garmin_login(world):
    """No 'Refresh from Garmin' button, error banner or background sync for someone who has no Garmin login."""
    connect_garmin(world.alice)
    from datetime import datetime

    with db.connect() as conn:
        db.set_meta(conn, world.bob, "last_sync_error", "BOB-SYNC-ERROR")
        db.set_meta(conn, world.alice, "last_sync_error", "ALICE-SYNC-ERROR")
        db.set_meta(conn, world.alice, "last_sync_at", datetime.now().strftime("%Y-%m-%d %H:%M"))
    alice, bob = world.a_client.get("/").text, world.b_client.get("/").text
    assert "Refresh from Garmin" in alice and "ALICE-SYNC-ERROR" in alice and 'fetch("/sync"' not in alice  # fresh sync time: no auto-sync
    assert "Refresh from Garmin" not in bob and "BOB-SYNC-ERROR" not in bob and "sync-status" not in bob
    with db.connect() as conn:
        db.set_meta(conn, world.alice, "last_sync_at", "2000-01-01 00:00")
    assert 'fetch("/sync"' in world.a_client.get("/").text  # stale for Alice: the page syncs quietly
    assert 'fetch("/sync"' not in world.b_client.get("/").text  # never for Bob
