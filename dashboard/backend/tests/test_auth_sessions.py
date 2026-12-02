"""2.3: session lifetime (30-day sliding idle, 90-day absolute), refresh throttling, logout, revoke, session list."""
from datetime import timedelta

from app.auth import policy
from authkit import actions, make_user, sessions, sign_in


def _only_session(app, uid):
    (s,) = sessions(app, uid)
    return s


def test_session_dies_after_30_idle_days(auth_app, clock):
    uid, secret = make_user(auth_app, "a@x.io")
    c = sign_in(auth_app, clock, "a@x.io", secret)
    clock.advance(days=30, seconds=1)
    r = c.get("/api/summary")
    assert r.status_code == 401 and r.json()["code"] == "session_expired"
    assert sessions(auth_app, uid) == []
    assert "__Host-bsdash_session=" in r.headers["set-cookie"] and "Max-Age=0" in r.headers["set-cookie"]


def test_session_alive_just_before_30_idle_days(auth_app, clock):
    _, secret = make_user(auth_app, "a@x.io")
    c = sign_in(auth_app, clock, "a@x.io", secret)
    clock.advance(days=29, hours=23)
    assert c.get("/api/auth/sessions").status_code == 200


def test_active_session_still_dies_at_90_days(auth_app, clock):
    uid, secret = make_user(auth_app, "a@x.io")
    c = sign_in(auth_app, clock, "a@x.io", secret)
    login_at = _only_session(auth_app, uid).created_at
    for _ in range(4):  # days 20, 40, 60, 80
        clock.advance(days=20)
        assert c.get("/api/auth/me").status_code == 200
    clock.t = login_at + timedelta(days=89, hours=23)
    assert c.get("/api/auth/me").status_code == 200
    s = _only_session(auth_app, uid)
    assert s.expires_at == s.absolute_expires_at == login_at + timedelta(days=90)
    clock.t = login_at + timedelta(days=90)
    r = c.get("/api/auth/me")
    assert r.status_code == 401 and r.json()["code"] == "session_expired"


def test_refresh_extends_idle_expiry_but_never_past_absolute(auth_app, clock):
    uid, secret = make_user(auth_app, "a@x.io")
    c = sign_in(auth_app, clock, "a@x.io", secret)
    s0 = _only_session(auth_app, uid)
    t0 = s0.created_at
    assert s0.expires_at == t0 + policy.SESSION_IDLE
    assert s0.absolute_expires_at == t0 + policy.SESSION_ABSOLUTE
    clock.t = t0 + timedelta(days=10)
    r = c.get("/api/auth/me")
    assert "set-cookie" in r.headers  # cookie lifetime follows the refreshed expiry
    s = _only_session(auth_app, uid)
    assert s.expires_at == t0 + timedelta(days=40) and s.last_seen_at == clock.t
    for day in (35, 60, 85):
        clock.t = t0 + timedelta(days=day)
        assert c.get("/api/auth/me").status_code == 200
    s = _only_session(auth_app, uid)
    assert s.expires_at == t0 + timedelta(days=90)  # day 85 + 30 would be day 115
    assert s.absolute_expires_at == t0 + policy.SESSION_ABSOLUTE


def test_refresh_is_throttled(auth_app, clock):
    uid, secret = make_user(auth_app, "a@x.io")
    c = sign_in(auth_app, clock, "a@x.io", secret)
    before = _only_session(auth_app, uid)
    clock.advance(minutes=2)
    r = c.get("/api/auth/me")
    assert r.status_code == 200 and "set-cookie" not in r.headers
    assert _only_session(auth_app, uid).last_seen_at == before.last_seen_at
    clock.advance(minutes=4)
    c.get("/api/auth/me")
    assert _only_session(auth_app, uid).last_seen_at == clock.t


def test_list_revoke_logout_and_logout_all(auth_app, clock):
    uid, secret = make_user(auth_app, "a@x.io")
    laptop = sign_in(auth_app, clock, "a@x.io", secret)
    laptop.headers["User-Agent"] = "laptop"
    phone = sign_in(auth_app, clock, "a@x.io", secret)
    phone.headers["User-Agent"] = "phone"
    listed = laptop.get("/api/auth/sessions").json()
    assert len(listed) == 2 and sum(s["current"] for s in listed) == 1
    other = next(s for s in listed if not s["current"])
    assert laptop.delete(f"/api/auth/sessions/{other['id']}").status_code == 200
    assert phone.get("/api/auth/me").status_code == 401
    # someone else's session id is not found, not revoked
    vid, vsecret = make_user(auth_app, "v@x.io")
    victim = sign_in(auth_app, clock, "v@x.io", vsecret)
    vsid = victim.get("/api/auth/sessions").json()[0]["id"]
    assert laptop.delete(f"/api/auth/sessions/{vsid}").status_code == 404
    assert victim.get("/api/auth/me").status_code == 200

    tablet = sign_in(auth_app, clock, "a@x.io", secret)
    assert tablet.post("/api/auth/logout-all").status_code == 200
    for c in (laptop, tablet):
        assert c.get("/api/auth/me").status_code == 401
    assert sessions(auth_app, uid) == []
    assert victim.get("/api/auth/me").status_code == 200

    again = sign_in(auth_app, clock, "a@x.io", secret)
    r = again.post("/api/auth/logout")
    assert r.status_code == 200 and "Max-Age=0" in r.headers["set-cookie"]
    assert again.get("/api/auth/me").status_code == 401
    assert {"session_revoked", "logout_all", "logout"} <= set(actions(auth_app))
