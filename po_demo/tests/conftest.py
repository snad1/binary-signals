"""Shared fakes: no network, no real clock, no live paths. Everything lives under pytest's tmp_path."""
import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from po_demo.bot import Bot
from po_demo.client import POClient
from po_demo.config import DEMO_URLS, Settings
from po_demo.guard import DemoGuard
from po_demo.signals import Signal
from po_demo.store import Store

FAKE_AUTH = '42["auth",{"session":"fake-session-for-tests","isDemo":1,"uid":1,"platform":2}]'
CLOSE = object()
T0 = 1_800_000_000.0   # a 5-minute boundary (divisible by 300)


def asset_row(asset_id, symbol, payout, otc=True, tradable=True):
    """updateAssets row in the library's layout (indices 1, 5, 9, 14, 15 used)."""
    return [asset_id, symbol, symbol, "currency", 2, payout, 60, 30, 3, 1 if otc else 0, 0, 0, [],
            1750000000, tradable, [{"time": 60}, {"time": 300}], -1, 60, 1750000000]


class FakeClock:
    """Virtual time: sleeping advances it at once."""

    def __init__(self, t=T0):
        self.t = t

    def now(self):
        return self.t

    async def sleep(self, s):
        self.t += max(0.0, s)
        await asyncio.sleep(0)

    async def sleep_until(self, t):
        await self.sleep(t - self.t)


class FakeWS:
    def __init__(self, server):
        self.server = server
        self.inbox = asyncio.Queue()
        self.sent = []
        self.closed = False

    async def recv(self):
        item = await self.inbox.get()
        if item is CLOSE:
            raise ConnectionError("fake socket closed")
        return item

    async def send(self, m):
        self.sent.append(m)
        await self.server.on_client(self, m)

    async def close(self):
        if not self.closed:
            self.closed = True
            self.inbox.put_nowait(CLOSE)

    def push(self, *frames):
        for f in frames:
            self.inbox.put_nowait(f)

    def push_event(self, name, data, binary=True):
        if binary:
            self.push("451-" + json.dumps([name, {"_placeholder": True, "num": 0}]), json.dumps(data).encode())
        else:
            self.push("42" + json.dumps([name, data]))


class FakePOServer:
    """Speaks the observed demo handshake and the library's order replies."""

    def __init__(self, balance=10000.0, balance_is_demo=1, payout=85, results=None, auto_close=True,
                 deal_is_demo=1, opened_deals=(), closed_deals=(), assets=None, reject=()):
        self.reject = list(reject)   # failopenOrder errors to answer, in order, before accepting
        self.balance = balance
        self.balance_is_demo = balance_is_demo
        self.payout = payout
        self.results = list(results or [])
        self.auto_close = auto_close
        self.deal_is_demo = deal_is_demo
        self.opened_deals = list(opened_deals)
        self.closed_deals = list(closed_deals)
        self.assets = assets if assets is not None else [
            asset_row(66, "EURUSD_otc", payout), asset_row(1, "EURUSD", payout, otc=False),
            asset_row(500, "USDPKR_otc", payout), asset_row(79, "EURJPY_otc", payout, tradable=False)]
        self.sockets = []
        self.orders = []
        self.urls = []
        self.n = 0

    async def connect(self, url, **kw):
        ws = FakeWS(self)
        self.sockets.append(ws)
        self.urls.append(url)
        ws.push('0{"sid":"abc","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')
        return ws

    @property
    def sent(self):
        return [m for ws in self.sockets for m in ws.sent]

    async def on_client(self, ws, m):
        if m == "40":
            ws.push('40{"sid":"ns1"}')
        elif m.startswith('42["auth"'):
            ws.push_event("updateAssets", self.assets)
            ws.push_event("successauth", {"id": "fake"})
            ws.push_event("updateOpenedDeals", self.opened_deals)
            if self.closed_deals:
                ws.push_event("updateClosedDeals", self.closed_deals)
            ws.push_event("successupdateBalance", {"balance": self.balance, "isDemo": self.balance_is_demo})
        elif m.startswith('42["openOrder"'):
            d = json.loads(m[2:])[1]
            if self.reject:
                self.rejected = getattr(self, "rejected", 0) + 1
                ws.push_event("failopenOrder", {"error": self.reject.pop(0), "requestId": d["requestId"]})
                return
            self.orders.append(d)
            self.n += 1
            did = f"D{self.n}"
            ws.push_event("successopenOrder", {"id": did, "requestId": d["requestId"], "asset": d["asset"],
                                               "amount": d["amount"], "command": 0 if d["action"] == "call" else 1,
                                               "isDemo": 1, "percentProfit": self.payout})
            if self.auto_close:
                clock = getattr(self, "clock", None)
                if clock is not None:
                    clock.t += float(d.get("time", 300)) + 1.0   # result arrives about 1 s after expiry
                self.close_deal(ws, did, d["action"], d["amount"], self.results.pop(0) if self.results else "loss")

    def close_deal(self, ws, did, action, amount, result):
        op = 1.1
        if result == "tie":
            cp = op
        else:
            up = (result == "win") == (action == "call")
            cp = op + 0.001 if up else op - 0.001
        profit = round(amount * self.payout / 100, 2) if result == "win" else (0.0 if result == "tie" else -amount)
        ws.push_event("successcloseOrder", {"profit": profit, "deals": [
            {"id": did, "openPrice": op, "closePrice": cp, "command": 0 if action == "call" else 1,
             "amount": amount, "profit": profit, "isDemo": self.deal_is_demo}]})


