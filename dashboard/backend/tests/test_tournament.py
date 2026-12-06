"""Tournament accounts (docs/tournament-mode.md) on the throwaway Postgres: owner only, step-up plus the name typed
again to add and to switch on, no session ever stored or handed out, tournament limits and money rules, the bot API
(tournament worker token, config block, refusals for the demo paths), Live and Analytics in T units kept apart from
the demo total, the "tournament guard tripped" alert, and one full-stack dry run: the dashboard's real bot API over
HTTP on 127.0.0.1, the po_demo supervisor with a demo worker on the fake Pocket Option server and a tournament
dry-run worker. No Telegram, no Pocket Option, no live path."""
import asyncio
import importlib.util
import os
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_botapi import auth, channel, status_body, step_up
from test_workers_api import account, supervisor_token

from app.alerts import conditions as cond
from app.alerts import rules
from app.botapi.app import create_internal_app
from app.models import BotStatus, MoneySettings, PoAccount, TournamentSettings
from authkit import make_user, sign_in
from conftest import make_settings
from fake_po import DEMO_FRAME
from po_demo import dashboard as dash
from po_demo import money_rules
from po_demo import supervisor as sup_mod
from po_demo.config import Settings as BotSettings
from po_demo.store import Store

API = "/api/po-accounts"
SUP = "/internal/bot/supervisor/accounts"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_spec = importlib.util.spec_from_file_location("po_fakes_t", os.path.join(ROOT, "po_demo", "tests", "conftest.py"))
po_fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(po_fakes)
PS = "1385109737"
TOUR = {"name": "Daily Free", "ref": "777", "start_balance": 100, "max_stake": 25}


@pytest.fixture(autouse=True)
def _no_leftover_supervisor_token(auth_db_url):
    """auth_app does not empty supervisor_tokens; leave none behind for the CLI test in test_workers_api."""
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


def create(c, label="Daily Free T100", confirm=None, **over):
    body = {"label": label, "kind": "tournament", "confirm": label if confirm is None else confirm,
            "tournament": dict(TOUR), **over}
    return c.post(API, json=body)


def enable(c, acc, confirm):
    return c.post(f"{API}/{acc}/enable", json={"confirm": confirm})


# ---------- the account ----------

def test_owner_adds_a_tournament_account_with_tournament_money_and_no_session(auth_app, people):
    _, _, owner = people["owner"]
    r = create(owner)
    assert r.status_code == 201, r.text
    a = r.json()
    assert (a["kind"], a["enabled"], a["has_session"], a["endpoints"]) == ("tournament", False, False, [])
    assert a["tournament"]["name"] == "Daily Free" and a["tournament"]["max_stake"] == 25
    with auth_app.state.sessionmaker() as db:
        m = db.scalar(select(MoneySettings).where(MoneySettings.account_id == a["id"]))
        assert m.version == 1 and m.data["max_level"] == 4 and m.data["max_ladder_cost"] == 45
        assert db.get(PoAccount, a["id"]).session_enc is None
        detail = db.execute(text("SELECT detail::text FROM audit_log WHERE action='po_account_created'")).scalar()
    assert '"kind": "tournament"' in detail and '"tournament": "Daily Free"' in detail
    meta = owner.get(f"{API}/meta").json()
    assert meta["tournament_stake_hard_max"] == money_rules.TOURNAMENT_STAKE_HARD_MAX


def test_adding_needs_owner_step_up_typed_name_valid_limits_and_no_session(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    aid, _, alice = people["alice"]
    assert create(alice).status_code == 403
    assert create(owner, user_id=aid).status_code == 403
    r = create(owner, confirm="daily free t100")
    assert r.status_code == 400 and r.json()["code"] == "confirmation_mismatch"
    assert create(owner, session_frame=DEMO_FRAME).json()["code"] == "not_supported"
    assert create(owner, tournament={**TOUR, "max_stake": 26}).json()["code"] == "invalid_tournament"
    assert create(owner, tournament={**TOUR, "start_balance": 0}).json()["code"] == "invalid_tournament"
    assert create(owner, tournament=None).json()["code"] == "invalid_tournament"
    clock.advance(minutes=16)
    r = create(owner)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    assert create(owner).status_code == 201
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(PoAccount).where(PoAccount.user_id == aid)) is None


