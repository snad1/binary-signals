"""Epic 8 phase B: the supervisor and its workers, against a fake bot API (a real HTTP server on 127.0.0.1) and one
fake Pocket Option server per account. Covers start/stop/disable/delete/crash-restart, duplicate sessions, REAL
accounts, the daily loss stop and profit target, per-account data (migration included), and that a session from
the dashboard never reaches the disk or the logs. No network beyond 127.0.0.1, no live path."""
import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FAKE_AUTH, T0, FakeClock, FakePOServer, make_bot, make_signal, run
from po_demo import bot as botmod
from po_demo import dashboard as dash
from po_demo import guard, money_rules, supervisor
from po_demo.config import Settings
from po_demo.store import ForeignDatabase, Store
from test_dashboard_mode import payload

SUP_TOKEN = "bss_supervisor-token-never-logged"
MAGIC = "1940077808"


def frame(session):
    return json.dumps(["auth", {"session": session, "isDemo": 1, "uid": 5, "platform": 2}]).join(("42", ""))


def fp(session):
    return guard.session_fingerprint(frame(session))


class MultiDash:
    """The internal bot API for several accounts: the supervisor's list and worker tokens, and per account the
    config, status and session endpoints, each checked against the token it was given."""

    def __init__(self):
        self.accounts = {}       # id -> {"kind", "enabled", "session", "values"}
        self.worker_tokens = {}  # token -> account id
        self.token_requests = []
        self.session_fetches = []
        self.statuses = {}       # account id -> [bodies]
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None):
                body = json.dumps(obj).encode() if obj is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _token(self):
                return (self.headers.get("Authorization") or "").removeprefix("Bearer ")

            def _account(self):
                m = re.match(r"^/internal/bot/accounts/(\d+)/(config|status|session)$", self.path)
                if not m:
                    return None, None
                aid = int(m.group(1))
                if outer.worker_tokens.get(self._token()) != aid or aid not in outer.accounts:
                    return aid, False
                return aid, m.group(2)

            def do_GET(self):
                with outer.lock:
                    if self.path == "/internal/bot/supervisor/accounts":
                        if self._token() != SUP_TOKEN:
                            return self._send(401)
                        return self._send(200, {"accounts": [
                            {"id": i, "kind": a["kind"], "enabled": a["enabled"], "has_session": bool(a["session"]),
                             "session_fingerprint": fp(a["session"]) if a["session"] else None}
                            for i, a in sorted(outer.accounts.items())]})
                    aid, what = self._account()
                    if what is None:
                        return self._send(404)
                    if what is False:
                        return self._send(401)
                    a = outer.accounts[aid]
                    if what == "config":
                        v = "%016x" % (abs(hash((aid, a["enabled"], json.dumps(a["values"], sort_keys=True),
                                                 bool(a.get("reversed")), bool(a.get("instant")))))
                                       % 16 ** 16)
                        body = payload(version=v, account_id=aid, kind=a["kind"], enabled=a["enabled"],
                                       channels={MAGIC: "Magic Trader"}, values=a["values"],
                                       new_ladders=a.get("new_ladders", "allowed"))
                        if a.get("reversed"):
                            body["reversed_channels"] = [MAGIC]
                        if a.get("instant"):
                            body["instant_channels"] = [MAGIC]
                        if a["kind"] == "tournament":
                            body["money"]["values"] = {**money_rules.TOURNAMENT_DEFAULTS, **a["values"]}
                            body["tournament"] = a.get("tournament") or {
                                "name": "Daily Free", "ref": None, "start_balance": 100.0, "max_stake": 25.0}
                        return self._send(200, body)
                    if what == "session":
                        outer.session_fetches.append(aid)
                        if a["kind"] != "demo" or not a["enabled"]:
                            return self._send(409)
                        return self._send(200, {"frame": frame(a["session"])})
                    return self._send(404)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                with outer.lock:
                    m = re.match(r"^/internal/bot/supervisor/accounts/(\d+)/(worker|tournament)-token$", self.path)
                    if m:
                        if self._token() != SUP_TOKEN:
                            return self._send(401)
                        aid = int(m.group(1))
                        outer.token_requests.append(aid)
                        a = outer.accounts.get(aid)
                        if a is None:
                            return self._send(404)
                        want = "demo" if m.group(2) == "worker" else "tournament"
                        if a["kind"] != want or not a["enabled"]:
                            return self._send(403)
                        outer.worker_tokens = {t: i for t, i in outer.worker_tokens.items() if i != aid}
                        tok = f"bsw_worker-{aid}-{len(outer.token_requests)}"
                        outer.worker_tokens[tok] = aid
                        return self._send(200, {"token": tok})
                    aid, what = self._account()
                    if what is False:
                        return self._send(401)
                    if what == "status":
                        outer.statuses.setdefault(aid, []).append(body)
                        return self._send(200, {"ok": True})
                    return self._send(404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def add(self, aid, session, kind="demo", enabled=True, **values):
        with self.lock:
            self.accounts[aid] = {"kind": kind, "enabled": enabled, "session": session, "values": values}

    def set(self, aid, **kw):
        with self.lock:
            self.accounts[aid].update(kw)

    def delete(self, aid):
        with self.lock:
            del self.accounts[aid]
            self.worker_tokens = {t: i for t, i in self.worker_tokens.items() if i != aid}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class SharedSource:
    """One recorder for every worker: each worker keeps its own channel list and watermark."""

    def __init__(self, rows):
        self.rows = rows
        self.chats = set()
        self.fail = False

    def allowed(self, sig):
        return sig.chat_id in self.chats

    def set_channels(self, channels):
        self.chats = set(channels)

    def max_id(self):
        return max((r.id for r in self.rows), default=0)

    def fetch_after(self, last_id):
        if self.fail:
            # built at run time, so the traceback's source line cannot contain it
            raise RuntimeError("recorder exploded " + str.join("-", ("secret", "in", "message")))
        return [r for r in list(self.rows) if r.id > last_id]

    def labels(self):
        return {}


@pytest.fixture
def mdash():
    d = MultiDash()
    yield d
    d.close()


@pytest.fixture
def ssettings(tmp_path, mdash):
    s = Settings(root=str(tmp_path), signals_db=str(tmp_path / "signals.db"))
    s.apply({"settings_source": "dashboard", "bot_mode": "supervisor", "dashboard_url": mdash.url})
    s.poll_s = s.dashboard_poll_s = s.dashboard_status_s = s.supervisor_poll_s = 0.05
    s.worker_restart_min_s, s.worker_restart_max_s = 0.2, 1.0
    os.makedirs(os.path.join(s.root, "secrets"), exist_ok=True)
    with open(s.supervisor_token_path, "w") as f:
        f.write(SUP_TOKEN)
    return s


class Rig:
    """A Supervisor wired to fakes: per-account fake PO servers and clocks, one shared recorder."""

    def __init__(self, settings, results=None, auto_close=None):
        self.settings = settings
        self.rows = []
        self.sources = {}
        self.servers = {}
        self.clocks = {}
        self.results = results or {}
        self.auto_close = auto_close or {}
        self.sup = supervisor.Supervisor(settings, dash.SupervisorClient(settings.dashboard_url, SUP_TOKEN),
                                         connect_for=self.connect_for, source_for=self.source_for,
                                         clock_for=self.clock_for)

    def clock_for(self, aid):
        return self.clocks.setdefault(aid, FakeClock(T0 + 60))

    def server(self, aid):
        if aid not in self.servers:
            self.servers[aid] = FakePOServer(results=list(self.results.get(aid, [])),
                                             auto_close=self.auto_close.get(aid, True))
            self.servers[aid].clock = self.clock_for(aid)
        return self.servers[aid]

    def connect_for(self, aid):
        return self.server(aid).connect

    def source_for(self, s):
        src = SharedSource(self.rows)
        self.sources[s.dashboard_account_id] = src
        return src

    def db(self, aid):
        d = self.settings.data_dir if aid == self.settings.legacy_account_id else \
            os.path.join(self.settings.data_dir, "accounts", str(aid))
        return os.path.join(d, "po_demo.db")

    def q(self, aid, sql, args=()):
        con = sqlite3.connect(f"file:{self.db(aid)}?mode=ro", uri=True)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def watermarked(self, aid):
        try:
            return bool(self.q(aid, "SELECT v FROM meta WHERE k='last_signal_id'"))
        except sqlite3.Error:
            return False

    def signal(self, sid, direction="CALL"):
        # timeless (PocketSignals style): entry on the next 5-minute mark of each worker's own clock; the stated
        # time only keeps the signals apart for the same-trade check
        self.rows.append(make_signal(sid=sid, chat=MAGIC, direction=direction, entry=sid,
                                     flags=["entry_aligned_5min"]))


async def until(pred, timeout=8.0):
    for _ in range(int(timeout / 0.02)):
        if pred():
            return True
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached in time")


def ladders(rig, aid):
    return rig.q(aid, "SELECT id, signal_id, status, final_level, pnl, account_id FROM ladders ORDER BY id")


# ---------- planning ----------

def test_plan_refuses_real_off_sessionless_and_duplicate_sessions(ssettings):
    sup = supervisor.Supervisor(ssettings, client=None)
    rows = [{"id": 7, "kind": "demo", "enabled": True, "has_session": True, "session_fingerprint": fp("s7")},
            {"id": 8, "kind": "demo", "enabled": True, "has_session": True, "session_fingerprint": fp("s8")},
            {"id": 9, "kind": "real", "enabled": True, "has_session": True, "session_fingerprint": fp("s9")},
            {"id": 10, "kind": "demo", "enabled": False, "has_session": True, "session_fingerprint": fp("s10")},
            {"id": 11, "kind": "demo", "enabled": True, "has_session": True, "session_fingerprint": fp("s7")},
            {"id": 12, "kind": "demo", "enabled": True, "has_session": False, "session_fingerprint": None}]
    plan = sup.plan(rows)
    assert {a for a, (_, why) in plan.items() if why is None} == {7, 8}
    assert "REAL" in plan[9][1] and "switched off" in plan[10][1] and "no session" in plan[12][1]
    assert "same session as account 7" in plan[11][1]
    # a running worker keeps its session even against a lower account id
    sup.workers[11] = supervisor.WorkerControl(11, fp("s7"), 0.0)
    plan = sup.plan(rows)
    assert plan[11][1] is None and "same session as account 11" in plan[7][1]


def test_legacy_account_keeps_its_data_dir_and_session_file(ssettings):
    with open(ssettings.secret_path, "w") as f:
        f.write(frame("legacy-file-session"))
    one = supervisor.worker_settings(ssettings, 1)
    seven = supervisor.worker_settings(ssettings, 7)
    assert one.data_dir == os.path.join(ssettings.root, "data") and one.account_id == 1
    assert seven.data_dir == os.path.join(ssettings.root, "data", "accounts", "7") and seven.account_id == 7
    assert seven.halt_path != one.halt_path and seven.db_path != one.db_path
    sup = supervisor.Supervisor(ssettings, client=None)
    plan = sup.plan([{"id": 1, "kind": "demo", "enabled": True, "has_session": True,
                      "session_fingerprint": fp("whatever the dashboard holds")}])
    assert plan[1] == (fp("legacy-file-session"), None)
    ssettings.session_source = "dashboard"
    assert sup.plan([{"id": 1, "kind": "demo", "enabled": True, "has_session": True,
                      "session_fingerprint": fp("d")}])[1] == (fp("d"), None)


def test_single_account_mode_is_unchanged(tmp_path, monkeypatch):
    s = Settings()
    assert (s.bot_mode, s.legacy_account_id, s.session_source, s.data_dir) == ("single", 1, "file", "/opt/po-demo/data")
    assert (s.daily_loss_stop, s.daily_profit_target, s.account_id) == (None, None, 1)
    # dashboard single mode: the daily limits saved in the dashboard are not taken (the bot runs as before)
    s.settings_source, s.dashboard_account_id = "dashboard", 1
    sync = dash.Sync(s, None, str(tmp_path / "c.json"))
    sync.current = dash.parse_config(payload(account_id=1, values={"daily_loss_stop": 5.0}), 1)
    assert sync.settings().daily_loss_stop is None
    s.bot_mode = "supervisor"
    assert sync.settings().daily_loss_stop == 5.0


def test_supervisor_mode_needs_dashboard_settings(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(json.dumps({"bot_mode": "supervisor"}))
    monkeypatch.setenv("PO_DEMO_ROOT", str(tmp_path))
    assert botmod.main(["check"]) == 2
    (tmp_path / "config.json").write_text(json.dumps({"bot_mode": "workers", "settings_source": "dashboard"}))
    assert botmod.main(["check"]) == 2


def test_supervisor_check_prints_the_plan_without_secrets(ssettings, mdash, monkeypatch, capsys):
    mdash.add(7, "check-session-7")
    mdash.add(9, "check-session-9", kind="real")
    with open(os.path.join(ssettings.root, "config.json"), "w") as f:
        json.dump({"settings_source": "dashboard", "bot_mode": "supervisor", "dashboard_url": mdash.url}, f)
    monkeypatch.setenv("PO_DEMO_ROOT", ssettings.root)
    assert botmod.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "account 7: would run" in out and "account 9: not run: REAL" in out
    assert "check-session" not in out and fp("check-session-7") not in out and SUP_TOKEN not in out


def test_refused_supervisor_token_exits_4(ssettings, mdash):
    with open(ssettings.supervisor_token_path, "w") as f:
        f.write("bss_wrong")
    assert run(supervisor.amain_supervisor(ssettings)) == 4
    os.unlink(ssettings.supervisor_token_path)
    assert run(supervisor.amain_supervisor(ssettings)) == 4


# ---------- the supervisor running workers ----------

def test_two_accounts_trade_the_same_signal_in_separate_ladders(ssettings, mdash, caplog):
    caplog.set_level(logging.DEBUG)
    mdash.add(7, "session-seven-SECRET")
    mdash.add(8, "session-eight-SECRET")
    mdash.add(9, "session-nine-SECRET", kind="real")
    mdash.add(10, "session-ten-SECRET", enabled=False)
    mdash.add(11, "session-seven-SECRET")      # the same session as 7: one socket per session
    rig = Rig(ssettings, results={7: ["win"], 8: ["loss", "win"]})

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: rig.watermarked(7) and rig.watermarked(8))
        assert set(rig.sup.workers) == {7, 8}
        rig.signal(1)
        await until(lambda: [x[2] for x in ladders(rig, 7)] == ["won"] and [x[2] for x in ladders(rig, 8)] == ["won"])
        await until(lambda: mdash.statuses.get(7) and mdash.statuses[7][-1]["daily_pnl"] == 0.85)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    l7, l8 = ladders(rig, 7), ladders(rig, 8)
    assert (l7[0][1], l7[0][3], l7[0][5]) == (1, 0, 7) and (l8[0][1], l8[0][3], l8[0][5]) == (1, 1, 8)
    assert len(rig.servers[7].orders) == 1 and len(rig.servers[8].orders) == 2
    assert all(o["isDemo"] == 1 for s in rig.servers.values() for o in s.orders)
    assert sorted(set(mdash.token_requests)) == [7, 8]          # never 9 (REAL), 10 (off) or 11 (same session)
    assert 9 not in mdash.session_fetches and 11 not in mdash.session_fetches
    assert not os.path.exists(rig.db(11)) and not os.path.exists(rig.db(9))
    assert mdash.statuses[8][-1]["connected"] in (True, False) and mdash.statuses[7][-1]["state"] == "running"
    # each account's signal row is its own: the same recorder signal is seen once per account
    assert rig.q(7, "SELECT signal_id, status FROM signals_seen") == [(1, "scheduled")]
    assert rig.q(8, "SELECT signal_id, status FROM signals_seen") == [(1, "scheduled")]
    assert "same session as account 7" in caplog.text and "REAL account" in caplog.text
    # the dashboard sessions never reached the disk or the logs
    for secret in ("session-seven-SECRET", "session-eight-SECRET", SUP_TOKEN, "bsw_worker-"):
        assert secret not in caplog.text, secret
    for root, _, files in os.walk(ssettings.root):
        for name in files:
            with open(os.path.join(root, name), "rb") as f:
                data = f.read()
            for secret in (b"session-seven-SECRET", b"session-eight-SECRET", b"bsw_worker-"):
                assert secret not in data, (name, secret)


def test_switched_off_account_stops_only_after_its_running_ladder(ssettings, mdash):
    mdash.add(7, "s7")
    mdash.add(8, "s8")
    rig = Rig(ssettings, results={7: ["win", "win"]}, auto_close={8: False})

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: rig.watermarked(7) and rig.watermarked(8))
        rig.signal(1)
        await until(lambda: len(rig.servers[8].orders) == 1)    # account 8's first order is open
        mdash.set(8, enabled=False)
        await until(lambda: rig.sup.workers[8].drain_reason is not None)
        rig.signal(2, direction="PUT")                          # 8 starts nothing new; 7 is not affected
        await until(lambda: len(ladders(rig, 7)) == 2 and ladders(rig, 7)[1][2] == "won")
        await asyncio.sleep(0.3)
        assert 8 in rig.sup.workers and not rig.sup.workers[8].task.done()
        assert [x[2] for x in ladders(rig, 8)] == ["running"]
        await until(lambda: mdash.statuses[8][-1]["state"] == "stopping")   # the Live page sees it stopping
        ws = rig.servers[8].sockets[-1]
        rig.servers[8].clock.t += 301
        rig.servers[8].close_deal(ws, "D1", "call", 1.0, "win")
        await until(lambda: 8 not in rig.sup.workers)
        assert 7 in rig.sup.workers
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert [x[2] for x in ladders(rig, 8)] == ["won"]
    assert rig.q(8, "SELECT signal_id, status FROM signals_seen ORDER BY signal_id") == [(1, "scheduled"),
                                                                                         (2, "paused")]
    assert len(rig.servers[8].orders) == 1 and rig.servers[8].sockets[-1].closed


