import asyncio, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dd import mg, mapping
from dd.guard import assert_demo, GuardError, DEMO_ACCOUNT_ID
from dd.bot import Bot, Halt
from dd.store import Store


class TestMG(unittest.TestCase):
    def test_level1_recovers(self):
        s = mg.next_stake(1.0, 1.0, 0.88)
        self.assertAlmostEqual(s, 2.14)
        self.assertGreaterEqual(s * 0.88 - 1.0, 0.88 - 0.01)

    def test_every_level_nets_base_profit(self):
        for r in (0.5, 0.8, 0.88, 0.95):
            lost = 0.0
            for lv, st in enumerate(mg.ladder(1.0, r)):
                net = st * r - lost
                self.assertGreaterEqual(net, r - 1e-9, (r, lv))
                self.assertLess(net, r + 0.02)
                lost += st

    def test_ladder_len_and_growth(self):
        l = mg.ladder(1.0, 0.88)
        self.assertEqual(len(l), 8)
        self.assertTrue(all(b > a for a, b in zip(l, l[1:])))
        self.assertTrue(150 < l[-1] < 250)

    def test_min_stake_and_bad_ratio(self):
        self.assertEqual(mg.next_stake(0, 0.01, 0.9), mg.MIN_STAKE)
        with self.assertRaises(ValueError):
            mg.next_stake(1, 1, 0)

    def test_break_even_wilson(self):
        self.assertAlmostEqual(mg.break_even(1.0), 0.5)
        p, lo, hi = mg.wilson(50, 100)
        self.assertAlmostEqual(p, 0.5)
        self.assertTrue(0.40 < lo < 0.41 and 0.59 < hi < 0.60)
        self.assertEqual(mg.wilson(0, 0), (0.0, 0.0, 1.0))


