"""2.1 / 2.2: login, generic errors, lockout, rate limit, TOTP (skew, replay), enrolment, recovery codes, CSRF."""
import pytest
from sqlalchemy import select, text

from app.auth import policy, routes
from app.auth.security import sha256_hex
from app.models import AuthSession, LoginFailure, RecoveryCode, User
from authkit import PW, actions, code, make_user, next_step, session_cookie, sign_in
from conftest import browser


def test_login_then_2fa_gives_a_full_session_with_safe_cookie(auth_app, clock):
    make_user(auth_app, "a@x.io")
    _, secret = make_user(auth_app, "b@x.io")
    c = browser(auth_app)
    r = c.post("/api/auth/login", json={"email": "  B@X.io ", "password": PW})
    assert r.json() == {"stage": "mfa"}
    set_cookie = r.headers["set-cookie"]
    assert set_cookie.startswith("__Host-bsdash_session=")
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert flag.lower() in set_cookie.lower()
    pending = session_cookie(c)
    # password alone is not enough to reach the app
    r = c.get("/api/summary")
    assert r.status_code == 401 and r.json()["code"] == "mfa_required"
    r = c.post("/api/auth/2fa", json={"code": code(secret)})
    assert r.status_code == 200
    # a new token after 2FA: the pre-2FA cookie value is dead (no session fixation)
    assert session_cookie(c) != pending
    assert c.get("/api/auth/sessions").status_code == 200
    me = c.get("/api/auth/me").json()
    assert (me["email"], me["role"], me["stage"]) == ("b@x.io", "user", "full")
    old = browser(auth_app)
    old.cookies.set("__Host-bsdash_session", pending)
    assert old.get("/api/auth/me").status_code == 401
    assert actions(auth_app)[-1] == "login_success"


def test_wrong_password_and_unknown_email_look_the_same(auth_app, clock, monkeypatch):
    make_user(auth_app, "a@x.io")
    calls = []
    real = routes.verify_password
    monkeypatch.setattr(routes, "verify_password", lambda h, p: calls.append(h) or real(h, p))
    c = browser(auth_app)
    bad_pw = c.post("/api/auth/login", json={"email": "a@x.io", "password": "nope nope nope"})
    no_user = c.post("/api/auth/login", json={"email": "ghost@x.io", "password": "nope nope nope"})
    assert bad_pw.status_code == no_user.status_code == 401
    assert bad_pw.json() == no_user.json() == {"detail": "Email or password is wrong.", "code": "invalid_credentials"}
    # one argon2 verification each, the unknown email against a dummy hash
    assert len(calls) == 2 and calls[0] is not None and calls[1] is None
    assert "set-cookie" not in bad_pw.headers


def test_account_lockout_after_repeated_failures_then_recovers(auth_app, clock):
    _, secret = make_user(auth_app, "a@x.io")
    c = browser(auth_app)
    for _ in range(policy.MAX_FAILURES_PER_ACCOUNT):
        assert c.post("/api/auth/login", json={"email": "a@x.io", "password": "wrong password!"}).status_code == 401
    r = c.post("/api/auth/login", json={"email": "a@x.io", "password": PW})
    assert r.status_code == 429 and r.json()["code"] == "too_many_attempts"
    # an unknown email locks the same way, so lockout does not reveal which emails exist
    for _ in range(policy.MAX_FAILURES_PER_ACCOUNT):
        c.post("/api/auth/login", json={"email": "ghost@x.io", "password": "wrong password!"})
    assert c.post("/api/auth/login", json={"email": "ghost@x.io", "password": PW}).status_code == 429
    clock.advance(minutes=15, seconds=1)
    assert c.post("/api/auth/login", json={"email": "a@x.io", "password": PW}).status_code == 200
    assert "login_locked" in actions(auth_app)


def test_ip_rate_limit_uses_the_last_forwarded_hop(auth_app, clock):
    make_user(auth_app, "a@x.io")
    attacker = browser(auth_app)
    attacker.headers["X-Forwarded-For"] = "6.6.6.6, 203.0.113.9"
    for i in range(policy.MAX_FAILURES_PER_IP):
        r = attacker.post("/api/auth/login", json={"email": f"u{i}@x.io", "password": "wrong password!"})
        assert r.status_code == 401
    # a forged first hop does not help: the proxy-added last one counts
    attacker.headers["X-Forwarded-For"] = "1.2.3.4, 203.0.113.9"
    assert attacker.post("/api/auth/login", json={"email": "a@x.io", "password": PW}).status_code == 429
    other = browser(auth_app)
    other.headers["X-Forwarded-For"] = "198.51.100.7"
    assert other.post("/api/auth/login", json={"email": "a@x.io", "password": PW}).status_code == 200
    with auth_app.state.sessionmaker() as db:
        assert set(db.scalars(select(LoginFailure.ip))) == {"203.0.113.9"}


def test_totp_skew_window_and_replay(auth_app, clock):
    _, secret = make_user(auth_app, "a@x.io")
    c = browser(auth_app)
    c.post("/api/auth/login", json={"email": "a@x.io", "password": PW})
    for far in (-2, 2):
        r = c.post("/api/auth/2fa", json={"code": code(secret, far)})
        assert r.status_code == 400 and r.json()["code"] == "invalid_code"
    previous = code(secret, -1)
    assert c.post("/api/auth/2fa", json={"code": previous}).status_code == 200
    # step-up with the same code, or any code from a step at or before it: replay, rejected
    for replay in (previous, code(secret, -1)):
        assert c.post("/api/auth/step-up", json={"code": replay}).status_code == 400
    assert c.post("/api/auth/step-up", json={"code": code(secret)}).status_code == 200
    assert c.post("/api/auth/step-up", json={"code": code(secret)}).status_code == 400
    next_step(clock)
    assert c.post("/api/auth/step-up", json={"code": code(secret)}).status_code == 200


