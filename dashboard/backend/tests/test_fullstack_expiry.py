"""Full stack once, with fakes only: the dashboard (public app + internal bot API over real HTTP on 127.0.0.1, the
throwaway Postgres), the po_demo bot in dashboard mode, the fake Pocket Option server and a manual clock.

Real PocketSignals cards (M1, M3, M5) go through the recorder's own parser into the bot. It proves that a 1-minute
signal enters on the next minute and trades 1-minute orders, a 3-minute one enters on the next multiple of 3 minutes
with 3-minute orders, a scheduled ladder cancelled on the Live page places nothing, "finish this level then stop"
ends a ladder after its first loss, every outcome is recorded with its status, and the bot reports which ladder
control version it applied. No Telegram, no Pocket Option, no live path.
"""
import asyncio
import calendar
import importlib.util
import os
import socket
import sys
import threading
import time

import pytest
import uvicorn
from sqlalchemy import select
from test_botapi import account, channel

from app.botapi import tokens
from app.botapi.app import create_internal_app
from app.models import LadderControl, MoneySettings
from authkit import make_user, sign_in
from conftest import make_settings
from po_demo import bot as botmod
from po_demo.config import Settings as BotSettings
from po_demo.signals import Signal
from po_demo.store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(ROOT, "recorder"))
from bs.parser import parse_message  # noqa: E402

_spec = importlib.util.spec_from_file_location("po_fakes", os.path.join(ROOT, "po_demo", "tests", "conftest.py"))
po_fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(po_fakes)

PS = "1385109737"
SEEN = calendar.timegm((2026, 12, 4, 12, 46, 10))
CARDS = [  # (card, what the test does with its ladder)
    ("SIGNAL ⬆\n\nAsset: EURUSD_otc\nPayout: 85%\nAccuracy: 90%\nExpiration: M1", "lose L0, win L1"),
    ("SIGNAL ⬇\n\nAsset: USDPKR_otc\nPayout: 85%\nAccuracy: 90%\nExpiration: M3", "win"),
    ("SIGNAL ⬇\n\nAsset: EURUSD_otc\nPayout: 85%\nAccuracy: 90%\nExpiration: M5", "cancel while scheduled"),
    ("SIGNAL ⬆\n\nAsset: USDPKR_otc\nPayout: 85%\nAccuracy: 90%\nExpiration: M1", "finish level then stop"),
]


class ManualClock:
    """The test moves time; a sleeping ladder wakes once the clock reaches its time."""

    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    async def sleep(self, s):
        await self.sleep_until(self.t + max(0.0, s))

    async def sleep_until(self, t):
        while self.t < t:
            await asyncio.sleep(0.01)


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


def _signals():
    out = []
    for i, (card, _) in enumerate(CARDS, 1):
        s = parse_message(card, SEEN, {"format": "po_signal_bot"})["signals"][0]
        out.append(Signal(i, PS, s["asset_raw"], s["asset"], "otc", s["direction"], s["expiry_s"], s["entry_utc"],
                          [], s["flags"]))
    return out


