"""Tournament mode: copy the same signals into a free Pocket Option tournament (docs/tournament-mode.md).

A tournament is traded with Snad's REAL (verified) Pocket Option session, so a bug here could place real-money
trades. This module therefore has two parts with very different rights:

1. The DRY RUN (`DryRun`, the only mode the supervisor runs in this build). It opens no Pocket Option socket, holds
   no session and has no code path that sends anything to Pocket Option. It replays the ladders a DEMO account's
   worker really traded (same signals, same broker-settled results, same payouts) with the tournament's own money
   settings against the tournament start balance (T units), and records what it would have traded: ladders and
   orders with order status `dry`, notes starting `dry:`. That answers "how would these signals do in a T100
   tournament" without any risk.

2. The LIVE parts (`TournamentGuard`, `TournamentClient`, `TournamentBot`), built and tested against the fake
   server only. The public code holds no tournament protocol (Phase 1 in docs/tournament-mode.md), so
   `VERIFIED_PROTOCOL` is None and `TOURNAMENT_HOSTS` is empty: a live client cannot connect, and any order frame is
   refused and HALTs. Turning live on needs Snad's DevTools capture, the fields written here in a reviewed PR, and
   a supervisor change; nothing in config can do it. Their guards:
   - orders go out only through `TournamentClient.place_tournament_order`, which adds the tournament targeting
     fields; the generic `place_order` HALTs on a tournament client (guard 1);
   - before each order the last balance message from the server must be the tournament balance, else HALT (2);
   - every order confirmation and closed deal must carry the tournament markers; anything else (an order
     confirmed on the real balance) HALTs for good and the dashboard raises the "tournament guard tripped" alert (3);
   - a stake above the max stake per order never leaves the process: the ladder stops before it, and the send
     check HALTs as a backstop (4);
   - outgoing events are an allowlist (`ps`, `auth`, `openOrder`): there is no re-buy, join or account-switch
     message in this code and the guard refuses any other event.
A HALT here is never cleared from the dashboard; Snad removes data/accounts/<id>/HALT by hand.
"""
import asyncio
import json
import logging
import os
import sqlite3
import time
from dataclasses import dataclass, field

from . import __version__, mg
from .bot import Bot, LadderAbort
from .client import NotReady, POClient
from .dashboard import Sync, parse_tournament_config
from .guard import GuardError
from .money_rules import TOURNAMENT_STAKE_HARD_MAX
from .store import ACTIVE_LADDER_STATES, Store

log = logging.getLogger("po_demo.tournament")

# No tournament trading endpoint and no tournament order format are confirmed (docs/tournament-mode.md, Phase 1).
TOURNAMENT_HOSTS = frozenset()
VERIFIED_PROTOCOL = None
# The only events a tournament socket may ever send. No re-buy, join, switch-balance or pending-order message.
ALLOWED_OUTGOING = ("ps", "auth", "openOrder")
HALT_MARK = "TOURNAMENT GUARD"
DRY = "dry"
CONFIRM_EVENTS = ("successopenOrder",)
CLOSE_EVENTS = ("successcloseOrder", "updateClosedDeals")


class TournamentGuardError(GuardError):
    """A tournament safety check failed: the worker stops and stays stopped until the HALT file is removed."""


class TournamentOff(Exception):
    """Tournament mode is switched off (config.json `tournament_enabled` is not true)."""


@dataclass(frozen=True)
class TournamentProtocol:
    """How the server tells the tournament balance apart, and how an order targets it. Values may hold "{ref}",
    replaced by the account's tournament id. Only a capture from the live site may fill this in."""
    balance_match: dict = field(default_factory=dict)
    order_fields: dict = field(default_factory=dict)
    confirm_match: dict = field(default_factory=dict)

    def resolve(self, ref):
        def fill(d):
            return {k: (v.replace("{ref}", str(ref)) if isinstance(v, str) else v) for k, v in d.items()}
        if any(isinstance(v, str) and "{ref}" in v for d in (self.balance_match, self.order_fields, self.confirm_match)
               for v in d.values()) and not ref:
            raise TournamentGuardError("this tournament protocol needs the tournament id; none is saved")
        return TournamentProtocol(fill(self.balance_match), fill(self.order_fields), fill(self.confirm_match))

    def complete(self):
        return bool(self.balance_match and self.order_fields and self.confirm_match)


