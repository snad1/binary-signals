"""Epic 6 controls and access on the throwaway Postgres: desired pause / resume / stop / clear-HALT state per PO
account with history and audit, the step-up rules (pause and stop: normal session on DEMO; resume and clear-HALT:
step-up; REAL: step-up for all), owner-only access, and that no control ever writes into the bot's data dir."""
import hashlib
import os

import pytest
from sqlalchemy import text

from app import clock as app_clock
from app.models import PoAccount
from authkit import code, make_user, sign_in

API = "/api/live"


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    aid, asec = make_user(auth_app, "alice@x.io")
    return {"owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec)),
            "alice": (aid, asec, sign_in(auth_app, clock, "alice@x.io", asec))}


def account(app, user_id, label="Demo", kind="demo", balance=None):
    with app.state.sessionmaker() as db:
        a = PoAccount(user_id=user_id, label=label, kind=kind, endpoints={"urls": []}, created_at=app_clock.now())
        if balance is not None:
            a.last_test_at, a.last_test_ok, a.last_test_balance = app_clock.now(), True, balance
        db.add(a)
        db.commit()
        return a.id


def step_up(c, sec, clock):
    clock.advance(seconds=30)
    assert c.post("/api/auth/step-up", json={"code": code(sec)}).status_code == 200


def stale_2fa(clock):
    clock.advance(minutes=20)


def act(c, acc, action):
    return c.post(f"{API}/accounts/{acc}/control", json={"action": action})


def audit_rows(app):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, user_id, detail FROM audit_log WHERE action LIKE 'bot_control%' "
                               "ORDER BY id")).all()


def data_dir_digest(app):
    d = os.path.dirname(app.state.settings.po_demo_db)
    return {f: hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest() for f in sorted(os.listdir(d))}


def test_live_is_scoped_to_the_callers_accounts(auth_app, people):
    """Epic 8 phase B: a user sees and controls only their own accounts (another's answers 404); the owner all."""
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    mine = account(auth_app, oid, "Snad demo")
    hers = account(auth_app, aid, "Alice demo")
    assert owner.get(API).status_code == 200
    assert [r["account_id"] for r in owner.get(f"{API}/accounts").json()] == [mine, hers]
    assert [r["account_id"] for r in alice.get(f"{API}/accounts").json()] == [hers]
    assert alice.get(f"{API}/accounts/{hers}/history").status_code == 200
    assert act(alice, hers, "pause").status_code == 200
    for r in (alice.get(f"{API}?account_id={mine}"), alice.get(f"{API}/accounts/{mine}/history"),
              act(alice, mine, "pause")):
        assert r.status_code == 404 and r.json()["code"] == "not_found"
    r = alice.get(API)
    assert r.status_code == 200 and r.json()["account_id"] == hers and r.json()["has_data"] is False
    from conftest import browser
    anon = browser(auth_app)
    assert anon.get(API).status_code == 401 and anon.get(f"{API}/accounts").status_code == 401


def test_a_user_without_accounts_gets_no_bot_figures(auth_app, people):
    _, _, alice = people["alice"]
    for r in (alice.get(API), alice.get("/api/summary")):
        assert r.status_code == 403 and r.json()["code"] == "no_accounts"
    assert alice.get(f"{API}/accounts").json() == []


def test_accounts_list_defaults_and_test_balance(auth_app, people):
    oid, _, owner = people["owner"]
    aid, _, _ = people["alice"]
    hers = account(auth_app, aid, "Alice demo")
    mine = account(auth_app, oid, "Snad demo", balance=1234.5)
    rows = owner.get(f"{API}/accounts").json()
    assert [r["account_id"] for r in rows] == [mine, hers]  # the owner's own first
    m = rows[0]
    assert (m["balance"], m["version"], m["updated_at"], m["applied_at"]) == (1234.5, 0, None, None)
    assert m["state"] == {"new_ladders": "allowed", "stop_after_current": False, "halt_clear_requested_at": None}
    assert rows[1]["user_email"] == "alice@x.io" and rows[1]["balance"] is None


