"""Pocket Option DEMO bot: recorder signals -> Martingale ladders on the demo account.

Timing (Snad's rules): a source without an entry time (PocketSignals) starts on the next UTC mark of its expiry
after the bot sees it (1 min: next minute, 3 min: :00/:03/.., 5 min: :00/:05/.., 1 h: next hour); a source with an
entry time starts at that time, and a call posted at or after its own entry time is skipped as late. Each later
level goes in as soon as the previous result is in, with the same expiry. A channel switched to Instant entry gets its
first order as soon as the bot sees the signal (Bot.handle_signal).

Expiry per ladder (dashboard money `expiry_mode`): "signal" = the signal's own expiry (the recorder fills in the
channel default when a post states none), "fixed" = the money expiry for every ladder (file mode: always 5 min).

Ladder controls (dashboard, Live page): cancel a scheduled or holding ladder, or finish the level in flight and stop.
They are checked only where no order is open, so an open order always runs to its expiry and is settled.

    python -m po_demo.bot run      # the service
    python -m po_demo.bot check    # offline preflight: HALT file, demo endpoint, secret frame

Dashboard mode (config.json `"settings_source": "dashboard"`, Epic 8): channels, money settings and controls come
from the dashboard (see dashboard.py); a change applies to ladders that start after it, never to a running one.
"""
import argparse
import asyncio
import json
import logging
import math
import os
import sqlite3
import sys
import time
import uuid

from . import __version__, mapping, mg, money_rules, protocol
from .client import AuthRefused, NotReady, OrderRejected, POClient
from .config import AUTH_EXIT, BOT_MODES, HALT_EXIT, SESSION_SOURCES, SETTINGS_SOURCES, Settings
from .dashboard import Controls, Sync, halt_cause, may_clear_halt
from .guard import DemoGuard, GuardError, check_url, parse_auth_frame
from .signals import SignalSource
from .store import Store

log = logging.getLogger("po_demo.bot")


class Clock:
    """Wall clock; tests swap in a fake one."""

    def now(self):
        return time.time()

    async def sleep(self, s):
        await asyncio.sleep(max(0.0, s))

    async def sleep_until(self, t):
        await self.sleep(t - self.now())


class LadderAbort(Exception):
    """Stop this ladder without placing more orders."""


class LadderStopped(Exception):
    """The user stopped this ladder from the Live page; `status` is cancelled_by_user or stopped_by_user."""

    def __init__(self, status, note):
        super().__init__(note)
        self.status = status


