"""Engine.io / socket.io framing, binary attachments, order frame, asset rows, deal results, handshake."""
import asyncio
import json

import pytest
from conftest import FakePOServer, asset_row, connected, run
from po_demo import protocol


def test_parse_text_kinds():
    assert protocol.parse_text('0{"sid":"a","pingInterval":25000}').kind == "open"
    assert protocol.parse_text('40{"sid":"b"}').kind == "connect"
    assert protocol.parse_text("2").kind == "ping"
    assert protocol.parse_text("41").kind == "disconnect"
    p = protocol.parse_text('42["updateStream",[["EURUSD_otc",1,1.1]]]')
    assert (p.kind, p.event) == ("event", "updateStream")
    b = protocol.parse_text('451-["successauth",{"_placeholder":true,"num":0}]')
    assert (b.kind, b.event, b.attachments) == ("binary_event", "successauth", 1)
    assert protocol.parse_text("42[broken").kind == "other"


def test_binary_attachment_is_filled_from_json_bytes():
    a = protocol.Assembler()
    p = protocol.parse_text('451-["successupdateBalance",{"_placeholder":true,"num":0}]')
    assert a.start(p.event, p.payload, p.attachments) is None
    ev, payload = a.feed(b'{"balance": 949.69, "isDemo": 1}')
    assert ev == "successupdateBalance"
    assert payload == {"balance": 949.69, "isDemo": 1}


def test_two_attachments_and_stray_binary():
    a = protocol.Assembler()
    assert a.feed(b"{}") is None   # no header pending: ignored
    a.start("x", [{"_placeholder": True, "num": 1}, {"_placeholder": True, "num": 0}], 2)
    assert a.feed(b'"first"') is None
    assert a.feed(b'"second"') == ("x", ["second", "first"])


def test_open_order_frame_is_demo_and_library_shaped():
    f = protocol.open_order_frame("EURUSD_otc", 2.18, "put", "req-1", 300)
    name, d = json.loads(f[2:])
    assert name == "openOrder"
    assert d == {"asset": "EURUSD_otc", "amount": 2.18, "action": "put", "isDemo": 1,
                 "requestId": "req-1", "optionType": 100, "time": 300}
    with pytest.raises(ValueError):
        protocol.open_order_frame("EURUSD_otc", 1, "CALL", "r", 300)


def test_parse_assets_library_indices():
    rows = [asset_row(66, "EURUSD_otc", 92), asset_row(1, "EURUSD", 80, otc=False, tradable=False), ["short"]]
    a = protocol.parse_assets(rows)
    assert a["EURUSD_otc"] == {"payout": 92.0, "otc": True, "tradable": True}
    assert a["EURUSD"]["tradable"] is False
    assert len(a) == 2


@pytest.mark.parametrize("deal,action,want", [
    ({"openPrice": 1.1, "closePrice": 1.2}, "call", "win"),
    ({"openPrice": 1.1, "closePrice": 1.0}, "call", "loss"),
    ({"openPrice": 1.1, "closePrice": 1.0}, "put", "win"),
    ({"openPrice": 1.1, "closePrice": 1.1}, "put", "tie"),
    ({"profit": 0.85}, "call", "win"),
    ({"profit": -1}, "call", "loss"),
    ({"profit": 0}, "call", "loss"),
])
def test_deal_result(deal, action, want):
    assert protocol.deal_result(deal, action) == want


def test_close_deals_shapes():
    assert protocol.close_deals({"profit": 1, "deals": [{"id": "a"}]}) == [{"id": "a"}]
    assert protocol.close_deals([{"id": "a"}, "x"]) == [{"id": "a"}]
    assert protocol.close_deals({"id": "b"}) == [{"id": "b"}]
    assert protocol.close_deals("nope") == []


def test_handshake_against_fake_server(guard):
    async def go():
        server = FakePOServer(balance=949.69)
        c = await connected(server, guard)
        # answer a server ping
        server.sockets[0].push("2")
        await c._wait(lambda: "3" in server.sockets[0].sent, 1.0)
        # read the flags while connected: asyncio.run tears the reader down afterwards
        return server, c, (c.demo_ok, c.authed, c.balance, c.payout("EURUSD_otc"))
    server, _, (demo_ok, authed, balance, payout) = run(go())
    sent = server.sockets[0].sent
    assert sent[0] == "40"
    assert sent[1].startswith('42["auth"')
    assert "3" in sent
    assert demo_ok and authed
    assert balance == pytest.approx(949.69)
    assert payout == 85
    assert server.urls[0].startswith("wss://demo-api-eu.po.market/")


def test_keepalive_ps_sent_while_connected(guard):
    # PO drops quiet sockets on a 3-minute schedule; the browser sends 42["ps"] about every 20 s.
    async def go():
        server = FakePOServer()
        c = await connected(server, guard)
        t = [1000.0]
        c.clock_fn = lambda: t[0]
        task = asyncio.create_task(c.run())
        await c._wait(lambda: '42["ps"]' in server.sockets[0].sent, 3.0)
        first = server.sockets[0].sent.count('42["ps"]')
        await asyncio.sleep(1.2)                      # less than keepalive_s of fake time: no new ps
        same = server.sockets[0].sent.count('42["ps"]')
        t[0] += 21.0
        await c._wait(lambda: server.sockets[0].sent.count('42["ps"]') > same, 3.0)
        later = server.sockets[0].sent.count('42["ps"]')
        task.cancel()
        return first, same, later
    first, same, later = run(go())
    assert first == 1 and same == 1 and later == 2


def test_server_disconnect_reason_is_logged(guard, caplog):
    async def go():
        server = FakePOServer()
        c = await connected(server, guard)
        server.sockets[0].push("41")
        await c._wait(lambda: not c.connected, 2.0)
        return c.connected
    with caplog.at_level("WARNING"):
        still = run(go())
    assert not still
    assert any("server sent disconnect (41)" in r.getMessage() for r in caplog.records)