def test_switching_on_needs_step_up_and_the_name_and_no_session_is_ever_taken(auth_app, people, clock):
    _, osec, owner = people["owner"]
    acc = create(owner).json()["id"]
    assert enable(owner, acc, "wrong").json()["code"] == "confirmation_mismatch"
    clock.advance(minutes=16)
    assert enable(owner, acc, "Daily Free T100").json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = enable(owner, acc, "Daily Free T100")
    assert r.status_code == 200 and r.json()["enabled"] is True
    r = owner.put(f"{API}/{acc}/session", json={"session_frame": DEMO_FRAME})
    assert r.status_code == 400 and r.json()["code"] == "not_supported"
    assert owner.post(f"{API}/{acc}/test").json()["code"] == "not_supported"
    assert owner.patch(f"{API}/{acc}", json={"endpoints": ["wss://x.po.market/"]}).json()["code"] == "not_supported"


def test_tournament_limits_change_with_step_up_and_must_fit_the_money(auth_app, people, clock):
    _, osec, owner = people["owner"]
    acc = create(owner).json()["id"]
    r = owner.put(f"{API}/{acc}/tournament", json={**TOUR, "start_balance": 40})
    assert r.status_code == 409 and r.json()["code"] == "money_does_not_fit"   # cost cap 45 > 40
    r = owner.put(f"{API}/{acc}/tournament", json={**TOUR, "name": "Weekend", "max_stake": 10})
    assert r.status_code == 200 and r.json()["tournament"]["max_stake"] == 10
    clock.advance(minutes=16)
    assert owner.put(f"{API}/{acc}/tournament", json=TOUR).json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    demo = account(auth_app, people["owner"][0], "Demo")
    assert owner.put(f"{API}/{demo}/tournament", json=TOUR).status_code == 404


def test_money_page_keeps_the_tournament_rules(auth_app, people, clock):
    _, osec, owner = people["owner"]
    acc = create(owner).json()["id"]
    cur = owner.get(f"/api/money/{acc}").json()
    v = cur["values"]

    def save(**over):
        return owner.put(f"/api/money/{acc}", json={"values": {**v, **over}, "expected_version": cur["version"],
                                                    "confirm": "Daily Free T100"})
    assert save(max_ladder_cost=None).json()["code"] == "invalid_settings"
    assert save(max_ladder_cost=101).json()["code"] == "invalid_settings"
    assert save(base_stake=26).json()["code"] == "invalid_settings"
    pv = owner.post(f"/api/money/{acc}/preview", json={"values": {**v, "max_ladder_cost": 101}, "payout_pct": 85})
    assert "max_ladder_cost" in pv.json()["errors"] and pv.json()["needs_step_up"] is True
    clock.advance(minutes=16)
    assert save(max_level=3).json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    assert save(max_level=3).status_code == 200


# ---------- bot API ----------

