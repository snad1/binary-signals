"""Epic 9: the recorder reads its channel list from the dashboard (channels_source: dashboard), with the cache and
config.yaml fallbacks, live changes without a reconnect, onboarding channels recorded and archived ones not, and the
list equal to what config.yaml / the Channels export hold. No Telegram and no dashboard: a fake Telethon client and
a local HTTP server on 127.0.0.1."""
import asyncio
import copy
import http.server
import json
import os
import sys
import threading
import types

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bs import dashboard, live_channels  # noqa: E402
from bs.store import channels, connect, load_config  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_CFG = os.path.join(os.path.dirname(HERE), "config.yaml")
MAGIC = -1001940077808
NEWC = -1009999999999


def payload(entries, version="a1b2c3d4e5f60718"):
    return {"schema": 1, "channels": entries, "warnings": [], "version": version}


def entry(cid, label, status="recording", **kw):
    e = {"id": cid, "label": label, "tz": "UTC-3", "expiry_s": 300, "max_mg": 2, "unmarked_otc": "weekend",
         "status": status}
    e.update(kw)
    return e


def cfg_for(tmp_path, **extra):
    cfg = load_config(REPO_CFG)
    cfg["paths"] = {"db": str(tmp_path / "data" / "signals.db"), "events": str(tmp_path / "data" / "events.jsonl")}
    cfg["telegram"] = {"session": str(tmp_path / "sess"), "secrets_file": str(tmp_path / "nope.json"),
                       "backfill_days": 0}
    cfg.update(extra)
    return cfg


