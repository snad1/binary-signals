"""/api/po-accounts on the throwaway Postgres: encryption at rest, no session in any response, validation, step-up,
typed confirmation for REAL, scoping between users, audit, connection test with its guards and rate limit."""
import pytest
from sqlalchemy import text

from authkit import code, make_user, sign_in
from fake_po import DEMO_FRAME, DEMO_FRAME_2, REAL_FRAME, SECRETS, FakePO
from po_demo.config import DEMO_URLS

API = "/api/po-accounts"


@pytest.fixture
def po(auth_app):
    server = FakePO()
    auth_app.state.po_connect = server.connect
    return server


@pytest.fixture
def people(auth_app, clock):
    """Owner and two users, each signed in (2FA fresh)."""
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    aid, asec = make_user(auth_app, "alice@x.io")
    bid, bsec = make_user(auth_app, "bob@x.io")
    return {
        "owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec)),
        "alice": (aid, asec, sign_in(auth_app, clock, "alice@x.io", asec)),
        "bob": (bid, bsec, sign_in(auth_app, clock, "bob@x.io", bsec)),
    }


def create(c, label="Demo 1", kind="demo", frame=DEMO_FRAME, **extra):
    return c.post(API, json={"label": label, "kind": kind, "session_frame": frame, **extra})


def assert_no_secret(text_):
    for s in SECRETS:
        assert s not in text_


def audit_rows(app):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, user_id, ip, detail::text FROM audit_log WHERE action LIKE 'po_%' "
                               "ORDER BY id")).all()


def test_create_demo_returns_metadata_only_and_stores_ciphertext(auth_app, people):
    _, _, alice = people["alice"]
    r = create(alice)
    assert r.status_code == 201, r.text
    a = r.json()
    assert_no_secret(r.text)
    assert "session_frame" not in a and "session_enc" not in a
    assert (a["label"], a["kind"], a["enabled"], a["has_session"]) == ("Demo 1", "demo", False, True)
    assert len(a["session_fingerprint"]) == 8 and a["session_updated_at"]
    assert a["endpoints"] == list(DEMO_URLS)
    assert a["last_test"] is None
    with auth_app.state.sessionmaker() as db:
        raw = db.execute(text("SELECT row_to_json(p)::text, encode(session_enc, 'escape') FROM po_accounts p")).one()
    assert_no_secret(raw[0])
    assert_no_secret(raw[1])
    assert auth_app.state.po_box.decrypt(_enc(auth_app)) == DEMO_FRAME
    assert_no_secret(alice.get(API).text)
    rows = audit_rows(auth_app)
    assert [x.action for x in rows] == ["po_account_created"]
    assert rows[0].user_id == people["alice"][0] and rows[0].ip
    assert '"kind": "demo"' in rows[0].detail and f'"account": {a["id"]}' in rows[0].detail
    assert_no_secret(rows[0].detail)


def _enc(app):
    with app.state.sessionmaker() as db:
        return bytes(db.execute(text("SELECT session_enc FROM po_accounts")).scalar())


def test_ciphertext_needs_the_po_key_not_the_totp_key(auth_app, people):
    create(people["alice"][2])
    with pytest.raises(ValueError):
        auth_app.state.totp_box.decrypt(_enc(auth_app))


def test_real_account_defaults_to_no_endpoints_and_disabled(people):
    r = create(people["alice"][2], label="Live", kind="real", frame=REAL_FRAME)
    assert r.status_code == 201, r.text
    assert (r.json()["endpoints"], r.json()["enabled"]) == ([], False)
    assert_no_secret(r.text)


@pytest.mark.parametrize("kind,frame,status,code_", [
    ("demo", REAL_FRAME, 400, "invalid_frame"),
    ("real", DEMO_FRAME, 400, "invalid_frame"),
    ("demo", "not a frame", 400, "invalid_frame"),
    ("demo", '42["auth",{"isDemo":1}]', 400, "invalid_frame"),
    ("live", DEMO_FRAME, 422, None),
])
def test_create_validation_never_echoes_the_frame(people, kind, frame, status, code_):
    r = create(people["alice"][2], kind=kind, frame=frame)
    assert r.status_code == status, r.text
    if code_:
        assert r.json()["code"] == code_
    assert_no_secret(r.text)


