"""Per-ladder Live page controls (cancel, finish this level then stop, continue) on the throwaway Postgres: the API
with its refusals, scoping, step-up on REAL accounts and audit rows, the bot payload (also accepted by the bot's own
parser), applied_at from the bot's status, each ladder's expiry in the live view, and the stale check / "bot quiet"
rule scoped to the channels switched on for the account (dashboard mode) with today's fallback in file mode."""
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import select, text
from test_alerts import bot_db, evaluator, sql
from test_botapi import (
    BOT,
    account,
    channel,
    internal,  # noqa: F401  (pytest fixture)
    issue,
    status_body,
)
from test_live import NOW, build_signals_db
from test_live_controls import stale_2fa, step_up

from app import clock as app_clock
from app.botapi.payload import build_config
from app.live import ladders
from app.models import BotStatus, LadderControl, PoAccount
from authkit import make_user, sign_in
from po_demo import dashboard as bot_dashboard

API = "/api/live"


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    aid, asec = make_user(auth_app, "alice@x.io")
    return {"owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec)),
            "alice": (aid, asec, sign_in(auth_app, clock, "alice@x.io", asec))}


def act(c, acc, lid, action):
    return c.post(f"{API}/accounts/{acc}/ladders/{lid}/control", json={"action": action})


def payload(app, acc):
    with app.state.sessionmaker() as db:
        return build_config(db, db.get(PoAccount, acc))


def audit_rows(app):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, detail FROM audit_log WHERE action LIKE 'ladder_control%' "
                               "ORDER BY id")).all()


def test_cancel_stop_continue_and_refusals(auth_app, people):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid, "Alice demo")
    bot_db(auth_app, acc)   # #1 running with an order open, #2 holding at MG2, #3 scheduled
    r = act(alice, acc, 3, "cancel")
    assert r.status_code == 200, r.text
    assert r.json()["action"] == "cancel" and r.json()["version"] == 1 and r.json()["applied"] is False
    assert act(alice, acc, 3, "cancel").json()["version"] == 1       # repeating writes nothing
    r = act(alice, acc, 1, "cancel")
    assert r.status_code == 409 and r.json()["code"] == "order_open" and "expiry" in r.json()["detail"]
    assert act(alice, acc, 1, "stop_after_level").status_code == 200
    assert act(alice, acc, 2, "cancel").status_code == 200           # holding: cancel keeps the losses
    p = payload(auth_app, acc)["ladder_controls"]
    assert p == {"version": 3, "items": [{"ladder_id": 1, "action": "stop_after_level"},
                                         {"ladder_id": 2, "action": "cancel"}, {"ladder_id": 3, "action": "cancel"}]}
    assert act(alice, acc, 1, "continue").status_code == 200
    assert [i["ladder_id"] for i in payload(auth_app, acc)["ladder_controls"]["items"]] == [2, 3]
    r = act(alice, acc, 1, "continue")
    assert r.status_code == 409 and r.json()["code"] == "not_allowed"
    assert act(alice, acc, 3, "stop_after_level").json()["code"] == "not_allowed"   # already being cancelled
    r = act(alice, acc, 99, "cancel")
    assert r.status_code == 409 and r.json()["code"] == "ladder_not_active"
    assert act(alice, acc, 3, "sell").status_code == 422
    assert [a for a, _ in audit_rows(auth_app)] == ["ladder_control_cancel", "ladder_control_stop_after_level",
                                                     "ladder_control_cancel", "ladder_control_continue"]
    detail = audit_rows(auth_app)[0][1]
    assert detail["ladder"] == 3 and detail["ladder_status"] == "scheduled" and detail["order_open"] is False
    # the bot's own parser takes the block as it is
    rc = bot_dashboard.parse_config(payload(auth_app, acc), acc)
    assert rc.controls.ladders == {2: "cancel", 3: "cancel"} and rc.controls.ladder_version == 4


def test_live_view_shows_each_ladders_expiry_and_request(auth_app, people):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    path = bot_db(auth_app, acc)
    sql(path, "UPDATE ladders SET expiry_s = 60, expiry_source = 'signal' WHERE id = 3")
    assert act(alice, acc, 3, "cancel").status_code == 200
    run = {x["id"]: x for x in alice.get(f"{API}?account_id={acc}").json()["running"]}
    assert (run[3]["expiry_s"], run[3]["expiry_source"]) == (60, "signal")
    assert (run[1]["expiry_s"], run[1]["expiry_source"]) == (300, "money")   # rows from before: 5 min
    assert run[3]["control"]["action"] == "cancel" and run[3]["control"]["created_by"] == "alice@x.io"
    assert run[1]["control"] is None


