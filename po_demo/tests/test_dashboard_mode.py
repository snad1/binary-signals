"""Epic 8 phase A: dashboard mode against a fake dashboard (a real HTTP server on 127.0.0.1) and the fake Pocket
Option server. File mode stays exactly as before; the dashboard's money settings and channels apply to new ladders
only; pause, stop-after-current and clear-HALT; the last good config is cached and used when the dashboard is down;
invalid or REAL configs are refused; status reports reach the dashboard. No network beyond 127.0.0.1."""
import asyncio
import dataclasses
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FAKE_AUTH, T0, FakeClock, FakePOServer, FakeSource, make_bot, make_signal, run
from po_demo import bot as botmod
from po_demo import dashboard as dash
from po_demo import mg, money_rules
from po_demo.config import DEFAULT_CHANNELS, Settings
from po_demo.guard import DemoGuard, GuardError

ACC = 7
TOKEN = "bsb_test-token-never-logged"


def payload(version="aaaa000000000001", kind="demo", enabled=True, channels=None, values=None, money_version=1,
            new_ladders="allowed", stop=False, halt_clear=None, control_version=0, account_id=ACC):
    return {
        "schema": 1, "version": version,
        "account": {"id": account_id, "kind": kind, "enabled": enabled, "label": "Demo"},
        "channels": {"1940077808": "Magic Trader"} if channels is None else channels,
        "money": {"version": money_version, "values": {**money_rules.DEFAULTS, **(values or {})}},
        "controls": {"version": control_version, "new_ladders": new_ladders, "stop_after_current": stop,
                     "halt_clear": halt_clear},
    }


class FakeDashboard:
    """The internal bot API as the bot sees it: GET config (with ETag/304) and POST status."""

    def __init__(self):
        self.payload = payload()
        self.raw = None          # bytes to answer instead of the payload (invalid JSON tests)
        self.code = 200
        self.requests = []
        self.statuses = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", headers=()):
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append(("GET", self.path, dict(self.headers)))
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self._send(401)
                if outer.code != 200:
                    return self._send(outer.code)
                etag = f'"{outer.payload.get("version")}"'
                if self.headers.get("If-None-Match") == etag:
                    return self._send(304, headers=[("ETag", etag)])
                body = outer.raw if outer.raw is not None else json.dumps(outer.payload).encode()
                self._send(200, body, [("Content-Type", "application/json"), ("ETag", etag)])

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                outer.requests.append(("POST", self.path, dict(self.headers)))
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self._send(401)
                outer.statuses.append(body)
                self._send(200, b'{"ok": true}', [("Content-Type", "application/json")])

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake_dash():
    d = FakeDashboard()
    yield d
    d.close()


@pytest.fixture
def dsettings(settings, fake_dash):
    """Dashboard-mode settings in the temp root, with the token file in place."""
    settings.settings_source = "dashboard"
    settings.dashboard_url = fake_dash.url
    settings.dashboard_account_id = ACC
    os.makedirs(os.path.dirname(settings.dashboard_token_path), exist_ok=True)
    with open(settings.dashboard_token_path, "w") as f:
        f.write(TOKEN + "\n")
    return settings


def dead_url():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


# ---------- file mode: unchanged ----------

def test_fixed_in_code_values_are_settings_with_todays_defaults():
    s = Settings()
    assert (s.base_stake, s.expiry_s, s.max_level, s.min_payout_pct) == (1.0, 300, 7, 60.0)
    assert s.max_level == mg.MAX_LEVEL
    assert {k: money_rules.DEFAULTS[k] for k in ("base_stake", "expiry_s", "max_level", "min_payout_pct")} == \
        {"base_stake": 1.0, "expiry_s": 300, "max_level": 7, "min_payout_pct": 60.0}
    assert s.settings_source == "file"


