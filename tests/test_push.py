"""Laptop sync: the push token, the /api/ routes on the cloud side, and the command the laptop runs."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import uvicorn
from fastapi.testclient import TestClient

from app import accounts, auth, db, garmin, main, push
from tests.conftest import add_activity
from tests.test_db_and_sync import FakeGarmin, garmin_activity

UID = db.OWNER_ID
PASSWORD = "push-test-password"
PUBLIC = "https://dash.example"
IMPORT, WINDOW = "/api/garmin/import", "/api/garmin/window"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def make_token(uid=UID) -> str:
    with db.connect() as conn:
        return accounts.create_push_token(conn, uid)


def token_in(html: str) -> str:
    return re.search(r'value="([A-Za-z0-9_-]{43})"', html).group(1)


def rows():
    with db.connect() as conn:
        return [tuple(r) for r in conn.execute("SELECT * FROM activities ORDER BY user_id, id")]


def meta(key):
    with db.connect() as conn:
        return db.get_meta(conn, UID, key)


@pytest.fixture
def secured(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", PASSWORD)


@pytest.fixture
def signed_in(client, secured):
    """A browser signed in as the owner, with login on."""
    client.cookies.set(auth.COOKIE, auth.make_token(UID))
    return client


@pytest.fixture
def laptop(client, secured):
    """No cookies: only what the laptop would send."""
    return client


# ---- the token ---------------------------------------------------------------------------
def test_a_created_token_works_and_is_shown_only_once(signed_in):
    r = signed_in.post("/account/push-token")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    token = token_in(r.text)
    assert token not in signed_in.get("/account").text  # never again
    signed_in.cookies.clear()
    assert signed_in.get(WINDOW, headers=bearer(token)).status_code == 200


def test_only_the_hash_is_in_the_database(signed_in, tmp_db):
    token = token_in(signed_in.post("/account/push-token").text)
    assert meta("push_token_hash") == db.token_hash(token)
    assert meta("push_token_created")
    assert token.encode() not in tmp_db.read_bytes()


@pytest.mark.parametrize("headers", [
    {}, bearer("wrong"), bearer(""), {"Authorization": "Bearer"}, {"Authorization": "Basic abc"}, {"Authorization": ""},
])
def test_a_missing_or_wrong_token_is_a_plain_401(laptop, headers):
    make_token()
    for r in (laptop.get(WINDOW, headers=headers), laptop.post(IMPORT, json={"activities": []}, headers=headers)):
        assert r.status_code == 401
        assert "location" not in r.headers and "hx-redirect" not in r.headers


def test_no_token_exists_until_one_is_created(laptop):
    assert laptop.get(WINDOW, headers=bearer("")).status_code == 401
    assert laptop.get(WINDOW, headers=bearer(db.token_hash(""))).status_code == 401


def test_the_stored_hash_is_not_itself_a_token(laptop):
    make_token()
    assert laptop.get(WINDOW, headers=bearer(meta("push_token_hash"))).status_code == 401


def test_replacing_the_token_stops_the_old_one(laptop):
    old, new = make_token(), make_token()
    assert laptop.get(WINDOW, headers=bearer(old)).status_code == 401
    assert laptop.get(WINDOW, headers=bearer(new)).status_code == 200


def test_withdrawing_the_token_stops_it(signed_in):
    token = make_token()
    r = signed_in.post("/account/push-token/revoke")
    assert r.status_code == 303 and r.headers["location"].startswith("/account")
    assert signed_in.get(WINDOW, headers=bearer(token)).status_code == 401
    assert meta("push_token_hash") is None and meta("push_token_created") is None


def test_changing_the_password_keeps_the_token_and_the_page_says_so(signed_in):
    token = make_token()
    with db.connect() as conn:
        accounts.set_password(conn, UID, "a-brand-new-password")
        epoch = conn.execute("SELECT session_epoch FROM users WHERE id = ?", (UID,)).fetchone()[0]
    assert signed_in.get(WINDOW, headers=bearer(token)).status_code == 200
    signed_in.cookies.set(auth.COOKIE, auth.make_token(UID, epoch))
    assert "Changing your password does not withdraw it" in signed_in.get("/account").text


def test_the_account_page_shows_whether_a_token_exists(signed_in):
    page = signed_in.get("/account").text
    assert 'id="laptop-sync"' in page and "Create token" in page and "/account/push-token/revoke" not in page
    make_token()
    page = signed_in.get("/account").text
    assert "Replace token" in page and "/account/push-token/revoke" in page and meta("push_token_created") in page


# ---- cookie and token never stand in for each other ------------------------------------------
def test_a_session_cookie_does_not_open_the_api(signed_in):
    assert signed_in.get("/account").status_code == 200  # the cookie itself is good
    assert signed_in.get(WINDOW).status_code == 401
    assert signed_in.post(IMPORT, json={"activities": []}).status_code == 401


def test_the_token_opens_nothing_but_the_api(laptop):
    token = make_token()
    for path in ("/", "/account", "/account/backup", "/help"):
        r = laptop.get(path, headers=bearer(token))
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), path
    assert laptop.post("/account/push-token", headers=bearer(token)).status_code == 401


def test_the_token_is_required_even_when_login_is_off(client):
    assert client.get("/account").status_code == 200  # login is off
    assert client.get(WINDOW).status_code == 401
    assert client.post(IMPORT, json={"activities": []}).status_code == 401
    assert client.get(WINDOW, headers=bearer(make_token())).status_code == 200


# ---- Origin check ----------------------------------------------------------------------------
def test_a_push_needs_no_origin_but_other_posts_still_do(signed_in, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", PUBLIC)
    token = make_token()
    assert signed_in.post(IMPORT, json={"activities": []}, headers=bearer(token)).status_code == 200
    r = signed_in.post("/account/push-token/revoke")
    assert r.status_code == 403
    assert signed_in.get(WINDOW, headers=bearer(token)).status_code == 200  # still there
    assert signed_in.post("/account/push-token/revoke", headers={"Origin": PUBLIC}).status_code == 303


# ---- window ------------------------------------------------------------------------------------
def test_the_window_overlaps_the_last_sync_by_a_week(laptop):
    token = make_token()
    with db.connect() as conn:
        db.set_meta(conn, UID, "last_sync_date", "2026-12-23")
    assert laptop.get(WINDOW, headers=bearer(token)).json() == {"since": "2026-12-16"}


# ---- import ------------------------------------------------------------------------------------
def send(client, token, activities):
    return client.post(IMPORT, json={"activities": activities}, headers=bearer(token))


def test_import_inserts_and_categorises(laptop):
    r = send(laptop, make_token(), [
        garmin_activity(1, "2026-12-28"), garmin_activity(2, "2026-12-29", "strength_training", 0),
        garmin_activity(3, "2026-12-30", "cycling", 20),
    ])
    assert r.status_code == 200 and r.json() == {"fetched": 3, "new": 3}
    with db.connect() as conn:
        assert {r["id"]: r["category"] for r in conn.execute("SELECT id, category FROM activities")} == {
            1: "run", 2: "strength", 3: "extra"}
        assert json.loads(conn.execute("SELECT raw_json FROM activities WHERE id = 1").fetchone()[0])["activityName"] == "Run 1"


def test_importing_twice_adds_nothing(laptop):
    token, batch = make_token(), [garmin_activity(1, "2026-12-28")]
    send(laptop, token, batch)
    before = rows()
    assert send(laptop, token, batch).json() == {"fetched": 1, "new": 0}
    assert rows() == before


def test_import_keeps_manual_fields_and_manual_activities(laptop, conn):
    token = make_token()
    send(laptop, token, [garmin_activity(1, "2026-12-28", km=10)])
    conn.execute("UPDATE activities SET category_override='extra', strength_focus='upper', day_override='2026-12-29' WHERE id=1")
    conn.commit()
    add_activity(conn, UID, -1, "2026-12-28", km=7)
    send(laptop, token, [garmin_activity(1, "2026-12-28", km=12.5)])
    row = conn.execute("SELECT * FROM activities WHERE id = 1").fetchone()
    assert row["distance_m"] == 12500
    assert (row["category_override"], row["strength_focus"], row["day_override"]) == ("extra", "upper", "2026-12-29")
    assert conn.execute("SELECT distance_m, source FROM activities WHERE id = -1").fetchone()[:] == (7000, "manual")


def test_import_records_the_sync_time_and_clears_the_last_error(laptop):
    with db.connect() as conn:
        db.set_meta(conn, UID, "last_sync_error", "Garmin login expired")
    assert send(laptop, make_token(), []).status_code == 200  # nothing new is still an update
    assert meta("last_sync_date") == date.today().isoformat()
    assert meta("last_sync_at") and meta("last_sync_error") == ""


def test_missing_optional_numbers_are_fine(laptop):
    a = garmin_activity(1, "2026-12-28")
    a["averageHR"] = None
    del a["distance"]
    assert send(laptop, make_token(), [a]).status_code == 200


def broken(**changes):
    return {**garmin_activity(2, "2026-12-29"), **changes}


BAD_ACTIVITIES = {
    "negative id": broken(activityId=-1),
    "zero id": broken(activityId=0),
    "text id": broken(activityId="2"),
    "decimal id": broken(activityId=2.0),
    "true as id": broken(activityId=True),
    "id too big for the database": broken(activityId=2**63),
    "no id": {k: v for k, v in broken().items() if k != "activityId"},
    "date that does not exist": broken(startTimeLocal="2026-02-30 07:00:00"),
    "date without a time": broken(startTimeLocal="2026-12-29"),
    "short date": broken(startTimeLocal="2026-1-5 7:03:00"),
    "no date": broken(startTimeLocal=None),
    "text distance": broken(distance="10000"),
    "true as distance": broken(distance=True),
    "text duration": broken(duration="long"),
    "list as heart rate": broken(averageHR=[150]),
    "number too big for the database": broken(distance=10**400),
    "list as name": broken(activityName=["x"]),
    "name that is not valid text": broken(activityName="\ud800"),
    "text as type": broken(activityType="running"),
    "number as type key": broken(activityType={"typeKey": 5}),
    "not an object": "running",
}


@pytest.mark.parametrize("bad", BAD_ACTIVITIES.values(), ids=BAD_ACTIVITIES.keys())
def test_one_bad_activity_refuses_the_whole_batch(laptop, conn, bad):
    token = make_token()
    add_activity(conn, UID, -1, "2026-12-28", km=7)
    before = rows()
    r = laptop.post(IMPORT, content=json.dumps({"activities": [garmin_activity(1, "2026-12-28"), bad]}), headers=bearer(token))
    assert r.status_code == 422, r.text
    assert rows() == before and meta("last_sync_at") is None


@pytest.mark.parametrize("body", [
    b"", b"not json", b"\xff\xfe", b"[]", b"{}", b'{"activities": {}}', b'{"activities": null}', b"[" * 100_000,
    b'{"activities": [{"activityId": 1, "startTimeLocal": "2026-12-28 07:00:00", "distance": NaN}]}',
    b'{"activities": [{"activityId": 1, "startTimeLocal": "2026-12-28 07:00:00", "distance": 1e999}]}',
])
def test_a_malformed_body_is_refused(laptop, body):
    assert laptop.post(IMPORT, content=body, headers=bearer(make_token())).status_code == 422
    assert rows() == [] and meta("last_sync_at") is None


def test_too_many_activities_are_refused(laptop):
    token = make_token()
    many = [garmin_activity(i, "2026-12-28") for i in range(1, 502)]
    assert send(laptop, token, many).status_code == 422
    assert rows() == []
    assert send(laptop, token, many[:500]).json()["new"] == 500


def test_a_body_over_5_mb_is_refused(laptop):
    token = make_token()
    a = {**garmin_activity(1, "2026-12-28"), "padding": "x" * (5 * 1024 * 1024)}
    assert send(laptop, token, [a]).status_code == 422

    def chunks():  # no Content-Length to go by
        yield json.dumps({"activities": [a]}).encode()

    assert laptop.post(IMPORT, content=chunks(), headers=bearer(token)).status_code == 422
    assert rows() == []


# ---- the laptop command --------------------------------------------------------------------------
class Stub:
    """A real HTTP server that answers from a script, to see exactly what the laptop sends."""

    def __init__(self):
        self.seen, self.script, self.delay = [], [], 0
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stub.seen.append((self.command, self.path, self.headers.get("Authorization"), body))
                time.sleep(stub.delay)
                status, headers, payload = stub.script.pop(0) if stub.script else (500, {}, b"script ran out")
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _answer

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def says(self, status, body=None, **headers):
        payload = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
        self.script.append((status, headers, payload))


TOKEN = "T0ken-that-must-never-be-printed_abcdefghijk"


@pytest.fixture
def stub(monkeypatch):
    s = Stub()
    monkeypatch.setenv("DASHBOARD_URL", s.url)
    monkeypatch.setenv("DASHBOARD_PUSH_TOKEN", TOKEN)
    monkeypatch.setattr(push, "PAUSE_S", 0)
    yield s
    s.server.shutdown()
    s.server.server_close()


@pytest.fixture
def fake_garmin(monkeypatch):
    api = FakeGarmin([garmin_activity(1, "2026-12-28"), garmin_activity(2, "2026-12-29")])
    monkeypatch.setattr(garmin, "client_from_cache", lambda uid: api)
    return api


@pytest.fixture
def no_database(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the push opened the local database")

    for module in (db, garmin):
        monkeypatch.setattr(module, "connect", refuse)
        monkeypatch.setattr(module, "init_db", refuse)


def run_push(monkeypatch) -> None:
    monkeypatch.setattr("sys.argv", ["garmin", "push"])
    garmin.main()


def failed_push(monkeypatch, capsys) -> str:
    """Run it, expect a non-zero exit, and return everything the user would see."""
    with pytest.raises(SystemExit) as stopped:
        run_push(monkeypatch)
    assert stopped.value.code not in (0, None)
    out = capsys.readouterr()
    text = f"{stopped.value.code} {out.out} {out.err}"
    assert TOKEN not in text
    return text


def test_push_sends_the_window_the_cloud_asked_for(stub, fake_garmin, no_database, monkeypatch, capsys):
    stub.says(200, {"since": "2026-12-16"})
    stub.says(200, {"fetched": 2, "new": 1})
    run_push(monkeypatch)
    assert fake_garmin.calls == [("2026-12-16", date.today().isoformat())]
    assert [(m, p, a) for m, p, a, _ in stub.seen] == [
        ("GET", WINDOW, f"Bearer {TOKEN}"), ("POST", IMPORT, f"Bearer {TOKEN}")]
    assert json.loads(stub.seen[1][3]) == {"activities": fake_garmin.activities}
    out = capsys.readouterr().out
    assert out.strip() == "Sent 2 activities, 1 new" and TOKEN not in out


def test_push_retries_while_the_cloud_wakes_up(stub, fake_garmin, monkeypatch, capsys):
    stub.says(502)
    stub.says(503)
    stub.says(200, {"since": "2026-12-16"})
    stub.says(502)
    stub.says(200, {"fetched": 2, "new": 2})
    run_push(monkeypatch)
    assert "2 new" in capsys.readouterr().out and len(stub.seen) == 5


def test_push_gives_up_after_three_retries(stub, fake_garmin, monkeypatch, capsys):
    for _ in range(10):
        stub.says(502)
    assert "didn't answer" in failed_push(monkeypatch, capsys)
    assert len(stub.seen) == 4 and fake_garmin.calls == []


def test_push_retries_a_timeout(stub, fake_garmin, monkeypatch, capsys):
    monkeypatch.setattr(push, "TIMEOUT_S", 0.1)
    stub.delay = 0.5
    assert "didn't answer" in failed_push(monkeypatch, capsys)
    assert len(stub.seen) == 4


def test_push_stops_at_once_on_a_rejected_token(stub, fake_garmin, monkeypatch, capsys):
    stub.says(401)
    assert "token was rejected" in failed_push(monkeypatch, capsys)
    assert len(stub.seen) == 1 and fake_garmin.calls == []


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_push_never_follows_a_redirect(stub, fake_garmin, monkeypatch, capsys, status):
    stub.says(status, Location=f"{stub.url}/elsewhere")
    stub.says(200, {"since": "2026-12-16"})
    assert "redirect" in failed_push(monkeypatch, capsys)
    assert [p for _, p, _, _ in stub.seen] == [WINDOW]


@pytest.mark.parametrize("url", [
    "http://dash.example", "http://localhost.evil.example", "http://localhost@evil.example", "dash.example", "ftp://dash.example",
])
def test_push_refuses_an_address_that_is_not_https(stub, fake_garmin, monkeypatch, capsys, url):
    def no_network(*args, **kwargs):
        raise AssertionError("a request was made")

    monkeypatch.setattr(push, "_send", no_network)
    monkeypatch.setenv("DASHBOARD_URL", url)
    assert "https://" in failed_push(monkeypatch, capsys)


@pytest.mark.parametrize("given, base", [
    ("https://dash.example/", "https://dash.example"),
    ("https://dash.example/account", "https://dash.example"),  # pasted from the address bar
    ("http://localhost:8001", "http://localhost:8001"),
    ("http://127.0.0.1:8001/", "http://127.0.0.1:8001"),
])
def test_accepted_addresses(monkeypatch, given, base):
    monkeypatch.setenv("DASHBOARD_URL", given)
    monkeypatch.setenv("DASHBOARD_PUSH_TOKEN", TOKEN)
    assert push.settings() == (base, TOKEN)


@pytest.mark.parametrize("name", ["DASHBOARD_URL", "DASHBOARD_PUSH_TOKEN"])
def test_push_says_which_setting_is_missing(stub, fake_garmin, monkeypatch, capsys, name):
    monkeypatch.setenv(name, " ")
    assert name in failed_push(monkeypatch, capsys)
    assert stub.seen == []


def test_a_mangled_token_is_refused_without_repeating_it(stub, fake_garmin, monkeypatch, capsys):
    monkeypatch.setenv("DASHBOARD_PUSH_TOKEN", TOKEN + "\nX-Other: 1")
    assert "DASHBOARD_PUSH_TOKEN" in failed_push(monkeypatch, capsys)
    assert stub.seen == []


def test_push_explains_an_expired_garmin_login(stub, monkeypatch, capsys):
    """No tokens are cached in tests, so this is the real 'login missing' path."""
    stub.says(200, {"since": "2026-12-16"})
    assert "app.garmin login" in failed_push(monkeypatch, capsys)
    assert len(stub.seen) == 1  # nothing was sent


def test_push_explains_an_unreachable_app(stub, fake_garmin, monkeypatch, capsys):
    monkeypatch.setenv("DASHBOARD_URL", "http://127.0.0.1:1")
    assert "Couldn't reach" in failed_push(monkeypatch, capsys)


def test_push_shows_why_the_cloud_refused_the_activities(stub, fake_garmin, monkeypatch, capsys):
    stub.says(200, {"since": "2026-12-16"})
    stub.says(422, {"detail": f"Activity 3: bad date {TOKEN}"})  # even a server that echoes the token
    assert "Activity 3: bad date" in failed_push(monkeypatch, capsys)


@pytest.mark.parametrize("body", [b"<html>Welcome to Hotel Wi-Fi</html>", b"[]", b'{"since": "soon"}', b'{"since": 5}'])
def test_push_notices_when_the_answer_is_not_from_the_dashboard(stub, fake_garmin, monkeypatch, capsys, body):
    stub.says(200, body)
    assert "DASHBOARD_URL" in failed_push(monkeypatch, capsys)
    assert fake_garmin.calls == []


def test_push_end_to_end_against_the_real_app(tmp_db, secured, fake_garmin, monkeypatch, capsys):
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    try:
        token = make_token()
        monkeypatch.setenv("DASHBOARD_URL", f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}")
        monkeypatch.setenv("DASHBOARD_PUSH_TOKEN", token)
        with db.connect() as conn:
            db.set_meta(conn, UID, "last_sync_date", (date.today() - timedelta(days=1)).isoformat())
        run_push(monkeypatch)
        run_push(monkeypatch)
        assert capsys.readouterr().out.splitlines() == ["Sent 2 activities, 2 new", "Sent 2 activities, 0 new"]
        assert fake_garmin.calls[0][0] == (date.today() - timedelta(days=8)).isoformat()
        assert len(rows()) == 2
        with db.connect() as conn:
            accounts.revoke_push_token(conn, UID)
        with pytest.raises(SystemExit, match="rejected"):
            run_push(monkeypatch)
        assert len(rows()) == 2
    finally:
        server.should_exit = True
        thread.join(10)