def test_demo_pause_and_stop_need_no_step_up_resume_and_clear_halt_do(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    acc = account(auth_app, oid)
    before = data_dir_digest(auth_app)
    stale_2fa(clock)
    r = act(owner, acc, "pause")
    assert r.status_code == 200, r.text
    assert (r.json()["version"], r.json()["state"]["new_ladders"], r.json()["updated_by"]) == (1, "paused",
                                                                                               "owner@x.io")
    # pausing again writes nothing
    assert act(owner, acc, "pause").json()["version"] == 1
    r = act(owner, acc, "stop_after_current")
    assert r.status_code == 200 and r.json()["state"]["stop_after_current"] is True and r.json()["version"] == 2
    for action in ("resume", "clear_halt"):
        r = act(owner, acc, action)
        assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = act(owner, acc, "resume")
    assert r.status_code == 200
    assert r.json()["state"] == {"new_ladders": "allowed", "stop_after_current": False,
                                 "halt_clear_requested_at": None}
    r = act(owner, acc, "clear_halt")
    assert r.status_code == 200 and r.json()["state"]["halt_clear_requested_at"] is not None
    assert r.json()["state"]["new_ladders"] == "allowed"
    # every clear-HALT request is recorded, even a repeat
    assert act(owner, acc, "clear_halt").json()["version"] == 5
    hist = owner.get(f"{API}/accounts/{acc}/history").json()
    assert [(h["version"], h["action"], h["created_by"], h["applied_at"]) for h in hist] == [
        (5, "clear_halt", "owner@x.io", None), (4, "clear_halt", "owner@x.io", None),
        (3, "resume", "owner@x.io", None), (2, "stop_after_current", "owner@x.io", None),
        (1, "pause", "owner@x.io", None)]
    rows = audit_rows(auth_app)
    assert [a for a, _, _ in rows] == ["bot_control_pause", "bot_control_stop_after_current", "bot_control_resume",
                                       "bot_control_clear_halt", "bot_control_clear_halt"]
    assert all(u == oid for _, u, _ in rows)
    d = rows[0][2]
    assert (d["account"], d["kind"], d["account_user"], d["version"], d["halt_file_present"]) == \
        (acc, "demo", oid, 1, False)
    assert d["before"]["new_ladders"] == "allowed" and d["after"]["new_ladders"] == "paused"
    # nothing reached the bot's files
    assert data_dir_digest(auth_app) == before


def test_real_account_needs_step_up_for_every_action(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    real = account(auth_app, oid, "Live money", kind="real")
    stale_2fa(clock)
    for action in ("pause", "stop_after_current", "resume", "clear_halt"):
        r = act(owner, real, action)
        assert r.status_code == 403 and r.json()["code"] == "step_up_required", action
    assert owner.get(f"{API}/accounts/{real}/history").json() == []
    step_up(owner, osec, clock)
    assert act(owner, real, "pause").status_code == 200
    assert act(owner, real, "stop_after_current").json()["version"] == 2
    assert audit_rows(auth_app)[0][2]["kind"] == "real"


def test_halt_file_presence_is_recorded_and_bad_requests(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    acc = account(auth_app, oid)
    halt = os.path.join(os.path.dirname(auth_app.state.settings.po_demo_db), "HALT")
    open(halt, "w").close()
    try:
        assert owner.get(API).json()["status"]["halted"] is True
        step_up(owner, osec, clock)
        assert act(owner, acc, "clear_halt").status_code == 200
        # the dashboard only records the request: the HALT file stays until the bot (Epic 8) or Snad removes it
        assert os.path.exists(halt)
        assert audit_rows(auth_app)[0][2]["halt_file_present"] is True
    finally:
        os.unlink(halt)
    assert act(owner, 9999, "pause").status_code == 404
    assert act(owner, acc, "reboot").status_code == 422
    r = owner.post(f"{API}/accounts/{acc}/control", json={"action": "pause", "extra": 1})
    assert r.status_code == 422


def test_deleting_an_account_drops_its_control_history(auth_app, people):
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid)
    assert act(owner, acc, "pause").status_code == 200
    with auth_app.state.sessionmaker() as db:
        db.execute(text("DELETE FROM po_accounts WHERE id = :a"), {"a": acc})
        db.commit()
        assert db.execute(text("SELECT count(*) FROM bot_controls")).scalar() == 0
