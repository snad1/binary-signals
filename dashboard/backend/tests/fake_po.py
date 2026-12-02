"""A fake Pocket Option server speaking the observed demo handshake. No network: sockets are in-memory queues.

`connect` has the signature POClient expects, so it goes in `app.state.po_connect`. Any order frame that reaches
the server is recorded and fails the socket, and every test checks `order_frames == []`.
"""
import asyncio
import json

from po_demo.guard import ORDER_EVENTS

DEMO_FRAME = '42["auth",{"session":"demo-sess-abc123def456","isDemo":1,"uid":7,"platform":2}]'
DEMO_FRAME_2 = '42["auth",{"session":"demo-sess-other-999","isDemo":1,"uid":7,"platform":2}]'
REAL_FRAME = '42["auth",{"session":"real-sess-xyz789uvw","isDemo":0,"uid":7,"platform":2}]'
SECRETS = ("demo-sess-abc123def456", "demo-sess-other-999", "real-sess-xyz789uvw")
_CLOSE = object()


def binary_event(name, data):
    return ["451-" + json.dumps([name, {"_placeholder": True, "num": 0}]), json.dumps(data).encode()]


class FakeWS:
    def __init__(self, server):
        self.server = server
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def recv(self):
        item = await self.inbox.get()
        if item is _CLOSE:
            raise ConnectionError("fake socket closed")
        return item

    async def send(self, m):
        await self.server.on_client(self, m)

    async def close(self):
        if not self.closed:
            self.closed = True
            self.server.closed += 1
            self.inbox.put_nowait(_CLOSE)

    def push(self, *frames):
        for f in frames:
            self.inbox.put_nowait(f)


class FakePO:
    """mode: `demo` (successauth + balance isDemo 1), `real` (balance isDemo 0), `refuse` (NotAuthorized),
    `silent` (no answer to auth), `down` (connect fails)."""

    def __init__(self, mode="demo", balance=9876.5):
        self.mode, self.balance = mode, balance
        self.urls: list[str] = []
        self.connect_kw: list[dict] = []
        self.auth_frames: list[str] = []
        self.order_frames: list[str] = []
        self.closed = 0

    async def connect(self, url, **kw):
        self.urls.append(url)
        self.connect_kw.append(kw)
        if self.mode == "down":
            raise OSError("fake host down")
        ws = FakeWS(self)
        ws.push('0{"sid":"abc","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')
        return ws

    async def on_client(self, ws, m):
        if any(e in m for e in ORDER_EVENTS):
            self.order_frames.append(m)
            raise AssertionError("an order frame reached the fake Pocket Option server")
        if m == "40":
            ws.push('40{"sid":"ns1"}')
        elif m.startswith('42["auth"'):
            self.auth_frames.append(m)
            if self.mode == "silent":
                return
            if self.mode == "refuse":
                ws.push('42["NotAuthorized",{}]')
                return
            ws.push(*binary_event("successauth", {"id": "fake"}))
            ws.push(*binary_event("successupdateBalance",
                                  {"balance": self.balance, "isDemo": 0 if self.mode == "real" else 1}))
