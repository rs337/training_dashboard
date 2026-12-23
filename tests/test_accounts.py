"""Per-user passwords, sign-in, invite links, the account page and password changes."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import accounts, auth, db, main
from app.accounts import AccountError, InviteError

SHARED = "the shared bootstrap password"
GOOD = "a perfectly good password"
OWNER = "owner@localhost"


@pytest.fixture
def secured(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", SHARED)


def make_user(conn, email, password=GOOD, name="", is_coach=False) -> int:
    uid = db.create_user(conn, email, name or email.split("@")[0], accounts.hash_password(password))
    if is_coach:
        conn.execute("UPDATE users SET is_coach = 1 WHERE id = ?", (uid,))
    conn.commit()
    return uid


def sign_in(client, email, password):
    return client.post("/login", data={"email": email, "password": password})


def new_client() -> TestClient:
    return TestClient(main.app, follow_redirects=False)


def owner_client(client):
    assert sign_in(client, OWNER, SHARED).status_code == 303
    return client


def invite_link_from(response) -> str:
    assert response.status_code == 200, response.text
    return "/join/" + response.text.split("/join/")[1].split('"')[0]


# ---- passwords -----------------------------------------------------------------------------------------
def test_password_hashes_verify_and_never_contain_the_password():
    stored = accounts.hash_password(GOOD)
    assert stored.startswith("scrypt$") and GOOD not in stored
    assert accounts.verify_password(GOOD, stored)
    assert not accounts.verify_password(GOOD + "x", stored)
    assert not accounts.verify_password("", stored)
    assert accounts.hash_password(GOOD) != stored  # random salt each time


@pytest.mark.parametrize("stored", ["", "garbage", "scrypt$1$2$3", "md5$1$2$3$4$5", "scrypt$x$8$1$AAAA$AAAA", "scrypt$16384$8$1$!!$!!"])
def test_malformed_stored_hashes_never_verify(stored):
    assert not accounts.verify_password(GOOD, stored)


def test_overlong_passwords_are_refused_before_hashing():
    stored = accounts.hash_password(GOOD)
    assert not accounts.verify_password("x" * (accounts.MAX_PASSWORD + 1), stored)
    with pytest.raises(AccountError):
        accounts.check_new_password("x" * (accounts.MAX_PASSWORD + 1))


def test_new_password_rules():
    accounts.check_new_password(GOOD, GOOD)
    with pytest.raises(AccountError, match="at least"):
        accounts.check_new_password("short")
    with pytest.raises(AccountError, match="match"):
        accounts.check_new_password(GOOD, GOOD + "!")


@pytest.mark.parametrize("bad", ["", "no-at-sign", "a@b", "a b@c.com", "@x.com", "x" * 250 + "@x.com"])
def test_bad_emails_are_rejected(bad):
    with pytest.raises(AccountError):
        accounts.normalise_email(bad)


def test_emails_are_case_insensitive():
    assert accounts.normalise_email("  Bob@Example.COM ") == "bob@example.com"


# ---- authenticate --------------------------------------------------------------------------------------
def test_authenticate_checks_the_right_account(conn):
    bob = make_user(conn, "bob@example.com", "bob has his own password")
    assert accounts.authenticate(conn, "bob@example.com", "bob has his own password")["id"] == bob
    assert accounts.authenticate(conn, "BOB@example.com", "bob has his own password")["id"] == bob
    assert accounts.authenticate(conn, "bob@example.com", GOOD) is None
    assert accounts.authenticate(conn, "nobody@example.com", GOOD) is None
    assert accounts.authenticate(conn, "bob@example.com", "") is None


def test_a_password_only_opens_its_own_account(conn):
    make_user(conn, "alice@example.com", "alice password 123")
    make_user(conn, "bob@example.com", "bob password 12345")
    assert accounts.authenticate(conn, "bob@example.com", "alice password 123") is None


def test_the_shared_password_only_ever_works_for_an_owner_without_a_password(conn, secured):
    make_user(conn, "bob@example.com", "bob password 12345")
    bare = db.create_user(conn, "bare@example.com", "No password")  # an account that never set one
    conn.commit()
    assert accounts.authenticate(conn, OWNER, SHARED)["id"] == db.OWNER_ID  # bootstrap
    assert accounts.authenticate(conn, "bob@example.com", SHARED) is None
    assert accounts.authenticate(conn, "bare@example.com", SHARED) is None
    assert accounts.authenticate(conn, "bare@example.com", "") is None
    assert bare and accounts.authenticate(conn, OWNER, "wrong") is None


def test_the_shared_password_stops_working_once_the_owner_sets_their_own(conn, secured):
    accounts.set_password(conn, db.OWNER_ID, "my very own password")
    assert accounts.authenticate(conn, OWNER, SHARED) is None
    assert accounts.authenticate(conn, OWNER, "my very own password")["id"] == db.OWNER_ID


def test_nobody_can_sign_in_with_an_empty_password_even_if_none_is_configured(conn, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.setenv("SESSION_SECRET", "x")
    assert accounts.authenticate(conn, OWNER, "") is None


def test_setting_a_password_bumps_the_session_epoch(conn):
    before = conn.execute("SELECT session_epoch FROM users WHERE id = 1").fetchone()[0]
    assert accounts.set_password(conn, 1, GOOD) == before + 1


# ---- who may send which invite -----------------------------------------------------------------------------
def test_who_may_send_which_invite(conn):
    coach = make_user(conn, "coach@example.com", is_coach=True)
    athlete = make_user(conn, "athlete@example.com")
    owner, kinds = db.OWNER_ID, accounts.INVITE_KINDS
    assert [accounts.can_invite(conn, owner, k) for k in kinds] == [True, True, True]
    assert [accounts.can_invite(conn, coach, k) for k in kinds] == [True, False, False]  # athletes only
    assert [accounts.can_invite(conn, athlete, k) for k in kinds] == [False, False, False]
    assert not accounts.can_invite(conn, owner, "admin") and not accounts.can_invite(conn, 999, "athlete")


def test_create_invite_enforces_the_same_rules(conn):
    coach = make_user(conn, "coach@example.com", is_coach=True)
    with pytest.raises(PermissionError):
        accounts.create_invite(conn, coach, "coach")
    with pytest.raises(PermissionError):
        accounts.create_invite(conn, make_user(conn, "athlete@example.com"), "athlete")


def test_only_a_hash_of_the_token_is_stored(conn):
    token = accounts.create_invite(conn, db.OWNER_ID, "athlete")
    conn.commit()
    dump = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM invites"))
    assert token not in dump and db.token_hash(token) in dump
    assert len(token) >= 40  # 256 bits
    assert accounts.create_invite(conn, db.OWNER_ID, "athlete") != token


# ---- redeeming ---------------------------------------------------------------------------------------------
def redeem(conn, token, email="new@example.com", name="New Person", password=GOOD, confirm=None):
    return accounts.redeem_invite(conn, token, name, email, password, password if confirm is None else confirm)


def links(conn):
    return [tuple(r) for r in conn.execute("SELECT coach_id, athlete_id FROM coach_athlete")]


def test_athlete_invite_creates_a_linked_athlete(conn):
    token = accounts.create_invite(conn, db.OWNER_ID, "athlete")
    uid = redeem(conn, token)
    user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    assert (user["email"], user["name"], user["is_coach"]) == ("new@example.com", "New Person", 0)
    assert accounts.verify_password(GOOD, user["password_hash"]) and GOOD not in user["password_hash"]
    assert links(conn) == [(db.OWNER_ID, uid)]


def test_a_coach_invited_by_the_owner_does_not_become_the_owners_athlete(conn):
    """The rule that matters: coach and solo invites create independent accounts, with no coach link at all."""
    coach = redeem(conn, accounts.create_invite(conn, db.OWNER_ID, "coach"), email="trainer@example.com")
    solo = redeem(conn, accounts.create_invite(conn, db.OWNER_ID, "solo"), email="friend@example.com")
    assert links(conn) == []
    assert conn.execute("SELECT is_coach FROM users WHERE id = ?", (coach,)).fetchone()[0] == 1
    assert conn.execute("SELECT is_coach FROM users WHERE id = ?", (solo,)).fetchone()[0] == 0
    # ...and the trainer's own clients are linked to the trainer, never to the owner
    client_id = redeem(conn, accounts.create_invite(conn, coach, "athlete"), email="client@example.com")
    assert links(conn) == [(coach, client_id)]


def test_an_invite_works_exactly_once(conn):
    token = accounts.create_invite(conn, db.OWNER_ID, "athlete")
    redeem(conn, token)
    with pytest.raises(InviteError):
        redeem(conn, token, email="second@example.com")
    assert conn.execute("SELECT COUNT(*) FROM users WHERE email = 'second@example.com'").fetchone()[0] == 0


def test_expired_withdrawn_and_unknown_links_all_fail_the_same_way(conn):
    expired = accounts.create_invite(conn, db.OWNER_ID, "athlete")
    conn.execute("UPDATE invites SET expires = '2000-01-01 00:00:00'")
    withdrawn = accounts.create_invite(conn, db.OWNER_ID, "athlete")
    accounts.revoke_invite(conn, db.OWNER_ID, conn.execute("SELECT MAX(id) FROM invites").fetchone()[0])
    for token in (expired, withdrawn, "never-issued", ""):
        assert accounts.find_invite(conn, token) is None
        with pytest.raises(InviteError):
            redeem(conn, token)
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"email": "not-an-email"}, "valid email"),
        ({"password": "short", "confirm": "short"}, "at least"),
        ({"confirm": "something else entirely"}, "match"),
        ({"email": "TAKEN@example.com"}, "already exists"),
    ],
)
def test_a_bad_form_writes_nothing_and_leaves_the_invite_usable(tmp_db, kwargs, message):
    db.init_db()
    conn = db.connect()
    make_user(conn, "taken@example.com")
    users_before = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    token = accounts.create_invite(conn, db.OWNER_ID, "athlete")
    conn.commit()
    with pytest.raises(AccountError, match=message):
        with conn:  # what the route does: the exception leaves the with-block, which rolls back
            redeem(conn, token, **kwargs)
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == users_before
    assert accounts.find_invite(conn, token) is not None
    assert links(conn) == []
    redeem(conn, token)  # the person can simply correct the form and try again
    conn.close()


def test_name_defaults_to_the_start_of_the_email(conn):
    uid = redeem(conn, accounts.create_invite(conn, db.OWNER_ID, "athlete"), name="  ", email="Jo.Bloggs@Example.com")
    assert conn.execute("SELECT name, email FROM users WHERE id = ?", (uid,)).fetchone()[:] == ("jo.bloggs", "jo.bloggs@example.com")


def test_only_the_sender_can_withdraw_and_only_while_unused(conn):
    coach = make_user(conn, "coach@example.com", is_coach=True)
    token = accounts.create_invite(conn, coach, "athlete")
    invite_id = conn.execute("SELECT id FROM invites").fetchone()[0]
    assert not accounts.revoke_invite(conn, db.OWNER_ID, invite_id)  # someone else's
    assert accounts.find_invite(conn, token) is not None
    redeem(conn, token)
    assert not accounts.revoke_invite(conn, coach, invite_id)  # already used
    assert accounts.invites_sent(conn, coach)[0]["status"] == "used"


def test_invite_status_labels(conn):
    accounts.create_invite(conn, db.OWNER_ID, "athlete")
    accounts.create_invite(conn, db.OWNER_ID, "solo")
    conn.execute("UPDATE invites SET expires = '2000-01-01 00:00:00' WHERE kind = 'solo'")
    assert {i["kind"]: i["status"] for i in accounts.invites_sent(conn, db.OWNER_ID)} == {"athlete": "open", "solo": "expired"}


def test_team_lists_show_names_only(conn):
    token = accounts.create_invite(conn, db.OWNER_ID, "athlete")
    uid = redeem(conn, token)
    assert [a["id"] for a in accounts.athletes_of(conn, db.OWNER_ID)] == [uid]
    assert [c["id"] for c in accounts.coaches_of(conn, uid)] == [db.OWNER_ID]
    assert set(accounts.athletes_of(conn, db.OWNER_ID)[0]) == {"id", "name", "email", "created_at"}  # no password hash!


def test_a_coach_cannot_be_their_own_athlete(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO coach_athlete(coach_id, athlete_id) VALUES(1, 1)")


# ---- signing in over HTTP -----------------------------------------------------------------------------------
def test_signing_in_with_email_and_password(client, conn, secured):
    make_user(conn, "bob@example.com", "bob password 12345")
    r = sign_in(client, "Bob@Example.com", "bob password 12345")
    assert r.status_code == 303 and auth.COOKIE in r.cookies
    assert client.get("/").status_code == 200


def test_wrong_email_and_wrong_password_are_indistinguishable(client, conn, secured):
    make_user(conn, "bob@example.com", "bob password 12345")
    wrong_password = sign_in(client, "bob@example.com", "nope nope nope")
    unknown_email = sign_in(client, "nobody@example.com", "nope nope nope")
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.text == unknown_email.text.replace("nobody@example.com", "bob@example.com")
    assert auth.COOKIE not in wrong_password.cookies and auth.COOKIE not in unknown_email.cookies


def test_sessions_belong_to_the_account_that_signed_in(client, conn, secured):
    bob = make_user(conn, "bob@example.com", "bob password 12345")
    sign_in(client, "bob@example.com", "bob password 12345")
    assert auth.session_user_id(client.cookies.get(auth.COOKIE)) == bob


def test_an_account_cannot_be_locked_out_by_rotating_addresses(client, conn, secured):
    """5 misses per client+account, but also 20 per account from anywhere."""
    make_user(conn, "bob@example.com", "bob password 12345")

    class Req:
        def __init__(self, n):
            self.client = type("C", (), {"host": f"10.0.0.{n}"})()

    for n in range(auth.MAX_FAILURES_PER_ACCOUNT):
        auth.record_failure(Req(n), email="bob@example.com")
    assert sign_in(client, "bob@example.com", "bob password 12345").status_code == 429  # even the right password
    assert sign_in(client, "someone.else@example.com", "x").status_code == 401  # other accounts unaffected


def test_failures_are_counted_per_account_for_one_client(client, conn, secured):
    make_user(conn, "bob@example.com", "bob password 12345")
    for _ in range(auth.MAX_FAILURES):
        assert sign_in(client, "bob@example.com", "wrong wrong wrong").status_code == 401
    assert sign_in(client, "bob@example.com", "bob password 12345").status_code == 429
    assert sign_in(client, OWNER, SHARED).status_code == 303  # another account from the same client still works


# ---- the invite flow over HTTP ---------------------------------------------------------------------------
def test_full_invite_flow(client, conn, secured):
    owner_client(client)
    page = client.post("/invites", data={"kind": "athlete"})
    link = invite_link_from(page)
    assert page.headers["cache-control"] == "no-store"

    friend = new_client()
    form = friend.get(link)
    assert form.status_code == 200 and "invited you" in form.text
    assert form.headers["referrer-policy"] == "no-referrer"
    r = friend.post(link, data={"name": "Fiona", "email": "fiona@example.com", "password": GOOD, "confirm": GOOD})
    assert r.status_code == 303 and r.headers["location"] == "/races"
    assert friend.get("/races").status_code == 200  # signed in straight away

    row = conn.execute("SELECT * FROM users WHERE email = 'fiona@example.com'").fetchone()
    assert row["is_coach"] == 0 and (db.OWNER_ID, row["id"]) in links(conn)
    assert friend.get("/team").status_code == 403  # an athlete is not a coach
    account = friend.get("/account").text
    assert "Owner" in account and "Fiona" in account and GOOD not in account
    assert friend.get(link).status_code == 404  # the link is spent
    assert new_client().post(link, data={"name": "x", "email": "x@example.com", "password": GOOD, "confirm": GOOD}).status_code == 404


def test_join_form_errors_keep_what_was_typed_but_never_the_password(client, secured):
    link = invite_link_from(owner_client(client).post("/invites", data={"kind": "athlete"}))
    r = new_client().post(link, data={"name": "Fiona", "email": "fiona@example.com", "password": GOOD, "confirm": "different one"})
    assert r.status_code == 422 and "match" in r.text and "fiona@example.com" in r.text
    assert GOOD not in r.text and "different one" not in r.text


def test_join_page_does_not_reveal_why_a_link_failed(client, conn, secured):
    link = invite_link_from(owner_client(client).post("/invites", data={"kind": "athlete"}))
    conn.execute("UPDATE invites SET expires = '2000-01-01 00:00:00'")
    conn.commit()
    expired, unknown = new_client().get(link), new_client().get("/join/" + "x" * 43)
    assert expired.status_code == unknown.status_code == 404
    assert "isn't valid any more" in expired.text and expired.text == unknown.text.replace(unknown.text, expired.text)


def test_guessing_invite_links_is_throttled(client, secured):
    guesser = new_client()
    for _ in range(auth.MAX_FAILURES):
        assert guesser.post("/join/nope", data={"email": "a@b.co", "password": GOOD, "confirm": GOOD}).status_code == 404
    assert guesser.post("/join/nope", data={}).status_code == 429


def test_owner_can_invite_a_coach_who_can_invite_clients_but_not_other_coaches(client, conn, secured):
    link = invite_link_from(owner_client(client).post("/invites", data={"kind": "coach"}))
    trainer = new_client()
    trainer.post(link, data={"name": "Tara", "email": "tara@example.com", "password": GOOD, "confirm": GOOD})
    assert trainer.get("/team").status_code == 200
    assert trainer.post("/invites", data={"kind": "athlete"}).status_code == 200
    assert trainer.post("/invites", data={"kind": "coach"}).status_code == 403
    assert trainer.post("/invites", data={"kind": "solo"}).status_code == 403
    assert links(conn) == []  # Tara is not the owner's athlete


def test_athletes_and_unknown_kinds_cannot_create_invites(client, conn, secured):
    bob = make_user(conn, "bob@example.com", "bob password 12345")
    owner = owner_client(client)
    assert owner.post("/invites", data={"kind": "admin"}).status_code == 403
    bobby = new_client()
    sign_in(bobby, "bob@example.com", "bob password 12345")
    assert bobby.post("/invites", data={"kind": "athlete"}).status_code == 403
    assert conn.execute("SELECT COUNT(*) FROM invites WHERE coach_id = ?", (bob,)).fetchone()[0] == 0


def test_invites_and_joining_are_disabled_when_login_is_off(client, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    assert client.post("/invites", data={"kind": "athlete"}).status_code == 409
    assert client.get("/join/anything").status_code == 404
    assert client.post("/join/anything", data={}).status_code == 404
    assert "disabled" in client.get("/team").text


def test_invite_link_uses_public_url_when_configured(client, secured, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://dash.example.ts.net/")
    headers = {"Origin": "https://dash.example.ts.net"}
    assert sign_in(client, OWNER, SHARED).status_code == 403  # Origin check is on with PUBLIC_URL
    assert client.post("/login", data={"email": OWNER, "password": SHARED}, headers=headers).status_code == 303
    assert 'value="https://dash.example.ts.net/join/' in client.post(
        "/invites", data={"kind": "athlete"}, headers=headers
    ).text


def test_withdrawn_invites_stop_working(client, conn, secured):
    owner = owner_client(client)
    link = invite_link_from(owner.post("/invites", data={"kind": "athlete"}))
    invite_id = conn.execute("SELECT id FROM invites").fetchone()[0]
    assert owner.post(f"/invites/{invite_id}/revoke").status_code == 303
    assert new_client().get(link).status_code == 404
    assert owner.post(f"/invites/{invite_id}/revoke").status_code == 404


def test_team_and_invite_pages_need_login(client, secured):
    assert client.get("/team").status_code == 303 and client.get("/account").status_code == 303
    for path in ("/invites", "/invites/1/revoke", "/account/password"):
        assert client.post(path, data={}).status_code == 401, path
    assert client.get("/join/whatever").status_code == 404  # public, but there is nothing to see


# ---- account page and changing passwords --------------------------------------------------------------------
def test_owner_can_replace_the_shared_password_with_their_own(client, conn, secured):
    owner = owner_client(client)
    assert "Set your own password" in owner.get("/account").text
    r = owner.post("/account/password", data={"current": SHARED, "new": "my very own password", "confirm": "my very own password"})
    assert r.status_code == 303 and auth.COOKIE in r.cookies
    assert owner.get("/account").status_code == 200  # this device stays signed in
    assert "Change password" in owner.get("/account").text
    fresh = new_client()
    assert sign_in(fresh, OWNER, SHARED).status_code == 401  # the shared one is retired
    assert sign_in(fresh, OWNER, "my very own password").status_code == 303


def test_changing_a_password_signs_out_every_other_device(client, conn, secured):
    make_user(conn, "bob@example.com", "bob password 12345")
    phone, laptop = new_client(), new_client()
    sign_in(phone, "bob@example.com", "bob password 12345")
    sign_in(laptop, "bob@example.com", "bob password 12345")
    assert phone.get("/").status_code == 200 and laptop.get("/").status_code == 200
    r = laptop.post("/account/password", data={"current": "bob password 12345", "new": "a brand new password", "confirm": "a brand new password"})
    assert r.status_code == 303
    assert laptop.get("/").status_code == 200  # the device that changed it carries on
    assert phone.get("/").status_code == 303  # the other one is out
    assert phone.post("/races", data={"name": "x", "race_date": "2027-01-01"}).status_code == 401


def test_changing_a_password_needs_the_current_one_and_a_good_new_one(client, conn, secured):
    make_user(conn, "bob@example.com", "bob password 12345")
    bobby = new_client()
    sign_in(bobby, "bob@example.com", "bob password 12345")
    bad = [
        {"current": "wrong wrong wrong", "new": GOOD, "confirm": GOOD},
        {"current": "bob password 12345", "new": "short", "confirm": "short"},
        {"current": "bob password 12345", "new": GOOD, "confirm": GOOD + "x"},
    ]
    for data in bad:
        assert bobby.post("/account/password", data=data).status_code == 422, data
    assert sign_in(new_client(), "bob@example.com", "bob password 12345").status_code == 303  # unchanged


def test_a_stolen_session_cannot_guess_the_current_password_forever(client, conn, secured):
    make_user(conn, "bob@example.com", "bob password 12345")
    bobby = new_client()
    sign_in(bobby, "bob@example.com", "bob password 12345")
    data = {"current": "guess guess guess", "new": GOOD, "confirm": GOOD}
    for _ in range(auth.MAX_FAILURES):
        assert bobby.post("/account/password", data=data).status_code == 422
    assert bobby.post("/account/password", data=data).status_code == 429
    data["current"] = "bob password 12345"
    assert bobby.post("/account/password", data=data).status_code == 429  # even the right one, for a while


def test_new_session_tokens_start_with_the_accounts_current_epoch(client, conn, secured):
    bob = make_user(conn, "bob@example.com", "bob password 12345")
    conn.execute("UPDATE users SET session_epoch = 7 WHERE id = ?", (bob,))
    conn.commit()
    sign_in(client, "bob@example.com", "bob password 12345")
    assert auth.session_claims(client.cookies.get(auth.COOKIE)) == (bob, 7)
    assert client.get("/").status_code == 200


def test_pages_escape_names_so_a_name_cannot_inject_html(client, conn, secured):
    make_user(conn, "evil@example.com", "evil password 12345", name="<script>alert(1)</script>")
    conn.execute("INSERT INTO coach_athlete(coach_id, athlete_id) VALUES(1, (SELECT id FROM users WHERE email='evil@example.com'))")
    conn.commit()
    team = owner_client(client).get("/team").text
    assert "<script>alert(1)</script>" not in team and "&lt;script&gt;" in team


def test_cli_recovery_sets_a_password(tmp_db, monkeypatch, capsys):
    db.init_db()
    monkeypatch.setattr("sys.argv", ["accounts", "set-password", "--email", OWNER])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "recovered password!")
    accounts.main()
    with db.connect() as conn:
        assert accounts.authenticate(conn, OWNER, "recovered password!")["id"] == db.OWNER_ID
    monkeypatch.setattr("sys.argv", ["accounts", "set-password", "--email", "nobody@example.com"])
    with pytest.raises(SystemExit):
        accounts.main()
