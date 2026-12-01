"""Pocket Option DEMO bot: recorder signals -> 5-minute Martingale ladders on the demo account.

Timing (Snad's rules): a source without an entry time (PocketSignals) starts on the next 5-minute UTC
boundary after the bot sees it; a source with an entry time starts at that time, and a call posted at or
after its own entry time is skipped as late. Each later level goes in as soon as the previous result is in.

    python -m po_demo.bot run      # the service
    python -m po_demo.bot check    # offline preflight: HALT file, demo endpoint, secret frame
"""
import argparse
import asyncio
import json
import logging
import sqlite3
import sys
import time
import uuid

from . import mapping, mg, protocol
from .client import AuthRefused, NotReady, OrderRejected, POClient
from .config import AUTH_EXIT, HALT_EXIT, Settings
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


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Bot:
    """Owns signal polling, ladder tasks, the exposure cap and restart reconciliation."""

    def __init__(self, settings, client, store, source, clock=None):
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
    def _entry_time(self, sig, now):
        """First-order time, or None for a late call.

        Sources without an entry time (PocketSignals): the next 5-minute mark after the bot sees it.
        Sources with one: their stated time, but only if it is still ahead with at least min_lead_s to send;
        a call posted at or after its own entry time (often together with its result) is late and skipped.
        """
        if sig.timeless or not sig.entry_utc:
            return mg.next_boundary(now, self.cfg.boundary_s, self.cfg.min_lead_s)
        if sig.entry_utc - now >= self.cfg.min_lead_s:
            return sig.entry_utc
        return None

    def handle_signal(self, sig):
        """Classify one recorder signal and schedule a ladder for it. Returns the status recorded."""
        if not self.src.allowed(sig):
            return "other_channel"
        now = self.clock.now()
        channel = self.labels.get(sig.chat_id, sig.chat_id)
        po, aligned, lid = None, None, None
        if sig.direction not in ("CALL", "PUT"):
            status = "unparsed"
        else:
            po = mapping.map_signal(sig.asset or sig.asset_raw, sig.source, self.c.assets)
            if po is None:
                status = "no_equivalent"
            else:
                aligned = self._entry_time(sig, now)
                lid = None if aligned is None else self.s.find_ladder(po, sig.direction, sig.entry_utc, aligned)
                if aligned is None:
                    status = "late"   # Snad: a call posted at or after its own entry time is not traded
                elif lid is not None:
                    status = "shared"   # same trade from another channel: traded once, credited to both
                else:
                    lid = self.s.new_ladder(signal_id=sig.id, chat_id=sig.chat_id, channel=channel, asset=po,
                                            direction=sig.direction, channel_entry_utc=sig.entry_utc,
                                            aligned_entry_utc=aligned, seen_utc=now, status="scheduled")
                    status = "scheduled"
                    self.spawn(self.run_ladder(lid))
        self.s.add_signal(signal_id=sig.id, chat_id=sig.chat_id, channel=channel, asset_raw=sig.asset_raw,
                          asset=sig.asset, source=sig.source, po_asset=po, direction=sig.direction,
                          channel_entry_utc=sig.entry_utc, aligned_entry_utc=aligned,
                          mg_entries=json.dumps(sig.mg_entries), status=status, ladder_id=lid, seen_utc=now)
        log.info("signal %s %s %s %s -> %s%s", sig.id, channel, sig.asset, sig.direction, status,
                 f" at {time.strftime('%H:%M:%S', time.gmtime(aligned))}Z" if aligned else "")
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
        """Run one Martingale ladder to win, full loss, or abort."""
        cfg = self.cfg
        L = self.s.ladder(lid)
        asset, action = L["asset"], L["direction"].lower()
        level, attempt, lost_exact, pnl = 0, 0, 0.0, 0.0
        try:
            await self.clock.sleep_until(L["aligned_entry_utc"])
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
                        now = self.clock.now()
                        held_since = held_since or now
                        if now - held_since >= cfg.hold_max_s:
                            raise LadderAbort(f"payout {pct}% under {cfg.hold_below_pct:g}% for "
                                              f"{cfg.hold_max_s / 3600:g} h; losses kept")
                        self.s.set_ladder(lid, note=f"holding at level {level}: payout {pct}% < {cfg.hold_below_pct:g}%")
                        log.info("ladder %s holding at level %s: payout %s%% < %g%%", lid, level, pct,
                                 cfg.hold_below_pct)
                        await self.clock.sleep_until(mg.next_boundary(now, cfg.boundary_s, cfg.min_lead_s))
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
                    self.s.set_ladder(lid, payout_pct=pct)
                bal = self.c.balance
                if bal is None or bal < stake:
                    raise LadderAbort(f"demo balance {bal} cannot cover stake {stake:.2f}")
                self.exposure[lid] = stake
                result, opnl = await self._place_and_settle(lid, level, attempt, asset, action, stake, pct, bal)
                pnl += opnl
                if result == "win":
                    self._end(lid, "won", pnl, final_level=level)
                    return
                if result == "tie":
                    if attempt == 0:
                        attempt = 1
                        continue
                    raise LadderAbort(f"second tie at level {level}")
                lost_exact += stake_exact
                level += 1
                attempt = 0
            self._end(lid, "full_loss", pnl, final_level=cfg.max_level)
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

    async def _place_and_settle(self, lid, level, attempt, asset, action, stake, pct, bal):
        cfg = self.cfg
        rid = str(uuid.uuid4())
        now = self.clock.now()
        try:
            oid = self.s.insert_order(ladder_id=lid, level=level, attempt=attempt, stake=stake, payout_pct=pct,
                                      request_id=rid, status="sending", open_utc=now,
                                      expected_close_utc=now + cfg.expiry_s, balance_before=bal)
        except sqlite3.IntegrityError:
            raise LadderAbort(f"level {level} attempt {attempt} already placed; not placing it twice") from None
        tries = 0
        while True:
            try:
                opened = await self.c.place_order(asset, stake, action, rid, cfg.expiry_s, cfg.open_timeout_s)
                break
            except OrderRejected as e:
                # A failopenOrder means nothing was opened, so resending is safe. PO answered IncorrectExpTime to
                # orders sent exactly at 22:00:00 UTC (its day rollover, 2026-11-30); a few seconds later is fine.
                if "IncorrectExpTime" in str(e) and tries < cfg.exptime_retries:
                    tries += 1
                    log.info("ladder %s level %s: %s, retry %d in %.0f s", lid, level, e, tries, cfg.exptime_retry_s)
                    await self.clock.sleep(cfg.exptime_retry_s)
                    rid, now = str(uuid.uuid4()), self.clock.now()
                    self.s.set_order(oid, request_id=rid, open_utc=now, expected_close_utc=now + cfg.expiry_s,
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
            deal = await self.c.wait_close(did, cfg.expiry_s + cfg.close_grace_s)
        except TimeoutError:
            self.s.set_order(oid, status="unknown", note="no close event")
            raise LadderAbort(f"deal {did} never reported closed") from None
        return self._settle(oid, deal, action, stake, pct_used)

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
        client_task = asyncio.create_task(self.c.run())
        try:
            while not await self.c.wait_ready(self.cfg.ready_timeout_s):
                if client_task.done():
                    client_task.result()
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
                if client_task.done():
                    client_task.result()
                try:
                    await self.poll_once()
                except sqlite3.Error as e:
                    log.warning("recorder db: %s", e)
                await asyncio.sleep(self.cfg.poll_s)
        finally:
            client_task.cancel()
            for t in list(self.tasks):
                t.cancel()


def preflight(settings):
    """Offline checks before any socket: HALT file, demo URLs, demo secret frame. Returns (guard, frame)."""
    guard = DemoGuard(settings.halt_path)
    guard.refuse_if_halted()
    for u in settings.urls:
        check_url(u)
    try:
        with open(settings.secret_path) as f:
            frame = f.read().strip()
    except OSError as e:
        raise GuardError(f"cannot read the secret frame ({type(e).__name__})") from None
    parse_auth_frame(frame)
    return guard, frame


async def amain(settings):
    guard, frame = preflight(settings)
    client = POClient(frame, guard, settings.urls, ready_timeout=settings.ready_timeout_s)
    bot = Bot(settings, client, Store(settings.db_path), SignalSource(settings.signals_db, settings.channels))
    return await bot.run()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="po_demo.bot")
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "check"])
    a = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    try:
        if a.cmd == "check":
            preflight(settings)
            print("preflight ok: no HALT file, demo endpoints, demo secret frame")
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