def _matches(payload, want):
    """True when the dict carries every wanted key with exactly the wanted value (1 and True are not equal)."""
    if not isinstance(payload, dict) or not want:
        return False
    for k, v in want.items():
        if k not in payload:
            return False
        got = payload[k]
        if isinstance(got, bool) != isinstance(v, bool) or got != v:
            return False
    return True


class TournamentGuard:
    """The tournament worker's HALT file and its incoming and outgoing checks (guards 1 to 4, see the module doc).
    `context` is "tournament" only while the newest balance message matched the protocol's tournament balance."""

    def __init__(self, halt_path, protocol, max_stake):
        self.halt_path = halt_path
        self.protocol = protocol
        self.max_stake = float(max_stake)
        self.context = None
        self.tripped = None

    def refuse_if_halted(self):
        if os.path.exists(self.halt_path):
            raise TournamentGuardError(f"HALT file present at {self.halt_path}; check the account, then delete it "
                                       "by hand")

    def halt(self, reason):
        """Write the persistent HALT file (marked as the tournament guard's) and raise."""
        self.tripped = reason
        try:
            os.makedirs(os.path.dirname(self.halt_path), exist_ok=True)
            with open(self.halt_path, "a") as f:
                f.write(f"{int(time.time())} {HALT_MARK}: {reason}\n")
        except OSError as e:
            log.critical("could not write HALT file: %s", e)
        log.critical("TOURNAMENT GUARD HALT: %s", reason)
        raise TournamentGuardError(reason)

    def check_incoming(self, event, payload):
        """Track the balance context and halt on any order confirmation or closed deal not on the tournament."""
        if "balance" in str(event).lower():
            ok = self.protocol is not None and _matches(payload, self.protocol.balance_match)
            self.context = "tournament" if ok else "other"
            return
        if event in CONFIRM_EVENTS:
            self._confirmed(event, payload)
        elif event in CLOSE_EVENTS:
            deals = payload.get("deals") if isinstance(payload, dict) and "deals" in payload else payload
            for d in deals if isinstance(deals, list) else [deals]:
                self._confirmed(event, d)

    def _confirmed(self, event, payload):
        if self.protocol is None or not _matches(payload, self.protocol.confirm_match):
            flag = payload.get("isDemo", "missing") if isinstance(payload, dict) else "missing"
            self.halt(f"{event} is not on the tournament balance (isDemo={flag!r}); a real-balance trade is "
                      "possible, worker stopped for good")

    def check_outgoing(self, frame):
        """Only engine.io control frames, the auth frame, keepalive and a tournament-targeted openOrder may go out."""
        if frame in ("2", "3", "40"):
            return
        try:
            arr = json.loads(frame[2:]) if frame.startswith("42") else None
        except ValueError:
            arr = None
        if not (isinstance(arr, list) and arr and isinstance(arr[0], str)):
            self.halt("refusing to send an unparseable frame")
        if arr[0] not in ALLOWED_OUTGOING:
            self.halt(f"refusing to send {arr[0]!r}: not an allowed tournament message")
        if arr[0] != "openOrder":
            return
        d = arr[1] if len(arr) > 1 and isinstance(arr[1], dict) else None
        if self.protocol is None or not self.protocol.complete():
            self.halt("refusing to send openOrder: the tournament protocol is not verified")
        if d is None or not _matches(d, self.protocol.order_fields):
            self.halt("refusing to send openOrder without the tournament targeting fields")
        try:
            amount = float(d.get("amount"))
        except (TypeError, ValueError):
            self.halt("refusing to send openOrder without a numeric amount")
        if amount > self.max_stake + 1e-9:
            self.halt(f"refusing to send openOrder of {amount:.2f}: above the max stake {self.max_stake:.2f}")


def tournament_order_frame(asset, amount, action, request_id, expiry_s, protocol):
    """openOrder in the library's layout plus the protocol's tournament targeting fields."""
    if action not in ("call", "put"):
        raise ValueError(f"bad action {action!r}")
    data = {"asset": asset, "amount": round(float(amount), 2), "action": action, "requestId": request_id,
            "optionType": 100, "time": int(expiry_s), **protocol.order_fields}
    return "42" + json.dumps(["openOrder", data], separators=(",", ":"))