def test_bot_api_gives_a_tournament_worker_config_and_status_only(auth_app, people, internal):
    oid, _, owner = people["owner"]
    acc = create(owner).json()["id"]
    demo = account(auth_app, oid, "Demo")
    channel(auth_app, PS, "PocketSignals", accounts=[acc, demo])
    sup = auth(supervisor_token(auth_app))
    rows = {r["id"]: r for r in internal.get(SUP, headers=sup).json()["accounts"]}
    assert rows[acc]["kind"] == "tournament" and rows[acc]["has_session"] is False
    assert internal.post(f"{SUP}/{acc}/tournament-token", headers=sup).json()["code"] == "disabled"
    enable(owner, acc, "Daily Free T100")
    assert internal.post(f"{SUP}/{acc}/worker-token", headers=sup).status_code == 403
    assert internal.post(f"{SUP}/{demo}/tournament-token", headers=sup).json()["code"] == "not_tournament"
    tok = internal.post(f"{SUP}/{acc}/tournament-token", headers=sup).json()["token"]
    r = internal.get(f"/internal/bot/accounts/{acc}/session", headers=auth(tok))
    assert r.status_code == 403 and "frame" not in r.text
    cfg = internal.get(f"/internal/bot/accounts/{acc}/config", headers=auth(tok)).json()
    assert cfg["tournament"] == {"name": "Daily Free", "ref": "777", "start_balance": 100.0, "max_stake": 25.0}
    rc = dash.parse_tournament_config(cfg, acc)
    assert rc.money["max_level"] == 4 and rc.channels == {PS: "PocketSignals"}
    with pytest.raises(dash.InvalidConfig, match="not demo"):
        dash.parse_config(cfg, acc)
    r = internal.post(f"/internal/bot/accounts/{acc}/status", headers=auth(tok),
                      json=status_body(connected=False, demo_verified=False, balance=101.5, mode="dry"))
    assert r.status_code == 200
    with auth_app.state.sessionmaker() as db:
        assert db.get(BotStatus, acc).mode == "dry"
    accs = {a["account_id"]: a for a in owner.get("/api/live/accounts").json()}
    assert accs[acc]["unit"] == "T" and accs[acc]["bot"]["mode"] == "dry" and accs[demo]["unit"] == "$"
    assert accs[acc]["tournament"]["start_balance"] == 100
    r = owner.post(f"/api/live/accounts/{acc}/ladders/1/control", json={"action": "cancel"})
    assert r.status_code == 409 and r.json()["code"] == "not_supported"


# ---------- alerts ----------

def _status(**over):
    base = dict(received_at=1000.0, connected=False, demo_verified=False, balance=100.0, halted=False,
                halt_reason=None, applied_version=None, mismatch_since=None, daily_stop=None, daily_pnl=None,
                mode="dry", tournament_guard=None)
    return cond.StatusFacts(**{**base, **over})


def test_tournament_guard_alert_and_no_disconnected_alert_for_a_dry_run():
    on = rules.effective({}, True)
    f = cond.Facts(account_id=9, label="T100", kind="tournament", status=_status())
    res = cond.evaluate(f, on, 1010.0)
    assert [c.rule for c in res.conditions] == [] and "disconnected" not in res.checked
    assert "tournament_guard" in res.checked
    f.status = _status(halted=True, tournament_guard="successopenOrder is not on the tournament balance")
    res = cond.evaluate(f, on, 1010.0)
    guard = [c for c in res.conditions if c.rule == "tournament_guard"]
    assert len(guard) == 1 and "TOURNAMENT GUARD" in guard[0].title and "real balance" in guard[0].body.lower()
    f2 = cond.Facts(account_id=9, label="T100", kind="tournament", halt_file=True)
    assert any(c.rule == "tournament_guard" for c in cond.evaluate(f2, on, 1010.0).conditions)
    demo = cond.Facts(account_id=1, label="Demo", halt_file=True, status=_status(mode=None))
    assert not any(c.rule == "tournament_guard" for c in cond.evaluate(demo, on, 1010.0).conditions)
    assert any(c.rule == "disconnected" for c in cond.evaluate(demo, on, 1010.0).conditions)


# ---------- full stack: dashboard bot API + supervisor + fake Pocket Option ----------

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def bot_api(auth_app, tmp_path, po_db, signals_db, auth_db_url):
    app = create_internal_app(make_settings(tmp_path, po_db, signals_db, database_url=auth_db_url))
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    th.join(10)
    app.state.db.engine.dispose()