class FakeClient:
    """Stands in for dashboard.Client: returns queued answers (payload, etag) or raises."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.etags = []

    def fetch(self, etag=None):
        self.etags.append(etag)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a


# ---------------- settings ----------------
def test_default_is_file_and_typo_is_file(caplog):
    assert dashboard.source({}) == "file"
    assert dashboard.source({"channels_source": "dashboard"}) == "dashboard"
    assert dashboard.source({"channels_source": "dashbaord"}) == "file"
    assert "not one of" in caplog.text


def test_repo_config_stays_in_file_mode():
    assert dashboard.source(load_config(REPO_CFG)) == "file"


def test_options_defaults_and_url_rule(tmp_path):
    o = dashboard.options({"paths": {"db": str(tmp_path / "d" / "signals.db")}})
    assert o["url"] == "http://127.0.0.1:9502" and o["poll_s"] == 60
    assert o["token_file"] == "/opt/binary-signals/secrets/recorder_token"
    assert o["cache"] == str(tmp_path / "d" / "dashboard_channels.json")
    with pytest.raises(ValueError):
        dashboard.options({"dashboard": {"url": "http://example.com:9502"}})
    assert dashboard.check_url("https://x.example/") == "https://x.example"


# ---------------- payload checks ----------------
def test_onboarding_kept_archived_dropped_status_removed():
    v, entries = dashboard.parse_channels(payload([entry(MAGIC, "Magic"), entry(NEWC, "New", "onboarding"),
                                                   entry(-1001, "Old", "archived")]))
    assert v == "a1b2c3d4e5f60718"
    assert [e["label"] for e in entries] == ["Magic", "New"]
    assert all("status" not in e for e in entries)


@pytest.mark.parametrize("bad", [
    {"schema": 2, "channels": [entry(MAGIC, "M")], "version": "a1b2c3d4e5f60718"},
    {"schema": 1, "channels": [entry(MAGIC, "M")], "version": "nope"},
    payload([]),
    payload([entry(-1001, "Old", "archived")]),
    payload([entry(MAGIC, "M"), entry(MAGIC, "M again")]),
    payload([entry(MAGIC, "M", tz="Mars/Base")]),
    payload([entry(MAGIC, "M", expiry_s=0)]),
    payload([entry(MAGIC, "M", unmarked_otc="sometimes")]),
    payload([entry(MAGIC, "M", templates=["(unclosed"])]),
    payload([entry(MAGIC, "M", nudge={"command": "hello there", "quiet_min": 60, "min_gap_min": 60})]),
    payload([entry(MAGIC, "M", nudge={"command": "/start", "quiet_min": 0, "min_gap_min": 60})]),
    payload([entry(MAGIC, "M", surprise=1)]),
    payload([{"label": "no id", "tz": "UTC", "expiry_s": 300, "max_mg": 0, "unmarked_otc": "never"}]),
    "not a dict",
])
def test_invalid_payloads_are_refused_whole(bad):
    with pytest.raises(dashboard.InvalidChannels):
        dashboard.parse_channels(bad)


def test_same_list_as_config_yaml_gives_the_same_channels():
    """Seeded from config.yaml (Epic 4 import), the dashboard list makes the recorder read exactly what file mode
    reads: same ids, labels, timezones, MG levels, OTC rules, templates, formats, incoming_only and nudge."""
    cfg = load_config(REPO_CFG)
    _, entries = dashboard.parse_channels(payload(copy.deepcopy(cfg["channels"])))
    assert channels({**cfg, "channels": entries}) == channels(cfg)


def test_entries_equal_the_export_yaml():
    """The recorder's list equals the Channels export's recorder_yaml (dump_yaml shape) for the same channels."""
    cfg = load_config(REPO_CFG)
    sent = [dict(e, status="recording") for e in copy.deepcopy(cfg["channels"])]
    sent.append(entry(NEWC, "Onboarding one", "onboarding"))
    export_yaml = yaml.safe_dump({"channels": [{k: v for k, v in e.items() if k != "status"} for e in sent]},
                                 sort_keys=False, allow_unicode=True, default_flow_style=False, width=4096)
    _, entries = dashboard.parse_channels(payload(sent))
    assert entries == yaml.safe_load(export_yaml)["channels"]


# ---------------- source, cache, fallback ----------------
def test_start_from_dashboard_writes_cache_atomically(tmp_path):
    cfg = cfg_for(tmp_path)
    src = dashboard.ChannelSource(cfg, client=FakeClient((payload([entry(MAGIC, "Magic")]), "a1b2c3d4e5f60718")))
    entries = src.start()
    assert src.source == "dashboard" and [e["label"] for e in entries] == ["Magic"]
    cache = tmp_path / "data" / "dashboard_channels.json"
    assert json.loads(cache.read_text())["version"] == "a1b2c3d4e5f60718"
    assert oct(cache.stat().st_mode & 0o777) == "0o644"
    assert not [p for p in os.listdir(cache.parent) if p.startswith(".dashboard_channels.")]


def test_unreachable_uses_cache_then_config_yaml(tmp_path):
    cfg = cfg_for(tmp_path)
    dashboard.ChannelSource(cfg, client=FakeClient((payload([entry(MAGIC, "Magic")]), None))).start()
    down = FakeClient(dashboard.DashboardError("dashboard unreachable (URLError)"))
    src = dashboard.ChannelSource(cfg, client=down)
    assert [e["label"] for e in src.start()] == ["Magic"] and src.source == "cache"
    os.unlink(tmp_path / "data" / "dashboard_channels.json")
    src = dashboard.ChannelSource(cfg, client=down)
    assert src.start() == cfg["channels"] and src.source == "file" and src.version is None


def test_corrupt_cache_is_ignored(tmp_path):
    cfg = cfg_for(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "dashboard_channels.json").write_text("{not json")
    src = dashboard.ChannelSource(cfg, client=FakeClient(dashboard.DashboardError("x")))
    assert src.start() == cfg["channels"] and src.source == "file"


def test_invalid_answer_keeps_the_list_in_use(tmp_path):
    cfg = cfg_for(tmp_path)
    good = (payload([entry(MAGIC, "Magic")]), None)
    src = dashboard.ChannelSource(cfg, client=FakeClient(good, (payload([]), None)))
    src.start()
    assert src.poll() is None and src.source == "dashboard" and src.version == "a1b2c3d4e5f60718"


def test_poll_unchanged_304_and_new_version(tmp_path):
    cfg = cfg_for(tmp_path)
    fc = FakeClient((payload([entry(MAGIC, "Magic")]), "a1b2c3d4e5f60718"), (None, "a1b2c3d4e5f60718"),
                    (payload([entry(MAGIC, "Magic"), entry(NEWC, "New", "onboarding")], "ffff000011112222"), None))
    src = dashboard.ChannelSource(cfg, client=fc)
    src.start()
    assert src.poll() is None
    assert fc.etags[1] == "a1b2c3d4e5f60718"
    new = src.poll()
    assert [e["label"] for e in new] == ["Magic", "New"] and src.version == "ffff000011112222"


def test_no_token_file_falls_back(tmp_path):
    cfg = cfg_for(tmp_path, dashboard={"token_file": str(tmp_path / "missing")})
    src = dashboard.ChannelSource(cfg)
    assert src.start() == cfg["channels"] and src.source == "file"


# ---------------- HTTP client against a local server ----------------
class _Handler(http.server.BaseHTTPRequestHandler):
    seen: list = []  # noqa: RUF012 - reset by the fixture, read by the test

    def log_message(self, *a):
        pass

    def do_GET(self):
        _Handler.seen.append((self.path, self.headers.get("Authorization"), self.headers.get("If-None-Match")))
        if self.headers.get("Authorization") != "Bearer bsr_good":
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/redirect/internal/recorder/channels":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()
            return
        if self.headers.get("If-None-Match") == '"a1b2c3d4e5f60718"':
            self.send_response(304)
            self.end_headers()
            return
        body = json.dumps(payload([entry(MAGIC, "Magic")])).encode()
        self.send_response(200)
        self.send_header("ETag", '"a1b2c3d4e5f60718"')
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _Handler.seen = []
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_http_client_bearer_etag_and_errors(server):
    c = dashboard.Client(server, "bsr_good")
    body, etag = c.fetch()
    assert etag == "a1b2c3d4e5f60718" and dashboard.parse_channels(body)[1][0]["label"] == "Magic"
    assert c.fetch(etag) == (None, etag)
    assert _Handler.seen[0] == ("/internal/recorder/channels", "Bearer bsr_good", None)
    with pytest.raises(dashboard.DashboardError, match="401"):
        dashboard.Client(server, "bsr_bad").fetch()
    with pytest.raises(dashboard.DashboardError):
        dashboard.Client(server + "/redirect", "bsr_good").fetch()
    with pytest.raises(dashboard.DashboardError, match="unreachable"):
        dashboard.Client("http://127.0.0.1:9", "bsr_good", timeout=2).fetch()


def test_token_never_in_errors_or_logs(server, tmp_path, caplog):
    tok = tmp_path / "recorder_token"
    tok.write_text("bsr_secretvalue\n")
    cfg = cfg_for(tmp_path, dashboard={"url": server, "token_file": str(tok)})
    src = dashboard.ChannelSource(cfg)
    src.start()
    assert src.source == "file"
    assert "bsr_secretvalue" not in caplog.text


# ---------------- live changes in the running recorder ----------------
class Ent:
    def __init__(self, i, title):
        self.id, self.title = i, title


class FakeTelegram:
    """The read side of Telethon the recorder uses: get_entity / get_dialogs, handlers, send_message."""

    def __init__(self, known):
        self.known = known
        self.handlers = []
        self.sent = []
        self.dialog_loads = 0
        self.connects = 0

    async def connect(self):
        self.connects += 1

    async def is_user_authorized(self):
        return True

    async def get_entity(self, target):
        if target in self.known:
            return self.known[target]
        raise ValueError(f"cannot find {target}")

    async def get_dialogs(self):
        self.dialog_loads += 1

    async def send_message(self, ent, text):
        self.sent.append((ent.id, text))

    def on(self, event):
        def deco(fn):
            self.handlers.append((event, fn))
            return fn
        return deco

    async def run_until_disconnected(self):
        await self.script(self)


def known():
    return {MAGIC: Ent(1940077808, "Magic Trader"), NEWC: Ent(9999999999, "New one"),
            1385109737: Ent(1385109737, "PocketSignals")}


def test_apply_adds_removes_changes_and_retries(tmp_path):
    cfg = cfg_for(tmp_path)
    con = connect(cfg["paths"]["db"])
    tg = FakeTelegram(known())
    live = live_channels.LiveChannels()
    first = [{k: v for k, v in entry(MAGIC, "Magic").items() if k != "status"}]
    asyncio.run(live_channels.apply(tg, con, cfg, live, first))
    assert live.active == {"1940077808"}
    second = first + [{k: v for k, v in entry(-1005555, "Wrong id").items() if k != "status"},
                      {k: v for k, v in entry(NEWC, "New").items() if k != "status"}]
    added, removed, changed = asyncio.run(live_channels.apply(tg, con, cfg, live, second))
    assert added == ["New"] and live.pending and live.active == {"1940077808", "9999999999"}
    third = [dict(second[2], nudge={"command": "/start", "quiet_min": 60, "min_gap_min": 60})]
    added, removed, changed = asyncio.run(live_channels.apply(tg, con, cfg, live, third))
    assert removed == ["Magic"] and changed == ["New"] and not live.pending
    assert [c["label"] for _, c in live.nudge_targets()] == ["New"]
    rows = {r[0]: r[1] for r in con.execute("SELECT chat_id, label FROM channels")}
    assert rows == {"1940077808": "Magic", "9999999999": "New"}       # archived: row and data kept
    assert cfg["channels"] == third


def _msg(mid, text, date, out=False):
    import datetime as dt
    return types.SimpleNamespace(id=mid, date=dt.datetime.fromtimestamp(date, dt.UTC), message=text, out=out,
                                 reply_to=None, edit_date=None)


def _run_reader(tmp_path, monkeypatch, cfg, tg, answers):
    import reader
    (tmp_path / "sess.session").write_text("")
    fc = FakeClient(*answers)

    class FastSource(dashboard.ChannelSource):
        def __init__(self, c, client=None):
            super().__init__(c, client=fc)
            self.opts["poll_s"] = 0.05

    monkeypatch.setattr(reader.dashboard, "ChannelSource", FastSource)
    monkeypatch.setattr(reader, "tg_client", lambda c: tg)
    monkeypatch.setattr(reader, "run_checks", lambda *a: 0)
    args = types.SimpleNamespace(backfill_days=None, only=None, check_only=False, config=None)
    asyncio.run(reader.main_async(args, cfg))


def _new_message(tg, chat, mid, text, date):
    from telethon import events
    for ev_type, fn in tg.handlers:
        if isinstance(ev_type, events.NewMessage) and not isinstance(ev_type, events.MessageEdited):
            assert ev_type.chats is None
            return fn(types.SimpleNamespace(chat_id=chat, message=_msg(mid, text, date)))


CARD = "GBP/CAD; 01:30; PUT \U0001F7E5\n\n\U0001F550 TIME TO 01:35\n\n1st GALE \u2192 01:40"


def test_reader_dashboard_mode_records_onboarding_not_archived_and_changes_live(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path, channels_source="dashboard")
    v1 = payload([entry(MAGIC, "Magic"), entry(NEWC, "New", "onboarding")], "1111111111111111")
    v2 = payload([entry(MAGIC, "Magic", "archived"), entry(NEWC, "New", "onboarding")], "2222222222222222")
    tg = FakeTelegram(known())

    events_path = cfg["paths"]["events"]

    def updated():
        if not os.path.exists(events_path):
            return False
        with open(events_path) as f:
            return "channels_update" in f.read()

    async def script(client):
        await _new_message(client, MAGIC, 1, CARD, 1795900000)
        await _new_message(client, NEWC, 2, CARD, 1795900000)
        await _new_message(client, -1007777777, 3, CARD, 1795900000)     # a chat not in the list
        for _ in range(200):                                              # wait for the 2nd pull to be applied
            await asyncio.sleep(0.02)
            if updated():
                break
        await _new_message(client, MAGIC, 4, CARD, 1795900300)            # archived now: not recorded
        await _new_message(client, NEWC, 5, CARD, 1795900300)

    tg.script = script
    _run_reader(tmp_path, monkeypatch, cfg, tg, [(v1, "1111111111111111"), (v2, "2222222222222222")])
    con = connect(cfg["paths"]["db"])
    got = sorted((r["chat_id"], r["msg_id"]) for r in con.execute("SELECT chat_id, msg_id FROM messages"))
    assert got == [("1940077808", 1), ("9999999999", 2), ("9999999999", 5)]
    assert tg.connects == 1                                               # never reconnected
    assert con.execute("SELECT COUNT(*) FROM signals WHERE chat_id='9999999999'").fetchone()[0] >= 1
    cache = json.loads((tmp_path / "data" / "dashboard_channels.json").read_text())
    assert cache["version"] == "2222222222222222"
    with open(events_path) as f:
        evs = [json.loads(x) for x in f]
    start = next(e for e in evs if e["event"] == "service_start")
    assert start["channels_source"] == "dashboard" and start["channels_version"] == "1111111111111111"
    upd = [e for e in evs if e["event"] == "channels_update"]
    assert upd and upd[0]["removed"] == ["Magic"]


def test_reader_file_mode_unchanged(tmp_path, monkeypatch):
    """File mode: the chats filter is the resolved list (as before) and the dashboard is never asked."""
    cfg = cfg_for(tmp_path)
    cfg["channels"] = [{k: v for k, v in entry(MAGIC, "Magic").items() if k != "status"}]
    tg = FakeTelegram(known())
    calls = []

    async def script(client):
        from telethon import events
        news = [e for e, _ in client.handlers if isinstance(e, events.NewMessage)
                and not isinstance(e, events.MessageEdited)]
        calls.append(news[0].chats)

    tg.script = script
    import reader
    (tmp_path / "sess.session").write_text("")
    monkeypatch.setattr(reader, "tg_client", lambda c: tg)
    monkeypatch.setattr(reader.dashboard, "ChannelSource", lambda *a, **k: pytest.fail("dashboard used"))
    args = types.SimpleNamespace(backfill_days=None, only=None, check_only=False, config=None)
    asyncio.run(reader.main_async(args, cfg))
    assert len(calls) == 1 and [e.id for e in calls[0]] == [1940077808]


def test_reader_file_mode_unresolvable_channel_still_stops_start(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    cfg["channels"] = [{k: v for k, v in entry(-1004242, "Unknown").items() if k != "status"}]
    tg = FakeTelegram(known())
    import reader
    (tmp_path / "sess.session").write_text("")
    monkeypatch.setattr(reader, "tg_client", lambda c: tg)
    args = types.SimpleNamespace(backfill_days=None, only=None, check_only=False, config=None)
    with pytest.raises(ValueError):
        asyncio.run(reader.main_async(args, cfg))