def test_deleted_account_lets_its_running_ladder_end_then_stops(ssettings, mdash):
    mdash.add(8, "s8")
    rig = Rig(ssettings, auto_close={8: False})

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: rig.watermarked(8))
        rig.signal(1)
        await until(lambda: len(rig.servers[8].orders) == 1)
        mdash.delete(8)                                         # its token is gone with it
        await until(lambda: rig.sup.workers[8].drain_reason == "account deleted from the dashboard")
        rig.signal(2, direction="PUT")
        await asyncio.sleep(0.3)
        assert not rig.sup.workers[8].task.done()
        rig.servers[8].clock.t += 301
        rig.servers[8].close_deal(rig.servers[8].sockets[-1], "D1", "call", 1.0, "win")
        await until(lambda: 8 not in rig.sup.workers)
        await asyncio.sleep(0.2)
        assert 8 not in rig.sup.workers and mdash.token_requests.count(8) == 1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert [x[2] for x in ladders(rig, 8)] == ["won"]
    assert rig.q(8, "SELECT signal_id, status FROM signals_seen ORDER BY signal_id") == [(1, "scheduled"),
                                                                                         (2, "paused")]


def test_crashed_worker_is_restarted_with_back_off(ssettings, mdash, caplog):
    mdash.add(7, "s7")
    mdash.add(8, "s8")
    rig = Rig(ssettings)

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: rig.watermarked(7) and rig.watermarked(8))
        first = rig.sup.workers[8]
        rig.sources[8].fail = True
        await until(lambda: rig.sup.backoff.get(8, (0, 0))[0] == 1)
        assert 8 not in rig.sup.workers or rig.sup.workers[8] is not first
        rig.sources[8].fail = False
        await until(lambda: 8 in rig.sup.workers and rig.sup.workers[8] is not first)
        assert rig.sup.workers[7] is not None and not rig.sup.workers[7].task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert mdash.token_requests.count(8) == 2 and mdash.token_requests.count(7) == 1
    assert "worker crashed (RuntimeError); restart in 0 s" in caplog.text
    assert "secret-in-message" not in caplog.text     # exception texts are not logged, only the code lines