def test_file_mode_config_json_loads_exactly_as_before(tmp_path, monkeypatch):
    live_like = {"channels": {"1940077808": "Magic Trader", "1385109737": "PocketSignals"},
                 "min_entry_payout_pct": 70, "max_ladder_cost": 100000, "exposure_cap": 100000,
                 "hold_below_pct": 70, "hold_max_s": 86400, "signals_db": "/x/signals.db",
                 # keys the bot has never read from config.json stay ignored in file mode
                 "base_stake": 5, "expiry_s": 60, "max_level": 2, "min_payout_pct": 90}
    (tmp_path / "config.json").write_text(json.dumps(live_like))
    monkeypatch.setenv("PO_DEMO_ROOT", str(tmp_path))
    s = Settings.from_env()
    expected = dataclasses.replace(Settings(), root=str(tmp_path), signals_db="/x/signals.db",
                                   channels={"1940077808": "Magic Trader", "1385109737": "PocketSignals"},
                                   min_entry_payout_pct=70.0, max_ladder_cost=100000.0, exposure_cap=100000.0,
                                   hold_below_pct=70.0, hold_max_s=86400.0)
    assert s == expected
    assert (s.base_stake, s.expiry_s, s.max_level, s.min_payout_pct) == (1.0, 300, 7, 60.0)


def test_file_mode_check_never_calls_the_dashboard(settings, monkeypatch, capsys):
    os.makedirs(os.path.dirname(settings.secret_path), exist_ok=True)
    with open(settings.secret_path, "w") as f:
        f.write(FAKE_AUTH)
    monkeypatch.setenv("PO_DEMO_ROOT", settings.root)
    monkeypatch.setattr(dash.Sync, "from_settings", classmethod(lambda cls, s: pytest.fail("dashboard used")))
    assert botmod.main(["check"]) == 0
    assert "preflight ok" in capsys.readouterr().out


def test_unknown_settings_source_refuses_to_start(settings, monkeypatch):
    with open(os.path.join(settings.root, "config.json"), "w") as f:
        json.dump({"settings_source": "dashbaord"}, f)
    monkeypatch.setenv("PO_DEMO_ROOT", settings.root)
    assert botmod.main(["check"]) == 2


# ---------- pulling the config ----------

def test_pulls_config_caches_it_and_uses_etag(dsettings, fake_dash):
    fake_dash.payload = payload(channels={"1385109737": "PocketSignals"},
                                values={"base_stake": 2.0, "expiry_s": 60, "max_level": 3, "min_payout_pct": 65.0,
                                        "min_entry_payout_pct": 75.0, "exposure_cap": 300.0})
    sync = dash.Sync.from_settings(dsettings)
    assert sync.refresh() is True and sync.source == "dashboard"
    s = sync.settings()
    assert (s.base_stake, s.expiry_s, s.max_level, s.min_payout_pct, s.min_entry_payout_pct) == (2.0, 60, 3, 65.0,
                                                                                                  75.0)
    assert (s.exposure_cap, s.max_ladder_cost, s.hold_max_s) == (300.0, money_rules.OFF_VALUE, 86400.0)
    assert s.channels == {"1385109737": "PocketSignals"}
    assert dsettings.base_stake == 1.0 and dsettings.channels == DEFAULT_CHANNELS   # the base is never mutated
    with open(dsettings.dashboard_cache_path) as f:
        assert json.load(f) == fake_dash.payload
    assert not [n for n in os.listdir(dsettings.data_dir) if n.startswith(".dashboard_config.")]
    method, path, headers = fake_dash.requests[0]
    assert (method, path) == ("GET", f"/internal/bot/accounts/{ACC}/config")
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert sync.refresh() is False and sync.source == "dashboard"
    assert fake_dash.requests[-1][2]["If-None-Match"] == '"aaaa000000000001"'


