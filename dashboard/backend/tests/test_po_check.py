"""Frame and URL validation, and the connect-only check against fake servers. No database, no real network."""
import asyncio
import json

import pytest

from app.accounts import frames
from app.accounts.check import ConnectOnlyGuard, run_check
from fake_po import DEMO_FRAME, REAL_FRAME, FakePO
from po_demo.config import DEMO_URLS
from po_demo.guard import GuardError
from po_demo.protocol import open_order_frame

DOMAINS = ("po.market", "pocketoption.com")


@pytest.mark.parametrize("frame,kind", [
    (DEMO_FRAME, "demo"),
    ("  " + DEMO_FRAME + "\n", "demo"),
    (REAL_FRAME, "real"),
    ('42["auth",{"session":"s1","uid":1}]', "real"),
    ('42["auth",{"session":"s1","isDemo":"0"}]', "real"),
])
def test_valid_frames(frame, kind):
    assert frames.validate_frame(frame, kind) == frame.strip()


@pytest.mark.parametrize("frame,kind,msg", [
    ("", "demo", "must start with 42"),
    ('["auth",{"session":"s","isDemo":1}]', "demo", "must start with 42"),
    ('42["auth",{"session":"s","isDemo":1}', "demo", "not valid JSON"),
    ('42["ping",{"session":"s","isDemo":1}]', "demo", "auth event"),
    ('42["auth","s"]', "demo", "auth event"),
    ('42["auth",{"isDemo":1}]', "demo", "no session"),
    ('42["auth",{"session":"","isDemo":1}]', "demo", "no session"),
    ('42["auth",{"session":{"a":1},"isDemo":1}]', "demo", "no session"),
    (REAL_FRAME, "demo", "demo session frame"),
    ('42["auth",{"session":"s"}]', "demo", "demo session frame"),
    ('42["auth",{"session":"s","isDemo":true}]', "real", "real session frame"),
    (DEMO_FRAME, "real", "real session frame"),
    ('42["auth",{"session":"s","isDemo":false}]', "real", "real session frame"),
    ("42" + "x" * 9000, "demo", "longer than"),
])
def test_bad_frames_never_echo_the_frame(frame, kind, msg):
    with pytest.raises(frames.BadFrame) as e:
        frames.validate_frame(frame, kind)
    assert msg in str(e.value)
    assert not any(s in str(e.value) for s in ("-sess-", "xxxx", '"s"', '{"a"'))


def test_fingerprint_is_the_session_hash_whatever_the_other_fields():
    other_uid = DEMO_FRAME.replace('"uid":7', '"uid":8')
    assert frames.fingerprint(DEMO_FRAME) == frames.fingerprint(other_uid)
    assert frames.fingerprint(DEMO_FRAME) != frames.fingerprint(REAL_FRAME)
    assert len(frames.fingerprint(DEMO_FRAME)) == 64
    assert "abc123" not in frames.fingerprint(DEMO_FRAME)


@pytest.mark.parametrize("url", [
    "wss://demo-api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://api-l.po.market/socket.io/",
    "wss://pocketoption.com/ws",
    "wss://ws.pocketoption.com:443/x",
    "wss://PO.MARKET/",
])
def test_allowed_endpoints(url):
    assert frames.validate_endpoints([url], DOMAINS) == [url]


@pytest.mark.parametrize("url,msg", [
    ("ws://demo-api-eu.po.market/socket.io/", "wss://"),
    ("https://demo-api-eu.po.market/", "wss://"),
    ("wss://evil.example/socket.io/", "not a Pocket Option host"),
    ("wss://po.market.evil.example/", "not a Pocket Option host"),
    ("wss://evilpo.market/", "not a Pocket Option host"),
    ("wss://notpocketoption.com/", "not a Pocket Option host"),
    ("wss://user:pw@demo-api-eu.po.market/", "user name"),
    ("wss://demo-api-eu.po.market:99999/", "could not be read"),
    ("wss:///nohost", "not a Pocket Option host"),
])
def test_rejected_endpoints(url, msg):
    with pytest.raises(frames.BadEndpoint) as e:
        frames.validate_endpoints([url], DOMAINS)
    assert msg in str(e.value)