def test_refused_session_is_not_restarted_until_it_changes(ssettings, mdash):
    mdash.add(8, "refused-session")
    rig = Rig(ssettings)
    server = rig.server(8)
    orig = server.on_client

    async def refuse(ws, m):
        if m.startswith('42["auth"') and rig.servers_refuse:
            ws.push_event("NotAuthorized", {})
            return
        await orig(ws, m)
    server.on_client = refuse
    rig.servers_refuse = True
    ssettings.ready_timeout_s = 1.0

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: 8 in rig.sup.refused, timeout=10)
        await asyncio.sleep(0.4)
        assert mdash.token_requests.count(8) == 1 and 8 not in rig.sup.workers
        rig.servers_refuse = False
        mdash.set(8, session="fresh-session")
        await until(lambda: 8 in rig.sup.workers and rig.watermarked(8))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert mdash.token_requests.count(8) == 2


def test_new_session_for_a_running_account_restarts_its_worker(ssettings, mdash):
    mdash.add(7, "old-session")
    rig = Rig(ssettings)

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: rig.watermarked(7))
        first = rig.sup.workers[7]
        mdash.set(7, session="new-session")
        await until(lambda: 7 in rig.sup.workers and rig.sup.workers[7] is not first)
        assert rig.sup.workers[7].fingerprint == fp("new-session") and first.task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())