@pytest.mark.parametrize("bad", [
    payload(values={"base_stake": 0.5}),                                  # under PO's smallest stake
    payload(values={"expiry_s": 45}),
    payload(values={"min_entry_payout_pct": 50.0}),                       # under the floor
    payload(values={"max_level": 11}),
    {**payload(), "controls": None},                                      # partial
    {k: v for k, v in payload().items() if k != "money"},
    payload(account_id=8),                                                # someone else's config
    payload(channels={"-1001940077808": "raw id"}),
    payload(version="NOT-HEX"),
    {**payload(), "money": {"version": 2, "values": {**money_rules.DEFAULTS, "surprise": 1}}},
    {**payload(), "schema": 2},
])
def test_invalid_config_is_refused_and_the_last_good_one_kept(dsettings, fake_dash, bad):
    sync = dash.Sync.from_settings(dsettings)
    assert sync.refresh() is True
    good = sync.current
    version = bad.get("version")
    fake_dash.payload = {**bad, "version": "bbbb000000000002" if version == "aaaa000000000001" else version}
    assert sync.refresh() is False
    assert sync.current is good and "refused" in sync.last_error
    assert sync.settings().base_stake == 1.0
    with open(dsettings.dashboard_cache_path) as f:
        assert json.load(f)["version"] == good.version


def test_invalid_json_and_http_errors_keep_the_last_good_config(dsettings, fake_dash):
    sync = dash.Sync.from_settings(dsettings)
    assert sync.refresh() is True
    fake_dash.payload = payload(version="cccc000000000003")
    fake_dash.raw = b"{not json"
    assert sync.refresh() is False and sync.source == "cache" and "invalid JSON" in sync.last_error
    fake_dash.raw, fake_dash.code = None, 500
    assert sync.refresh() is False and "500" in sync.last_error
    assert sync.current.version == "aaaa000000000001"


def test_real_account_config_is_refused(dsettings, fake_dash):
    fake_dash.payload = payload(kind="real", values={"base_stake": 50.0})
    sync = dash.Sync.from_settings(dsettings)
    assert sync.refresh() is False
    assert sync.current is None and sync.real_refused is True and "REAL" in sync.last_error
    assert sync.settings() == dsettings          # config.json, never the REAL account's money settings
    assert not os.path.exists(dsettings.dashboard_cache_path)


def test_unreachable_dashboard_uses_the_cache(dsettings, fake_dash):
    fake_dash.payload = payload(values={"base_stake": 3.0})
    assert dash.Sync.from_settings(dsettings).refresh() is True
    dsettings.dashboard_url = dead_url()
    sync = dash.Sync.from_settings(dsettings)
    assert sync.load_cache() is not None and sync.source == "cache"
    assert sync.refresh() is False and "unreachable" in sync.last_error
    assert sync.source == "cache" and sync.settings().base_stake == 3.0


def test_unreachable_dashboard_without_cache_runs_on_config_json(dsettings):
    dsettings.dashboard_url = dead_url()
    sync = dash.Sync.from_settings(dsettings)
    assert sync.load_cache() is None
    assert sync.refresh() is False
    assert sync.source == "file" and sync.settings() == dsettings and sync.controls() == dash.Controls()


def test_corrupt_or_foreign_cache_is_ignored(dsettings):
    os.makedirs(dsettings.data_dir, exist_ok=True)
    with open(dsettings.dashboard_cache_path, "w") as f:
        f.write("{half a file")
    assert dash.load_cache(dsettings.dashboard_cache_path, ACC) is None
    dash.save_cache(dsettings.dashboard_cache_path, payload(account_id=99))
    assert dash.load_cache(dsettings.dashboard_cache_path, ACC) is None
    dash.save_cache(dsettings.dashboard_cache_path, payload(values={"base_stake": 0.1}))
    assert dash.load_cache(dsettings.dashboard_cache_path, ACC) is None


def test_missing_token_file_falls_back(settings):
    settings.settings_source, settings.dashboard_account_id = "dashboard", ACC
    sync = dash.Sync.from_settings(settings)
    assert sync.client is None and sync.refresh() is False and sync.last_error == "no dashboard token file"


def test_url_rules_and_the_token_is_never_logged(dsettings, fake_dash, caplog):
    for bad in ("http://10.0.0.5:9502", "ftp://127.0.0.1", "http://binary.snadstudio.com"):
        with pytest.raises(ValueError):
            dash.check_url(bad)
    assert dash.check_url("https://dash.example") == "https://dash.example"
    caplog.set_level(logging.DEBUG)
    sync = dash.Sync.from_settings(dsettings)
    sync.refresh()
    fake_dash.code = 401
    sync.refresh()
    sync.push({"state": "running"})
    assert TOKEN not in caplog.text


