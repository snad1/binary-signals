"""Demo lock: refuses non-demo secrets and hosts, halts on real-account messages, HALT blocks start,
and no order frame can leave without isDemo 1."""
import json
import os

import pytest
from conftest import FAKE_AUTH, FakePOServer, connected, run
from po_demo import bot as botmod
from po_demo.client import NotReady, POClient
from po_demo.config import DEMO_URLS
from po_demo.guard import GuardError, check_url, parse_auth_frame


def test_auth_frame_demo_accepted_without_exposing_session():
    info = parse_auth_frame(FAKE_AUTH)
    assert info["isDemo"] == 1
    assert "session" not in info


@pytest.mark.parametrize("frame", [
    '42["auth",{"session":"s","isDemo":0,"uid":1,"platform":2}]',
    '42["auth",{"session":"s","uid":1}]',
    '42["auth",{"isDemo":1,"uid":1}]',
    '42["ping",{"session":"s","isDemo":1}]',
    'not a frame',
])
def test_auth_frame_refused(frame):
    with pytest.raises(GuardError):
        parse_auth_frame(frame)


def test_client_refuses_real_frame_before_any_socket(guard):
    server = FakePOServer()
    with pytest.raises(GuardError):
        POClient('42["auth",{"session":"s","isDemo":0}]', guard, DEMO_URLS, connect=server.connect)
    assert server.sockets == []


@pytest.mark.parametrize("url", [
    "wss://api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "ws://demo-api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://demo-api-eu.po.market.evil.com/socket.io/",
])
def test_non_demo_endpoint_refused(url):
    with pytest.raises(GuardError):
        check_url(url)


def test_demo_endpoints_accepted():
    for u in DEMO_URLS:
        check_url(u)


def test_real_balance_event_writes_halt(guard, settings):
    with pytest.raises(GuardError):
        guard.check_incoming("successupdateBalance", {"balance": 50000, "isDemo": 0})
    assert os.path.exists(settings.halt_path)


def test_balance_event_without_demo_flag_halts(guard, settings):
    with pytest.raises(GuardError):
        guard.check_incoming("successupdateBalance", {"balance": 10})
    assert os.path.exists(settings.halt_path)


def test_nested_real_deal_halts(guard, settings):
    with pytest.raises(GuardError):
        guard.check_incoming("successcloseOrder", {"profit": 1, "deals": [{"id": "x", "isDemo": 0}]})
    assert os.path.exists(settings.halt_path)


def test_demo_payloads_pass(guard, settings):
    guard.check_incoming("successupdateBalance", {"balance": 949.69, "isDemo": 1})
    guard.check_incoming("updateAssets", [[1, "EURUSD", "EUR/USD", "currency", 2, 85, 60, 30, 3, 0, 0, 0, [],
                                           0, True, [{"time": 300}]]])
    guard.check_incoming("successopenOrder", {"id": "d", "isDemo": 1})
    assert not os.path.exists(settings.halt_path)


def test_halt_file_blocks_start(guard, settings):
    with open(settings.halt_path, "w") as f:
        f.write("manual\n")
    with pytest.raises(GuardError):
        guard.refuse_if_halted()
    with pytest.raises(GuardError):
        botmod.preflight(settings)


def test_preflight_refuses_real_secret_and_accepts_demo(settings):
    os.makedirs(os.path.dirname(settings.secret_path), exist_ok=True)
    with open(settings.secret_path, "w") as f:
        f.write('42["auth",{"session":"s","isDemo":0,"uid":1}]')
    with pytest.raises(GuardError):
        botmod.preflight(settings)
    with open(settings.secret_path, "w") as f:
        f.write(FAKE_AUTH)
    _, frame = botmod.preflight(settings)
    assert frame == FAKE_AUTH


def test_main_returns_halt_exit_when_halted(settings, monkeypatch):
    with open(settings.halt_path, "w") as f:
        f.write("x\n")
    monkeypatch.setenv("PO_DEMO_ROOT", settings.root)
    monkeypatch.setenv("PO_DEMO_CONFIG", os.path.join(settings.root, "none.json"))
    assert botmod.main(["run"]) == 3


@pytest.mark.parametrize("payload", [
    {"asset": "EURUSD_otc", "amount": 1, "action": "call", "isDemo": 0},
    {"asset": "EURUSD_otc", "amount": 1, "action": "call"},
    {"asset": "EURUSD_otc", "amount": 1, "action": "call", "isDemo": True},
    {"asset": "EURUSD_otc", "amount": 1, "action": "call", "isDemo": "1"},
])
def test_outgoing_order_without_demo_1_halts(guard, settings, payload):
    with pytest.raises(GuardError):
        guard.check_outgoing("42" + json.dumps(["openOrder", payload]))
    assert os.path.exists(settings.halt_path)


def test_outgoing_unparseable_order_halts(guard):
    with pytest.raises(GuardError):
        guard.check_outgoing('42["openOrder",{broken')


def test_outgoing_demo_order_and_other_frames_pass(guard, settings):
    guard.check_outgoing('42["openOrder",{"asset":"EURUSD_otc","amount":1,"action":"call","isDemo":1}]')
    guard.check_outgoing("3")
    guard.check_outgoing("40")
    guard.check_outgoing(FAKE_AUTH)
    assert not os.path.exists(settings.halt_path)


def test_client_halts_on_real_balance_from_server(guard, settings):
    server = FakePOServer(balance_is_demo=0)
    with pytest.raises(GuardError):
        run(connected(server, guard))
    assert os.path.exists(settings.halt_path)
    assert not any("openOrder" in m for m in server.sent)


def test_no_order_before_demo_proof(guard):
    async def go():
        server = FakePOServer()
        c = POClient(FAKE_AUTH, guard, DEMO_URLS, connect=server.connect)
        with pytest.raises(NotReady):
            await c.place_order("EURUSD_otc", 1.0, "call", "r1", 300, 1.0)
        return server
    server = run(go())
    assert server.sent == []


def test_demo_proof_resets_on_disconnect(guard):
    async def go():
        server = FakePOServer()
        c = await connected(server, guard)
        assert c.demo_ok
        await c.drop()
        return c
    c = run(go())
    assert not c.demo_ok and not c.authed