class TournamentClient(POClient):
    """The socket client for a tournament. `demo_ok` means "ready" here: successauth plus a balance message that
    the server's own fields mark as the tournament balance, on this connection. Only that balance is kept."""

    def __init__(self, auth_frame, guard, urls, connect=None, ready_timeout=45.0, idle_timeout=120.0,
                 hosts=TOURNAMENT_HOSTS):
        self.hosts = frozenset(hosts)
        super().__init__(auth_frame, guard, urls, connect=connect, ready_timeout=ready_timeout,
                         idle_timeout=idle_timeout)

    def _check_frame(self, auth_frame):
        try:
            arr = json.loads((auth_frame or "").strip()[2:])
            ok = arr[0] == "auth" and isinstance(arr[1].get("session"), str) and arr[1]["session"].strip()
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            ok = False
        if not ok:
            raise TournamentGuardError("the tournament session frame is not an auth frame with a session")

    def _check_host(self, url):
        from urllib.parse import urlsplit

        p = urlsplit(url)
        if p.scheme != "wss" or (p.hostname or "") not in self.hosts:
            raise TournamentGuardError(f"endpoint {p.hostname or url!r} is not a confirmed tournament host")
        return p.hostname

    async def _dispatch(self, event, payload):
        if event == "successupdateBalance":
            self.guard.check_incoming(event, payload)
            if self.guard.context == "tournament":
                try:
                    self.balance = float(payload.get("balance"))
                except (TypeError, ValueError, AttributeError):
                    self.balance = None
                self.demo_ok = bool(self.authed and self.balance is not None)
            else:
                self.demo_ok = False   # the server now talks about another balance: no order until it is back
            return
        await super()._dispatch(event, payload)

    async def place_order(self, asset, amount, action, request_id, expiry_s, timeout):
        """The generic (demo) order path. Refused on a tournament client, and that refusal is a HALT."""
        self.guard.halt("generic order path used on a tournament account")

    async def place_tournament_order(self, asset, amount, action, request_id, expiry_s, timeout):
        """The single tournament order path: verified protocol, tournament balance context now, stake within the
        max, targeting fields added; the guard re-checks the frame right before it is sent."""
        if self.halted:
            raise self.halted
        if not (self.connected and self.authed):
            raise NotReady("no connection")
        g = self.guard
        if g.protocol is None or not g.protocol.complete():
            g.halt("live tournament orders need a verified protocol")
        if g.context != "tournament" or not self.demo_ok:
            g.halt(f"balance context is {g.context or 'unknown'}, not the tournament balance; no order sent")
        if float(amount) > g.max_stake + 1e-9:
            g.halt(f"stake {float(amount):.2f} above the max stake {g.max_stake:.2f}")
        frame = tournament_order_frame(asset, amount, action, request_id, expiry_s, g.protocol)
        return await self._place(frame, asset, amount, request_id, timeout)


def effective_max_stake(account_max, ceiling):
    """The max stake per order the worker enforces: the lowest of the account's, the config's and the code's."""
    return min(float(account_max), float(ceiling), TOURNAMENT_STAKE_HARD_MAX)


class TournamentBot(Bot):
    """Today's ladder engine on a TournamentClient: every order goes through place_tournament_order, and a level
    whose stake is above the max stake per order stops the ladder before anything is written or sent."""

    def __init__(self, *a, max_stake=1.0, **kw):
        super().__init__(*a, **kw)
        self.max_stake = float(max_stake)

    async def _place_and_settle(self, lid, level, attempt, asset, action, stake, pct, bal, cfg=None, expiry=None):
        if stake > self.max_stake + 1e-9:
            raise LadderAbort(f"stake {stake:.2f} above the max stake per order {self.max_stake:.2f}; ladder "
                              "stopped, losses kept")
        return await super()._place_and_settle(lid, level, attempt, asset, action, stake, pct, bal, cfg, expiry)

    async def _send_order(self, asset, stake, action, rid, expiry, timeout):
        return await self.c.place_tournament_order(asset, stake, action, rid, expiry, timeout)

    def status_body(self):
        body = super().status_body()
        body.update(demo_verified=False, mode="live", tournament_guard=self.c.guard.tripped)
        return body


# ---------------------------------------------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------------------------------------------

