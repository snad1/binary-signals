"""Real-money mode: an opt-in worker for one REAL Pocket Option account (docs/REAL_TRADING.md).

It trades exactly like a demo worker, with the account's own money and Martingale settings, channels and Reverse
switches from the dashboard. No limit is forced on it (Snad's decision); the optional daily loss stop and profit
target on the Money page apply as they do on demo. What it adds are safety checks that fail closed:
- config.json `real_trading_enabled` must be JSON true (host switch, off by default);
- the dashboard account is kind `real`, switched on, and its owner opted in with 2FA (`real.enabled`); a missing,
  malformed or stale (older than CONFIG_MAX_AGE_S) opt-in places no order, and switching it off stops new ladders and
  any further level of a running one (an order already open runs to its expiry: Pocket Option cannot close it);
- the socket is on a real host, the saved frame says isDemo 0, and the server's own balance message says isDemo 0 on
  this connection: a DEMO balance on an account configured REAL halts the worker (a demo/real mismatch);
- orders go out only through RealClient.place_real_order with isDemo 0, and the RealGuard checks each frame right
  before it is sent (allowed events only, isDemo 0, the stake the bot authorised for that one order).
Each finished real ladder queues an event (level, total staked, P&L, today's P&L) that the dashboard turns into a
Telegram alert. A HALT here is cleared by hand only (data/accounts/<id>/HALT).
"""
import asyncio
import json
import logging
import math
import os
import time
from urllib.parse import urlsplit

from . import __version__
from .bot import Bot, LadderAbort, LadderStopped
from .client import NotReady, POClient
from .config import REAL_HOSTS
from .dashboard import DashboardError, Sync, parse_real_config
from .guard import GuardError, is_demo_flag
from .store import Store

log = logging.getLogger("po_demo.real")

REAL_URLS = ("wss://api-eu.po.market/socket.io/?EIO=4&transport=websocket",)
HALT_MARK = "REAL GUARD"
ALLOWED_OUTGOING = ("ps", "auth", "openOrder")
# the dashboard is polled every 30 s; without a fresh answer for this long the worker places nothing
CONFIG_MAX_AGE_S = 120.0
EVENT_RETRY_S = 5.0


class RealGuardError(GuardError):
    """A real-money safety check failed: the worker stops and stays stopped until the HALT file is removed."""


class RealOff(Exception):
    """Real trading is switched off on this host (config.json `real_trading_enabled` is not true)."""


def _is_zero(v):
    """Only an explicit 0 (not False, not missing) counts as the server saying REAL."""
    return not isinstance(v, bool) and v in (0, "0")


def check_real_url(url):
    """Raise RealGuardError unless url is wss:// on a real Pocket Option host. Returns the host."""
    p = urlsplit(url)
    host = p.hostname or ""
    if p.scheme != "wss" or host not in REAL_HOSTS:
        raise RealGuardError(f"endpoint {host or url!r} is not a Pocket Option real host")
    return host


def parse_real_frame(frame):
    """Validate a REAL auth frame without echoing it: an auth event with a session and isDemo exactly 0."""
    try:
        arr = json.loads((frame or "").strip()[2:]) if (frame or "").strip().startswith("42") else None
    except ValueError:
        arr = None
    if not (isinstance(arr, list) and len(arr) == 2 and arr[0] == "auth" and isinstance(arr[1], dict)):
        raise RealGuardError("the real session frame is not an auth event")
    if not _is_zero(arr[1].get("isDemo")):
        raise RealGuardError("the real session frame does not say isDemo 0; refusing a demo or unknown session")
    if not isinstance(arr[1].get("session"), str) or not arr[1]["session"].strip():
        raise RealGuardError("the real session frame has no session")


def find_demo_marker(payload, depth=0):
    """A short reason if any dict inside payload says it is DEMO (isDemo 1), else None."""
    if depth > 4:
        return None
    if isinstance(payload, dict):
        for key in ("isDemo", "is_demo"):
            if key in payload and is_demo_flag(payload[key]):
                return f"{key}={payload[key]!r}"
        children = payload.values()
    elif isinstance(payload, list):
        children = payload
    else:
        return None
    for v in children:
        if isinstance(v, (dict, list)):
            r = find_demo_marker(v, depth + 1)
            if r:
                return r
    return None