LADDER_STOPS = ("cancel", "stop_after_level")
OPPOSITE = {"CALL": "PUT", "PUT": "CALL"}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Bot:
    """Owns signal polling, ladder tasks, the exposure cap and restart reconciliation.

    `cfg` is replaced (never mutated) when dashboard mode takes a new config, and each ladder binds the object in
    force when it starts, so running ladders keep their settings. In file mode `sync` is None and nothing changes.
    """

    def __init__(self, settings, client, store, source, clock=None, sync=None, worker=None):
        self.cfg = settings
        self.c = client
        self.s = store
        self.src = source
        self.clock = clock or Clock()
        self.exposure = {}        # ladder id -> stake currently at risk
        self.tasks = set()
        self.labels = dict(settings.channels)
        self.halted = None
        self._logged_deal_keys = False
        self.sync = sync
        self.controls = Controls()
        self.enabled = True
        self.applied_version = None
        self.applied_money_version = None
        self.stopped = False
        self.client_task = None
        self.halt_note = None
        # supervisor mode: the worker's control block (drain_reason set = finish running ladders, then return)
        self.worker = worker
        self.wake = {}            # ladder id -> Event set when a ladder control arrives for a waiting ladder

    # ---------- dashboard mode ----------
    def apply_remote(self, settings, controls, version=None, enabled=True, money_version=None):
        """Take new settings and controls for ladders that start from now on."""
        self.cfg = settings
        self.labels.update(settings.channels)
        self.src.set_channels(settings.channels)
        self.controls = controls
        for lid in controls.ladders:
            ev = self.wake.get(lid)
            if ev is not None:
                ev.set()
        self.enabled = enabled
        self.applied_version = version
        self.applied_money_version = money_version

    def apply_sync(self):
        rc = self.sync.current
        self.apply_remote(self.sync.settings(), self.sync.controls(), rc.version if rc else None,
                          self.sync.enabled(), rc.money_version if rc else None)

    def daily(self):
        """(realised P&L of today's finished ladders, UTC day; which daily limit is hit or None). The limits are
        off unless a supervisor worker took them from the dashboard."""
        cfg = self.cfg
        start = math.floor(self.clock.now() / 86_400) * 86_400
        pnl = self.s.realised_pnl(start, start + 86_400)
        if cfg.daily_loss_stop is not None and pnl <= -cfg.daily_loss_stop + 1e-9:
            return pnl, "loss_stop"
        if cfg.daily_profit_target is not None and pnl >= cfg.daily_profit_target - 1e-9:
            return pnl, "profit_target"
        return pnl, None

    def stop_reason(self):
        """(status, plain reason) when no new ladder may start now, else None. Always None in file mode."""
        if self.worker is not None and self.worker.drain_reason:
            return "paused", f"worker stopping: {self.worker.drain_reason}"
        why = self.paused_reason()
        if why:
            return "paused", why
        if self.cfg.daily_loss_stop is None and self.cfg.daily_profit_target is None:
            return None
        pnl, hit = self.daily()
        if hit == "loss_stop":
            return "daily_stop", f"daily loss stop: today {pnl:+.2f} <= -{self.cfg.daily_loss_stop:.2f} (UTC day)"
        if hit == "profit_target":
            return "daily_stop", f"daily profit target: today {pnl:+.2f} >= {self.cfg.daily_profit_target:.2f} (UTC day)"
        return None

    def paused_reason(self):
        """Why no new ladder may start now, or None. Always None in file mode."""
        if not self.enabled:
            return "account switched off in the dashboard"
        if self.controls.stop_after_current:
            return "stop after current ladders"
        if self.controls.new_ladders_paused:
            return "new ladders paused"
        return None

    def state(self):
        if self.halted or self.c.halted:
            return "halted"
        if self.stopped:
            return "stopped"
        if self.controls.stop_after_current or (self.worker is not None and self.worker.drain_reason):
            return "stopping"
        if not self.enabled:
            return "disabled"
        if self.controls.new_ladders_paused:
            return "paused"
        if (self.cfg.daily_loss_stop is not None or self.cfg.daily_profit_target is not None) and self.daily()[1]:
            return "paused"
        return "running"

    def status_body(self):
        """The status report the dashboard's Live page shows. No secret, no session data."""
        sync = self.sync
        daily_pnl, daily_hit = self.daily()
        return {
            "heartbeat_utc": time.time(), "connected": bool(self.c.connected), "demo_verified": bool(self.c.demo_ok),
            "balance": self.c.balance, "applied_version": self.applied_version,
            "applied_money_version": self.applied_money_version,
            "applied_control_version": self.controls.version if self.applied_version else None,
            "applied_ladder_control_version": self.controls.ladder_version if self.applied_version else None,
            "state": self.state(), "source": sync.source if sync else "file", "halted": self.state() == "halted",
            "halt_reason": None, "running": len(self.s.ladders("running")),
            "scheduled": len(self.s.ladders("scheduled")),
            "note": (sync.last_error if sync else None) or self.halt_note, "bot_version": __version__,
            "daily_pnl": daily_pnl, "daily_stop": daily_hit,
        }

    def _status_key(self):
        b = self.status_body()
        return tuple(b[k] for k in ("connected", "demo_verified", "applied_version", "state", "source", "running",
                                    "scheduled", "note", "daily_pnl", "daily_stop"))

    async def sync_loop(self):
        """Pull the config every dashboard_poll_s, push status every dashboard_status_s and whenever it changes."""
        base = self.sync.base
        last_fetch = last_push = -1e18
        last_key = None
        while True:
            now = time.monotonic()
            try:
                if now - last_fetch >= base.dashboard_poll_s:
                    last_fetch = now
                    if await asyncio.to_thread(self.sync.refresh):
                        self.apply_sync()
                key = self._status_key()
                if key != last_key or now - last_push >= base.dashboard_status_s:
                    last_push, last_key = now, key
                    await asyncio.to_thread(self.sync.push, self.status_body())
            except Exception:   # the sync loop must never take the trading loop down
                log.exception("dashboard sync")
            await asyncio.sleep(1.0)

    async def _stop_or_resume(self):
        """Stop after current: once no ladder runs, close the Pocket Option socket and idle (the process stays up).
        Resume (or pause only) reconnects."""
        if self.controls.stop_after_current and not self.tasks and not self.stopped:
            log.info("stop after current ladders: none running, closing the Pocket Option socket and idling")
            if self.client_task is not None:
                self.client_task.cancel()
                await asyncio.gather(self.client_task, return_exceptions=True)
                self.client_task = None
            await self.c.drop()
            self.stopped = True
        elif self.stopped and not self.controls.stop_after_current:
            log.info("stop lifted: reconnecting to the demo account")
            self.client_task = asyncio.create_task(self.c.run())
            self.stopped = False

    # ---------- helpers ----------
    def open_exposure(self):
        return round(sum(self.exposure.values()), 2)

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self._task_done)
        return t

    def _task_done(self, t):
        self.tasks.discard(t)
        if not t.cancelled() and isinstance(t.exception(), GuardError):
            self.halted = t.exception()

    def _end(self, lid, status, pnl, **kw):
        self.s.set_ladder(lid, status=status, pnl=round(pnl, 2), ended_utc=self.clock.now(), **kw)
        log.info("ladder %s %s pnl %+.2f %s", lid, status, pnl, kw.get("note", ""))

    # ---------- signals ----------
    def _expiry(self, sig):
        """(seconds, source) for a new ladder: "money" when the money settings fix it (override, or the signal
        carries none), else "signal" or "channel" (the recorder used the channel default: `expiry_defaulted`).
        Returns (None, reason) when the signal's own expiry is outside what Pocket Option accepts."""
        cfg = self.cfg
        if cfg.expiry_mode != "signal" or not isinstance(sig.expiry_s, int) or sig.expiry_s <= 0:
            return int(cfg.expiry_s), "money"
        if not money_rules.MIN_EXPIRY_S <= sig.expiry_s <= money_rules.MAX_EXPIRY_S:
            return None, f"expiry {sig.expiry_s} s outside {money_rules.MIN_EXPIRY_S} s to {money_rules.MAX_EXPIRY_S} s"
        return sig.expiry_s, "channel" if "expiry_defaulted" in sig.flags else "signal"

    def _entry_time(self, sig, now, expiry_s=None):
        """First-order time, or None for a late call.

        Sources without an entry time (PocketSignals): the next mark of the ladder's expiry after the bot sees it
        (seconds since UTC midnight a multiple of the expiry; 5 min gives the old 5-minute marks).
        Sources with one: their stated time, but only if it is still ahead with at least min_lead_s to send;
        a call posted at or after its own entry time (often together with its result) is late and skipped.
        """
        if sig.timeless or not sig.entry_utc:
            return mg.expiry_boundary(now, expiry_s or self.cfg.expiry_s, self.cfg.min_lead_s)
        if sig.entry_utc - now >= self.cfg.min_lead_s:
            return sig.entry_utc
        return None

    @staticmethod
    def _instant_late(sig, now, expiry_s):
        """Seconds the signal is past its entry time (stated, or the recorder's mark for a timeless one) when an
        instant entry must not take it: a call seen a whole expiry or more after its entry time describes a trade
        that is already over (a late repost, a backlog after downtime). None when instant entry may take it."""
        if not sig.entry_utc:
            return None
        late = now - sig.entry_utc
        return late if late >= expiry_s else None

    def handle_signal(self, sig):
        """Classify one recorder signal and schedule a ladder for it. Returns the status recorded.

        A channel switched to Reverse is traded in the opposite direction: the ladder row stores the traded
        direction (every level uses it), the signal's own direction and reversed=1. The switch is read here only,
        so turning it on or off changes new ladders and never a running one.

        A channel switched to Instant entry gets its first order as soon as the signal is seen (entry = now) instead
        of at the time the normal rule gives, even when that time already passed (a late call), unless it is a
        whole expiry or more past it (then the normal rule decides, as with the switch off). Every check at entry
        (payout, asset open, balance, exposure, controls) still runs in run_ladder."""
        if not self.src.allowed(sig):
            return "other_channel"
        now = self.clock.now()
        channel = self.labels.get(sig.chat_id, sig.chat_id)
        po, aligned, lid, note = None, None, None, None
        expiry, exp_src = self._expiry(sig)
        rev = sig.direction in OPPOSITE and sig.chat_id in self.cfg.reversed_channels
        traded = OPPOSITE[sig.direction] if rev else sig.direction
        instant, scheduled = False, None
        if sig.direction not in ("CALL", "PUT"):
            status = "unparsed"
        elif expiry is None:
            status, note = "bad_expiry", exp_src
        else:
            po = mapping.map_signal(sig.asset or sig.asset_raw, sig.source, self.c.assets)
            if po is None:
                status = "no_equivalent"
            else:
                aligned = self._entry_time(sig, now, expiry)
                scheduled = aligned if aligned is not None else sig.entry_utc
                if sig.chat_id in self.cfg.instant_channels:
                    too_late = self._instant_late(sig, now, expiry)
                    if too_late is None:
                        instant, aligned = True, now
                    else:
                        note = f"instant entry skipped: seen {too_late:.0f} s after its entry time"
                lid = None if aligned is None else self.s.find_ladder(po, traded, sig.entry_utc, aligned)
                if aligned is None:
                    status = "late"   # Snad: a call posted at or after its own entry time is not traded
                elif lid is not None:
                    status = "shared"   # same trade from another channel: traded once, credited to both
                elif (stop := self.stop_reason()) is not None:
                    status = stop[0]    # dashboard mode only: paused, stopping, or a daily limit hit
                else:
                    lid = self.s.new_ladder(signal_id=sig.id, chat_id=sig.chat_id, channel=channel, asset=po,
                                            direction=traded, signal_direction=sig.direction, reversed=int(rev),
                                            channel_entry_utc=sig.entry_utc, aligned_entry_utc=aligned,
                                            seen_utc=now, status="scheduled", expiry_s=expiry, expiry_source=exp_src,
                                            instant=int(instant), scheduled_entry_utc=scheduled)
                    status = "scheduled"
                    self.spawn(self.run_ladder(lid))
        if instant and scheduled is not None and now > scheduled:
            note = f"instant entry {now - scheduled:.0f} s after its entry time"
        self.s.add_signal(signal_id=sig.id, chat_id=sig.chat_id, channel=channel, asset_raw=sig.asset_raw,
                          asset=sig.asset, source=sig.source, po_asset=po, direction=sig.direction,
                          traded_direction=traded, reversed=int(rev), instant=int(instant),
                          channel_entry_utc=sig.entry_utc, aligned_entry_utc=aligned,
                          mg_entries=json.dumps(sig.mg_entries), status=status, ladder_id=lid, seen_utc=now, note=note)
        log.info("signal %s %s %s %s%s -> %s%s", sig.id, channel, sig.asset, sig.direction,
                 f" REVERSED to {traded}" if rev else "", status,
                 (" INSTANT" if instant else "")
                 + (f" at {time.strftime('%H:%M:%S', time.gmtime(aligned))}Z, {expiry} s ({exp_src})" if aligned else ""))
        return status

    async def poll_once(self):
        """Read new recorder rows. The first ever poll only sets the watermark (no backlog trading)."""
        last = self.s.meta("last_signal_id")
        if last is None:
            mx = await asyncio.to_thread(self.src.max_id)
            self.s.meta("last_signal_id", mx)
            log.info("first start: watermark at recorder signal %s", mx)
            return 0
        rows = await asyncio.to_thread(self.src.fetch_after, int(last))
        for sig in rows:
            self.handle_signal(sig)
        if rows:
            self.s.meta("last_signal_id", max(r.id for r in rows))
        return len(rows)

    # ---------- ladder ----------
    async def run_ladder(self, lid):
        """Run one Martingale ladder to win, full loss, or abort. The settings in force when it starts are used
        to the end, whatever the dashboard changes meanwhile."""
        cfg = self.cfg
        L = self.s.ladder(lid)
        asset, action = L["asset"], L["direction"].lower()
        expiry = int(L["expiry_s"] or cfg.expiry_s)
        level, attempt, lost_exact, pnl, last_level = 0, 0, 0.0, 0.0, None
        try:
            await self._wait(lid, L["aligned_entry_utc"], ("cancel",))
            self._check_user(lid, placed=False)
            cfg = self.cfg
            stop = self.stop_reason()
            if stop:
                self._end(lid, stop[0], 0.0, note=f"not started: {stop[1]}")
                return
            self.s.set_ladder(lid, status="running", started_utc=self.clock.now())
            while level <= cfg.max_level:
                # Snad's rule: only the first order waits for a 5-minute mark; after a loss or tie the
                # next level goes straight in as soon as the result is known (about 1 s after the mark).
                if not await self.c.wait_ready(cfg.ready_timeout_s):
                    raise LadderAbort("no demo-verified connection")
                first = level == 0 and attempt == 0
                if first and not self.c.tradable(asset):
                    self._end(lid, "closed", 0.0, note="asset not tradable at entry")
                    return
                pct = self.c.payout(asset)
                if first:
                    if pct is None or pct < cfg.min_entry_payout_pct:
                        self._end(lid, "low_payout", 0.0,
                                  note=f"payout {pct}% under the {cfg.min_entry_payout_pct:g}% entry minimum")
                        return
                    cost = mg.ladder_cost(cfg.base_stake, pct, cfg.max_level, cfg.min_payout_pct)
                    if cost > cfg.max_ladder_cost + 1e-9:
                        self._end(lid, "too_costly", 0.0,
                                  note=f"full ladder at {pct}% costs {cost:.2f} > {cfg.max_ladder_cost:.2f}")
                        return
                if not first:
                    # Snad 2026-11-30: a running ladder always places its next level, whatever the payout now is.
                    # Only an unknown payout waits (a few seconds) for the next asset update.
                    for _ in range(cfg.payout_wait_s):
                        if pct is not None:
                            break
                        await asyncio.sleep(1)
                        pct = self.c.payout(asset)
                    # Snad 2026-12-01: below hold_below_pct the next level is not placed. The ladder holds its
                    # losses and re-checks the payout on every 5-minute mark, then carries on at the same level
                    # (stake sized from the new payout) once it is back at or above hold_below_pct.
                    held_since = None
                    while (pct is None or pct < cfg.hold_below_pct) and cfg.hold_below_pct > 0:
                        self._check_user(lid, placed=True)
                        now = self.clock.now()
                        held_since = held_since or now
                        if now - held_since >= cfg.hold_max_s:
                            raise LadderAbort(f"payout {pct}% under {cfg.hold_below_pct:g}% for "
                                              f"{cfg.hold_max_s / 3600:g} h; losses kept")
                        self.s.set_ladder(lid, note=f"holding at level {level}: payout {pct}% < {cfg.hold_below_pct:g}%")
                        log.info("ladder %s holding at level %s: payout %s%% < %g%%", lid, level, pct,
                                 cfg.hold_below_pct)
                        await self._wait(lid, mg.expiry_boundary(now, expiry, cfg.min_lead_s), LADDER_STOPS)
                        self._check_user(lid, placed=True)
                        if not await self.c.wait_ready(cfg.ready_timeout_s):
                            raise LadderAbort("no demo-verified connection")
                        pct = self.c.payout(asset)
                    if held_since is not None:
                        self.s.set_ladder(lid, note=f"held {(self.clock.now() - held_since) / 60:.0f} min at level {level}")
                floor = cfg.min_payout_pct if first else cfg.min_running_payout_pct
                try:
                    r = mg.ratio_from_pct(pct, floor)
                except mg.PayoutError as e:
                    raise LadderAbort(str(e)) from None
                stake_exact = cfg.base_stake if level == 0 else mg.next_stake_exact(lost_exact, cfg.base_stake, r)
                stake = mg.round_cents(stake_exact)
                if first:
                    if self.open_exposure() + stake > cfg.exposure_cap + 1e-9:
                        self._end(lid, "capped", 0.0, note=f"open exposure {self.open_exposure():.2f} at cap")
                        return
                    self.s.set_ladder(lid, payout_pct=pct, **self._placement(L))
                bal = self.c.balance
                if bal is None or bal < stake:
                    raise LadderAbort(f"demo balance {bal} cannot cover stake {stake:.2f}")
                self.exposure[lid] = stake
                last_level = level
                result, opnl = await self._place_and_settle(lid, level, attempt, asset, action, stake, pct, bal,
                                                            cfg, expiry)
                pnl += opnl
                if result == "win":
                    self._end(lid, "won", pnl, final_level=level)
                    return
                if result == "tie":
                    if attempt == 0:
                        attempt = 1
                        self._check_user(lid, placed=True)
                        continue
                    raise LadderAbort(f"second tie at level {level}")
                lost_exact += stake_exact
                level += 1
                attempt = 0
                if level <= cfg.max_level:
                    self._check_user(lid, placed=True)
            self._end(lid, "full_loss", pnl, final_level=cfg.max_level)
        except LadderStopped as e:
            self._end(lid, e.status, pnl, final_level=last_level, note=str(e)[:200])
        except LadderAbort as e:
            self._end(lid, "aborted", pnl, final_level=level, note=str(e)[:200])
        except GuardError:
            self._end(lid, "aborted", pnl, final_level=level, note="demo guard halt")
            raise
        except asyncio.CancelledError:
            raise   # left 'running'; reconcile() settles it on the next start
        except Exception as e:
            log.exception("ladder %s", lid)
            self._end(lid, "aborted", pnl, final_level=level, note=repr(e)[:200])
        finally:
            self.exposure.pop(lid, None)
            self.wake.pop(lid, None)

    def _placement(self, L):
        """When the first order goes out: its time, seconds since the signal was seen and since the time the normal
        rule gave (negative = before it, as with Instant entry on a signal whose entry time is still ahead)."""
        now = self.clock.now()
        sched = L["scheduled_entry_utc"] if L["scheduled_entry_utc"] is not None else L["aligned_entry_utc"]
        return {"placed_utc": now,
                "seen_to_place_s": None if L["seen_utc"] is None else round(now - L["seen_utc"], 3),
                "schedule_to_place_s": None if sched is None else round(now - sched, 3)}

    def _check_user(self, lid, placed):
        """Raise LadderStopped when the Live page asked to stop this ladder at this point. Only called while no
        order is open. Before the first order only a cancel counts ("finish this level" then places level 0)."""
        want = self.controls.ladders.get(lid)
        if want is None or (not placed and want != "cancel"):
            return
        if not placed:
            raise LadderStopped("cancelled_by_user", "cancelled from the Live page before its first order")
        how = "cancelled" if want == "cancel" else "finish this level then stop"
        raise LadderStopped("stopped_by_user", f"stopped from the Live page ({how}); losses so far kept")

    async def _wait(self, lid, t, stop_on):
        """Sleep until t, returning early when a ladder control in stop_on arrives for this ladder."""
        ev = self.wake.setdefault(lid, asyncio.Event())
        while self.controls.ladders.get(lid) not in stop_on and self.clock.now() < t:
            sleeper = asyncio.ensure_future(self.clock.sleep_until(t))
            waiter = asyncio.ensure_future(ev.wait())
            try:
                done, _ = await asyncio.wait({sleeper, waiter}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for f in (sleeper, waiter):
                    if not f.done():
                        f.cancel()
            ev.clear()
            if sleeper in done:
                return

    async def _place_and_settle(self, lid, level, attempt, asset, action, stake, pct, bal, cfg=None, expiry=None):
        cfg = cfg or self.cfg
        expiry = int(expiry or cfg.expiry_s)
        rid = str(uuid.uuid4())
        now = self.clock.now()
        try:
            oid = self.s.insert_order(ladder_id=lid, level=level, attempt=attempt, stake=stake, payout_pct=pct,
                                      request_id=rid, status="sending", open_utc=now,
                                      expected_close_utc=now + expiry, balance_before=bal)
        except sqlite3.IntegrityError:
            raise LadderAbort(f"level {level} attempt {attempt} already placed; not placing it twice") from None
        tries = 0
        while True:
            try:
                opened = await self._send_order(asset, stake, action, rid, expiry, cfg.open_timeout_s)
                break
            except OrderRejected as e:
                # A failopenOrder means nothing was opened, so resending is safe. PO answered IncorrectExpTime to
                # orders sent exactly at 22:00:00 UTC (its day rollover, 2026-11-30); a few seconds later is fine.
                if "IncorrectExpTime" in str(e) and tries < cfg.exptime_retries:
                    tries += 1
                    log.info("ladder %s level %s: %s, retry %d in %.0f s", lid, level, e, tries, cfg.exptime_retry_s)
                    await self.clock.sleep(cfg.exptime_retry_s)
                    rid, now = str(uuid.uuid4()), self.clock.now()
                    self.s.set_order(oid, request_id=rid, open_utc=now, expected_close_utc=now + expiry,
                                     note=f"IncorrectExpTime x{tries}")
                    continue
                self.s.set_order(oid, status="failed", note=str(e)[:200])
                raise LadderAbort(f"order rejected: {e}") from None
            except NotReady as e:
                self.s.set_order(oid, status="failed", note=f"not sent: {e}")
                raise LadderAbort("connection not ready, order not sent") from None
            except GuardError:
                self.s.set_order(oid, status="failed", note="demo guard")
                raise
            except (TimeoutError, ConnectionError) as e:
                # It may or may not be open on the server: never resend, leave it for reconcile().
                self.s.set_order(oid, status="unconfirmed", note=type(e).__name__)
                raise LadderAbort("open reply missing; order left unconfirmed and not resent") from None
        did = str(opened.get("id") or "")
        pct_used = _num(opened.get("percentProfit")) or pct
        if not did:
            self.s.set_order(oid, status="unconfirmed", note="open reply without deal id")
            raise LadderAbort("open reply without deal id")
        self.s.set_order(oid, status="open", deal_id=did, payout_pct=pct_used)
        try:
            deal = await self.c.wait_close(did, expiry + cfg.close_grace_s)
        except TimeoutError:
            self.s.set_order(oid, status="unknown", note="no close event")
            raise LadderAbort(f"deal {did} never reported closed") from None
        return self._settle(oid, deal, action, stake, pct_used)

    async def _send_order(self, asset, stake, action, rid, expiry, timeout):
        """The one place a ladder sends an order: the demo client's openOrder (isDemo 1, checked by the guard).
        The tournament bot overrides it with its own targeted order path."""
        return await self.c.place_order(asset, stake, action, rid, expiry, timeout)

    def _settle(self, oid, deal, action, stake, pct):
        if not self._logged_deal_keys:
            # The close payload format is taken from the library, not verified live: log its shape once.
            log.info("first closed deal keys: %s", sorted(deal)[:30])
            self._logged_deal_keys = True
        result = protocol.deal_result(deal, action)
        if result == "win":
            pnl = mg.round_cents(stake * (pct or 0) / 100.0)
        elif result == "loss":
            pnl = -stake
        else:
            pnl = 0.0
        self.s.set_order(oid, status="settled", result=result, pnl=pnl, raw_profit=_num(deal.get("profit")),
                         close_utc=self.clock.now())
        return result, pnl

    # ---------- restart ----------
    async def reconcile(self):
        """Settle or mark orders left open by a previous run. Never places an order."""
        cfg = self.cfg
        await self.c.wait_opened(5.0)
        now = self.clock.now()
        busy, touched = set(), set()
        for o in self.s.unsettled_orders():
            lid = o["ladder_id"]
            touched.add(lid)
            action = self.s.ladder(lid)["direction"].lower()
            did = o["deal_id"]
            if not did:
                hit = self.c.find_deal_by_request(o["request_id"])
                if hit:
                    did = hit[0]
                    self.s.set_order(o["id"], deal_id=did)
            if did and did in self.c.closed:
                self._settle(o["id"], self.c.closed[did], action, o["stake"], o["payout_pct"])
            elif did and (did in self.c.opened or now < (o["expected_close_utc"] or 0) + cfg.close_grace_s):
                busy.add(lid)
                self.spawn(self._resume(o, did, action))
            else:
                self.s.set_order(o["id"], status="unknown", note="not found after restart")
        for L in self.s.ladders("running"):
            if L["id"] not in busy:
                self._close_after_restart(L["id"])
        for lid in touched - busy:
            self._close_after_restart(lid)
        for L in self.s.ladders("scheduled"):
            if (L["aligned_entry_utc"] or 0) > now + cfg.min_lead_s:
                self.spawn(self.run_ladder(L["id"]))
            else:
                self._end(L["id"], "missed_restart", 0.0, note="entry passed while the bot was down")

    async def _resume(self, o, did, action):
        timeout = max(0.0, (o["expected_close_utc"] or 0) - self.clock.now()) + self.cfg.close_grace_s
        try:
            deal = await self.c.wait_close(did, timeout)
            self._settle(o["id"], deal, action, o["stake"], o["payout_pct"])
        except TimeoutError:
            self.s.set_order(o["id"], status="unknown", note="no close after restart")
        self._close_after_restart(o["ladder_id"])

    def _close_after_restart(self, lid):
        """A ladder cut by a restart is never continued: won if its last order won, else interrupted."""
        orders = self.s.orders(lid)
        pnl = sum(o["pnl"] or 0.0 for o in orders)
        L = self.s.ladder(lid)
        if L["status"] != "running":
            self.s.set_ladder(lid, pnl=round(pnl, 2))
            return
        last = orders[-1] if orders else None
        if last is not None and last["result"] == "win":
            self._end(lid, "won", pnl, final_level=last["level"])
        elif last is not None and last["result"] == "loss" and last["level"] >= self.cfg.max_level:
            self._end(lid, "full_loss", pnl, final_level=last["level"])
        else:
            self._end(lid, "interrupted", pnl, final_level=last["level"] if last else None, note="bot restart")

    # ---------- main loop ----------
    async def run(self):
        """Connect, reconcile, then poll the recorder until halted."""
        self.client_task = asyncio.create_task(self.c.run())
        sync_task = asyncio.create_task(self.sync_loop()) if self.sync is not None else None
        try:
            while not await self.c.wait_ready(self.cfg.ready_timeout_s):
                if self.client_task.done():
                    self.client_task.result()
                if self.worker is not None and self.worker.drain_reason:
                    await self.c.drop()
                    return "drained"
            try:
                self.labels.update(await asyncio.to_thread(self.src.labels))
            except sqlite3.Error as e:
                log.warning("recorder channels: %s", e)
            await self.reconcile()
            while True:
                if self.c.halted:
                    raise self.c.halted
                if self.halted:
                    raise self.halted
                if self.client_task is not None and self.client_task.done():
                    self.client_task.result()
                if self.sync is not None:
                    await self._stop_or_resume()
                if self.worker is not None and self.worker.drain_reason and not self.tasks:
                    log.info("worker for account %s stopping (%s): no ladder left", self.s.account_id,
                             self.worker.drain_reason)
                    await self.c.drop()
                    return "drained"
                try:
                    await self.poll_once()
                except sqlite3.Error as e:
                    log.warning("recorder db: %s", e)
                await asyncio.sleep(self.cfg.poll_s)
        finally:
            if self.client_task is not None:
                self.client_task.cancel()
            if sync_task is not None:
                sync_task.cancel()
            for t in list(self.tasks):
                t.cancel()


def preflight(settings, frame=None):
    """Offline checks before any socket: HALT file, demo URLs, demo secret frame (read from secrets/ssid unless a
    supervisor worker passes the frame it holds in memory). Returns (guard, frame)."""
    guard = DemoGuard(settings.halt_path)
    guard.refuse_if_halted()
    for u in settings.urls:
        check_url(u)
    if frame is None:
        try:
            with open(settings.secret_path) as f:
                frame = f.read().strip()
        except OSError as e:
            raise GuardError(f"cannot read the secret frame ({type(e).__name__})") from None
    parse_auth_frame(frame)
    return guard, frame


async def amain(settings):
    if settings.bot_mode == "supervisor":
        from .supervisor import amain_supervisor

        return await amain_supervisor(settings)
    if settings.settings_source == "dashboard":
        return await amain_dashboard(settings)
    guard, frame = preflight(settings)
    client = POClient(frame, guard, settings.urls, ready_timeout=settings.ready_timeout_s)
    bot = Bot(settings, client, Store(settings.db_path, settings.account_id),
              SignalSource(settings.signals_db, settings.channels))
    return await bot.run()


def _halt_status(settings, sync, store, note):
    cause = halt_cause(settings.halt_path)
    rc = sync.current
    return {
        "heartbeat_utc": time.time(), "connected": False, "demo_verified": False, "balance": None,
        "applied_version": rc.version if rc else None, "applied_money_version": rc.money_version if rc else None,
        "applied_control_version": rc.controls.version if rc else None, "state": "halted", "source": sync.source,
        "halted": True, "halt_reason": cause[1][:300] if cause else "HALT file without a recorded cause",
        "running": len(store.ladders("running")), "scheduled": len(store.ladders("scheduled")), "note": note,
        "bot_version": __version__,
    }


async def wait_halt_cleared(settings, sync, store, worker=None):
    """Dashboard mode with a HALT file: no socket, no orders, the process stays up. Polls the dashboard and removes
    the file only when may_clear_halt allows it (cause recorded, 2FA-confirmed request made after it). Returns once
    the file is gone, whoever removed it, or when a supervisor worker is told to stop (nothing runs while halted)."""
    log.error("HALT file present: no Pocket Option connection until it is cleared (dashboard or by hand)")
    last = None
    while os.path.exists(settings.halt_path):
        if worker is not None and worker.drain_reason:
            return
        await asyncio.to_thread(sync.refresh)
        ok, why = may_clear_halt(settings.halt_path, sync.controls())
        if ok:
            log.warning("dashboard: %s; request confirmed with 2FA", why)
            os.unlink(settings.halt_path)
            note = "HALT cleared from the dashboard"
        else:
            note = f"HALT kept: {why}"
        if note != last:
            log.info(note)
            last = note
        await asyncio.to_thread(sync.push, _halt_status(settings, sync, store, note))
        if ok:
            return
        await asyncio.sleep(settings.dashboard_poll_s)


async def amain_dashboard(settings, connect=None, source=None, sync=None, session=None, worker=None, clock=None):
    """Dashboard mode: settings from the dashboard (else the cache, else config.json), a HALT waits for a confirmed
    clear request instead of ending the process, then the demo preflight and connection run again.

    Supervisor workers pass `session` (a blocking callable returning the frame, fetched from the dashboard and held
    in memory only) and `worker` (its control block: the current Bot is put on `worker.bot`, and a drain request
    makes this return "drained" once no ladder runs)."""
    sync = sync or Sync.from_settings(settings)
    await asyncio.to_thread(sync.load_cache)
    await asyncio.to_thread(sync.refresh)
    store = Store(settings.db_path, settings.account_id)
    src = source or SignalSource(settings.signals_db, settings.channels)
    try:
        while True:
            if os.path.exists(settings.halt_path):
                await wait_halt_cleared(settings, sync, store, worker)
                if worker is not None and worker.drain_reason:
                    return "drained"
            frame = await asyncio.to_thread(session) if session is not None else None
            try:
                guard, frame = preflight(settings, frame)
            except GuardError:
                if os.path.exists(settings.halt_path):
                    continue
                raise
            client = POClient(frame, guard, settings.urls, connect=connect, ready_timeout=settings.ready_timeout_s)
            frame = None
            bot = Bot(sync.settings(), client, store, src, clock=clock, sync=sync, worker=worker)
            bot.apply_sync()
            if worker is not None:
                worker.bot = bot
            try:
                return await bot.run()
            except GuardError as e:
                if not os.path.exists(settings.halt_path):
                    raise
                log.error("stopped by the demo guard: %s", e)
                await client.drop()
    finally:
        store.db.close()


def check_dashboard(settings):
    """`check` in dashboard mode: one config pull, printed without secrets. True when a valid config came back."""
    sync = Sync.from_settings(settings)
    sync.refresh()
    rc = sync.current
    if rc is None:
        print(f"dashboard: {sync.last_error or 'no config'}; the bot would use the cache or config.json")
        return False
    print(f"dashboard ok: config {rc.version}, account {rc.account_id} ({'on' if rc.enabled else 'OFF'}), "
          f"{len(rc.channels)} channels, money v{rc.money_version}, controls v{rc.controls.version}")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(prog="po_demo.bot")
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "check"])
    a = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    if settings.settings_source not in SETTINGS_SOURCES:
        log.error("settings_source %r is not one of %s", settings.settings_source, ", ".join(SETTINGS_SOURCES))
        return 2
    if settings.bot_mode not in BOT_MODES or settings.session_source not in SESSION_SOURCES:
        log.error("bot_mode must be one of %s and session_source one of %s", ", ".join(BOT_MODES),
                  ", ".join(SESSION_SOURCES))
        return 2
    if settings.bot_mode == "supervisor" and settings.settings_source != "dashboard":
        log.error("bot_mode supervisor needs settings_source dashboard")
        return 2
    try:
        if a.cmd == "check" and settings.bot_mode == "supervisor":
            from .supervisor import check_supervisor

            return 0 if check_supervisor(settings) else 1
        if a.cmd == "check":
            preflight(settings)
            print("preflight ok: no HALT file, demo endpoints, demo secret frame")
            if settings.settings_source == "dashboard":
                return 0 if check_dashboard(settings) else 1
            return 0
        return asyncio.run(amain(settings)) or 0
    except GuardError as e:
        log.error("stopped by the demo guard: %s", e)
        return HALT_EXIT
    except AuthRefused as e:
        log.error("session refused (%s); refresh the secret frame by hand", e)
        return AUTH_EXIT


if __name__ == "__main__":
    sys.exit(main())