def test_2fa_guessing_is_locked_out(auth_app, clock):
    _, secret = make_user(auth_app, "a@x.io")
    c = browser(auth_app)
    c.post("/api/auth/login", json={"email": "a@x.io", "password": PW})
    for _ in range(policy.MAX_FAILURES_PER_ACCOUNT - 1):
        assert c.post("/api/auth/2fa", json={"code": "000000"}).status_code == 400
    assert c.post("/api/auth/2fa", json={"code": "000000"}).status_code == 400
    assert c.post("/api/auth/2fa", json={"code": code(secret)}).status_code == 429


def test_pending_login_expires(auth_app, clock):
    _, secret = make_user(auth_app, "a@x.io")
    c = browser(auth_app)
    c.post("/api/auth/login", json={"email": "a@x.io", "password": PW})
    clock.advance(minutes=15, seconds=1)
    r = c.post("/api/auth/2fa", json={"code": code(secret)})
    assert r.status_code == 401 and r.json()["code"] == "session_expired"


def test_enrolment_qr_recovery_codes_and_single_use(auth_app, clock):
    make_user(auth_app, "new@x.io", enrolled=False)
    c = browser(auth_app)
    assert c.post("/api/auth/login", json={"email": "new@x.io", "password": PW}).json() == {"stage": "enrol"}
    r = c.get("/api/summary")
    assert r.status_code == 401 and r.json()["code"] == "enrol_required"
    start = c.post("/api/auth/enrol/start").json()
    assert start["qr_svg"].startswith("data:image/svg+xml")
    assert start["otpauth_uri"].startswith("otpauth://totp/") and "issuer=binary-signals" in start["otpauth_uri"]
    secret = start["secret"]
    assert c.post("/api/auth/enrol/confirm", json={"code": "123456"}).status_code == 400
    r = c.post("/api/auth/enrol/confirm", json={"code": code(secret)})
    assert r.status_code == 200
    codes = r.json()["recovery_codes"]
    assert len(codes) == len(set(codes)) == policy.RECOVERY_CODE_COUNT
    assert c.get("/api/auth/sessions").status_code == 200
    assert c.post("/api/auth/enrol/start").status_code == 400  # cannot re-enrol over a working authenticator
    assert c.get("/api/auth/me").json()["recovery_codes_left"] == 10
    assert c.post("/api/auth/logout").status_code == 200

    def recovery_login(rc):
        b = browser(auth_app)
        b.post("/api/auth/login", json={"email": "new@x.io", "password": PW})
        return b, b.post("/api/auth/2fa", json={"recovery_code": rc})

    b, r = recovery_login(codes[0].lower().replace("-", " "))
    assert r.status_code == 200
    assert b.get("/api/auth/me").json()["recovery_codes_left"] == 9
    _, r = recovery_login(codes[0])
    assert r.status_code == 400
    acts = actions(auth_app)
    assert {"2fa_enrolled", "recovery_code_used", "login_success", "logout"} <= set(acts)


def test_only_hashes_and_ciphertext_are_stored(auth_app, clock):
    owner_id, osecret = make_user(auth_app, "boss@x.io", role="owner")
    c = sign_in(auth_app, clock, "boss@x.io", osecret)
    token = session_cookie(c)
    invite = c.post("/api/admin/invites", json={"email": "friend@x.io"}).json()
    invite_token = invite["path"].rsplit("/", 1)[1]
    friend = browser(auth_app)
    friend.post("/api/invites/accept", json={"token": invite_token, "password": "a long friend password"})
    secret = friend.post("/api/auth/enrol/start").json()["secret"]
    codes = friend.post("/api/auth/enrol/confirm", json={"code": code(secret)}).json()["recovery_codes"]
    with auth_app.state.sessionmaker() as db:
        dump = " ".join(str(row) for t in ("users", "auth_sessions", "invites", "recovery_codes", "audit_log")
                        for row in db.execute(text(f"SELECT * FROM {t}")).all())
        for plain in [token, session_cookie(friend), invite_token, secret, osecret, *codes, "a long friend password"]:
            assert plain not in dump
        assert db.scalar(select(AuthSession.id).where(AuthSession.token_hash == sha256_hex(token))) is not None
        friend_user = db.scalar(select(User).where(User.email == "friend@x.io"))
        assert friend_user.password_hash.startswith("$argon2id$")
        assert auth_app.state.totp_box.decrypt(friend_user.totp_secret_enc) == secret
        assert db.scalar(select(RecoveryCode.code_hash).limit(1)) is not None


@pytest.mark.parametrize("method,path,body", [
    ("post", "/api/auth/login", {"email": "a@x.io", "password": PW}),
    ("post", "/api/auth/logout", None),
    ("post", "/api/invites/accept", {"token": "t", "password": "x" * 20}),
    ("delete", "/api/auth/sessions/00000000-0000-0000-0000-000000000000", None),
])
def test_state_changing_requests_need_the_csrf_header(auth_app, clock, method, path, body):
    make_user(auth_app, "a@x.io")
    c = browser(auth_app, csrf=False)
    r = c.request(method.upper(), path, json=body)
    assert r.status_code == 403 and r.json()["code"] == "csrf"
    c.headers["X-Requested-With"] = "something-else"
    assert c.request(method.upper(), path, json=body).status_code == 403
    # reads do not need it
    assert c.get("/api/healthz").status_code == 200
