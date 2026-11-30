"""Deriv DEMO binary-options test bot: MIRROR (channel signals on real FX) + CONTROL (random R_75)."""
import argparse, asyncio, logging, os, random, re, sqlite3, subprocess, sys, time

from .client import APIError, DerivClient
from .guard import GuardError, assert_demo
from . import mapping, mg

ROOT = "/opt/deriv-demo"
SIGNALS_DB = "/opt/binary-signals/data/signals.db"
ALERT_CMD = ["/usr/local/bin/ops", "send", "--to", "telegram:680974641"]
CONTROL_SYMBOL = "R_75"
CONTROL_DURATION_S = 300
MIN_DURATION_S = 300
HALT_EXIT = 3
log = logging.getLogger("bot")
rng = random.SystemRandom()


def parse_dur(s):
    m = re.fullmatch(r"(\d+)([smhd])", str(s))
    if not m:
        return None
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def alert(text):
    try:
        subprocess.run(ALERT_CMD, input=text.encode(), timeout=30, check=False)
    except Exception as e:
        log.error("alert failed: %s", e)


class Halt(Exception):
    pass


class Bot:
    def __init__(self, client, store, data_dir, alert_fn=alert):
        self.c, self.s, self.data_dir, self.alert = client, store, data_dir, alert_fn
        self.halted = False
        self.fx_symbols = set(mapping.DERIV_FX)
        self.tasks = set()
        self.signals_db = SIGNALS_DB
        self.channels = {}          # chat_id -> {"label", "max_mg"} from the recorder's channels table

    # ---------- safety ----------
    def halt_path(self):
        return os.path.join(self.data_dir, "HALT")

    async def guard(self):
        """Hard-coded: connected loginid must be DOT95309700 AND REST account_type 'demo'."""
        if self.halted or os.path.exists(self.halt_path()):
            raise Halt("bot halted")
        try:
            b = await self.c.call({"balance": 1})
            loginid = b["balance"]["loginid"]
            atype = await self.c.account_type()
            assert_demo(loginid, atype, self.c.ws_url)
            return loginid, float(b["balance"]["balance"])
        except (GuardError, KeyError, TypeError) as e:
            self.halted = True
            with open(self.halt_path(), "w") as f:
                f.write(f"{time.time()} {e}\n")
            self.s.event("error", where="guard", msg=str(e))
            log.error("DEMO GUARD REFUSED BUY: %s", e)
            self.alert(f"deriv-demo: DEMO GUARD refused a buy and STOPPED the bot: {e}")
            raise Halt(str(e))

    async def safe_buy(self, proposal_id, price):
        loginid, bal = await self.guard()
        r = await self.c.call({"buy": proposal_id, "price": price}, retry=False)
        return loginid, bal, r["buy"]

    # ---------- primitives ----------
    async def proposal(self, symbol, direction, stake, duration_s):
        unit, dur = ("m", duration_s // 60) if duration_s % 60 == 0 else ("s", duration_s)
        r = await self.c.call({"proposal": 1, "amount": round(stake, 2), "basis": "stake",
                               "contract_type": direction, "currency": "USD", "duration": dur,
                               "duration_unit": unit, "underlying_symbol": symbol})
        p = r["proposal"]
        p["ratio"] = round(float(p["payout"]) / float(p["ask_price"]) - 1, 4)
        return p

    async def settle(self, contract_id, expiry):
        await asyncio.sleep(max(0, expiry - time.time() + 1))
        for _ in range(300):
            try:
                r = await self.c.call({"proposal_open_contract": 1, "contract_id": contract_id})
                poc = r["proposal_open_contract"]
                if poc.get("is_sold") and poc.get("status") in ("won", "lost"):
                    return poc
            except (APIError, ConnectionError, asyncio.TimeoutError, OSError) as e:
                log.warning("poc %s: %s", contract_id, e)
            await asyncio.sleep(2)
        raise RuntimeError(f"contract {contract_id} not settled")

    async def min_duration(self, symbol):
        r = await self.c.call({"contracts_for": symbol})
        mins = [parse_dur(a.get("min_contract_duration")) for a in r["contracts_for"]["available"]
                if a.get("contract_category") == "callput" and a.get("expiry_type") == "intraday"
                and a.get("contract_type") in ("CALL", "PUT") and not a.get("barriers") == 2]
        mins = [m for m in mins if m]
        if not mins:
            return None
        return max(MIN_DURATION_S, min(mins))

    # ---------- a martingale sequence ----------
    async def run_sequence(self, arm, symbol, direction, start_at, duration_s, max_level=mg.MAX_LEVEL,
                           signal_key=None, signal_id=None, channel=None, chat_id=None, channel_max_mg=None):
        seq = self.s.ins("sequences", arm=arm, symbol=symbol, direction=direction, signal_key=signal_key,
                         signal_id=signal_id, start_utc=int(start_at), duration_s=duration_s,
                         max_level=max_level, status="running", pnl=0.0, created_utc=int(time.time()),
                         channel=channel, chat_id=chat_id, channel_max_mg=channel_max_mg)
        lost, pnl = 0.0, 0.0
        try:
            for level in range(max_level + 1):
                if level == 0:
                    await asyncio.sleep(max(0, start_at - time.time() - 3))
                    stake = mg.BASE
                else:
                    ratio = (await self.proposal(symbol, direction, 1.0, duration_s))["ratio"]
                    stake = mg.next_stake(lost, mg.BASE, ratio)
                p = await self.proposal(symbol, direction, stake, duration_s)
                self.s.event("proposal", arm=arm, seq=seq, symbol=symbol, direction=direction, level=level,
                             stake=stake, ask=p["ask_price"], payout=p["payout"], ratio=p["ratio"],
                             spot=p.get("spot"), id=p["id"])
                if level == 0:
                    await asyncio.sleep(max(0, start_at - time.time()))
                loginid, bal0, b = await self.safe_buy(p["id"], p["ask_price"])
                tid = self.s.ins("trades", seq_id=seq, arm=arm, symbol=symbol, direction=direction, level=level,
                                 stake=float(b.get("buy_price", stake)), ask_price=p["ask_price"],
                                 payout=float(b.get("payout", p["payout"])), ratio=p["ratio"], proposal_id=p["id"],
                                 contract_id=b["contract_id"], buy_utc=int(b.get("purchase_time") or time.time()),
                                 duration_s=duration_s, balance_before=bal0, loginid=loginid)
                self.s.event("buy", arm=arm, seq=seq, trade=tid, symbol=symbol, direction=direction, level=level,
                             stake=b.get("buy_price"), payout=b.get("payout"), contract_id=b["contract_id"],
                             balance_after=b.get("balance_after"), loginid=loginid)
                expiry = int(b.get("start_time") or time.time()) + duration_s
                poc = await self.settle(b["contract_id"], expiry)
                bal1 = float((await self.c.call({"balance": 1}))["balance"]["balance"])
                profit = float(poc.get("profit", 0))
                self.s.upd("trades", tid, entry_spot=poc.get("entry_spot"), exit_spot=poc.get("exit_spot"),
                           entry_utc=poc.get("entry_spot_time") or poc.get("date_start"),
                           exit_utc=poc.get("exit_spot_time") or poc.get("date_expiry"),
                           expiry_utc=poc.get("date_expiry"), result=poc["status"], profit=profit, balance_after=bal1)
                self.s.event("settle", arm=arm, seq=seq, trade=tid, symbol=symbol, direction=direction, level=level,
                             stake=b.get("buy_price"), payout=b.get("payout"), entry_spot=poc.get("entry_spot"),
                             exit_spot=poc.get("exit_spot"), result=poc["status"], profit=profit,
                             balance_after=bal1, contract_id=b["contract_id"])
                pnl += profit
                if poc["status"] == "won":
                    self.s.upd("sequences", seq, status="won", won_level=level, pnl=round(pnl, 2))
                    return seq
                lost += float(b.get("buy_price", stake))
            self.s.upd("sequences", seq, status="full_loss", pnl=round(pnl, 2))
            return seq
        except Halt:
            self.s.upd("sequences", seq, status="aborted", pnl=round(pnl, 2), note="guard halt")
            raise
        except APIError as e:
            st = "market_closed" if "closed" in str(e).lower() else "aborted"
            self.s.upd("sequences", seq, status=st if lost == 0 and pnl == 0 else "aborted",
                       pnl=round(pnl, 2), note=str(e)[:200])
            self.s.event("error", arm=arm, seq=seq, msg=str(e))
            log.warning("seq %s %s: %s", seq, symbol, e)
            return seq
        except Exception as e:
            self.s.upd("sequences", seq, status="aborted", pnl=round(pnl, 2), note=repr(e)[:200])
            self.s.event("error", arm=arm, seq=seq, msg=repr(e))
            log.exception("seq %s", seq)
            return seq

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self._done)
        return t

    def _done(self, t):
        self.tasks.discard(t)
        if not t.cancelled() and isinstance(t.exception(), Halt):
            self.halted = True

    # ---------- arms ----------
    async def control_loop(self):
        while not self.halted:
            now = time.time()
            nxt = (int(now) // 3600) * 3600 + 1800
            if nxt <= now + 5:
                nxt += 3600
            await asyncio.sleep(nxt - time.time() - 10)
            self.spawn(self.run_sequence("control", CONTROL_SYMBOL, rng.choice(["CALL", "PUT"]), nxt,
                                         CONTROL_DURATION_S))
            await asyncio.sleep(20)

    def read_signals(self, after_id):
        """New recorder signals from ALL channels (+ the recorder's channel labels / max MG levels)."""
        con = sqlite3.connect(f"file:{self.signals_db}?mode=ro", uri=True, timeout=10)
        try:
            try:
                self.channels = {str(c): {"label": l, "max_mg": m} for c, l, m in
                                 con.execute("SELECT chat_id, label, max_mg FROM channels")}
            except sqlite3.OperationalError:   # old recorder without a channels table
                pass
            return con.execute("SELECT id, asset_raw, asset, direction, entry_utc, chat_id FROM signals "
                               "WHERE id>? ORDER BY id", (after_id,)).fetchall()
        finally:
            con.close()

    def signal_entry(self, sid):
        """Current entry time of a recorder signal (the recorder may correct it, e.g. a recap re-post)."""
        con = sqlite3.connect(f"file:{self.signals_db}?mode=ro", uri=True, timeout=10)
        try:
            r = con.execute("SELECT entry_utc FROM signals WHERE id=?", (sid,)).fetchone()
            return r[0] if r else None
        finally:
            con.close()

    def chan(self, chat_id):
        c = self.channels.get(str(chat_id)) if chat_id is not None else None
        return (c or {}).get("label") or (str(chat_id) if chat_id else None), (c or {}).get("max_mg")

    async def refresh_fx(self):
        try:
            r = await self.c.call({"active_symbols": "brief"})
            fx = {a.get("underlying_symbol") for a in r["active_symbols"] if a.get("market") == "forex"}
            if fx:
                self.fx_symbols = fx
        except Exception as e:
            log.warning("active_symbols: %s", e)

    async def schedule_mirror(self, key, sid, symbol, direction, entry, channel=None, chat_id=None,
                              channel_max_mg=None, recheck_s=45):
        # re-check the signal shortly before entry: the recorder may have moved it (recap re-post) or it
        # may be gone; never trade a stale entry time
        await asyncio.sleep(max(0, entry - time.time() - recheck_s))
        try:
            cur = await asyncio.to_thread(self.signal_entry, sid)
        except Exception as e:
            cur = entry
            log.warning("signal recheck %s: %s", sid, e)
        if cur != entry:
            self.s.upd("mirror_signals", key, key="key", status="entry_changed", note=f"entry now {cur}")
            self.s.event("signal", key=key, signal_id=sid, status="entry_changed", new_entry=cur)
            return
        try:
            dur = await self.min_duration(symbol)
        except APIError as e:
            dur = None
            self.s.upd("mirror_signals", key, key="key", status="error", note=str(e)[:200])
        if dur is None:
            return
        self.s.upd("mirror_signals", key, key="key", status="started", note=f"duration {dur}s")
        await self.run_sequence("mirror", symbol, direction, entry, dur, signal_key=key, signal_id=sid,
                                channel=channel, chat_id=chat_id, channel_max_mg=channel_max_mg)

    async def mirror_loop(self):
        last = int(self.s.meta("last_signal_id") or 0)
        first = self.s.meta("mirror_initialized") is None
        n = 0
        while not self.halted:
            if n % 1000 == 0:
                await self.refresh_fx()
            n += 1
            try:
                rows = await asyncio.to_thread(self.read_signals, last)
            except Exception as e:
                log.warning("signals db: %s", e)
                rows = []
            for sid, raw, asset, direction, entry, chat_id in rows:
                last = max(last, sid)
                key = f"{asset}|{direction}|{entry}"
                label, cmax = self.chan(chat_id)
                dup = self.s.db.execute("SELECT channel FROM mirror_signals WHERE key=?", (key,)).fetchone()
                if dup:   # same trade already seen (maybe from another channel): trade it once
                    if dup[0] != label:
                        self.s.event("signal_dup", key=key, signal_id=sid, channel=label, first_channel=dup[0])
                    continue
                sym = mapping.to_deriv(raw or asset, self.fx_symbols)
                now = time.time()
                if first:
                    st = "pre_start"
                elif direction not in ("CALL", "PUT") or not entry:
                    st = "unparsed"
                elif sym is None:
                    st = "no_equivalent"
                elif entry < now - 30:
                    st = "late"
                else:
                    st = "scheduled"
                self.s.ins("mirror_signals", key=key, signal_id=sid, asset=raw or asset, symbol=sym,
                           direction=direction, entry_utc=entry, status=st, seen_utc=int(now),
                           channel=label, chat_id=chat_id, channel_max_mg=cmax)
                self.s.event("signal", key=key, signal_id=sid, asset=raw, symbol=sym, status=st, channel=label)
                if st == "scheduled":
                    self.spawn(self.schedule_mirror(key, sid, sym, direction, entry, label, chat_id, cmax))
            self.s.meta("last_signal_id", last)
            if first:
                self.s.meta("mirror_initialized", int(time.time()))
                first = False
            await asyncio.sleep(20)

    async def recover(self):
        """Restart: settle any bought-but-unsettled trades, mark their sequences interrupted,
        and re-schedule mirror signals still in the future."""
        for t in self.s.db.execute("SELECT * FROM trades WHERE result IS NULL AND contract_id IS NOT NULL").fetchall():
            try:
                poc = await self.settle(t["contract_id"], 0)
                self.s.upd("trades", t["id"], entry_spot=poc.get("entry_spot"), exit_spot=poc.get("exit_spot"),
                           result=poc["status"], profit=float(poc.get("profit", 0)))
            except Exception as e:
                log.warning("recover trade %s: %s", t["id"], e)
        for q in self.s.db.execute("SELECT id FROM sequences WHERE status='running'").fetchall():
            pnl = self.s.db.execute("SELECT COALESCE(SUM(profit),0) FROM trades WHERE seq_id=?", (q[0],)).fetchone()[0]
            self.s.upd("sequences", q[0], status="interrupted", pnl=round(pnl, 2), note="bot restart")
        now = time.time()
        for m in self.s.db.execute("SELECT * FROM mirror_signals WHERE status IN ('scheduled','started')").fetchall():
            if m["entry_utc"] > now + 5:
                self.spawn(self.schedule_mirror(m["key"], m["signal_id"], m["symbol"], m["direction"], m["entry_utc"],
                                                m["channel"], m["chat_id"], m["channel_max_mg"]))
            else:
                self.s.upd("mirror_signals", m["key"], key="key", status="missed_restart")

    async def run(self):
        if os.path.exists(self.halt_path()):
            log.error("HALT file present (%s); refusing to start", self.halt_path())
            return HALT_EXIT
        loginid, bal = await self.guard()
        self.s.event("start", loginid=loginid, balance=bal)
        log.info("start loginid=%s balance=%.2f", loginid, bal)
        await self.recover()
        loops = [asyncio.create_task(self.control_loop()), asyncio.create_task(self.mirror_loop())]
        while not self.halted:
            await asyncio.sleep(5)
            for l in loops:
                if l.done() and l.exception():
                    raise l.exception()
        for t in list(self.tasks) + loops:
            t.cancel()
        return HALT_EXIT


async def amain(args):
    from .store import Store
    data = os.path.join(ROOT, "data")
    store = Store(data)
    c = DerivClient(os.path.join(ROOT, "secrets"))
    b = Bot(c, store, data)
    try:
        if args.cmd == "smoke":
            await b.guard()
            d = rng.choice(["CALL", "PUT"])
            sid = await b.run_sequence("smoke", CONTROL_SYMBOL, d, time.time() + 4, args.minutes * 60, max_level=0)
            r = store.db.execute("SELECT * FROM trades WHERE seq_id=?", (sid,)).fetchone()
            print(dict(r) if r else store.db.execute("SELECT * FROM sequences WHERE id=?", (sid,)).fetchone())
            return 0
        if args.cmd == "durations":
            for sym in args.symbols:
                r = await c.call({"contracts_for": sym})
                for a in r["contracts_for"]["available"]:
                    if a.get("contract_category") == "callput" and a.get("barriers") != 2:
                        print(sym, a.get("contract_type"), a.get("expiry_type"),
                              a.get("min_contract_duration"), a.get("max_contract_duration"))
            return 0
        return await b.run()
    except Halt:
        return HALT_EXIT
    finally:
        await c.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "smoke", "durations"])
    ap.add_argument("--minutes", type=int, default=1)
    ap.add_argument("symbols", nargs="*", default=["frxEURUSD"])
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    sys.exit(asyncio.run(amain(a)))


if __name__ == "__main__":
    main()
