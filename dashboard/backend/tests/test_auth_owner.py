"""Step-up 2FA, roles, invites (expiry, single use), disabling users, audit log, owner bootstrap CLI."""
import pytest
from sqlalchemy import select

from app import cli
from app.auth.deps import owned
from app.models import AuditLog, PoAccount, User
from app.settings import get_settings
from authkit import PW, actions, code, make_user, next_step, sign_in
from conftest import browser


@pytest.fixture
def owner(auth_app, clock):
    uid, secret = make_user(auth_app, "boss@x.io", role="owner")
    return uid, secret, sign_in(auth_app, clock, "boss@x.io", secret)


def test_step_up_403_then_code_then_retry_succeeds(auth_app, clock, owner):
    _, secret, c = owner
    # login itself was a 2FA, so right after it no extra code is needed
    assert c.post("/api/admin/invites", json={"email": "one@x.io"}).status_code == 201
    clock.advance(minutes=15, seconds=1)
    r = c.post("/api/admin/invites", json={"email": "two@x.io"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    bad = c.post("/api/auth/step-up", json={"code": "000000"})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_code"
    assert c.post("/api/auth/step-up", json={"code": code(secret)}).status_code == 200
    assert c.post("/api/admin/invites", json={"email": "two@x.io"}).status_code == 201
    assert {"step_up", "step_up_failure", "invite_created"} <= set(actions(auth_app))


def test_recovery_code_regeneration_needs_step_up(auth_app, clock):
    make_user(auth_app, "a@x.io", enrolled=False)
    c = browser(auth_app)
    c.post("/api/auth/login", json={"email": "a@x.io", "password": PW})
    secret = c.post("/api/auth/enrol/start").json()["secret"]
    old = c.post("/api/auth/enrol/confirm", json={"code": code(secret)}).json()["recovery_codes"]
    next_step(clock)
    clock.advance(minutes=16)
    assert c.post("/api/auth/recovery-codes").json()["code"] == "step_up_required"
    c.post("/api/auth/step-up", json={"code": code(secret)})
    new = c.post("/api/auth/recovery-codes").json()["recovery_codes"]
    assert len(new) == 10 and not set(new) & set(old)
    b = browser(auth_app)
    b.post("/api/auth/login", json={"email": "a@x.io", "password": PW})
    assert b.post("/api/auth/2fa", json={"recovery_code": old[0]}).status_code == 400
    assert b.post("/api/auth/2fa", json={"recovery_code": new[0]}).status_code == 200


def test_roles_owner_only_routes(auth_app, clock, owner):
    _, _, boss = owner
    _, secret = make_user(auth_app, "u@x.io")
    user = sign_in(auth_app, clock, "u@x.io", secret)
    for method, path in [("GET", "/api/admin/users"), ("GET", "/api/admin/invites"), ("GET", "/api/admin/audit"),
                         ("POST", "/api/admin/invites"), ("POST", "/api/admin/users/1/disable")]:
        r = user.request(method, path, json={"email": "z@x.io"})
        assert r.status_code == 403 and r.json()["code"] == "forbidden", path
        assert browser(auth_app).request(method, path, json={"email": "z@x.io"}).status_code == 401
    users = boss.get("/api/admin/users").json()
    assert [(u["email"], u["role"], u["two_factor"], u["active_sessions"]) for u in users] == [
        ("boss@x.io", "owner", True, 1), ("u@x.io", "user", True, 1)]


def test_owned_query_scopes_rows_to_the_user(auth_app, clock):
    boss_id, _ = make_user(auth_app, "boss@x.io", role="owner")
    uid, _ = make_user(auth_app, "u@x.io")
    with auth_app.state.sessionmaker() as db:
        db.add_all([PoAccount(user_id=boss_id, label="boss demo"), PoAccount(user_id=uid, label="user demo")])
        db.commit()
        boss, user = db.get(User, boss_id), db.get(User, uid)
        assert set(db.scalars(owned(select(PoAccount.label), PoAccount, user))) == {"user demo"}
        assert set(db.scalars(owned(select(PoAccount.label), PoAccount, boss))) == {"boss demo", "user demo"}


def test_invite_is_single_use_expires_and_needs_enrolment(auth_app, clock, owner):
    _, _, boss = owner
    r = boss.post("/api/admin/invites", json={"email": "Friend@X.io"})
    assert r.status_code == 201
    inv = r.json()
    assert inv["email"] == "friend@x.io" and inv["status"] == "pending" and inv["path"].startswith("/invite/")
    token = inv["path"].rsplit("/", 1)[1]
    assert "path" not in boss.get("/api/admin/invites").json()[0]
    anon = browser(auth_app)
    assert anon.get(f"/api/invites/{token}").json()["email"] == "friend@x.io"
    assert anon.post("/api/invites/accept", json={"token": token, "password": "short"}).status_code == 422
    r = anon.post("/api/invites/accept", json={"token": token, "password": "a long friend password"})
    assert r.status_code == 200 and r.json() == {"stage": "enrol"}
    assert anon.get("/api/summary").json()["code"] == "enrol_required"
    again = browser(auth_app)
    for r in (again.get(f"/api/invites/{token}"),
              again.post("/api/invites/accept", json={"token": token, "password": "another long password"})):
        assert r.status_code == 404 and r.json()["code"] == "invite_invalid"
    assert boss.get("/api/admin/invites").json()[0]["status"] == "used"
    assert boss.post("/api/admin/invites", json={"email": "friend@x.io"}).status_code == 409

    late = boss.post("/api/admin/invites", json={"email": "late@x.io"}).json()["path"].rsplit("/", 1)[1]
    revoked = boss.post("/api/admin/invites", json={"email": "nope@x.io"}).json()
    assert boss.delete(f"/api/admin/invites/{revoked['id']}").status_code == 200
    rtoken = revoked["path"].rsplit("/", 1)[1]
    assert anon.get(f"/api/invites/{rtoken}").status_code == 404
    clock.advance(days=7, seconds=1)
    assert anon.get(f"/api/invites/{late}").status_code == 404
    assert browser(auth_app).post("/api/invites/accept",
                                  json={"token": late, "password": "a long late password"}).status_code == 404
    assert {"invite_created", "invite_used", "invite_revoked"} <= set(actions(auth_app))


def test_disable_user_kills_sessions_and_blocks_login(auth_app, clock, owner):
    boss_id, _, boss = owner
    uid, secret = make_user(auth_app, "u@x.io")
    user = sign_in(auth_app, clock, "u@x.io", secret)
    assert boss.post(f"/api/admin/users/{boss_id}/disable").status_code == 400
    assert boss.post(f"/api/admin/users/{uid}/disable").status_code == 200
    assert user.get("/api/auth/me").status_code == 401
    r = browser(auth_app).post("/api/auth/login", json={"email": "u@x.io", "password": PW})
    assert r.status_code == 401 and r.json()["code"] == "invalid_credentials"
    row = next(u for u in boss.get("/api/admin/users").json() if u["id"] == uid)
    assert row["disabled"] is True and row["active_sessions"] == 0
    assert boss.post(f"/api/admin/users/{uid}/enable").status_code == 200
    assert sign_in(auth_app, clock, "u@x.io", secret).get("/api/auth/me").status_code == 200


def test_audit_log_records_who_what_when_where(auth_app, clock, owner):
    _, _, boss = owner
    browser(auth_app).post("/api/auth/login", json={"email": "boss@x.io", "password": "not the password"})
    boss.headers["User-Agent"] = "boss-browser"
    boss.post("/api/admin/invites", json={"email": "z@x.io"})
    rows = boss.get("/api/admin/audit").json()
    assert rows[0]["action"] == "invite_created" and rows[0]["email"] == "boss@x.io"
    assert rows[0]["user_agent"] == "boss-browser" and rows[0]["ip"] and rows[0]["at"]
    assert rows[0]["detail"]["email"] == "z@x.io"
    fail = next(r for r in rows if r["action"] == "login_failure")
    assert fail["detail"] == {"reason": "bad_password"}
    assert [r["action"] for r in boss.get("/api/admin/audit", params={"action": "login_success"}).json()] == [
        "login_success"]
    assert len(boss.get("/api/admin/audit", params={"limit": 1}).json()) == 1
    older = boss.get("/api/admin/audit", params={"before": rows[0]["id"]}).json()
    assert all(r["id"] < rows[0]["id"] for r in older)


def test_cli_creates_the_owner_once_without_echoing_the_password(auth_app, auth_db_url, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", auth_db_url)
    get_settings.cache_clear()
    secret_pw = "the owner password 123"
    answers = iter([secret_pw, secret_pw])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    try:
        assert cli.main(["create-owner", "--email", "Boss@Example.com"]) == 0
        out = capsys.readouterr()
        assert secret_pw not in out.out + out.err
        with auth_app.state.sessionmaker() as db:
            u = db.scalar(select(User))
            assert (u.email, u.role, u.totp_confirmed_at) == ("boss@example.com", "owner", None)
            assert u.password_hash.startswith("$argon2id$") and secret_pw not in u.password_hash
            assert db.scalar(select(AuditLog.action)) == "owner_created"
        answers = iter([secret_pw, secret_pw])
        with pytest.raises(SystemExit, match="already exists"):
            cli.main(["create-owner", "--email", "other@example.com"])
        # the new owner signs in and is sent to 2FA enrolment
        c = browser(auth_app)
        assert c.post("/api/auth/login", json={"email": "boss@example.com", "password": secret_pw}).json() == {
            "stage": "enrol"}
    finally:
        get_settings.cache_clear()


def test_cli_rejects_mismatched_or_short_passwords(auth_app, auth_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", auth_db_url)
    get_settings.cache_clear()
    try:
        for answers in (["a long password one", "a long password two"], ["short"]):
            it = iter(answers)
            monkeypatch.setattr(cli.getpass, "getpass", lambda prompt, it=it: next(it))
            with pytest.raises(SystemExit):
                cli.main(["create-owner", "--email", "boss@example.com"])
        with pytest.raises(SystemExit, match="valid"):
            cli.main(["create-owner", "--email", "not an email"])
        with auth_app.state.sessionmaker() as db:
            assert db.scalar(select(User)) is None
    finally:
        get_settings.cache_clear()


def test_bot_figures_are_owner_only_until_epic_3(auth_app, clock, owner):
    # Snad 2026-12-02: until users have their own PO accounts, only the owner sees the demo bot numbers.
    _, _, boss = owner
    assert boss.get("/api/summary").status_code == 200
    assert boss.get("/api/health").status_code == 200
    _, secret = make_user(auth_app, "member@x.io")
    member = sign_in(auth_app, clock, "member@x.io", secret)
    assert member.get("/api/summary").status_code == 403
    assert member.get("/api/health").status_code == 403
    assert member.get("/api/healthz").status_code == 200
