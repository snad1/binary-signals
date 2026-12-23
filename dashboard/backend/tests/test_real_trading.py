"""Real-money opt-in (docs/REAL_TRADING.md) on the throwaway Postgres: off by default, owner + step-up 2FA both ways,
audited and alerted, the bot config block (accepted by the bot's own parser) with the account's own settings and
every channel, Reverse on a real account only while opted in, sessions and worker tokens only while opted in, and the
ladder-result alerts. No Telegram, no Pocket Option."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_botapi import auth, channel, status_body, step_up
from test_workers_api import account, audit, supervisor_token

from app.alerts.models import Alert, AlertUser
from app.botapi import tokens
from app.botapi.app import create_internal_app
from app.models import PoAccount
from authkit import make_user, sign_in
from conftest import make_settings
from fake_po import REAL_FRAME
from po_demo import dashboard as dash

API = "/api/po-accounts"


@pytest.fixture(autouse=True)
def _clean(auth_db_url):
    yield
    from app.db import make_engine
    eng = make_engine(auth_db_url)
    with eng.begin() as con:
        con.execute(text("DELETE FROM supervisor_tokens"))
    eng.dispose()


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    aid, asec = make_user(auth_app, "alice@x.io")
    return {"owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec)),
            "alice": (aid, asec, sign_in(auth_app, clock, "alice@x.io", asec))}


@pytest.fixture
def internal(auth_app, tmp_path, po_db, signals_db, auth_db_url):
    app = create_internal_app(make_settings(tmp_path, po_db, signals_db, database_url=auth_db_url))
    yield TestClient(app)
    app.state.db.engine.dispose()


def real_acc(app, uid, label="Live money"):
    return account(app, uid, label, kind="real", frame=REAL_FRAME)


def get(c, acc):
    return next(a for a in c.get(API).json() if a["id"] == acc)


def opt_in(c, acc, label="Live money"):
    return c.post(f"{API}/{acc}/real/on", json={"confirm": label})


def worker(app, acc):
    with app.state.sessionmaker() as db:
        tok = tokens.issue_worker(db, db.get(PoAccount, acc))
        db.commit()
        return tok


def test_off_by_default(auth_app, people, internal):
    oid, _, owner = people["owner"]
    acc = real_acc(auth_app, oid)
    r = get(owner, acc)["real"]
    assert r["enabled"] is False and r["opt_in_id"] == 0
    tok = worker(auth_app, acc)
    cfg = internal.get(f"/internal/bot/accounts/{acc}/config", headers=auth(tok)).json()
    assert cfg["real"] == {"enabled": False, "opt_in_id": 0}
    assert dash.parse_real_config(cfg, acc).real["enabled"] is False
    demo = account(auth_app, oid)
    assert "real" not in internal.get(f"/internal/bot/accounts/{demo}/config",
                                      headers=auth(worker(auth_app, demo))).json()
    assert get(owner, demo)["real"] is None


def test_opt_in_needs_the_owner_step_up_and_the_name_typed_again(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    aid, asec, alice = people["alice"]
    acc = real_acc(auth_app, oid)
    mine = real_acc(auth_app, aid, "Alice real")
    step_up(alice, asec, clock)
    assert opt_in(alice, mine, "Alice real").status_code == 403          # not the owner, even on her own account
    clock.advance(seconds=3600)
    assert opt_in(owner, acc).json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    assert opt_in(owner, acc, "wrong").json()["code"] == "confirmation_mismatch"
    r = opt_in(owner, acc)
    assert r.status_code == 200, r.text
    assert r.json()["real"]["enabled"] is True and r.json()["real"]["opt_in_id"] == 1
    assert [a for a, _ in audit(auth_app, "real_trading_%")] == ["real_trading_on"]
    with auth_app.state.sessionmaker() as db:
        titles = db.scalars(select(Alert.title).where(Alert.rule == "real_trading")).all()
    assert titles and all("switched ON" in t for t in titles)


def test_switch_off_needs_owner_and_step_up_and_a_new_opt_in_counts_again(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    acc = real_acc(auth_app, oid)
    step_up(owner, osec, clock)
    assert opt_in(owner, acc).status_code == 200
    clock.advance(seconds=3600)
    assert owner.post(f"{API}/{acc}/real/off").json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = owner.post(f"{API}/{acc}/real/off")
    assert r.json()["real"]["enabled"] is False and r.json()["real"]["off_reason"] == "owner"
    assert opt_in(owner, acc).json()["real"]["opt_in_id"] == 2
    assert [a for a, _ in audit(auth_app, "real_trading_%")] == ["real_trading_on", "real_trading_off",
                                                                   "real_trading_on"]
    with auth_app.state.sessionmaker() as db:
        titles = db.scalars(select(Alert.title).where(Alert.rule == "real_trading").order_by(Alert.id)).all()
    assert any("switched OFF" in t for t in titles)


def test_real_trades_every_channel_and_its_own_money_settings_with_reverse_once_opted_in(auth_app, people, clock,
                                                                                         internal):
    oid, osec, owner = people["owner"]
    acc = real_acc(auth_app, oid)
    c1, c2 = channel(auth_app, "111", "One"), channel(auth_app, "222", "Two")
    step_up(owner, osec, clock)
    for c in (c1, c2):
        assert owner.put(f"/api/channels/{c}/accounts/{acc}", json={"enabled": True}).status_code == 200
    r = owner.put(f"/api/channels/{c1}/accounts/{acc}/reverse", json={"enabled": True})
    assert (r.status_code, r.json()["code"]) == (409, "demo_only")          # not opted in yet
    assert opt_in(owner, acc).status_code == 200
    assert owner.put(f"/api/channels/{c1}/accounts/{acc}/reverse", json={"enabled": True}).status_code == 200
    cur = owner.get(f"/api/money/{acc}").json()
    vals = {**cur["values"], "base_stake": 2.0, "max_level": 6}
    m = owner.put(f"/api/money/{acc}", json={"values": vals, "expected_version": cur.get("version") or 0,
                                             "confirm": "Live money"})
    assert m.status_code == 200, m.text
    cfg = internal.get(f"/internal/bot/accounts/{acc}/config", headers=auth(worker(auth_app, acc))).json()
    rc = dash.parse_real_config(cfg, acc)
    assert set(rc.channels) == {"111", "222"} and rc.reversed_channels == {"111"}
    assert (rc.money["base_stake"], rc.money["max_level"]) == (2.0, 6)


def test_session_and_worker_token_only_while_opted_in(auth_app, people, clock, internal):
    oid, osec, owner = people["owner"]
    acc = real_acc(auth_app, oid)
    sup = {"Authorization": f"Bearer {supervisor_token(auth_app)}"}
    row = next(a for a in internal.get("/internal/bot/supervisor/accounts", headers=sup).json()["accounts"]
               if a["id"] == acc)
    assert row["real_trading"] is False
    r = internal.post(f"/internal/bot/supervisor/accounts/{acc}/worker-token", headers=sup)
    assert (r.status_code, r.json()["code"]) == (403, "real_refused")
    tok = worker(auth_app, acc)
    r = internal.get(f"/internal/bot/accounts/{acc}/session", headers=auth(tok))
    assert (r.status_code, r.json()["code"]) == (403, "real_refused") and "real-sess" not in r.text
    step_up(owner, osec, clock)
    assert opt_in(owner, acc).status_code == 200
    row = next(a for a in internal.get("/internal/bot/supervisor/accounts", headers=sup).json()["accounts"]
               if a["id"] == acc)
    assert row["real_trading"] is True
    tok = internal.post(f"/internal/bot/supervisor/accounts/{acc}/worker-token", headers=sup).json()["token"]
    assert internal.get(f"/internal/bot/accounts/{acc}/session", headers=auth(tok)).json()["frame"] == REAL_FRAME
    cfg = internal.get(f"/internal/bot/accounts/{acc}/config", headers=auth(tok)).json()
    assert dash.parse_real_config(cfg, acc).real == {"enabled": True, "opt_in_id": 1}


def test_ladder_results_alert_once_with_level_staked_pnl_and_today(auth_app, people, clock, internal):
    oid, osec, owner = people["owner"]
    acc = real_acc(auth_app, oid)
    with auth_app.state.sessionmaker() as db:
        db.add(AlertUser(user_id=oid, telegram_chat_id=12345))
        db.commit()
    step_up(owner, osec, clock)
    assert opt_in(owner, acc).status_code == 200
    tok = worker(auth_app, acc)
    url = f"/internal/bot/accounts/{acc}/real-events"
    res = {"kind": "ladder_result", "key": "result:1", "opt_in_id": 1, "ladder_id": 1, "asset": "EURUSD_otc",
           "direction": "CALL", "channel": "One", "status": "full_loss", "final_level": 3, "pnl": -18.23,
           "staked": 18.23, "orders": 4, "today_pnl": -21.41}
    assert internal.post(url, json=res, headers=auth(tok)).json()["alerts"] == 1
    assert internal.post(url, json=res, headers=auth(tok)).json()["alerts"] == 0      # resend: nothing new
    for bad in ({**res, "kind": "budget_exhausted"}, {**res, "key": "no spaces allowed"}):
        assert internal.post(url, json=bad, headers=auth(tok)).status_code == 422
    with auth_app.state.sessionmaker() as db:
        rows = db.execute(select(Alert.title, Alert.body, Alert.telegram).where(Alert.rule == "real_trading")
                          .order_by(Alert.id)).all()
    title, body, tg = rows[-1]
    assert "REAL ladder #1 full loss" in title
    assert "at MG3" in body and "staked $18.23" in body and "P&L -$18.23" in body and "Today (UTC) -$21.41" in body
    assert {t for *_, t in rows} <= {"pending", "sent", "off"}        # always routed to the linked chat
    demo = account(auth_app, oid)
    r = internal.post(f"/internal/bot/accounts/{demo}/real-events", json=res, headers=auth(worker(auth_app, demo)))
    assert (r.status_code, r.json()["code"]) == (403, "not_real")


def test_real_status_is_stored_for_real_accounts_and_shown_on_live(auth_app, people, clock, internal):
    oid, _, owner = people["owner"]
    acc = real_acc(auth_app, oid)
    tok = worker(auth_app, acc)
    rep = {"verified": True, "opted_in": False, "opt_in_id": 0, "refusal": "real trading switched off",
           "today_pnl": -2.0}
    r = internal.post(f"/internal/bot/accounts/{acc}/status", headers=auth(tok),
                      json=status_body(demo_verified=False, mode="real", real=rep))
    assert r.status_code == 200, r.text
    live = next(a for a in owner.get("/api/live/accounts").json() if a["account_id"] == acc)
    assert live["real"]["today_pnl"] == -2.0 and live["real"]["refusal"] == "real trading switched off"
    assert live["real"]["verified"] is True and live["real"]["opted_in"] is False
    assert live["bot"]["mode"] == "real"