# ---------- ladders: new settings for new ladders only ----------

def _apply_after_first_order(server, fn):
    orig = server.on_client
    state = {"done": False}

    async def hooked(ws, m):
        await orig(ws, m)
        if m.startswith('42["openOrder"') and not state["done"]:
            state["done"] = True
            fn()
    server.on_client = hooked


def test_new_settings_apply_to_new_ladders_only(settings, guard):
    async def go():
        server = FakePOServer(results=["loss"] * 8 + ["loss"] * 3)
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        new = settings.with_dashboard(settings.channels, money_rules.to_po_config(
            {**money_rules.DEFAULTS, "base_stake": 2.0, "max_level": 2}))
        _apply_after_first_order(server, lambda: bot.apply_remote(new, dash.Controls(), "dddd000000000004"))
        assert bot.handle_signal(make_signal()) == "scheduled"
        await asyncio.gather(*list(bot.tasks))
        first = bot.s.orders(bot.s.signal(1)["ladder_id"])
        # the running ladder kept base 1 and 7 levels although the new settings arrived after its first order
        assert [o["stake"] for o in first] == mg.ladder(1.0, 85)
        assert bot.s.ladder(first[0]["ladder_id"])["status"] == "full_loss"
        sig = make_signal(sid=2, direction="PUT", entry=int(bot.clock.now()) + 120)
        assert bot.handle_signal(sig) == "scheduled"
        await asyncio.gather(*list(bot.tasks))
        second = bot.s.orders(bot.s.signal(2)["ladder_id"])
        assert [o["stake"] for o in second] == mg.ladder(2.0, 85, 2)
        assert bot.s.ladder(second[0]["ladder_id"])["final_level"] == 2
    run(go())


def test_new_expiry_and_floor_apply_to_new_ladders(settings, guard):
    async def go():
        server = FakePOServer(results=["win"])
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        bot.apply_remote(settings.with_dashboard(settings.channels, money_rules.to_po_config(
            {**money_rules.DEFAULTS, "expiry_s": 60, "expiry_mode": "fixed", "min_payout_pct": 90.0,
             "min_entry_payout_pct": 90.0,
             "hold_below_pct": 90.0})), dash.Controls(), "eeee000000000005")
        bot.handle_signal(make_signal())
        await asyncio.gather(*list(bot.tasks))
        lad = bot.s.ladder(bot.s.signal(1)["ladder_id"])
        assert lad["status"] == "low_payout" and "90%" in lad["note"] and server.orders == []
        server.payout = 95
        for row in server.assets:
            row[5] = 95
        await bot.c.drop()
        await bot.c.connect_once()
        bot.handle_signal(make_signal(sid=2, direction="PUT", entry=int(bot.clock.now()) + 60))
        await asyncio.gather(*list(bot.tasks))
        assert server.orders[0]["time"] == 60
    run(go())


def test_new_channels_apply_to_new_signals(settings, guard):
    async def go():
        server = FakePOServer(results=["win"])
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        bot.apply_remote(settings.with_dashboard({"1940077808": "Magic Trader"}, money_rules.to_po_config(
            money_rules.DEFAULTS)), dash.Controls(), "ffff000000000006")
        assert bot.handle_signal(make_signal(chat="3669697680")) == "other_channel"
        assert bot.handle_signal(make_signal(sid=2, chat="1940077808")) == "scheduled"
        await asyncio.gather(*list(bot.tasks))
    run(go())


# ---------- controls ----------