def real_order_frame(asset, amount, action, request_id, expiry_s):
    """openOrder in the library's layout with isDemo 0 (the real balance)."""
    if action not in ("call", "put"):
        raise ValueError(f"bad action {action!r}")
    data = {"asset": asset, "amount": round(float(amount), 2), "action": action, "isDemo": 0,
            "requestId": request_id, "optionType": 100, "time": int(expiry_s)}
    return "42" + json.dumps(["openOrder", data], separators=(",", ":"))


class RealGuard:
    """The real worker's HALT file and its checks. `verified` is true only while the newest balance message on this
    connection said isDemo 0. `max_stake` is the amount the bot authorised for the next order (0 = none); it is
    used up by that one order."""

    def __init__(self, halt_path):
        self.halt_path = halt_path
        self.verified = False
        self.max_stake = 0.0
        self.tripped = None

    def refuse_if_halted(self):
        if os.path.exists(self.halt_path):
            raise RealGuardError(f"HALT file present at {self.halt_path}; check the account, then delete it by hand")

    def halt(self, reason):
        self.tripped = reason
        try:
            os.makedirs(os.path.dirname(self.halt_path), exist_ok=True)
            with open(self.halt_path, "a") as f:
                f.write(f"{int(time.time())} {HALT_MARK}: {reason}\n")
        except OSError as e:
            log.critical("could not write HALT file: %s", e)
        log.critical("REAL GUARD HALT: %s", reason)
        raise RealGuardError(reason)

    def check_incoming(self, event, payload):
        """A demo balance (or any demo marker) on an account configured REAL halts: the account is not what it
        was configured as. A balance without isDemo 0 leaves the connection unverified (no order)."""
        if "balance" in str(event).lower():
            flag = payload.get("isDemo", "missing") if isinstance(payload, dict) else "missing"
            if is_demo_flag(flag):
                self.verified = False
                self.halt(f"balance event {event!r} says DEMO (isDemo={flag!r}) on an account configured REAL")
            self.verified = isinstance(payload, dict) and _is_zero(flag)
            return
        reason = find_demo_marker(payload)
        if reason:
            self.halt(f"event {event!r} carries {reason} on an account configured REAL")

    def check_outgoing(self, frame):
        """Only engine.io control frames, the auth frame, the keepalive and an authorised real openOrder."""
        if frame in ("2", "3", "40"):
            return
        try:
            arr = json.loads(frame[2:]) if frame.startswith("42") else None
        except ValueError:
            arr = None
        if not (isinstance(arr, list) and arr and isinstance(arr[0], str)):
            self.halt("refusing to send an unparseable frame")
        if arr[0] not in ALLOWED_OUTGOING:
            self.halt(f"refusing to send {arr[0]!r}: not an allowed real-account message")
        if arr[0] != "openOrder":
            return
        d = arr[1] if len(arr) > 1 and isinstance(arr[1], dict) else {}
        allowed, self.max_stake = self.max_stake, 0.0
        if not _is_zero(d.get("isDemo")):
            self.halt(f"refusing to send openOrder with isDemo={d.get('isDemo')!r} on a REAL account")
        amount = d.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount):
            self.halt("refusing to send openOrder without a numeric amount")
        if amount > allowed + 1e-9:
            self.halt(f"refusing to send openOrder of {amount:.2f}: above the {allowed:.2f} authorised for it")


class RealClient(POClient):
    """The socket client for a REAL account. `demo_ok` means "ready" here: successauth plus a balance message the
    server marked isDemo 0, on this connection."""

    def _check_frame(self, auth_frame):
        parse_real_frame(auth_frame)

    def _check_host(self, url):
        return check_real_url(url)

    async def _dispatch(self, event, payload):
        await super()._dispatch(event, payload)
        if event == "successupdateBalance":
            if not self.guard.verified:
                self.balance = None
            self.demo_ok = bool(self.authed and self.balance is not None and self.guard.verified)

    async def place_order(self, asset, amount, action, request_id, expiry_s, timeout):
        """The generic (demo) order path. Refused on a real client, and that refusal is a HALT."""
        self.guard.halt("generic demo order path used on a REAL account")

    async def place_real_order(self, asset, amount, action, request_id, expiry_s, timeout, max_stake):
        """The single real order path: a verified real connection, and the stake authorised for this one order."""
        if self.halted:
            raise self.halted
        if not (self.connected and self.demo_ok and self.guard.verified):
            raise NotReady("no verified REAL connection")
        self.guard.max_stake = float(max_stake)
        frame = real_order_frame(asset, amount, action, request_id, expiry_s)
        return await self._place(frame, asset, amount, request_id, timeout)