def test_one_account_halting_leaves_the_other_trading(ssettings, mdash):
    mdash.add(7, "s7")
    mdash.add(8, "s8")
    rig = Rig(ssettings, results={7: ["win", "win"]})
    rig.server(8).deal_is_demo = 0      # account 8's close says isDemo 0: its demo guard halts it

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: rig.watermarked(7) and rig.watermarked(8))
        rig.signal(1)
        await until(lambda: os.path.exists(supervisor.worker_settings(ssettings, 8).halt_path))
        rig.signal(2, direction="PUT")
        await until(lambda: [x[2] for x in ladders(rig, 7)] == ["won", "won"])
        await until(lambda: mdash.statuses.get(8) and mdash.statuses[8][-1]["state"] == "halted")
        assert not rig.sup.workers[8].task.done() and not rig.sup.workers[7].task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert not os.path.exists(supervisor.worker_settings(ssettings, 7).halt_path)


# ---------- daily loss stop and profit target ----------

def test_daily_loss_stop_blocks_new_ladders_until_the_next_utc_day(ssettings, mdash):
    mdash.add(7, "s7")
    mdash.add(8, "s8", max_level=1, daily_loss_stop=3.0)    # a full loss at 85%: 1 + 2.18 = 3.18
    rig = Rig(ssettings, results={7: ["win"] * 4, 8: ["loss", "loss", "win"]})

    async def go():
        task = asyncio.create_task(rig.sup.run())
        await until(lambda: rig.watermarked(7) and rig.watermarked(8))
        rig.signal(1)
        await until(lambda: [x[2] for x in ladders(rig, 8)] == ["full_loss"] and len(ladders(rig, 7)) == 1)
        await until(lambda: mdash.statuses.get(8) and mdash.statuses[8][-1]["daily_stop"] == "loss_stop")
        assert mdash.statuses[8][-1]["daily_pnl"] == -3.18 and mdash.statuses[8][-1]["state"] == "paused"
        rig.signal(2, direction="PUT")
        await until(lambda: len(ladders(rig, 7)) == 2)
        await until(lambda: rig.q(8, "SELECT status FROM signals_seen WHERE signal_id=2") == [("daily_stop",)])
        # the next UTC day starts clean
        clk = rig.clocks[8]
        clk.t = (clk.t // 86_400 + 1) * 86_400 + 30
        rig.signal(3)
        await until(lambda: len(ladders(rig, 8)) == 2 and ladders(rig, 8)[1][2] == "won")
        await until(lambda: [x[2] for x in ladders(rig, 7)] == ["won", "won", "won"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert [x[2] for x in ladders(rig, 7)] == ["won", "won", "won"]


def test_running_ladders_finish_when_a_daily_stop_is_hit(settings, guard):
    """Two ladders run side by side; one ends in a full loss that hits the loss stop, the other still places its
    next level and finishes. New signals are refused from then on."""
    settings.daily_loss_stop, settings.max_level = 1.0, 1

    async def go():
        server = FakePOServer(auto_close=False)
        b = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        assert b.handle_signal(make_signal()) == "scheduled"
        assert b.handle_signal(make_signal(sid=2, asset="USDPKR")) == "scheduled"
        await until(lambda: len(server.orders) == 2)
        ws = server.sockets[-1]
        server.clock.t += 301
        server.close_deal(ws, "D1", "call", 1.0, "loss")        # ladder 1, level 0 lost
        await until(lambda: len(server.orders) == 3)
        server.close_deal(ws, "D2", "call", 1.0, "loss")        # ladder 2, level 0 lost
        await until(lambda: len(server.orders) == 4)
        server.close_deal(ws, "D3", "call", 2.18, "loss")       # ladder 1, level 1 lost: full loss, -3.18
        await until(lambda: b.s.ladder(1)["status"] == "full_loss")
        assert b.stop_reason()[0] == "daily_stop" and b.status_body()["daily_stop"] == "loss_stop"
        assert b.handle_signal(make_signal(sid=3, direction="PUT", entry=int(b.clock.now()) + 120)) == "daily_stop"
        assert b.s.ladder(2)["status"] == "running"
        server.close_deal(ws, "D4", "call", 2.18, "win")        # ladder 2 still finishes
        await asyncio.gather(*list(b.tasks))
        return b

    b = run(go())
    assert [(x["status"], x["pnl"]) for x in b.s.db.execute("SELECT status, pnl FROM ladders ORDER BY id")] == \
        [("full_loss", -3.18), ("won", 0.85)]
    assert b.s.signal(3)["status"] == "daily_stop" and b.s.realised_pnl(0, 1e12) == -2.33


def test_daily_profit_target_and_status(settings, guard):
    async def go():
        settings.daily_profit_target = 0.80
        b = await make_bot(settings, FakePOServer(results=["win", "win"]), guard, clock=FakeClock(T0 + 60))
        assert b.status_body()["daily_stop"] is None and b.state() == "running"
        assert b.handle_signal(make_signal()) == "scheduled"
        await asyncio.gather(*list(b.tasks))
        body = b.status_body()
        assert (body["daily_pnl"], body["daily_stop"], body["state"]) == (0.85, "profit_target", "paused")
        assert b.handle_signal(make_signal(sid=2, direction="PUT", entry=int(b.clock.now()) + 120)) == "daily_stop"
        assert b.s.signal(2)["ladder_id"] is None
        return b

    run(go())


def test_daily_limits_off_change_nothing(settings, guard):
    async def go():
        b = await make_bot(settings, FakePOServer(results=["loss"] * 8 + ["win"]), guard, clock=FakeClock(T0 + 60))
        b.handle_signal(make_signal())
        await asyncio.gather(*list(b.tasks))
        assert b.stop_reason() is None and b.state() == "running"
        assert b.handle_signal(make_signal(sid=2, direction="PUT", entry=int(b.clock.now()) + 60)) == "scheduled"
        b.tasks and await asyncio.gather(*list(b.tasks))

    run(go())


# ---------- per-account data and the migration ----------

OLD_SCHEMA = """
CREATE TABLE signals_seen(signal_id INTEGER PRIMARY KEY, chat_id TEXT, channel TEXT, asset_raw TEXT, asset TEXT,
  source TEXT, po_asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, mg_entries TEXT,
  status TEXT, ladder_id INTEGER, seen_utc REAL, note TEXT);
CREATE TABLE ladders(id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER UNIQUE, chat_id TEXT, channel TEXT,
  asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, seen_utc REAL, status TEXT,
  final_level INTEGER, pnl REAL DEFAULT 0, payout_pct REAL, created_utc REAL, started_utc REAL, ended_utc REAL,
  note TEXT);
CREATE TABLE orders(id INTEGER PRIMARY KEY AUTOINCREMENT, ladder_id INTEGER NOT NULL, level INTEGER NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0, stake REAL, payout_pct REAL, request_id TEXT UNIQUE, deal_id TEXT, status TEXT,
  open_utc REAL, expected_close_utc REAL, close_utc REAL, result TEXT, pnl REAL, raw_profit REAL,
  balance_before REAL, note TEXT, UNIQUE(ladder_id, level, attempt));
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
INSERT INTO ladders(signal_id, asset, status, pnl) VALUES (1, 'EURUSD_otc', 'won', 0.85), (2, 'X', 'running', 0);
INSERT INTO orders(ladder_id, level, request_id, status, pnl) VALUES (1, 0, 'r1', 'settled', 0.85);
INSERT INTO signals_seen(signal_id, status, ladder_id) VALUES (1, 'scheduled', 1), (3, 'late', NULL);
INSERT INTO meta VALUES ('last_signal_id', '3');
"""


def _counts(path):
    con = sqlite3.connect(path)
    try:
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("ladders", "orders",
                                                                                   "signals_seen", "meta")}
    finally:
        con.close()


def test_old_database_is_migrated_once_and_rows_become_account_1(tmp_path):
    p = str(tmp_path / "old.db")
    con = sqlite3.connect(p)
    con.executescript(OLD_SCHEMA)
    con.close()
    before = _counts(p)
    s = Store(p)
    assert sorted(s.migrated) == ["ladders", "orders", "signals_seen"]
    for t in ("ladders", "orders", "signals_seen"):
        assert {r[0] for r in s.db.execute(f"SELECT DISTINCT account_id FROM {t}")} == {1}
    assert s.meta("account_id") == "1" and s.meta("last_signal_id") == "3"
    lid = s.new_ladder(signal_id=9, asset="EURUSD_otc", direction="CALL", status="scheduled")
    assert s.ladder(lid)["account_id"] == 1
    s.db.close()
    after = _counts(p)
    assert after == {**before, "ladders": before["ladders"] + 1, "meta": before["meta"] + 1}
    s2 = Store(p)
    assert s2.migrated == [] and _counts(p) == after
    s2.db.close()


def test_a_database_of_another_account_is_refused(tmp_path):
    p = str(tmp_path / "acc7.db")
    s = Store(p, account_id=7)
    s.add_signal(signal_id=1, status="late")
    s.db.close()
    with pytest.raises(ForeignDatabase):
        Store(p, account_id=8)
    with pytest.raises(ForeignDatabase):
        Store(p)
    assert Store(p, account_id=7).signal(1)["account_id"] == 7
    with pytest.raises(ValueError):
        Store(str(tmp_path / "x.db"), account_id=0)


@pytest.mark.skipif(not os.environ.get("PO_DEMO_LIVE_COPY"), reason="set PO_DEMO_LIVE_COPY to a .backup copy")
def test_migration_on_a_copy_of_the_live_database(tmp_path):
    """Run with PO_DEMO_LIVE_COPY=<a sqlite3 .backup copy of /opt/po-demo/data/po_demo.db>; works on a further copy
    in tmp_path, so even the backup is never changed."""
    p = str(tmp_path / "po_demo.db")
    shutil.copyfile(os.environ["PO_DEMO_LIVE_COPY"], p)
    before = _counts(p)
    con = sqlite3.connect(p)
    sums = con.execute("SELECT COALESCE(SUM(pnl), 0), COUNT(DISTINCT status) FROM ladders").fetchone()
    con.close()
    s = Store(p, account_id=1)
    assert s.migrated or s.meta("account_id") == "1"
    s.db.close()
    after = _counts(p)
    assert {k: after[k] for k in ("ladders", "orders", "signals_seen")} == \
        {k: before[k] for k in ("ladders", "orders", "signals_seen")}
    con = sqlite3.connect(p)
    for t in ("ladders", "orders", "signals_seen"):
        assert {r[0] for r in con.execute(f"SELECT DISTINCT account_id FROM {t}")} <= {1}
    assert con.execute("SELECT COALESCE(SUM(pnl), 0), COUNT(DISTINCT status) FROM ladders").fetchone() == sums
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()
    Store(p, account_id=1).db.close()
    assert _counts(p) == after
    print(f"live copy: {before} -> {after}")


def test_session_fingerprint_matches_the_dashboard_formula():
    import hashlib
    assert guard.session_fingerprint(FAKE_AUTH) == hashlib.sha256(b"fake-session-for-tests").hexdigest()
    with pytest.raises(guard.GuardError):
        guard.session_fingerprint('42["auth",{"isDemo":1}]')