def test_full_stack_dry_run_beside_the_demo_bot(auth_app, people, bot_api, tmp_path):
    oid, _, owner = people["owner"]
    demo = account(auth_app, oid, "Demo")
    assert demo == auth_app.state.settings.po_demo_legacy_account_id
    acc = create(owner).json()["id"]
    assert enable(owner, acc, "Daily Free T100").status_code == 200
    channel(auth_app, PS, "PocketSignals", accounts=[demo, acc])
    root = tmp_path / "bot"
    os.makedirs(root / "secrets")
    (root / "secrets" / "supervisor_token").write_text(supervisor_token(auth_app))
    (root / "secrets" / "ssid").write_text(po_fakes.FAKE_AUTH)
    data = os.path.dirname(auth_app.state.settings.po_demo_db)
    s = BotSettings(root=str(root), data_root=data, settings_source="dashboard", bot_mode="supervisor",
                    dashboard_url=bot_api, poll_s=0.05, dashboard_poll_s=0.2, dashboard_status_s=0.3,
                    supervisor_poll_s=0.2, tournament_enabled=True)
    po = po_fakes.FakePOServer(results=["loss", "loss", "win"])
    clk = po_fakes.FakeClock(po_fakes.T0 + 60)
    po.clock = clk
    src = po_fakes.FakeSource(chats={PS})
    client = dash.SupervisorClient(bot_api, (root / "secrets" / "supervisor_token").read_text())
    sup = sup_mod.Supervisor(s, client, connect_for=lambda aid: po.connect, source_for=lambda ws: src,
                             clock_for=lambda aid: clk)
    tdb = os.path.join(data, "accounts", str(acc), "po_demo.db")

    async def scenario():
        task = asyncio.create_task(sup.run())
        try:
            for _ in range(400):
                await asyncio.sleep(0.05)
                if os.path.exists(tdb) and Store(tdb, acc).meta("shadow_rowid") is not None \
                        and Store(s.db_path, demo).meta("last_signal_id") is not None:
                    break
            src.rows.append(po_fakes.make_signal(sid=9001, chat=PS, flags=["entry_aligned_5min"]))
            for _ in range(400):
                await asyncio.sleep(0.05)
                st = Store(tdb, acc)
                done = st.db.execute("SELECT status FROM ladders WHERE signal_id=9001").fetchone()
                st.db.close()
                if done and done[0] == "won":
                    break
            await asyncio.sleep(0.5)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    st = Store(tdb, acc)
    lad = dict(st.db.execute("SELECT * FROM ladders WHERE signal_id=9001").fetchone())
    orders = [dict(o) for o in st.orders(lad["id"])]
    st.db.close()
    assert lad["status"] == "won" and lad["final_level"] == 2 and lad["account_id"] == acc
    assert [o["stake"] for o in orders] == [1.0, 2.18, 4.74] and {o["status"] for o in orders} == {"dry"}
    assert all(o["request_id"] is None for o in orders)
    assert len(po.sockets) == 1 and len(po.orders) == 3       # only the demo worker spoke to Pocket Option
    with auth_app.state.sessionmaker() as db:
        row = db.get(BotStatus, acc)
        assert row.mode == "dry" and row.connected is False and row.balance == pytest.approx(100.85, abs=0.011)
        assert db.get(TournamentSettings, acc).start_balance == 100
        fetched = db.execute(text("SELECT count(*) FROM audit_log WHERE action='bot_session_fetched' AND "
                                  "(detail->>'account')::int = :a"), {"a": acc}).scalar()
    assert fetched == 0
    auth_app.state.po_accounts.for_path(acc, tdb).max_age_s = 0.0
    an = owner.get(f"/api/analytics?account_id={acc}").json()
    assert an["unit"] == "T" and an["kind"] == "tournament"
    assert an["summary"]["balance"]["start"] == 100.0
    total = owner.get("/api/analytics?account_id=all").json()
    assert acc not in {r["account_id"] for r in total["accounts"]} and total["unit"] == "$"
    auth_app.state.po_live_accounts.for_path(acc, tdb).max_age_s = 0.0
    live = owner.get(f"/api/live?account_id={acc}").json()
    assert live["recent"][0]["status"] == "won" and live["recent"][0]["note"].startswith("dry:")