class RealBot(Bot):
    """The demo ladder engine on a RealClient, with the opt-in checked before every ladder and every order."""

    def __init__(self, *a, mono=time.monotonic, **kw):
        super().__init__(*a, **kw)
        self.mono = mono
        self._authorised = 0.0

    def real(self):
        rc = self.sync.current if self.sync is not None else None
        return rc.real if rc is not None else None

    def refusal(self):
        """(code, plain reason) when no real order may be placed now, else None. code "off": the owner switched
        the opt-in or the account off (or the worker is draining); any other code: the worker cannot trust its
        state, so it fails closed."""
        if not self.cfg.real_trading_enabled:
            return "host", "real trading is off on this host (config.json real_trading_enabled)"
        r = self.real()
        if r is None:
            return "config", "no valid real-trading config from the dashboard"
        if self.sync.source != "dashboard" or self.sync.last_ok is None or \
                self.mono() - self.sync.last_ok > CONFIG_MAX_AGE_S:
            return "config", f"the dashboard has not confirmed the opt-in for over {CONFIG_MAX_AGE_S:.0f} s"
        if not r["enabled"] or not self.enabled:
            return "off", "real trading switched off in the dashboard"
        if self.worker is not None and self.worker.drain_reason:
            return "off", f"worker stopping: {self.worker.drain_reason}"
        return None

    # ---------- gates ----------
    def stop_reason(self):
        base = super().stop_reason()
        if base:
            return base
        ref = self.refusal()
        return ("paused", ref[1]) if ref else None

    def _check_user(self, lid, placed):
        """The Live page's requests, then the opt-in: switched off, nothing more is placed (losses kept)."""
        super()._check_user(lid, placed)
        ref = self.refusal()
        if ref is None:
            return
        if not placed:
            raise LadderStopped("paused", f"not started: {ref[1]}")
        if ref[0] == "off":
            raise LadderStopped("stopped_by_user", f"stopped: {ref[1]}; losses so far kept")
        raise LadderAbort(f"stopped: {ref[1]}; losses so far kept")

    async def _place_and_settle(self, lid, level, attempt, asset, action, stake, pct, bal, cfg=None, expiry=None):
        self._check_user(lid, placed=not (level == 0 and attempt == 0))
        self._authorised = stake
        return await super()._place_and_settle(lid, level, attempt, asset, action, stake, pct, bal, cfg, expiry)

    async def _send_order(self, asset, stake, action, rid, expiry, timeout):
        allowed, self._authorised = self._authorised, 0.0
        return await self.c.place_real_order(asset, stake, action, rid, expiry, timeout, max_stake=allowed)

    def _end(self, lid, status, pnl, **kw):
        super()._end(lid, status, pnl, **kw)
        orders = [o for o in self.s.orders(lid) if o["status"] != "failed"]
        if not orders:
            return
        L = self.s.ladder(lid)
        r = self.real()
        today = self.s.realised_pnl(*self._day())
        body = {"kind": "ladder_result", "key": f"result:{lid}", "opt_in_id": r["opt_in_id"] if r else None,
                "ladder_id": lid, "asset": L["asset"], "direction": L["direction"], "channel": L["channel"],
                "status": status, "pnl": round(pnl, 2), "final_level": kw.get("final_level"), "orders": len(orders),
                "staked": round(sum(o["stake"] or 0.0 for o in orders), 2), "note": kw.get("note"),
                "today_pnl": today, "at": self.clock.now()}
        if self.s.add_real_event(body["key"], "ladder_result", body, self.clock.now()):
            log.warning("real ladder %s %s pnl %+.2f, today %+.2f", lid, status, pnl, today)

    def _day(self):
        start = math.floor(self.clock.now() / 86_400) * 86_400
        return start, start + 86_400

    # ---------- status ----------
    def state(self):
        s = super().state()
        if s == "running" and self.refusal() is not None:
            return "paused"
        return s

    def status_body(self):
        body = super().status_body()
        r = self.real()
        ref = self.refusal()
        body.update(demo_verified=False, mode="real", real={
            "verified": bool(self.c.demo_ok and self.c.guard.verified), "opted_in": bool(r and r["enabled"]),
            "opt_in_id": r["opt_in_id"] if r else None, "refusal": ref[1][:200] if ref else None,
            "today_pnl": body.get("daily_pnl")})
        return body

    def _status_key(self):
        b = self.status_body()
        return (*super()._status_key(), json.dumps(b["real"], sort_keys=True))

    # ---------- the event outbox ----------
    async def flush_events(self):
        """Post every queued event; one that fails stays queued for the next round. True when all went out."""
        for row in self.s.unsent_real_events():
            try:
                await asyncio.to_thread(self.sync.client.post_real_event, json.loads(row["body"]))
            except (DashboardError, AttributeError) as e:
                log.warning("real event %s not delivered yet: %s", row["key"], type(e).__name__)
                return False
            self.s.real_event_sent(row["id"], time.time())
        return True

    async def _events_loop(self):
        while True:
            try:
                await self.flush_events()
            except Exception:   # the outbox must never take the trading loop down; events stay queued
                log.exception("real event outbox")
            await asyncio.sleep(EVENT_RETRY_S)

    async def run(self):
        task = asyncio.create_task(self._events_loop())
        try:
            return await super().run()
        finally:
            task.cancel()