def test_bot_status_marks_ladder_requests_applied(auth_app, people, internal):  # noqa: F811
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid)
    bot_db(auth_app, acc)
    assert act(owner, acc, 3, "cancel").status_code == 200
    tok = issue(auth_app, acc)
    r = internal.post(f"{BOT}/{acc}/status", json=status_body(applied_ladder_control_version=1),
                      headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200, r.text
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(LadderControl.applied_at)) is not None


def test_scoping_and_real_account_step_up(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    aid, _, alice = people["alice"]
    mine = account(auth_app, oid, "Snad real", kind="real")
    bot_db(auth_app, mine)
    hers = account(auth_app, aid)
    bot_db(auth_app, hers)
    assert act(alice, mine, 3, "cancel").status_code == 404
    assert act(owner, hers, 3, "cancel").status_code == 200          # the owner may act on any account
    stale_2fa(clock)
    r = act(owner, mine, 3, "cancel")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    assert act(owner, mine, 3, "cancel").status_code == 200
    with auth_app.state.sessionmaker() as db:
        row = ladders.latest(db, mine)[3]
        assert row.step_up_at is not None and row.created_by == oid


def _signals(app, rows):
    p = Path(app.state.settings.signals_db)
    for f in p.parent.glob(p.name + "*"):
        f.unlink()
    build_signals_db(p, rows)


def _status(app, acc, source):
    with app.state.sessionmaker() as db:
        db.add(BotStatus(account_id=acc, received_at=app_clock.now(), connected=True, demo_verified=True,
                         balance=900.0, state="running", source=source, halted=False))
        db.commit()


def test_bot_quiet_ignores_channels_switched_off_for_the_account(auth_app, people):
    """2026-12-04 12:49 UTC false alarm: Evelyn (switched off, still in signals_seen) posted, the bot rightly did
    nothing, and the Live stale check / bot quiet rule blamed it."""
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    bot_db(auth_app, acc, now=NOW)            # signals_seen holds chats "a" and "b"
    channel(auth_app, "a", "PocketSignals", accounts=[acc])
    channel(auth_app, "b", "Evelyn", status="recording")   # recorded, not switched on for this account
    _signals(auth_app, [("a", NOW - 3600), ("b", NOW + 1500)])
    ev = evaluator(auth_app)
    with auth_app.state.sessionmaker() as db:
        a = db.get(PoAccount, acc)
        assert ev.facts(db, a, NOW + 1800).newest_signal == NOW + 1500    # file mode (no report): today's rule
    _status(auth_app, acc, "dashboard")
    with auth_app.state.sessionmaker() as db:
        a = db.get(PoAccount, acc)
        assert ev.facts(db, a, NOW + 1800).newest_signal == NOW - 3600    # only "a" counts
        db.get(BotStatus, acc).source = "file"
        db.commit()
        assert ev.facts(db, a, NOW + 1800).newest_signal == NOW + 1500
    with auth_app.state.sessionmaker() as db:
        db.get(BotStatus, acc).source = "cache"
        db.execute(text("DELETE FROM po_account_channels"))
        db.commit()
        assert ev.facts(db, db.get(PoAccount, acc), NOW + 1800).newest_signal is None   # copies nothing


def test_live_stale_check_uses_the_enabled_channels(auth_app, people):
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid)
    now = time.time()   # /api/live judges staleness on the wall clock
    path = bot_db(auth_app, acc, now=now - 1800)        # the bot last did something about 30 min ago
    channel(auth_app, "a", "PocketSignals", accounts=[acc])
    _signals(auth_app, [("b", now - 300)])
    _status(auth_app, acc, "dashboard")
    s = owner.get(f"{API}?account_id={acc}").json()["status"]
    assert s["stale"] is False and s["newest_signal_utc"] is None
    _signals(auth_app, [("a", now - 300)])
    os.utime(path)
    for snap in auth_app.state.signals, auth_app.state.po_live_accounts.for_path(acc, path):
        snap.max_age_s = 0.0
    s = owner.get(f"{API}?account_id={acc}").json()["status"]
    assert s["newest_signal_utc"] == int(now - 300) and s["stale"] is True