NOT_STARTED = ("low_payout", "too_costly", "capped", "closed", "paused", "daily_stop", "cancelled_by_user",
               "missed_restart", "late", "bad_expiry", "no_equivalent")


@dataclass
class Money:
    """The tournament money rules a dry ladder is replayed with."""
    base: float
    max_level: int
    min_payout_pct: float
    min_entry_payout_pct: float
    max_ladder_cost: float
    max_stake: float


@dataclass
class Replay:
    orders: list
    status: str | None     # None: the demo ladder has not given enough to finish this one yet
    note: str
    final_level: int | None
    pnl: float


def replay(shadow_status, shadow_orders, money, balance):
    """What the tournament would have traded on one demo ladder: the demo's own payouts and results, with the
    tournament's stakes (base, Martingale depth, cost cap, max stake) and balance. Pure: no I/O.

    `balance` is the dry balance before this ladder. Each returned order is a dict for the store, never sent."""
    placed = sorted((o for o in shadow_orders if o.get("status") != "failed"),
                    key=lambda o: (o["level"], o["attempt"]))
    done = shadow_status not in ACTIVE_LADDER_STATES
    out, pnl, lost_exact, level, attempt = [], 0.0, 0.0, 0, 0
    if not placed:
        if done:
            return Replay([], shadow_status if shadow_status in NOT_STARTED else "aborted",
                          f"dry: the demo ladder ended {shadow_status} before its first order", None, 0.0)
        return Replay([], None, "dry: waiting for the demo ladder", None, 0.0)
    first_pct = placed[0].get("payout_pct")
    if first_pct is None or first_pct < money.min_entry_payout_pct:
        return Replay([], "low_payout", f"dry: payout {first_pct}% under the {money.min_entry_payout_pct:g}% entry "
                      "minimum", None, 0.0)
    try:
        cost = mg.ladder_cost(money.base, first_pct, money.max_level, money.min_payout_pct)
    except mg.PayoutError as e:
        return Replay([], "low_payout", f"dry: {e}", None, 0.0)
    if cost > money.max_ladder_cost + 1e-9:
        return Replay([], "too_costly", f"dry: full ladder at {first_pct}% costs T{cost:.2f} > "
                      f"T{money.max_ladder_cost:.2f}", None, 0.0)
    if balance < money.base - 1e-9:
        return Replay([], "no_balance", f"dry: balance T{balance:.2f} cannot cover the base stake", None, 0.0)
    for o in placed:
        if (o["level"], o["attempt"]) != (level, attempt):
            return Replay(out, "aborted", f"dry: the demo ladder has no order for level {level}", level, pnl)
        pct = o.get("payout_pct")
        try:
            r = mg.ratio_from_pct(pct, money.min_payout_pct if level == 0 and attempt == 0 else 1.0)
        except mg.PayoutError as e:
            return Replay(out, "aborted", f"dry: {e}", level, pnl)
        stake_exact = money.base if level == 0 else mg.next_stake_exact(lost_exact, money.base, r)
        stake = mg.round_cents(stake_exact)
        if stake > money.max_stake + 1e-9:
            return Replay(out, "aborted", f"dry: MG{level} stake T{stake:.2f} above the max stake per order "
                          f"T{money.max_stake:.2f}; stopped, losses kept", level, pnl)
        if balance + pnl < stake - 1e-9:
            return Replay(out, "aborted", f"dry: balance T{balance + pnl:.2f} cannot cover the MG{level} stake "
                          f"T{stake:.2f}; tournament balance used up", level, pnl)
        result = o.get("result") if o.get("result") in ("win", "loss", "tie") else None
        opnl = None
        if result == "win":
            opnl = mg.round_cents(stake * pct / 100.0)
        elif result == "loss":
            opnl = -stake
        elif result == "tie":
            opnl = 0.0
        out.append({"level": level, "attempt": attempt, "stake": stake, "payout_pct": pct, "result": result,
                    "pnl": opnl, "balance_before": round(balance + pnl, 2), "open_utc": o.get("open_utc"),
                    "expected_close_utc": o.get("expected_close_utc"), "close_utc": o.get("close_utc")})
        if result is None:
            return Replay(out, None, f"dry: MG{level} in flight on the demo account", level, pnl)
        pnl += opnl
        if result == "win":
            return Replay(out, "won", "dry: won", level, pnl)
        if result == "tie":
            if attempt == 0:
                attempt = 1
                continue
            return Replay(out, "aborted", f"dry: second tie at level {level}", level, pnl)
        lost_exact += stake_exact
        level, attempt = level + 1, 0
        if level > money.max_level:
            return Replay(out, "full_loss", f"dry: lost every level up to MG{money.max_level}", money.max_level, pnl)
    if done:
        return Replay(out, "aborted", f"dry: the demo ladder ended {shadow_status} before MG{level}", level, pnl)
    return Replay(out, None, f"dry: waiting for the demo result of MG{level}", level, pnl)