def test_422_does_not_echo_the_body(people):
    r = people["alice"][2].post(API, json={"label": "", "session_frame": DEMO_FRAME})
    assert r.status_code == 422
    assert_no_secret(r.text)


@pytest.mark.parametrize("urls", [["wss://evil.example/socket.io/"], ["ws://demo-api-eu.po.market/"],
                                  ["wss://po.market.evil.example/"]])
def test_endpoint_allow_list_on_create_and_patch(people, urls):
    c = people["alice"][2]
    r = create(c, endpoints=urls)
    assert r.status_code == 400 and r.json()["code"] == "invalid_endpoint"
    acc = create(c).json()
    r = c.patch(f"{API}/{acc['id']}", json={"endpoints": urls})
    assert r.status_code == 400 and r.json()["code"] == "invalid_endpoint"
    assert c.get(API).json()[0]["endpoints"] == list(DEMO_URLS)


def test_patch_endpoints_needs_step_up_but_rename_does_not(auth_app, people, clock):
    _, sec, c = people["alice"]
    acc = create(c).json()
    clock.advance(minutes=16)
    r = c.patch(f"{API}/{acc['id']}", json={"label": "Renamed"})
    assert r.status_code == 200 and r.json()["label"] == "Renamed"
    new = ["wss://try-demo-eu.po.market/socket.io/?EIO=4&transport=websocket"]
    r = c.patch(f"{API}/{acc['id']}", json={"endpoints": new})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert c.post("/api/auth/step-up", json={"code": code(sec)}).status_code == 200
    r = c.patch(f"{API}/{acc['id']}", json={"endpoints": new})
    assert r.status_code == 200 and r.json()["endpoints"] == new
    assert [x.action for x in audit_rows(auth_app)][-2:] == ["po_account_updated", "po_account_updated"]


def test_step_up_needed_for_create_replace_delete(people, clock):
    _, sec, c = people["alice"]
    acc = create(c).json()
    clock.advance(minutes=16)
    for r in (create(c, label="Second"),
              c.put(f"{API}/{acc['id']}/session", json={"session_frame": DEMO_FRAME_2}),
              c.delete(f"{API}/{acc['id']}")):
        assert r.status_code == 403 and r.json()["code"] == "step_up_required", r.text
    assert len(c.get(API).json()) == 1
    assert c.get(API).json()[0]["session_fingerprint"] == acc["session_fingerprint"]


def test_replace_session_changes_fingerprint_and_clears_last_test(auth_app, people, po, clock):
    c = people["alice"][2]
    acc = create(c).json()
    assert c.post(f"{API}/{acc['id']}/test").json()["last_test"]["ok"] is True
    clock.advance(minutes=1)
    r = c.put(f"{API}/{acc['id']}/session", json={"session_frame": DEMO_FRAME_2})
    assert r.status_code == 200, r.text
    assert r.json()["session_fingerprint"] != acc["session_fingerprint"]
    assert r.json()["last_test"] is None
    assert_no_secret(r.text)
    assert auth_app.state.po_box.decrypt(_enc(auth_app)) == DEMO_FRAME_2
    r = c.put(f"{API}/{acc['id']}/session", json={"session_frame": REAL_FRAME})
    assert r.status_code == 400 and r.json()["code"] == "invalid_frame"
    assert "po_account_session_replaced" in [x.action for x in audit_rows(auth_app)]


def test_delete_keeps_the_audit_record(auth_app, people, clock):
    uid, _, c = people["alice"]
    acc = create(c).json()
    assert c.delete(f"{API}/{acc['id']}").status_code == 200
    assert c.get(API).json() == []
    with auth_app.state.sessionmaker() as db:
        assert db.execute(text("SELECT count(*) FROM po_accounts")).scalar() == 0
    last = audit_rows(auth_app)[-1]
    assert last.action == "po_account_deleted" and last.user_id == uid
    assert '"label": "Demo 1"' in last.detail and '"kind": "demo"' in last.detail


def test_demo_enable_disable_without_2fa(auth_app, people, clock):
    c = people["alice"][2]
    acc = create(c).json()
    clock.advance(minutes=16)
    assert c.post(f"{API}/{acc['id']}/enable", json={}).json()["enabled"] is True
    assert c.post(f"{API}/{acc['id']}/disable").json()["enabled"] is False
    assert [x.action for x in audit_rows(auth_app)][-2:] == ["po_account_enabled", "po_account_disabled"]