def test_full_stack_flexible_expiry_and_ladder_controls(auth_app, clock, bot_api, tmp_path):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    owner = sign_in(auth_app, clock, "owner@x.io", osec)
    acc = account(auth_app, oid, "Demo")
    assert acc == auth_app.state.settings.po_demo_legacy_account_id
    channel(auth_app, PS, "PocketSignals", accounts=[acc])
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(MoneySettings)) is None   # defaults: expiry from each signal
        tok = tokens.issue(db, acc)[0]
        db.commit()

    data = os.path.join(os.path.dirname(auth_app.state.settings.po_demo_db), "accounts", str(acc))
    root = tmp_path / "bot"
    os.makedirs(root / "secrets")
    (root / "secrets" / "dashboard_token").write_text(tok)
    (root / "secrets" / "ssid").write_text(po_fakes.FAKE_AUTH)
    settings = BotSettings(root=str(root), data_root=data, settings_source="dashboard", dashboard_url=bot_api,
                           dashboard_account_id=acc, dashboard_poll_s=0.2, dashboard_status_s=0.5, poll_s=0.05)
    po = po_fakes.FakePOServer(auto_close=False)
    clk = ManualClock(SEEN)
    src = po_fakes.FakeSource(chats={PS})
    sigs = _signals()
    assert [(s.expiry_s, s.entry_utc - SEEN) for s in sigs] == [(60, 50), (180, 110), (300, 230), (60, 50)]

    async def scenario():
        task = asyncio.create_task(botmod.amain_dashboard(settings, connect=po.connect, source=src, clock=clk))
        store = None
        for _ in range(400):
            await asyncio.sleep(0.05)
            if os.path.exists(os.path.join(data, "po_demo.db")):
                store = store or Store(os.path.join(data, "po_demo.db"), acc)
                if store.meta("last_signal_id") is not None:
                    break
        src.rows.extend(sigs)
        for _ in range(200):
            await asyncio.sleep(0.05)
            if store.db.execute("SELECT COUNT(*) FROM ladders").fetchone()[0] == 4:
                break
        lad = {r["signal_id"]: dict(r) for r in store.db.execute("SELECT * FROM ladders")}
        assert {k: (v["expiry_s"], v["aligned_entry_utc"] - SEEN) for k, v in lad.items()} == \
            {1: (60, 50), 2: (180, 110), 3: (300, 230), 4: (60, 50)}
        # the Live page: cancel #3 (scheduled, 5 min) and "finish this level then stop" on #4
        live = owner.get(f"/api/live?account_id={acc}").json()
        assert {x["id"]: (x["expiry_s"], x["expiry_source"]) for x in live["running"]} == \
            {1: (60, "signal"), 2: (180, "signal"), 3: (300, "signal"), 4: (60, "signal")}
        assert owner.post(f"/api/live/accounts/{acc}/ladders/{lad[3]['id']}/control",
                          json={"action": "cancel"}).status_code == 200
        assert owner.post(f"/api/live/accounts/{acc}/ladders/{lad[4]['id']}/control",
                          json={"action": "stop_after_level"}).status_code == 200
        for _ in range(200):
            await asyncio.sleep(0.05)
            if store.db.execute("SELECT status FROM ladders WHERE id=?", (lad[3]["id"],)).fetchone()[0] != \
                    "scheduled":
                break
        assert store.ladder(lad[3]["id"])["status"] == "cancelled_by_user"   # woken at once, long before 12:50

        opened, plan = {}, {("EURUSD_otc", "call"): ["loss", "win"], ("USDPKR_otc", "put"): ["win"],
                            ("USDPKR_otc", "call"): ["loss"]}
        while clk.t < SEEN + 600:
            clk.t += 1
            await asyncio.sleep(0.05)
            for n, o in enumerate(po.orders, 1):
                did = f"D{n}"
                opened.setdefault(did, (clk.t, o))
                t_open, _ = opened[did]
                if did not in po.closed and clk.t >= t_open + o["time"] + 1:
                    po.closed[did] = True
                    po.close_deal(po.sockets[-1], did, o["action"], o["amount"], plan[(o["asset"], o["action"])].pop(0))
        await asyncio.sleep(1.0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return store, lad, opened

    po.closed = {}
    store, lad, opened = asyncio.run(scenario())
    by = {k: dict(store.ladder(v["id"])) for k, v in lad.items()}
    orders = {k: [dict(o) for o in store.orders(v["id"])] for k, v in lad.items()}
    t = {did: (t_open - SEEN, o["asset"], o["action"], o["time"]) for did, (t_open, o) in opened.items()}
    # 1-minute EURUSD call: L0 at 12:47:00 for 60 s, lost; L1 straight after the result (12:48:01), won
    assert by[1]["status"] == "won" and [o["level"] for o in orders[1]] == [0, 1]
    # entries are exact (asserted on aligned_entry_utc above); open times may trail by the test's 1 s clock steps
    assert 50 <= orders[1][0]["open_utc"] - SEEN <= 52 and 111 <= orders[1][1]["open_utc"] - SEEN <= 114
    # 3-minute USDPKR put: 12:48:00 (a multiple of 3 minutes), one 180 s order, won
    assert by[2]["status"] == "won" and len(orders[2]) == 1 and 110 <= orders[2][0]["open_utc"] - SEEN <= 112
    assert by[3]["status"] == "cancelled_by_user" and orders[3] == [] and by[3]["pnl"] == 0
    assert by[4]["status"] == "stopped_by_user" and by[4]["pnl"] == -1.0 and len(orders[4]) == 1
    assert sorted(v[3] for v in t.values()) == [60, 60, 60, 180]
    assert all(o["status"] == "settled" for os_ in orders.values() for o in os_)
    with auth_app.state.sessionmaker() as db:
        rows = db.scalars(select(LadderControl).order_by(LadderControl.version)).all()
        assert [(r.action, r.applied_at is not None) for r in rows] == [("cancel", True), ("stop_after_level", True)]
    auth_app.state.po_live_accounts.for_path(acc, os.path.join(data, "po_demo.db")).max_age_s = 0.0
    recent = {x["id"]: x for x in owner.get(f"/api/live?account_id={acc}").json()["recent"]}
    assert recent[lad[1]["id"]]["expiry_s"] == 60 and recent[lad[2]["id"]]["expiry_s"] == 180