def _ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _col(row, name, default=None):
    """A column of a demo database row, or `default` when that database predates the column."""
    return row[name] if name in row.keys() else default  # noqa: SIM118 (`in` on a sqlite3.Row checks the values)


def _reverse_of(sl):
    """The demo ladder's reverse fields, so a dry copy follows the direction the demo account TRADED (its
    `direction`) and records the same reversal. A demo database from before Reverse has neither column."""
    return {"signal_direction": _col(sl, "signal_direction"), "reversed": int(bool(_col(sl, "reversed", 0)))}


def _instant_of(sl):
    """The demo ladder's Instant entry fields, so a dry copy is counted on the same side of the instant split. A
    demo database from before Instant entry has none of them."""
    return {"instant": int(bool(_col(sl, "instant", 0))), "scheduled_entry_utc": _col(sl, "scheduled_entry_utc")}


class DryRun:
    """The tournament worker in dry mode: follows one DEMO account's database read-only and records what the
    tournament would have traded on the same signals. No socket, no session, no order ever leaves the process."""

    def __init__(self, settings, store, shadow_path, shadow_account_id, sync, worker=None, clock=time.time):
        self.cfg = settings
        self.s = store
        self.shadow_path = shadow_path
        self.shadow_account_id = shadow_account_id
        self.sync = sync
        self.worker = worker
        self.now = clock
        self.note = None

    # ---------- settings ----------
    def tournament(self):
        rc = self.sync.current
        return rc.tournament if rc is not None else None

    def money(self):
        t = self.tournament()
        cfg = self.sync.settings()
        return Money(base=cfg.base_stake, max_level=cfg.max_level, min_payout_pct=cfg.min_payout_pct,
                     min_entry_payout_pct=cfg.min_entry_payout_pct, max_ladder_cost=cfg.max_ladder_cost,
                     max_stake=effective_max_stake(t["max_stake"], self.cfg.tournament_stake_ceiling))

    def balance(self):
        """Start balance plus every settled dry order's P&L."""
        t = self.tournament()
        r = self.s.db.execute("SELECT COALESCE(SUM(pnl), 0) FROM orders WHERE status=? AND result IS NOT NULL",
                              (DRY,)).fetchone()
        return round(t["start_balance"] + (r[0] or 0.0), 2)

    def stop_reason(self):
        if self.worker is not None and self.worker.drain_reason:
            return "paused"
        if not self.sync.enabled():
            return "paused"
        c = self.sync.controls()
        if c.new_ladders_paused or c.stop_after_current:
            return "paused"
        return None

    # ---------- one pass ----------
    def tick(self):
        """Pick up the demo account's new signals and replay every unfinished dry ladder. Returns a status note."""
        if self.tournament() is None:
            return "no tournament settings from the dashboard yet"
        if not os.path.exists(self.shadow_path):
            return f"demo account {self.shadow_account_id} has no data yet; nothing to replay"
        con = _ro(self.shadow_path)
        try:
            owner = con.execute("SELECT v FROM meta WHERE k='account_id'").fetchone()
            if owner is not None and str(owner[0]) != str(self.shadow_account_id):
                return f"the demo database is recorded as account {owner[0]}, not {self.shadow_account_id}"
            self._new_signals(con)
            self._replay_open(con)
        finally:
            con.close()
        return f"dry run: replaying demo account {self.shadow_account_id}"

    def _new_signals(self, con):
        wm = self.s.meta("shadow_rowid")
        if wm is None:
            mx = con.execute("SELECT COALESCE(MAX(rowid), 0) FROM signals_seen").fetchone()[0]
            self.s.meta("shadow_rowid", mx)
            log.info("dry run: watermark at demo signal row %s (no history replayed)", mx)
            return
        chans = set(self.sync.settings().channels)
        rows = con.execute("SELECT rowid AS rid, * FROM signals_seen WHERE rowid > ? ORDER BY rowid",
                           (int(wm),)).fetchall()
        for r in rows:
            if r["chat_id"] in chans:
                self._take(con, r)
        if rows:
            self.s.meta("shadow_rowid", rows[-1]["rid"])

    def _take(self, con, r):
        base = dict(signal_id=r["signal_id"], chat_id=r["chat_id"], channel=r["channel"], asset_raw=r["asset_raw"],
                    asset=r["asset"], source=r["source"], po_asset=r["po_asset"], direction=r["direction"],
                    channel_entry_utc=r["channel_entry_utc"], aligned_entry_utc=r["aligned_entry_utc"],
                    mg_entries=r["mg_entries"], seen_utc=self.now(), traded_direction=_col(r, "traded_direction"),
                    reversed=int(bool(_col(r, "reversed", 0))), instant=int(bool(_col(r, "instant", 0))))
        stop = self.stop_reason()
        if stop:
            self.s.add_signal(**base, status=stop, note="dry: tournament worker paused")
            return
        sl = con.execute("SELECT * FROM ladders WHERE id=?", (r["ladder_id"],)).fetchone() if r["ladder_id"] else None
        if sl is None:
            self.s.add_signal(**base, status="no_demo_ladder", note=f"dry: demo signal status {r['status']}")
            return
        own = self.s.db.execute("SELECT id FROM ladders WHERE signal_id=?", (sl["signal_id"],)).fetchone()
        if own is not None:
            self.s.add_signal(**base, status="shared", ladder_id=own[0])
            return
        lid = self.s.new_ladder(signal_id=sl["signal_id"], chat_id=sl["chat_id"], channel=sl["channel"],
                                asset=sl["asset"], direction=sl["direction"], channel_entry_utc=sl["channel_entry_utc"],
                                aligned_entry_utc=sl["aligned_entry_utc"], seen_utc=self.now(), status="scheduled",
                                expiry_s=sl["expiry_s"], expiry_source=sl["expiry_source"],
                                note=f"dry: replays demo ladder #{sl['id']}", **_reverse_of(sl), **_instant_of(sl))
        self.s.meta(f"shadow_ladder:{lid}", sl["id"])
        self.s.add_signal(**base, status="scheduled", ladder_id=lid)

    def _replay_open(self, con):
        money = self.money()
        for L in [*self.s.ladders("scheduled"), *self.s.ladders("running")]:
            sid = self.s.meta(f"shadow_ladder:{L['id']}")
            sl = con.execute("SELECT * FROM ladders WHERE id=?", (int(sid),)).fetchone() if sid else None
            if sl is None:
                self.s.set_ladder(L["id"], status="aborted", ended_utc=self.now(), note="dry: demo ladder not found")
                continue
            orders = [dict(o) for o in con.execute("SELECT * FROM orders WHERE ladder_id=?", (sl["id"],))]
            own_pnl = sum(o["pnl"] or 0.0 for o in self.s.orders(L["id"]) if o["result"] is not None)
            rp = replay(sl["status"], orders, money, round(self.balance() - own_pnl, 2))
            self._write(L, sl, rp)

    def _write(self, L, sl, rp):
        have = {(o["level"], o["attempt"]): o for o in self.s.orders(L["id"])}
        for o in rp.orders:
            row = have.get((o["level"], o["attempt"]))
            if row is None:
                self.s.insert_order(ladder_id=L["id"], status=DRY, note="dry: never sent", **o)
            elif row["result"] != o["result"]:
                self.s.set_order(row["id"], result=o["result"], pnl=o["pnl"], close_utc=o["close_utc"])
        kw = dict(note=rp.note[:200], pnl=round(rp.pnl, 2))
        if rp.orders:
            kw.update(payout_pct=rp.orders[0]["payout_pct"], started_utc=rp.orders[0]["open_utc"])
        if rp.status is None:
            kw["status"] = "running" if rp.orders else "scheduled"
        else:
            kw.update(status=rp.status, final_level=rp.final_level, ended_utc=sl["ended_utc"] or self.now())
            log.info("dry ladder %s %s pnl T%+.2f (%s)", L["id"], rp.status, rp.pnl, rp.note)
        self.s.set_ladder(L["id"], **kw)

    # ---------- status ----------
    def status_body(self, note):
        rc = self.sync.current
        t = self.tournament()
        bal = self.balance() if t else None
        return {
            "heartbeat_utc": time.time(), "connected": False, "demo_verified": False, "balance": bal,
            "applied_version": rc.version if rc else None, "applied_money_version": rc.money_version if rc else None,
            "applied_control_version": rc.controls.version if rc else None,
            "state": "stopping" if (self.worker and self.worker.drain_reason) else
            ("paused" if self.stop_reason() else "running"),
            "source": self.sync.source, "halted": False, "halt_reason": None,
            "running": len(self.s.ladders("running")), "scheduled": len(self.s.ladders("scheduled")),
            "note": (self.sync.last_error or note or "")[:300] or None, "bot_version": __version__,
            "mode": DRY, "tournament_guard": None,
        }

    async def run(self):
        """Until drained: refresh the config, replay, report. Never opens a Pocket Option socket."""
        last_fetch = last_push = -1e18
        last_note = None
        while True:
            now = time.monotonic()
            if now - last_fetch >= self.cfg.dashboard_poll_s:
                last_fetch = now
                await asyncio.to_thread(self.sync.refresh)
            try:
                note = self.tick()
            except sqlite3.Error as e:
                note = f"demo database not readable ({type(e).__name__})"
            if note != last_note:
                log.info("tournament account %s: %s", self.s.account_id, note)
                last_note = note
            if now - last_push >= self.cfg.dashboard_status_s or note != self.note:
                last_push, self.note = now, note
                await asyncio.to_thread(self.sync.push, self.status_body(note))
            if self.worker is not None and self.worker.drain_reason:
                await asyncio.to_thread(self.sync.push, {**self.status_body(note), "state": "stopped"})
                return "drained"
            await asyncio.sleep(self.cfg.poll_s)