TOURNAMENT_REF = "777"
REAL_AUTH = '42["auth",{"session":"fake-real-session-for-tests","isDemo":0,"uid":1,"platform":2}]'
FAKE_TOURNAMENT_URL = "wss://tournament.fake.test/socket.io/?EIO=4&transport=websocket"


class FakeTournamentServer(FakePOServer):
    """A HYPOTHETICAL tournament protocol for the tests only (the real one is unknown, docs/tournament-mode.md):
    after auth the server sends the real balance (isDemo 0) and then the tournament balance (isDemo 0 plus
    tournamentId). An order carrying the tournamentId opens on the tournament and every reply carries it.

    Hostile switches: `last_balance="real"` (the real balance comes last, so the context is not the tournament),
    `confirm_on_real` (successopenOrder comes back on the real balance), `close_on_real` (the closed deal does)."""

    def __init__(self, tournament_balance=100.0, real_balance=50.0, last_balance="tournament", confirm_on_real=False,
                 close_on_real=False, **kw):
        super().__init__(balance=tournament_balance, balance_is_demo=0, deal_is_demo=0, **kw)
        self.real_balance = real_balance
        self.last_balance = last_balance
        self.confirm_on_real = confirm_on_real
        self.close_on_real = close_on_real

    def balances(self, ws):
        real = {"balance": self.real_balance, "isDemo": 0}
        tour = {"balance": self.balance, "isDemo": 0, "tournamentId": TOURNAMENT_REF}
        for b in ((tour, real) if self.last_balance == "real" else (real, tour)):
            ws.push_event("successupdateBalance", b)

    async def on_client(self, ws, m):
        if m.startswith('42["auth"'):
            ws.push_event("updateAssets", self.assets)
            ws.push_event("successauth", {"id": "fake"})
            ws.push_event("updateOpenedDeals", self.opened_deals)
            self.balances(ws)
        elif m.startswith('42["openOrder"'):
            d = json.loads(m[2:])[1]
            self.orders.append(d)
            self.n += 1
            did = f"T{self.n}"
            on_tour = d.get("tournamentId") == TOURNAMENT_REF and not self.confirm_on_real
            reply = {"id": did, "requestId": d["requestId"], "asset": d["asset"], "amount": d["amount"],
                     "command": 0 if d["action"] == "call" else 1, "isDemo": 0, "percentProfit": self.payout}
            if on_tour:
                reply["tournamentId"] = TOURNAMENT_REF
            ws.push_event("successopenOrder", reply)
            if self.auto_close and on_tour:
                clock = getattr(self, "clock", None)
                if clock is not None:
                    clock.t += float(d.get("time", 300)) + 1.0
                self.close_deal(ws, did, d["action"], d["amount"], self.results.pop(0) if self.results else "loss")
        else:
            await super().on_client(ws, m)

    def close_deal(self, ws, did, action, amount, result):
        op = 1.1
        cp = op if result == "tie" else (op + 0.001 if (result == "win") == (action == "call") else op - 0.001)
        profit = round(amount * self.payout / 100, 2) if result == "win" else (0.0 if result == "tie" else -amount)
        deal = {"id": did, "openPrice": op, "closePrice": cp, "command": 0 if action == "call" else 1,
                "amount": amount, "profit": profit, "isDemo": 0}
        if not self.close_on_real:
            deal["tournamentId"] = TOURNAMENT_REF
        ws.push_event("successcloseOrder", {"profit": profit, "deals": [deal]})


class FakeSource:
    """Stands in for SignalSource (the real one is tested against a temp recorder DB)."""

    def __init__(self, rows=None, chats=None):
        self.rows = list(rows or [])
        self.chats = set(chats or {"3669697680", "1940077808", "3180705668", "2074799242", "1385109737"})

    def allowed(self, sig):
        return sig.chat_id in self.chats

    def set_channels(self, channels):
        self.chats = set(channels)

    def max_id(self):
        return max((r.id for r in self.rows), default=0)

    def fetch_after(self, last_id):
        return [r for r in self.rows if r.id > last_id]

    def labels(self):
        return {}


def make_signal(sid=1, chat="3669697680", asset="EURUSD", source="otc", direction="CALL", entry=None, flags=None):
    entry = int(T0 + 300) if entry is None else entry
    return Signal(sid, chat, asset[:3] + "/" + asset[3:], asset, source, direction, 300, entry,
                  [entry + 300, entry + 600, entry + 900], list(flags or []))


@pytest.fixture
def settings(tmp_path):
    s = Settings(root=str(tmp_path), signals_db=str(tmp_path / "signals.db"))
    os.makedirs(s.data_dir, exist_ok=True)
    return s


@pytest.fixture
def guard(settings):
    return DemoGuard(settings.halt_path)


def run(coro):
    return asyncio.run(coro)


async def connected(server, guard):
    """A POClient on the fake server, connected and demo-verified."""
    c = POClient(FAKE_AUTH, guard, DEMO_URLS, connect=server.connect, ready_timeout=2.0)
    await c.connect_once()
    return c


async def make_bot(settings, server, guard, rows=None, clock=None):
    c = await connected(server, guard)
    clock = clock or FakeClock()
    # The fake server moves virtual time to just after expiry before it sends a result, like the real one.
    server.clock = clock
    return Bot(settings, c, Store(settings.db_path), FakeSource(rows), clock)
