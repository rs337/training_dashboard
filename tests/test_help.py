"""The Help page, the "Garmin is out of date" note, and the empty messages that mention Refresh."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import accounts, auth, db, main, plan
from tests.conftest import connect_garmin

UID = db.OWNER_ID
NOTE = 'class="banner garmin-note"'
THIS_WEEK = plan.monday(date.today())


def synced(hours_ago):
    with db.connect() as conn:
        when = datetime.now() - timedelta(hours=hours_ago)
        db.set_meta(conn, UID, "last_sync_at", when.strftime("%Y-%m-%d %H:%M"))
    return when


@pytest.fixture
def weeks(client):
    """Three weeks ago, this week and next week, all in the plan."""
    starts = [THIS_WEEK - timedelta(days=21), THIS_WEEK, THIS_WEEK + timedelta(days=7)]
    with db.connect() as conn:
        for number, start in enumerate(starts, 1):
            conn.execute("INSERT INTO plan_weeks(user_id, week_start, week_no) VALUES(?,?,?)", (UID, start.isoformat(), number))
            db.blank_days(conn, UID, start.isoformat())
    return [f"/week/{s.isoformat()}" for s in starts]


# ---- the Help page ------------------------------------------------------------------------
def test_help_has_all_three_sections_and_jump_links(client):
    page = client.get("/help")
    assert page.status_code == 200
    for section in ("runs", "week", "templates"):
        assert f'id="{section}"' in page.text and f'href="#{section}"' in page.text


def test_help_needs_a_login(client, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "help-test-password")
    r = client.get("/help")
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_help_on_the_cloud_explains_the_laptop(client):
    page = client.get("/help").text
    assert "push-garmin.command" in page and "app.garmin login" in page
    assert "Garmin hasn't sent anything yet" in page
    assert 'href="/account#laptop-sync"' in page  # no token yet: how to set it up
    with db.connect() as conn:
        accounts.create_push_token(conn, UID)
    when = synced(1)
    page = client.get("/help").text
    assert 'href="/account#laptop-sync"' not in page
    assert when.strftime("%a %d %b, %H:%M") in page


def test_help_where_garmin_is_connected_says_press_refresh(client):
    connect_garmin(UID)
    page = client.get("/help").text
    assert "This copy fetches from Garmin itself" in page
    assert "push-garmin.command" not in page


def test_help_for_anyone_else_says_garmin_is_not_connected(client, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "help-test-password")
    with db.connect() as conn:
        bob = db.create_user(conn, "bob@example.com", "Bob")
    with TestClient(main.app, follow_redirects=False) as c:
        c.cookies.set(auth.COOKIE, auth.make_token(bob))
        page = c.get("/help").text
    assert "Garmin isn't connected for this account" in page
    assert "push-garmin.command" not in page and "/account#laptop-sync" not in page


@pytest.mark.parametrize("login_on", [False, True])
def test_the_help_link_is_in_both_layouts(client, monkeypatch, login_on):
    if login_on:
        monkeypatch.setenv("DASHBOARD_PASSWORD", "help-test-password")
        client.cookies.set(auth.COOKIE, auth.make_token(UID))
    for path in ("/", "/activities", "/races", "/templates", "/account", "/help"):
        page = client.get(path).text
        top = re.search(r'<header class="topbar">.*?</header>', page, re.S).group(0)
        bottom = re.search(r'<p class="[^"]*accountlinks">.*?</p>', page, re.S).group(0)
        assert 'href="/help"' in top and 'href="/help"' in bottom, path
        assert ('href="/account"' in bottom) == login_on, path


# ---- the note -------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/", "/activities"])
def test_the_note_appears_after_a_day_without_an_update(client, path):
    synced(23)
    assert NOTE not in client.get(path).text
    when = synced(25)
    page = client.get(path).text
    assert NOTE in page and f"Garmin last updated {when.strftime('%a %d %b, %H:%M')}" in page
    assert 'href="/help#runs"' in page


def test_the_note_when_nothing_was_ever_synced(client, weeks):
    for path in ("/", "/activities", weeks[0], weeks[1]):
        page = client.get(path).text
        assert NOTE in page and "Garmin hasn't sent anything yet" in page, path
    assert NOTE not in client.get(weeks[2]).text  # a future week has no runs to miss


def test_no_note_where_this_server_has_the_garmin_login(client, weeks):
    connect_garmin(UID)
    synced(100)
    for path in ("/", "/activities", *weeks):
        assert NOTE not in client.get(path).text, path


def test_the_note_on_a_week_page_only_where_runs_could_be_missing(client, weeks):
    synced(48)
    older, current, future = (client.get(path).text for path in weeks)
    assert NOTE in current
    assert NOTE not in older and NOTE not in future


def test_the_week_of_the_last_update_still_shows_the_note(client, weeks):
    """Synced on that week's last day: a run later the same day could be missing."""
    sunday = THIS_WEEK - timedelta(days=15)
    with db.connect() as conn:
        db.set_meta(conn, UID, "last_sync_at", f"{sunday.isoformat()} 09:00")
    assert NOTE in client.get(weeks[0]).text
    with db.connect() as conn:
        db.set_meta(conn, UID, "last_sync_at", f"{(sunday + timedelta(days=1)).isoformat()} 09:00")
    assert NOTE not in client.get(weeks[0]).text


# ---- empty messages ----------------------------------------------------------------------------
def test_empty_messages_mention_refresh_only_where_the_button_is(client, weeks):
    synced(1)
    for path in ("/activities", weeks[1]):
        assert "Refresh from Garmin" not in client.get(path).text, path
    connect_garmin(UID)
    for path in ("/activities", weeks[1]):
        assert "Click “Refresh from Garmin”" in client.get(path).text, path


# ---- possible duplicates ------------------------------------------------------------------------
def test_a_manual_run_that_garmin_also_sent_is_flagged_on_both_pages(client, weeks):
    from tests.conftest import add_activity

    day = THIS_WEEK.isoformat()
    with db.connect() as conn:
        add_activity(conn, UID, -1, day, km=10)
    for path in ("/activities", weeks[1]):
        assert "Possible duplicate" not in client.get(path).text
    with db.connect() as conn:
        add_activity(conn, UID, 5, day, km=10.4)
    for path in ("/activities", "/activities?category=run", weeks[1]):
        assert client.get(path).text.count("Possible duplicate") == 1, path  # the manual row only
    with db.connect() as conn:  # flagged, never removed
        assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 2