def shadow_db_path(base, worker_settings):
    """The demo account's database the dry run follows (legacy account unless config names another)."""
    sid = base.tournament_shadow_account_id or base.legacy_account_id
    return sid, worker_settings(base, sid).db_path


def halted_status(sync, store, reason):
    rc = sync.current
    return {
        "heartbeat_utc": time.time(), "connected": False, "demo_verified": False, "balance": None,
        "applied_version": rc.version if rc else None, "applied_money_version": rc.money_version if rc else None,
        "applied_control_version": rc.controls.version if rc else None, "state": "halted", "source": sync.source,
        "halted": True, "halt_reason": reason[:300], "running": len(store.ladders("running")),
        "scheduled": len(store.ladders("scheduled")), "note": "tournament worker stopped by its guard",
        "bot_version": __version__, "mode": DRY, "tournament_guard": reason[:300],
    }


async def amain_tournament(base, settings, token, worker=None, clock=time.time):
    """One tournament worker (supervisor mode): the dry run. Refuses while tournament mode is off, for the legacy
    account's data dir, and while a HALT file is present (it is never cleared from here)."""
    from .supervisor import worker_settings

    if not base.tournament_enabled:
        raise TournamentOff("tournament mode is off (config.json tournament_enabled is not true)")
    if settings.dashboard_account_id == base.legacy_account_id:
        raise TournamentGuardError("the legacy demo account can never be a tournament account")
    sync = Sync.from_settings(settings, token=token, parser=parse_tournament_config)
    del token
    store = Store(settings.db_path, settings.account_id)
    try:
        store.meta("mode", DRY)
        guard = TournamentGuard(settings.halt_path, None, TOURNAMENT_STAKE_HARD_MAX)
        try:
            guard.refuse_if_halted()
        except TournamentGuardError as e:
            await asyncio.to_thread(sync.refresh)
            await asyncio.to_thread(sync.push, halted_status(sync, store, str(e)))
            raise
        await asyncio.to_thread(sync.load_cache)
        await asyncio.to_thread(sync.refresh)
        sid, path = shadow_db_path(base, worker_settings)
        return await DryRun(settings, store, path, sid, sync, worker=worker, clock=clock).run()
    finally:
        store.db.close()