def test_pause_lets_running_ladders_finish_and_starts_no_new_one(settings, guard):
    async def go():
        server = FakePOServer(results=["loss", "loss", "win"])
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        paused = dash.Controls(version=1, new_ladders_paused=True)
        _apply_after_first_order(server, lambda: bot.apply_remote(bot.cfg, paused, "1111000000000007"))
        bot.handle_signal(make_signal())
        await asyncio.gather(*list(bot.tasks))
        lad = bot.s.ladder(bot.s.signal(1)["ladder_id"])
        assert lad["status"] == "won" and lad["final_level"] == 2
        assert bot.state() == "paused"
        assert bot.handle_signal(make_signal(sid=2, direction="PUT", entry=int(bot.clock.now()) + 60)) == "paused"
        assert bot.s.signal(2)["ladder_id"] is None and not bot.tasks and len(server.orders) == 3
    run(go())


def test_pause_cancels_a_scheduled_ladder_before_its_first_order(settings, guard):
    async def go():
        server = FakePOServer(results=["win"])
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        assert bot.handle_signal(make_signal()) == "scheduled"
        bot.apply_remote(bot.cfg, dash.Controls(version=1, new_ladders_paused=True), "1111000000000008")
        await asyncio.gather(*list(bot.tasks))
        lad = bot.s.ladder(bot.s.signal(1)["ladder_id"])
        assert lad["status"] == "paused" and "not started" in lad["note"] and server.orders == []
    run(go())


def test_account_switched_off_starts_no_ladder(settings, guard):
    async def go():
        bot = await make_bot(settings, FakePOServer(), guard, clock=FakeClock(T0 + 60))
        bot.apply_remote(bot.cfg, dash.Controls(), "1111000000000009", enabled=False)
        assert bot.handle_signal(make_signal()) == "paused" and bot.state() == "disabled"
    run(go())


def test_stop_after_current_idles_then_resume_reconnects(settings, guard):
    async def go():
        server = FakePOServer()
        bot = await make_bot(settings, server, guard, clock=FakeClock(T0 + 60))
        bot.controls = dash.Controls(version=2, stop_after_current=True)
        busy = asyncio.create_task(asyncio.sleep(30))
        bot.tasks.add(busy)
        await bot._stop_or_resume()
        assert not bot.stopped and bot.c.connected and bot.state() == "stopping"
        busy.cancel()
        bot.tasks.discard(busy)
        await bot._stop_or_resume()
        assert bot.stopped and not bot.c.connected and bot.state() == "stopped"
        assert bot.handle_signal(make_signal()) == "paused"
        assert len(server.sockets) == 1
        bot.controls = dash.Controls(version=3)
        await bot._stop_or_resume()
        assert not bot.stopped and await bot.c.wait_ready(2.0)
        assert len(server.sockets) == 2 and bot.state() == "running"
        bot.client_task.cancel()
    run(go())


def _halt(settings, reason="balance event without isDemo 1"):
    with pytest.raises(GuardError):
        DemoGuard(settings.halt_path).halt(reason)
    return int(open(settings.halt_path).read().split()[0])


def test_may_clear_halt_rules(settings):
    C = dash.Controls
    assert dash.may_clear_halt(settings.halt_path, C(halt_clear_requested_utc=time.time() + 9,
                                                     halt_clear_confirmed=True)) == (False, "no HALT file")
    t = _halt(settings)
    assert dash.may_clear_halt(settings.halt_path, C())[1] == "no clear request"
    assert "2FA" in dash.may_clear_halt(settings.halt_path, C(halt_clear_requested_utc=t + 5))[1]
    old = C(halt_clear_requested_utc=t - 5, halt_clear_confirmed=True)
    assert dash.may_clear_halt(settings.halt_path, old) == (False, "clear request is older than the HALT")
    ok, why = dash.may_clear_halt(settings.halt_path, C(halt_clear_requested_utc=t + 5, halt_clear_confirmed=True))
    assert ok and "isDemo" in why
    with open(settings.halt_path, "w") as f:
        f.write("written by hand\n")
    ok, why = dash.may_clear_halt(settings.halt_path, C(halt_clear_requested_utc=t + 5, halt_clear_confirmed=True))
    assert not ok and "not recorded" in why