def halted_status(sync, store, reason):
    rc = sync.current
    return {
        "heartbeat_utc": time.time(), "connected": False, "demo_verified": False, "balance": None,
        "applied_version": rc.version if rc else None, "applied_money_version": rc.money_version if rc else None,
        "applied_control_version": rc.controls.version if rc else None, "state": "halted", "source": sync.source,
        "halted": True, "halt_reason": reason[:300], "running": len(store.ladders("running")),
        "scheduled": len(store.ladders("scheduled")), "note": "real worker stopped by its guard; HALT by hand only",
        "bot_version": __version__, "mode": "real",
    }


async def amain_real(base, settings, token, fingerprint, worker=None, connect=None, source=None, clock=None):
    """One real-money worker (supervisor mode). Refuses while the host kill switch is off, for the legacy account,
    and while a HALT file is present (never cleared from here). The session comes from the dashboard only, held in
    memory, and only if it is the one the supervisor planned with."""
    from .signals import SignalSource
    from .supervisor import _session_loader

    if not base.real_trading_enabled:
        raise RealOff("real trading is off on this host (config.json real_trading_enabled is not true)")
    if settings.dashboard_account_id == base.legacy_account_id:
        raise RealGuardError("the legacy demo account can never be a real account")
    sync = Sync.from_settings(settings, token=token, parser=parse_real_config)
    del token
    if sync.client is None:
        raise RealOff("no dashboard token for the real worker")
    session = _session_loader(sync.client.fetch_session, fingerprint, sync)
    store = Store(settings.db_path, settings.account_id)
    try:
        guard = RealGuard(settings.halt_path)
        await asyncio.to_thread(sync.load_cache)
        await asyncio.to_thread(sync.refresh)
        try:
            guard.refuse_if_halted()
        except RealGuardError as e:
            await asyncio.to_thread(sync.push, halted_status(sync, store, str(e)))
            raise
        for u in REAL_URLS:
            check_real_url(u)
        frame = await asyncio.to_thread(session)
        client = RealClient(frame, guard, REAL_URLS, connect=connect, ready_timeout=settings.ready_timeout_s)
        del frame
        src = source or SignalSource(settings.signals_db, settings.channels)
        bot = RealBot(sync.settings(), client, store, src, clock=clock, sync=sync, worker=worker)
        bot.apply_sync()
        if worker is not None:
            worker.bot = bot
        return await bot.run()
    finally:
        store.db.close()
