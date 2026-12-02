"""Helpers for the auth tests: users straight in the database, TOTP codes on the fake clock, signed-in clients."""
from sqlalchemy import select

from app import clock
from app.auth.security import hash_password, new_totp_secret, totp_code_at, totp_step
from app.models import AuditLog, AuthSession, User
from conftest import browser

PW = "correct horse battery staple"


def make_user(app, email, role="user", enrolled=True, password=PW):
    """Returns (user id, TOTP secret or None)."""
    secret = new_totp_secret() if enrolled else None
    with app.state.sessionmaker() as db:
        u = User(email=email, password_hash=hash_password(password), role=role, created_at=clock.now())
        if secret:
            u.totp_secret_enc = app.state.totp_box.encrypt(secret)
            u.totp_confirmed_at = clock.now()
        db.add(u)
        db.commit()
        return u.id, secret


def code(secret, steps=0):
    return totp_code_at(secret, totp_step(clock.now()) + steps)


def next_step(fake_clock):
    """Move to the next 30 s TOTP step, so a new code is not a replay of the last one."""
    fake_clock.advance(seconds=30)


def sign_in(app, fake_clock, email, secret, password=PW, **client_kw):
    c = browser(app, **client_kw)
    r = c.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200 and r.json() == {"stage": "mfa"}, r.text
    r = c.post("/api/auth/2fa", json={"code": code(secret)})
    assert r.status_code == 200 and r.json() == {"stage": "full"}, r.text
    next_step(fake_clock)
    return c


def sessions(app, user_id=None):
    with app.state.sessionmaker() as db:
        q = select(AuthSession)
        if user_id is not None:
            q = q.where(AuthSession.user_id == user_id)
        return db.scalars(q).all()


def actions(app):
    with app.state.sessionmaker() as db:
        return [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.id))]


def session_cookie(c):
    return c.cookies.get("__Host-bsdash_session")