def test_halt_waits_for_a_confirmed_request_then_clears_and_the_lock_stays(dsettings, fake_dash):
    dsettings.dashboard_poll_s = 0.05
    t = _halt(dsettings)
    sync = dash.Sync.from_settings(dsettings)
    store = botmod.Store(dsettings.db_path)

    async def go():
        fake_dash.payload = payload(halt_clear={"requested_at": t + 5, "step_up_confirmed": False},
                                    control_version=4)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(botmod.wait_halt_cleared(dsettings, sync, store), 0.5)
        assert os.path.exists(dsettings.halt_path)
        assert fake_dash.statuses[-1]["state"] == "halted" and "2FA" in fake_dash.statuses[-1]["note"]
        assert "isDemo" in fake_dash.statuses[-1]["halt_reason"]
        fake_dash.payload = payload(version="aaaa000000000009",
                                    halt_clear={"requested_at": t + 5, "step_up_confirmed": True},
                                    control_version=5)
        await asyncio.wait_for(botmod.wait_halt_cleared(dsettings, sync, store), 2.0)
    run(go())
    assert not os.path.exists(dsettings.halt_path)
    last = fake_dash.statuses[-1]
    assert (last["note"], last["applied_control_version"]) == ("HALT cleared from the dashboard", 5)
    # the demo lock is untouched: a non-demo order frame still halts and writes a new HALT
    with pytest.raises(GuardError):
        DemoGuard(dsettings.halt_path).check_outgoing('42["openOrder",{"asset":"X","isDemo":0}]')
    assert os.path.exists(dsettings.halt_path)


# ---------- status push and the whole dashboard-mode process ----------

def test_status_body_and_push(dsettings, fake_dash, guard):
    async def go():
        server = FakePOServer(balance=4321.0)
        bot = await make_bot(dsettings, server, guard, clock=FakeClock(T0 + 60))
        bot.sync = dash.Sync.from_settings(dsettings)
        bot.sync.refresh()
        bot.apply_sync()
        body = bot.status_body()
        assert (body["connected"], body["demo_verified"], body["balance"], body["state"], body["source"]) == \
            (True, True, 4321.0, "running", "dashboard")
        assert (body["applied_version"], body["applied_money_version"], body["applied_control_version"]) == \
            ("aaaa000000000001", 1, 0)
        assert bot.sync.push(body) is True
        task = asyncio.create_task(bot.sync_loop())
        await asyncio.sleep(0.3)
        task.cancel()
    run(go())
    assert fake_dash.statuses[-1]["connected"] is True
    assert any(m == "POST" and p.endswith("/status") for m, p, _ in fake_dash.requests)
    assert FAKE_AUTH not in json.dumps(fake_dash.statuses) and "session" not in json.dumps(fake_dash.statuses)


def test_dashboard_mode_process_end_to_end_with_fakes(dsettings, fake_dash):
    """amain_dashboard as the service runs it: settings from the dashboard, status pushed, a HALT at start keeps
    the socket closed until a confirmed request clears it."""
    os.makedirs(os.path.dirname(dsettings.secret_path), exist_ok=True)
    with open(dsettings.secret_path, "w") as f:
        f.write(FAKE_AUTH)
    dsettings.poll_s = dsettings.dashboard_poll_s = 0.05
    t = _halt(dsettings)
    fake_dash.payload = payload(values={"base_stake": 2.0})
    server = FakePOServer()

    async def go():
        task = asyncio.create_task(botmod.amain_dashboard(dsettings, connect=server.connect, source=FakeSource()))
        await asyncio.sleep(0.4)
        assert server.sockets == [] and fake_dash.statuses[-1]["state"] == "halted"
        fake_dash.payload = payload(version="aaaa00000000000a", values={"base_stake": 2.0}, control_version=1,
                                    halt_clear={"requested_at": t + 1, "step_up_confirmed": True})
        for _ in range(100):
            await asyncio.sleep(0.05)
            if fake_dash.statuses and fake_dash.statuses[-1].get("connected"):
                break
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(go())
    last = fake_dash.statuses[-1]
    assert (last["connected"], last["demo_verified"], last["state"], last["applied_version"]) == \
        (True, True, "running", "aaaa00000000000a")
    assert len(server.sockets) == 1 and not os.path.exists(dsettings.halt_path)
