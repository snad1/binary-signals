"""Pocket Option demo websocket client: engine.io handshake, auth, event dispatch, order I/O.

Own code on purpose: the vendored library turns TLS verification off. This client uses the
`websockets` default (verified TLS) and accepts only the hard-coded demo hosts.
"""
import asyncio
import contextlib
import logging
import time

from . import protocol
from .config import HEADERS
from .guard import GuardError, check_url, parse_auth_frame

log = logging.getLogger("po_demo.client")


class AuthRefused(Exception):
    """Server rejected the session; the secret frame must be refreshed by hand."""


class OrderRejected(Exception):
    """Server answered failopenOrder."""


class NotReady(Exception):
    """No demo-verified connection right now."""


async def _safe_close(ws):
    try:
        await ws.close()
    except Exception as e:  # noqa: BLE001 - closing a dead socket may raise anything; nothing to recover
        log.debug("close: %s", type(e).__name__)


async def _default_connect(url, **kw):
    import websockets  # imported here so the tests never need a network library
    return await websockets.connect(url, **kw)


class POClient:
    """One socket.io connection at a time. `demo_ok` is true only after successauth AND a balance
    event with isDemo 1 on the CURRENT connection; it resets on every disconnect."""

    def __init__(self, auth_frame, guard, urls, connect=None, ready_timeout=45.0, idle_timeout=120.0):
        self._check_frame(auth_frame)   # GuardError for a non-demo frame, before any socket exists
        for u in urls:
            self._check_host(u)
        self.guard = guard
        self._auth = auth_frame.strip()
        self.urls = tuple(urls)
        self._connect_fn = connect or _default_connect
        self.ready_timeout = ready_timeout
        self.idle_timeout = idle_timeout
        self.keepalive_s = 20.0
        self._last_ps = 0.0
        self.clock_fn = time.monotonic
        self.ws = None
        self.url = None
        self.halted = None
        self.auth_refused = False
        self.assets = {}
        self.balance = None
        self.opened = {}     # deal id -> deal, from updateOpenedDeals / successopenOrder
        self.closed = {}     # deal id -> deal, from successcloseOrder / updateClosedDeals
        self.opened_seen = False
        self._open_waiters = {}   # request id -> (future, asset, amount)
        self._close_waiters = {}  # deal id -> future
        self._reader_task = None
        self._reset_session()

    def __repr__(self):
        return f"<POClient url={self.url!r} demo_ok={self.demo_ok}>"

    def _check_frame(self, auth_frame):
        """The demo lock's frame check (isDemo 1, a session). A tournament client brings its own."""
        parse_auth_frame(auth_frame)

    def _check_host(self, url):
        """The demo lock's host check (wss:// on a demo host). Returns the host."""
        return check_url(url)

    def _reset_session(self):
        self.authed = False
        self.demo_ok = False
        self.connected = False
        self._auth_sent = False
        self._asm = protocol.Assembler()

    # ---------- connection ----------
    async def _wait(self, pred, timeout):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not pred() and loop.time() < end:
            await asyncio.sleep(0.02)
        return pred()

    async def connect_once(self):
        """Connect to the first reachable demo URL and wait until demo is proven.
        Raises GuardError (halt), AuthRefused or ConnectionError."""
        if self.halted:
            raise self.halted
        for url in self.urls:
            host = self._check_host(url)
            try:
                ws = await self._connect_fn(url, extra_headers=HEADERS, open_timeout=20, max_size=2 ** 22)
            except Exception as e:  # noqa: BLE001 - DNS, TLS and handshake errors all mean: try the next host
                log.warning("connect %s failed: %s", host, type(e).__name__)
                continue
            self._reset_session()
            self.ws, self.url, self.connected = ws, url, True
            self.opened_seen = False
            self._reader_task = asyncio.create_task(self._reader(ws))
            ok = await self._wait(lambda: self.demo_ok or self.halted or self.auth_refused or not self.connected,
                                  self.ready_timeout)
            if self.halted:
                raise self.halted
            if self.auth_refused:
                raise AuthRefused("server refused the session")
            if ok and self.demo_ok:
                log.info("connected to %s, demo verified, balance %.2f", host, self.balance or 0.0)
                return
            log.warning("no demo proof from %s within %.0fs", host, self.ready_timeout)
            await self.drop()
        raise ConnectionError("no demo endpoint reachable")

    async def run(self):
        """Keep a demo-verified connection up until halted or the session is refused."""
        backoff = 5.0
        while True:
            if self.halted:
                raise self.halted
            if not self.connected:
                try:
                    await self.connect_once()
                    backoff = 5.0
                except ConnectionError as e:
                    log.warning("%s; retry in %.0fs", e, backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 300.0)
                    continue
            # The browser sends 42["ps"] about every 20 s on this socket; the server drops quiet clients on a
            # fixed 3-minute schedule, so mirror the browser's keepalive.
            if self.demo_ok and self.clock_fn() - self._last_ps >= self.keepalive_s:
                self._last_ps = self.clock_fn()
                with contextlib.suppress(Exception):
                    await self._send_raw('42["ps"]')
            await asyncio.sleep(1.0)

    async def wait_opened(self, timeout):
        """Wait for this connection's updateOpenedDeals snapshot; True if it came."""
        return await self._wait(lambda: self.opened_seen or self.halted, timeout) and self.opened_seen

    async def wait_ready(self, timeout):
        """True once demo_ok; raises the halt if the guard tripped meanwhile."""
        ok = await self._wait(lambda: self.demo_ok or self.halted or self.auth_refused, timeout)
        if self.halted:
            raise self.halted
        if self.auth_refused:
            raise AuthRefused("server refused the session")
        return ok and self.demo_ok

    async def drop(self):
        """Close the current socket; the reader marks the session down."""
        if self.ws is not None:
            await _safe_close(self.ws)
        if self._reader_task is not None:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(self._reader_task), 2.0)
        self._mark_down()

    def _mark_down(self):
        self._reset_session()
        # An order whose open reply never came is unknown: fail it, the bot will not resend it.
        for rid, (fut, _, _) in list(self._open_waiters.items()):
            if not fut.done():
                fut.set_exception(self.halted or ConnectionError("connection lost before the open reply"))
        if self.halted:
            for fut in self._close_waiters.values():
                if not fut.done():
                    fut.set_exception(self.halted)

    async def _reader(self, ws):
        try:
            while True:
                raw = await asyncio.wait_for(ws.recv(), self.idle_timeout)
                await self._handle(raw)
        except GuardError as e:
            self.halted = e
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - any socket failure ends this session; run() reconnects
            log.warning("connection lost: %s %s", type(e).__name__, str(e)[:60])
        finally:
            if ws is self.ws:
                self._mark_down()
            await _safe_close(ws)

    async def _send_raw(self, frame):
        self.guard.check_outgoing(frame)
        if self.ws is None:
            raise NotReady("no socket")
        await self.ws.send(frame)

    async def _handle(self, raw):
        if isinstance(raw, (bytes, bytearray)):
            done = self._asm.feed(raw)
            if done:
                await self._dispatch(*done)
            return
        pkt = protocol.parse_text(raw)
        if pkt.kind == "ping":
            await self._send_raw("3")
        elif pkt.kind == "open":
            await self._send_raw("40")
        elif pkt.kind == "connect":
            if not self._auth_sent:
                self._auth_sent = True
                await self._send_raw(self._auth)   # never logged
        elif pkt.kind == "event":
            await self._dispatch(pkt.event, pkt.payload)
        elif pkt.kind == "binary_event":
            done = self._asm.start(pkt.event, pkt.payload, pkt.attachments)
            if done:
                await self._dispatch(*done)
        elif pkt.kind in ("disconnect", "close"):
            raise ConnectionError(f"server sent {pkt.kind} ({raw[:8]})")
        elif pkt.kind == "connect_error":
            raise ConnectionError("socket.io connect_error")

    # ---------- events ----------
    async def _dispatch(self, event, payload):
        self.guard.check_incoming(event, payload)   # raises GuardError and writes HALT
        if event == "successauth":
            self.authed = True
        elif event == "successupdateBalance":
            try:
                self.balance = float(payload.get("balance"))
            except (TypeError, ValueError):
                pass
            if self.authed and self.balance is not None:
                self.demo_ok = True
        elif event == "updateAssets":
            assets = protocol.parse_assets(payload)
            if assets:
                self.assets = assets
        elif event == "successopenOrder":
            self._on_open(payload)
        elif event == "failopenOrder":
            self._on_fail(payload)
        elif event in ("successcloseOrder", "updateClosedDeals"):
            for d in protocol.close_deals(payload):
                self._on_closed_deal(d)
        elif event == "updateOpenedDeals":
            deals = payload if isinstance(payload, list) else protocol.close_deals(payload)
            self.opened = {str(d["id"]): d for d in deals if isinstance(d, dict) and "id" in d}
            self.opened_seen = True
        elif event == "NotAuthorized":
            self.auth_refused = True
            raise ConnectionError("NotAuthorized")

    def _match_open_waiter(self, payload):
        rid = payload.get("requestId")
        if rid is not None and str(rid) in self._open_waiters:
            return str(rid)
        # Unverified: if the reply carries no requestId, match on asset and amount.
        for k, (_, asset, amount) in self._open_waiters.items():
            try:
                same_amount = abs(float(payload.get("amount")) - amount) < 0.005
            except (TypeError, ValueError):
                same_amount = False
            if payload.get("asset") == asset and same_amount:
                return k
        return None

    def _on_open(self, payload):
        if not isinstance(payload, dict):
            return
        did = payload.get("id")
        if did is not None:
            self.opened[str(did)] = payload
        k = self._match_open_waiter(payload)
        if k is None:
            log.warning("unmatched successopenOrder for deal %s", did)
            return
        fut = self._open_waiters.pop(k)[0]
        if self.balance is not None:
            try:
                self.balance -= float(payload.get("amount") or 0)   # local estimate until the next balance event
            except (TypeError, ValueError):
                pass
        if not fut.done():
            fut.set_result(payload)

    def _on_fail(self, payload):
        msg = str(payload.get("error") or payload) if isinstance(payload, dict) else str(payload)
        k = self._match_open_waiter(payload) if isinstance(payload, dict) else None
        if k is None and len(self._open_waiters) == 1:
            k = next(iter(self._open_waiters))
        if k is None:
            log.warning("failopenOrder with no matching order: %s", msg[:120])
            return
        fut = self._open_waiters.pop(k)[0]
        if not fut.done():
            fut.set_exception(OrderRejected(msg[:200]))

    def _on_closed_deal(self, deal):
        did = str(deal.get("id"))
        self.closed[did] = deal
        self.opened.pop(did, None)
        fut = self._close_waiters.pop(did, None)
        if fut is not None and not fut.done():
            fut.set_result(deal)

    # ---------- public API ----------
    def payout(self, asset):
        info = self.assets.get(asset)
        return info.get("payout") if info else None

    def tradable(self, asset):
        info = self.assets.get(asset)
        return bool(info and info.get("tradable"))

    async def place_order(self, asset, amount, action, request_id, expiry_s, timeout):
        """Send one openOrder and wait for its open reply. Never retries."""
        if self.halted:
            raise self.halted
        if not (self.connected and self.demo_ok):
            raise NotReady("no demo-verified connection")
        frame = protocol.open_order_frame(asset, amount, action, request_id, expiry_s)
        return await self._place(frame, asset, amount, request_id, timeout)

    async def _place(self, frame, asset, amount, request_id, timeout):
        """Send a built order frame (through the guard's send check) and wait for its open reply."""
        fut = asyncio.get_running_loop().create_future()
        self._open_waiters[request_id] = (fut, asset, round(float(amount), 2))
        try:
            await self._send_raw(frame)
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._open_waiters.pop(request_id, None)

    async def wait_close(self, deal_id, timeout):
        """The closed deal for deal_id; raises asyncio.TimeoutError if none arrives in time."""
        deal_id = str(deal_id)
        if deal_id in self.closed:
            return self.closed[deal_id]
        if self.halted:
            raise self.halted
        fut = self._close_waiters.get(deal_id)
        if fut is None or fut.done():
            fut = asyncio.get_running_loop().create_future()
            self._close_waiters[deal_id] = fut
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout)
        finally:
            self._close_waiters.pop(deal_id, None)

    def find_deal_by_request(self, request_id):
        """Deal carrying this requestId in the opened or closed lists (unverified field), else None."""
        for src in (self.closed, self.opened):
            for did, d in src.items():
                if str(d.get("requestId")) == str(request_id):
                    return did, d
        return None