class TestGuard(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(assert_demo(DEMO_ACCOUNT_ID, "demo", "wss://api.derivws.com/trading/v1/options/ws/demo"))

    def test_refuses(self):
        for lid, at, url in [("ROT92986998", "demo", None), ("ROT92986998", "real", None),
                             (DEMO_ACCOUNT_ID, "real", None), (DEMO_ACCOUNT_ID, None, None),
                             (None, "demo", None), ("dot95309700", "demo", None),
                             (DEMO_ACCOUNT_ID, "demo", "wss://api.derivws.com/trading/v1/options/ws/real")]:
            with self.assertRaises(GuardError):
                assert_demo(lid, at, url)


class FakeClient:
    def __init__(self, loginid, atype="demo"):
        self.loginid, self.atype, self.calls = loginid, atype, []
        self.ws_url = "wss://api.derivws.com/trading/v1/options/ws/demo"

    async def call(self, msg, timeout=20, retry=True):
        self.calls.append(msg)
        if "balance" in msg:
            return {"balance": {"loginid": self.loginid, "balance": 100.0}}
        if "buy" in msg:
            return {"buy": {"contract_id": 1, "buy_price": 1, "payout": 1.9, "start_time": 0}}
        raise AssertionError(msg)

    async def account_type(self):
        return self.atype


class TestBotGuard(unittest.TestCase):
    def _bot(self, loginid, atype="demo"):
        d = tempfile.mkdtemp()
        alerts = []
        b = Bot(FakeClient(loginid, atype), Store(d), d, alert_fn=alerts.append)
        return b, alerts, d

    def test_wrong_loginid_refuses_buy_and_halts(self):
        b, alerts, d = self._bot("ROT92986998")
        with self.assertRaises(Halt):
            asyncio.run(b.safe_buy("pid", 1.0))
        self.assertFalse(any("buy" in c for c in b.c.calls), "buy must never be sent")
        self.assertTrue(b.halted and os.path.exists(os.path.join(d, "HALT")))
        self.assertEqual(len(alerts), 1)
        with open(os.path.join(d, "events.jsonl")) as f:
            self.assertIn('"kind": "error"', f.read())
        # stays halted even with a good account afterwards
        b.c.loginid = DEMO_ACCOUNT_ID
        with self.assertRaises(Halt):
            asyncio.run(b.safe_buy("pid", 1.0))
        self.assertFalse(any("buy" in c for c in b.c.calls))

    def test_real_account_type_refuses(self):
        b, alerts, _ = self._bot(DEMO_ACCOUNT_ID, "real")
        with self.assertRaises(Halt):
            asyncio.run(b.safe_buy("pid", 1.0))
        self.assertFalse(any("buy" in c for c in b.c.calls))

    def test_demo_buys(self):
        b, alerts, _ = self._bot(DEMO_ACCOUNT_ID)
        lid, bal, r = asyncio.run(b.safe_buy("pid", 1.0))
        self.assertEqual(r["contract_id"], 1)
        self.assertEqual(alerts, [])


class TestMapping(unittest.TestCase):
    def test_maps(self):
        self.assertEqual(mapping.to_deriv("EUR/USD OTC"), "frxEURUSD")
        self.assertEqual(mapping.to_deriv("GBP/JPY OTC"), "frxGBPJPY")
        self.assertEqual(mapping.to_deriv("AUD/CAD"), "frxAUDCAD")
        self.assertEqual(mapping.to_deriv("usd/mxn otc"), "frxUSDMXN")
        self.assertEqual(mapping.to_deriv("EURUSD"), "frxEURUSD")

    def test_no_equivalent(self):
        for a in ("USD/PKR OTC", "USD/VND OTC", "YER/USD OTC", "CAD/JPY OTC", "ZAR/USD OTC",
                  "CHF/NOK OTC", "EUR/TRY OTC", "", None, "BTC/USD OTC"):
            self.assertIsNone(mapping.to_deriv(a), a)

    def test_live_set_overrides(self):
        self.assertIsNone(mapping.to_deriv("EUR/USD OTC", {"frxGBPUSD"}))


class TestMultiChannel(unittest.TestCase):
    """Mirror arm reads signals from ALL recorder channels and tags sequences with the channel label."""

    def _signals_db(self, d):
        import sqlite3
        p = os.path.join(d, "signals.db")
        c = sqlite3.connect(p)
        c.executescript("CREATE TABLE signals(id INTEGER PRIMARY KEY, asset_raw TEXT, asset TEXT, direction TEXT,"
                        " entry_utc INTEGER, chat_id TEXT);"
                        "CREATE TABLE channels(chat_id TEXT PRIMARY KEY, label TEXT, max_mg INTEGER);")
        c.executemany("INSERT INTO channels VALUES (?,?,?)", [("111", "Chan A", 3), ("222", "Chan B", 2)])
        c.commit()
        return p, c

    def test_store_migration_adds_channel_columns(self):
        import sqlite3
        d = tempfile.mkdtemp()
        old = sqlite3.connect(os.path.join(d, "deriv_demo.db"))
        old.executescript("CREATE TABLE sequences(id INTEGER PRIMARY KEY, arm TEXT);"
                          "CREATE TABLE mirror_signals(key TEXT PRIMARY KEY, status TEXT);")
        old.commit(); old.close()
        st = Store(d)
        for t in ("sequences", "mirror_signals"):
            cols = {r[1] for r in st.db.execute(f"PRAGMA table_info({t})")}
            self.assertTrue({"channel", "chat_id", "channel_max_mg"} <= cols, t)

    def test_mirror_loop_tags_channels_and_dedupes_across_channels(self):
        import time as _t
        d = tempfile.mkdtemp()
        sp, c = self._signals_db(d)
        fut = int(_t.time()) + 3600
        c.executemany("INSERT INTO signals VALUES (?,?,?,?,?,?)", [
            (1, "EUR/USD OTC", "EURUSD", "CALL", fut, "111"),
            (2, "USD/PKR OTC", "USDPKR", "PUT", fut, "222"),
            (3, "EUR/USD OTC", "EURUSD", "CALL", fut, "222"),      # same trade from another channel
            (4, "GBP/USD OTC", "GBPUSD", "PUT", fut - 7200, "222"), # entry passed -> late
        ])
        c.commit()
        st = Store(d)
        st.meta("mirror_initialized", 1)
        b = Bot(FakeClient(DEMO_ACCOUNT_ID), st, d, alert_fn=lambda x: None)
        b.signals_db = sp
        spawned = []
        b.spawn = lambda coro: (spawned.append(coro), coro.close())

        async def fake_sleep(x):
            raise asyncio.CancelledError
        orig = asyncio.sleep
        asyncio.sleep = fake_sleep
        try:
            async def go():
                b.refresh_fx = lambda: orig(0)
                try:
                    await b.mirror_loop()
                except asyncio.CancelledError:
                    pass
            asyncio.run(go())
        finally:
            asyncio.sleep = orig
        rows = {r["signal_id"]: dict(r) for r in st.db.execute("SELECT * FROM mirror_signals")}
        self.assertEqual(set(rows), {1, 2, 4})
        self.assertEqual((rows[1]["channel"], rows[1]["status"], rows[1]["channel_max_mg"]), ("Chan A", "scheduled", 3))
        self.assertEqual((rows[2]["channel"], rows[2]["status"]), ("Chan B", "no_equivalent"))
        self.assertEqual((rows[4]["channel"], rows[4]["status"]), ("Chan B", "late"))
        self.assertEqual(len(spawned), 1)

    def test_schedule_mirror_skips_changed_entry(self):
        import time as _t
        d = tempfile.mkdtemp()
        sp, c = self._signals_db(d)
        now = int(_t.time())
        c.execute("INSERT INTO signals VALUES (1,'EUR/USD OTC','EURUSD','CALL',?, '111')", (now - 86400 + 30,))
        c.commit()
        st = Store(d)
        st.ins("mirror_signals", key="k", signal_id=1, status="scheduled", entry_utc=now + 30)
        b = Bot(FakeClient(DEMO_ACCOUNT_ID), st, d, alert_fn=lambda x: None)
        b.signals_db = sp
        asyncio.run(b.schedule_mirror("k", 1, "frxEURUSD", "CALL", now + 30, "Chan A", "111", 3, recheck_s=60))
        r = st.db.execute("SELECT status FROM mirror_signals WHERE key='k'").fetchone()
        self.assertEqual(r[0], "entry_changed")
        self.assertFalse(any("buy" in x for x in b.c.calls))


class TestReportRisk(unittest.TestCase):
    def _db(self):
        import sqlite3
        d = tempfile.mkdtemp()
        st = Store(d)
        return st

    def test_capped_tally(self):
        import report as R
        seqs = [{"id": 1, "status": "won", "won_level": 0, "pnl": 0.9, "channel_max_mg": 3},
                {"id": 2, "status": "won", "won_level": 5, "pnl": 0.9, "channel_max_mg": 3},
                {"id": 3, "status": "full_loss", "won_level": None, "pnl": -100.0, "channel_max_mg": 2},
                {"id": 4, "status": "interrupted", "won_level": None, "pnl": -1.0, "channel_max_mg": 3}]
        lad = mg.ladder(1.0, 0.9)
        tb = {2: [{"level": k, "profit": -lad[k] if k < 5 else lad[k] * 0.9} for k in range(6)],
              3: [{"level": k, "profit": -lad[k]} for k in range(8)]}
        r = R.capped_tally(seqs, tb)
        self.assertEqual((r["n"], r["won"]), (3, 1))
        exp = 0.9 - sum(lad[:4]) - sum(lad[:3])
        self.assertAlmostEqual(r["pnl_cap"], round(exp, 2), places=2)
        self.assertAlmostEqual(r["pnl_act"], 0.9 + 0.9 - 100.0)

    def test_peak_at_risk_overlapping_ladders(self):
        import report as R
        st = self._db()
        # seq A: lost 1 at t=0..900, bought 2.1 at 900, won at 1800. seq B starts at 1000, wins at 1900.
        a = st.ins("sequences", arm="mirror", status="won", max_level=7)
        b = st.ins("sequences", arm="mirror", status="won", max_level=7)
        st.ins("trades", seq_id=a, arm="mirror", level=0, stake=1.0, ratio=0.9, buy_utc=0, exit_utc=900, result="lost", profit=-1.0)
        st.ins("trades", seq_id=a, arm="mirror", level=1, stake=2.12, ratio=0.9, buy_utc=900, exit_utc=1800, result="won", profit=1.9)
        st.ins("trades", seq_id=b, arm="mirror", level=0, stake=1.0, ratio=0.9, buy_utc=1000, exit_utc=1900, result="won", profit=0.9)
        r = R.peak_at_risk(st.db, ("mirror",), now=5000)
        self.assertAlmostEqual(r["peak"], 4.12)
        self.assertEqual(r["concurrent"], 2)
        self.assertAlmostEqual(r["worst"], round(2 * sum(mg.ladder(1.0, 0.9)), 2), places=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