def test_real_enable_needs_step_up_and_typed_label(auth_app, people, clock):
    _, sec, c = people["alice"]
    acc = create(c, label="My Real", kind="real", frame=REAL_FRAME).json()
    url = f"{API}/{acc['id']}/enable"
    clock.advance(minutes=16)
    r = c.post(url, json={"confirm": "My Real"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert c.post("/api/auth/step-up", json={"code": code(sec)}).status_code == 200
    for wrong in (None, "", "my real", "My Rea"):
        r = c.post(url, json={"confirm": wrong})
        assert r.status_code == 400 and r.json()["code"] == "confirmation_mismatch"
    assert c.get(API).json()[0]["enabled"] is False
    r = c.post(url, json={"confirm": " My Real "})
    assert r.status_code == 200 and r.json()["enabled"] is True
    clock.advance(minutes=16)
    r = c.post(f"{API}/{acc['id']}/disable")
    assert r.status_code == 200 and r.json()["enabled"] is False
    rows = audit_rows(auth_app)
    assert [x.action for x in rows][-2:] == ["po_account_enabled", "po_account_disabled"]
    assert '"kind": "real"' in rows[-2].detail


def test_scoping_between_users(people, po):
    _, _, alice = people["alice"]
    _, _, bob = people["bob"]
    mine = create(alice).json()
    create(bob, label="Bob demo", frame=DEMO_FRAME_2)
    assert [a["label"] for a in bob.get(API).json()] == ["Bob demo"]
    assert [a["label"] for a in alice.get(API).json()] == ["Demo 1"]
    u = f"{API}/{mine['id']}"
    for r in (bob.patch(u, json={"label": "x"}), bob.put(f"{u}/session", json={"session_frame": DEMO_FRAME_2}),
              bob.post(f"{u}/enable", json={}), bob.post(f"{u}/disable"), bob.delete(u), bob.post(f"{u}/test")):
        assert r.status_code == 404 and r.json()["code"] == "not_found", r.text
    assert po.urls == []
    assert alice.get(API).json()[0]["label"] == "Demo 1"


def test_users_cannot_create_for_someone_else(people):
    bob_id = people["bob"][0]
    r = create(people["alice"][2], user_id=bob_id)
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert people["bob"][2].get(API).json() == []


def test_owner_sees_everyone_and_creates_for_others_with_step_up(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    alice_id = people["alice"][0]
    create(people["alice"][2])
    create(people["bob"][2], label="Bob demo", frame=DEMO_FRAME_2)
    rows = owner.get(API).json()
    assert sorted((a["user_email"], a["label"]) for a in rows) == [("alice@x.io", "Demo 1"), ("bob@x.io", "Bob demo")]
    assert_no_secret(owner.get(API).text)
    clock.advance(minutes=16)
    r = create(owner, label="For Alice", user_id=alice_id)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert owner.post("/api/auth/step-up", json={"code": code(osec)}).status_code == 200
    r = create(owner, label="For Alice", user_id=alice_id)
    assert r.status_code == 201 and r.json()["user_id"] == alice_id
    assert "For Alice" in [a["label"] for a in people["alice"][2].get(API).json()]
    assert create(owner, user_id=99999).status_code == 404
    last = audit_rows(auth_app)[-1]
    assert last.user_id == oid and f'"account_user": {alice_id}' in last.detail


def test_meta(auth_app, people):
    m = people["alice"][2].get(f"{API}/meta").json()
    assert m["default_endpoints"] == {"demo": list(DEMO_URLS), "real": [], "tournament": []}
    assert m["allowed_domains"] == ["po.market", "pocketoption.com"]
    assert m["bot_session_guard"] is False and m["test_timeout_s"] == 30


def test_needs_sign_in_and_csrf(auth_app, people):
    from conftest import browser
    assert browser(auth_app).get(API).status_code == 401
    r = browser(auth_app, csrf=False).post(API, json={})
    assert r.status_code == 403 and r.json()["code"] == "csrf"


def test_connection_test_ok_and_rate_limited(auth_app, people, po, clock):
    c = people["alice"][2]
    acc = create(c).json()
    r = c.post(f"{API}/{acc['id']}/test")
    assert r.status_code == 200, r.text
    t = r.json()["last_test"]
    assert (t["ok"], t["balance"], t["is_demo"], t["error"]) == (True, 9876.5, True, None)
    assert po.auth_frames == [DEMO_FRAME] and po.order_frames == [] and po.closed == 1
    clock.advance(seconds=30)
    r = c.post(f"{API}/{acc['id']}/test")
    assert r.status_code == 429 and r.json()["code"] == "rate_limited" and "31 s" in r.json()["detail"]
    assert len(po.urls) == 1
    clock.advance(seconds=31)
    assert c.post(f"{API}/{acc['id']}/test").status_code == 200
    assert len(po.urls) == 2
    rows = [x for x in audit_rows(auth_app) if x.action == "po_account_tested"]
    assert len(rows) == 2 and '"ok": true' in rows[0].detail
    for x in rows:
        assert_no_secret(x.detail)


def test_connection_test_server_says_real_is_refused(auth_app, people, po):
    po.mode = "real"
    c = people["alice"][2]
    acc = create(c).json()
    t = c.post(f"{API}/{acc['id']}/test").json()["last_test"]
    assert (t["ok"], t["is_demo"], t["balance"]) == (False, False, None)
    assert "did not confirm a demo account" in t["error"]
    assert po.order_frames == [] and po.closed == 1
    assert c.get(API).json()[0]["last_test"]["ok"] is False


def test_connection_test_timeout(auth_app, people, po):
    po.mode = "silent"
    auth_app.state.settings.po_test_timeout_s = 0.3
    c = people["alice"][2]
    acc = create(c).json()
    t = c.post(f"{API}/{acc['id']}/test").json()["last_test"]
    assert t["ok"] is False and t["error"] == "No answer from Pocket Option within 0.3 s."
    assert po.order_frames == []


def test_connection_test_only_for_demo_and_needs_endpoints(people, po, clock):
    c = people["alice"][2]
    real = create(c, label="R", kind="real", frame=REAL_FRAME).json()
    r = c.post(f"{API}/{real['id']}/test")
    assert r.status_code == 409 and r.json()["code"] == "not_supported"
    demo = create(c, endpoints=[]).json()
    r = c.post(f"{API}/{demo['id']}/test")
    assert r.status_code == 409 and r.json()["code"] == "no_endpoints"
    assert po.urls == []


def test_connection_test_refuses_the_demo_bot_session(auth_app, people, po, tmp_path):
    ssid = tmp_path / "bot-ssid"
    # same session, other uid: still the bot's socket
    ssid.write_text(DEMO_FRAME.replace('"uid":7', '"uid":1') + "\n")
    auth_app.state.settings.po_demo_ssid_path = str(ssid)
    c = people["alice"][2]
    m = c.get(f"{API}/meta").json()
    assert m["bot_session_guard"] is True
    same = create(c).json()
    r = c.post(f"{API}/{same['id']}/test")
    assert r.status_code == 409 and r.json()["code"] == "bot_session"
    assert po.urls == []
    other = create(c, label="Other", frame=DEMO_FRAME_2).json()
    assert c.post(f"{API}/{other['id']}/test").json()["last_test"]["ok"] is True
    # refused attempts do not use up the rate-limit slot
    assert c.get(API).json()[0]["last_test"] is None


def test_unreadable_bot_session_file_refuses_every_test(auth_app, people, po, tmp_path):
    auth_app.state.settings.po_demo_ssid_path = str(tmp_path / "missing")
    c = people["alice"][2]
    acc = create(c, frame=DEMO_FRAME_2).json()
    r = c.post(f"{API}/{acc['id']}/test")
    assert r.status_code == 409 and r.json()["code"] == "bot_session_unknown"
    assert po.urls == []


def test_enable_without_session_is_refused(auth_app, people):
    uid, _, c = people["alice"]
    with auth_app.state.sessionmaker() as db:
        aid = db.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'empty') RETURNING id"),
                         {"u": uid}).scalar()
        db.commit()
    r = c.post(f"{API}/{aid}/enable", json={})
    assert r.status_code == 409 and r.json()["code"] == "no_session"
    assert c.get(API).json()[0]["has_session"] is False