def test_endpoints_dedupe_blank_and_limit():
    u = DEMO_URLS[0]
    assert frames.validate_endpoints([u, " ", u + " "], DOMAINS) == [u]
    with pytest.raises(frames.BadEndpoint):
        frames.validate_endpoints([u] * (frames.MAX_ENDPOINTS + 1), DOMAINS)


def test_guard_refuses_any_order_frame_even_demo():
    g = ConnectOnlyGuard()
    with pytest.raises(GuardError):
        g.check_outgoing(open_order_frame("EURUSD_otc", 1, "call", "r1", 300))
    g.check_outgoing('42["ps"]')
    g.check_outgoing(DEMO_FRAME)


def test_guard_never_writes_a_halt_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(GuardError):
        ConnectOnlyGuard().check_incoming("successupdateBalance", {"balance": 1, "isDemo": 0})
    assert list(tmp_path.iterdir()) == []


def check(server, frame=DEMO_FRAME, urls=DEMO_URLS, timeout=2.0):
    return asyncio.run(run_check(frame, list(urls), timeout, connect=server.connect))


def test_demo_handshake_reads_balance_and_disconnects():
    s = FakePO(balance=1234.56)
    r = check(s)
    assert (r.ok, r.balance, r.is_demo, r.error) == (True, 1234.56, True, None)
    assert s.urls == [DEMO_URLS[0]] and s.auth_frames == [DEMO_FRAME]
    assert s.closed == 1 and s.order_frames == []
    assert s.connect_kw[0]["extra_headers"]["Origin"] == "https://pocketoption.com"


def test_real_balance_is_refused_by_the_demo_guard():
    s = FakePO(mode="real")
    r = check(s)
    assert (r.ok, r.is_demo, r.balance) == (False, False, None)
    assert "did not confirm a demo account" in r.error
    assert s.closed == 1 and s.order_frames == []


def test_refused_session():
    s = FakePO(mode="refuse")
    r = check(s)
    assert not r.ok and "refused this session" in r.error and s.order_frames == []


def test_timeout_when_the_server_never_answers():
    s = FakePO(mode="silent")
    r = check(s, timeout=0.3)
    assert not r.ok and r.error == "No answer from Pocket Option within 0.3 s."
    assert s.closed == 1 and s.order_frames == []


def test_unreachable_hosts_try_each_url_then_fail():
    s = FakePO(mode="down")
    r = check(s)
    assert not r.ok and r.error == "No socket URL answered."
    assert s.urls == list(DEMO_URLS)


def test_non_demo_host_is_refused_before_any_connect():
    s = FakePO()
    r = check(s, urls=["wss://api-eu.po.market/socket.io/"])
    assert not r.ok and "not a known Pocket Option demo host" in r.error
    assert s.urls == []


def test_real_frame_is_refused_before_any_connect():
    s = FakePO()
    r = check(s, frame=REAL_FRAME)
    assert not r.ok and s.urls == []


def test_against_a_real_local_websocket_server():
    """Same handshake over an actual socket on 127.0.0.1 (plain ws, the URL is rewritten in the connect hook)."""
    import websockets

    received: list[str] = []

    async def handler(ws):
        await ws.send('0{"sid":"abc","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')
        async for m in ws:
            received.append(m)
            if m == "40":
                await ws.send('40{"sid":"ns1"}')
            elif m.startswith('42["auth"'):
                await ws.send("42" + json.dumps(["successauth", {"id": "x"}]))
                await ws.send("451-" + json.dumps(["successupdateBalance", {"_placeholder": True, "num": 0}]))
                await ws.send(json.dumps({"balance": 50.25, "isDemo": 1}).encode())

    async def main():
        async with websockets.serve(handler, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]

            async def connect(url, **kw):
                assert url == DEMO_URLS[0]
                return await websockets.connect(f"ws://127.0.0.1:{port}/socket.io/?EIO=4&transport=websocket", **kw)

            return await run_check(DEMO_FRAME, list(DEMO_URLS), 5.0, connect=connect)

    r = asyncio.run(main())
    assert (r.ok, r.balance, r.is_demo) == (True, 50.25, True)
    assert received[:2] == ["40", DEMO_FRAME]
    assert not any("openOrder" in m for m in received)
