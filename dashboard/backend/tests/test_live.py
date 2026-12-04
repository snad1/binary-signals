"""Epic 6 live view: bot status (activity, HALT, balance, today, stale detection), running and scheduled ladders
with the next level's cost from po_demo.mg, recent ladders, the 10 s live snapshot, and owner-only access.

Fixture databases are built with the bot's own Store in pytest's tmp_path; nothing reads /opt.
"""
import hashlib
import multiprocessing as mp
import os
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app.live import status as st
from app.main import create_app
from app.settings import Settings
from conftest import TEST_SECRET_KEY, signed_in
from po_demo import mg
from po_demo.store import Store

NOW = 1_800_003_000.0  # 2027-01-15 08:50 UTC
LAD85 = mg.ladder(1.0, 85, 7)


def _order(s, lid, level, stake, t, result=None, pnl=None, status="settled", attempt=0, pct=85.0, balance=None):
    return s.insert_order(ladder_id=lid, level=level, attempt=attempt, stake=stake, payout_pct=pct,
                          request_id=f"r{lid}-{level}-{attempt}", status=status, open_utc=t,
                          expected_close_utc=t + 300, close_utc=None if result is None else t + 300, result=result,
                          pnl=pnl, balance_before=balance)


def build_live_db(path, now=NOW):
    """Running at MG3 with an order in flight (A), running and holding at MG2 (B), scheduled (A), plus finished
    ladders today and yesterday and one older than the recent list."""
    s = Store(str(path))
    day = st.day_start(now)
    lid = s.new_ladder(signal_id=1, chat_id="a", channel="Chan A", asset="EURUSD_otc", direction="CALL",
                       aligned_entry_utc=now - 1000, seen_utc=now - 1100, status="running", payout_pct=85.0,
                       created_utc=now - 1100, started_utc=now - 1000)
    for k in range(3):
        _order(s, lid, k, LAD85[k], now - 1000 + 301 * k, "loss", -LAD85[k], balance=900.0 - sum(LAD85[:k]))
    _order(s, lid, 3, LAD85[3], now - 100, status="open", balance=880.0)
    hold = s.new_ladder(signal_id=2, chat_id="b", channel="Chan B", asset="GBPJPY_otc", direction="PUT",
                        aligned_entry_utc=now - 2000, seen_utc=now - 2100, status="running", payout_pct=85.0,
                        created_utc=now - 2100, started_utc=now - 2000,
                        note="holding at level 2: payout 55.0% < 70%")
    _order(s, hold, 0, LAD85[0], now - 2000, "loss", -LAD85[0])
    _order(s, hold, 1, LAD85[1], now - 1699, "loss", -LAD85[1])
    s.new_ladder(signal_id=3, chat_id="a", channel="Chan A", asset="AUDCAD_otc", direction="CALL",
                 aligned_entry_utc=now + 240, seen_utc=now - 60, status="scheduled", created_utc=now - 60)
    won = s.new_ladder(signal_id=4, chat_id="a", channel="Chan A", asset="EURUSD_otc", direction="PUT",
                       aligned_entry_utc=day + 600, seen_utc=day + 500, status="won", final_level=1, pnl=0.85,
                       payout_pct=85.0, created_utc=day + 500, ended_utc=day + 1201)
    _order(s, won, 0, 1.0, day + 600, "loss", -1.0)
    _order(s, won, 1, 2.18, day + 901, "win", 1.85)
    s.new_ladder(signal_id=5, chat_id="b", channel="Chan B", asset="EURUSD_otc", direction="CALL",
                 aligned_entry_utc=day + 1500, seen_utc=day + 1400, status="aborted", final_level=0, pnl=-1.0,
                 created_utc=day + 1400, ended_utc=day + 1801, note="order rejected: x")
    s.new_ladder(signal_id=6, chat_id="b", channel="Chan B", asset="EURUSD_otc", direction="CALL",
                 aligned_entry_utc=day + 1600, seen_utc=day + 1550, status="low_payout", pnl=0.0,
                 created_utc=day + 1550, ended_utc=day + 1600, note="payout 60% under the 70% entry minimum")
    s.new_ladder(signal_id=7, chat_id="a", channel="Chan A", asset="EURUSD_otc", direction="CALL",
                 aligned_entry_utc=day - 3600, seen_utc=day - 3700, status="full_loss", final_level=7,
                 pnl=-427.16, payout_pct=85.0, created_utc=day - 3700, ended_utc=day - 1200)
    for sid, chat, lad in ((1, "a", 1), (2, "b", 2), (3, "a", 3)):
        s.add_signal(signal_id=sid, chat_id=chat, channel="x", status="scheduled", ladder_id=lad, seen_utc=now - 70)
    s.db.close()
    return str(path)


def build_signals_db(path, rows):
    """A recorder-shaped signals.db: rows are (chat_id, stored_utc)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, chat_id TEXT, date_utc INTEGER, created_utc INTEGER)")
    con.execute("CREATE TABLE signals(id INTEGER PRIMARY KEY, message_id INTEGER, chat_id TEXT)")
    for i, (chat, t) in enumerate(rows, 1):
        con.execute("INSERT INTO messages VALUES (?, ?, ?, ?)", (i, chat, int(t) - 1, int(t)))
        con.execute("INSERT INTO signals(message_id, chat_id) VALUES (?, ?)", (i, chat))
    con.commit()
    con.close()
    return str(path)


@pytest.fixture
def live_db(tmp_path):
    return build_live_db(tmp_path / "po-data" / "po_demo.db")


def by_id(rows):
    return {r["id"]: r for r in rows}


# ---------- ladders ----------

def test_running_holding_and_scheduled_ladders(live_db):
    body = st.build(live_db, None, False, 900, now=NOW)
    run = by_id(body["running"])
    assert list(run) == [2, 1, 3]  # by entry time
    a = run[1]
    assert (a["asset"], a["direction"], a["channel"], a["level"], a["payout_at_entry"]) == \
        ("EURUSD_otc", "CALL", "Chan A", 3, 85.0)
    assert a["order"]["stake"] == LAD85[3] and a["order"]["status"] == "open"
    assert (a["order"]["open_utc"], a["order"]["expected_close_utc"]) == (NOW - 100, NOW + 200)
    assert a["holding"] is None
    assert a["staked"] == mg.ladder_cost(1.0, 85, 3)
    assert a["lost"] == round(sum(LAD85[:3]), 2)
    h = run[2]
    assert h["holding"] == {"level": 2, "payout_pct": 55.0, "below_pct": 70.0, "since_utc": NOW - 1399}
    assert (h["level"], h["order"]) == (2, None)
    sch = run[3]
    assert (sch["status"], sch["level"], sch["order"], sch["entry_utc"]) == ("scheduled", 0, None, NOW + 240)
    assert sch["next"] == {"level": 0, "stake": st.BOT_BASE_STAKE, "payout_pct": None, "staked_after": 1.0}


def test_next_level_cost_equals_po_demo_mg(live_db):
    run = by_id(st.build(live_db, None, False, 900, now=NOW)["running"])
    nxt = run[1]["next"]
    assert nxt["level"] == 4 and nxt["payout_pct"] == 85.0
    assert nxt["stake"] == mg.ladder(1.0, 85, 4)[4]
    assert nxt["staked_after"] == mg.ladder_cost(1.0, 85, 4)
    held = run[2]["next"]
    assert (held["level"], held["stake"]) == (2, mg.ladder(1.0, 85, 2)[2])


def _synthetic(level, pct, base=1.0, open_last=True):
    stakes = mg.ladder(base, pct, level)
    orders = [{"level": k, "attempt": 0, "stake": stakes[k], "payout_pct": pct, "status": "settled",
               "result": "loss", "pnl": -stakes[k], "open_utc": k * 301.0, "expected_close_utc": k * 301.0 + 300}
              for k in range(level + 1)]
    if open_last:
        orders[-1].update(status="open", result=None, pnl=None)
    lad = {"id": 9, "status": "running", "asset": "X", "direction": "CALL", "channel": "c", "chat_id": "c",
           "created_utc": 0.0, "aligned_entry_utc": 0.0, "started_utc": 0.0, "payout_pct": pct, "note": None}
    return lad, orders


@pytest.mark.parametrize("pct", [70, 80, 85, 92])
@pytest.mark.parametrize("level", range(7))
def test_next_level_matches_mg_ladder_for_any_payout_and_level(pct, level):
    lad, orders = _synthetic(level, pct, base=2.0)
    v = st.ladder_view(lad, orders)
    assert v["next"]["stake"] == mg.ladder(2.0, pct, level + 1)[level + 1]
    assert v["staked"] == mg.ladder_cost(2.0, pct, level)
    # same ladder between levels (last order lost, next not placed yet): the pending level costs the same
    lad, orders = _synthetic(level, pct, base=2.0, open_last=False)
    v = st.ladder_view(lad, orders)
    assert (v["level"], v["next"]["stake"]) == (level + 1, mg.ladder(2.0, pct, level + 1)[level + 1])


def test_last_level_has_no_next_and_a_tie_repeats_the_level():
    lad, orders = _synthetic(7, 85)
    assert st.ladder_view(lad, orders)["next"] is None
    lad, orders = _synthetic(1, 85, open_last=False)
    orders[-1].update(result="tie", pnl=0.0)
    v = st.ladder_view(lad, orders)
    assert (v["level"], v["attempt"], v["next"]["stake"]) == (1, 1, mg.ladder(1.0, 85, 1)[1])
    # a failed (never opened) order is not money staked
    lad, orders = _synthetic(1, 85)
    orders[-1]["status"] = "failed"
    v = st.ladder_view(lad, orders)
    assert v["staked"] == 1.0 and v["order"] is None


def test_hold_note_parsing():
    assert st.parse_hold("holding at level 3: payout None% < 70%") == {"level": 3, "payout_pct": None,
                                                                         "below_pct": 70.0}
    assert st.parse_hold("held 15 min at level 3") is None
    assert st.parse_hold(None) is None


def test_recent_ladders_newest_first_with_result_and_pnl(live_db):
    rec = st.build(live_db, None, False, 900, now=NOW)["recent"]
    assert [r["status"] for r in rec] == ["aborted", "low_payout", "won", "full_loss"]
    won = next(r for r in rec if r["status"] == "won")
    assert (won["pnl"], won["final_level"], won["orders"], won["staked"], won["biggest_stake"]) == \
        (0.85, 1, 2, 3.18, 2.18)
    assert len(st.read_bot(live_db, NOW, recent_limit=2).recent) == 2


# ---------- status ----------

def test_status_activity_balance_counts_and_today(live_db):
    s = st.build(live_db, None, False, 900, now=NOW)["status"]
    assert (s["running"], s["scheduled"]) == (2, 1)
    assert s["balance"] == {"value": 880.0, "at": NOW - 100}
    assert (s["last_activity_utc"], s["last_activity"]) == (NOW - 60, "ladder created")
    assert s["heartbeat_utc"] is None
    # won +0.85 and aborted -1.00 today; low_payout has no P&L; yesterday's full loss is not today
    assert s["today"] == {"date": "2027-01-15", "ladders": 2, "pnl": -0.15}
    assert s["halted"] is False and s["stale"] is False and s["signals_readable"] is False


def test_today_matches_the_summary_per_day(live_db):
    from app.summary import summarize
    from po_demo import report
    ladders, orders, signals = report.load(live_db)
    per_day = {d["date"]: d for d in summarize(ladders, orders, signals, now=NOW)["per_day"]}
    today = st.build(live_db, None, False, 900, now=NOW)["status"]["today"]
    assert (per_day[today["date"]]["ladders"], per_day[today["date"]]["pnl"]) == (today["ladders"], today["pnl"])


def test_heartbeat_in_meta_counts_as_activity(tmp_path):
    p = build_live_db(tmp_path / "d" / "po_demo.db")
    s = Store(p)
    s.meta("heartbeat_utc", NOW - 5)
    s.db.close()
    status = st.build(p, None, False, 900, now=NOW)["status"]
    assert (status["heartbeat_utc"], status["last_activity_utc"], status["last_activity"]) == \
        (NOW - 5, NOW - 5, "heartbeat")


@pytest.mark.parametrize("quiet_min, signal_age_s, chat, stale", [
    (30, 300, "a", True),      # bot quiet 30 min, a copied channel posted 5 min ago: stale
    (30, 300, "z", False),     # only a channel the bot does not copy posted
    (30, 20, "a", False),      # the signal is too fresh to blame the bot yet
    (10, 300, "a", False),     # quiet, but under the 15-minute threshold
    (180, None, None, False),  # quiet for hours with no new signal: nothing to do, not stale
])
def test_stale_detection(tmp_path, quiet_min, signal_age_s, chat, stale):
    now = NOW + quiet_min * 60
    p = build_live_db(tmp_path / "d" / "po_demo.db", now=NOW + 60)  # last bot write at NOW
    rows = [("a", NOW - 3600)] + ([(chat, now - signal_age_s)] if chat else [])
    sig = build_signals_db(tmp_path / "s" / "signals.db", rows)
    s = st.build(p, sig, False, 15 * 60, now=now)["status"]
    assert s["signals_readable"] is True
    assert s["stale"] is stale
    assert s["newest_signal_utc"] == (int(now - signal_age_s) if chat == "a" else NOW - 3600)


def test_stale_check_edges():
    assert st.stale_check(1000.0, None, 100.0, 600) is True
    assert st.stale_check(1000.0, 500.0, 400.0, 60) is False
    assert st.stale_check(1000.0, 500.0, None, 60) is False


# ---------- endpoint ----------

def _settings(tmp_path, po, sig, **kw):
    return Settings(po_demo_db=po, signals_db=sig, snapshot_dir=str(tmp_path / "snap"), app_env="testing",
                    dashboard_secret_key=TEST_SECRET_KEY, **kw)


def test_live_endpoint_with_halt_file_and_fresh_data(tmp_path):
    now = time.time()
    po = build_live_db(tmp_path / "po-data" / "po_demo.db", now=now)
    sig = build_signals_db(tmp_path / "sig" / "signals.db", [("a", now - 120)])
    c = TestClient(signed_in(create_app(_settings(tmp_path, po, sig))))
    r = c.get("/api/live")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"]["halted"] is False and b["max_age_s"] == 10.0
    assert b["data_as_of"] is not None and b["signals_as_of"] is not None
    assert abs(b["data_as_of"] - now) < 30 and b["status"]["signals_readable"] is True
    assert [x["id"] for x in b["running"]] == [2, 1, 3]
    open(os.path.join(os.path.dirname(po), "HALT"), "w").close()
    assert c.get("/api/live").json()["status"]["halted"] is True
    assert c.get("/api/health").json()["halted"] is True


def test_live_endpoint_503_without_bot_data(tmp_path, signals_db):
    c = TestClient(signed_in(create_app(_settings(tmp_path, str(tmp_path / "nope.db"), signals_db))))
    r = c.get("/api/live")
    assert r.status_code == 503 and "not readable" in r.json()["detail"]


def test_live_snapshot_has_its_own_max_age_and_leaves_the_summary_copy_alone(tmp_path, monkeypatch):
    po = build_live_db(tmp_path / "po-data" / "po_demo.db")
    sig = build_signals_db(tmp_path / "sig" / "signals.db", [])
    app = create_app(_settings(tmp_path, po, sig))
    assert (app.state.po_live.max_age_s, app.state.po.max_age_s) == (10.0, 60.0)
    monkeypatch.setenv("LIVE_SNAPSHOT_MAX_AGE_S", "4")
    assert Settings().live_snapshot_max_age_s == 4.0
    t = [1000.0]
    app.state.po_live.clock = lambda: t[0]
    c = TestClient(signed_in(app))
    staked = lambda: by_id(c.get("/api/live").json()["running"])[1]["staked"]  # noqa: E731
    first = staked()
    s = Store(po)
    s.set_order(4, stake=50.0)
    s.db.close()
    t[0] += 9
    assert staked() == first
    t[0] += 2
    assert staked() == round(first - LAD85[3] + 50.0, 2)
    # the live page never refreshed the 60 s copy the summary reads
    assert app.state.po._attempt_at is None and not os.path.exists(app.state.po.path)


def _writer(path, stop, errors, written):
    con = sqlite3.connect(path, timeout=0)  # busy timeout 0: any lock held by a reader would raise at once
    i = 0
    while not stop.is_set():
        i += 1
        try:
            con.execute("INSERT INTO orders(ladder_id, level, attempt, stake, status, request_id) "
                        "VALUES (1, 0, ?, 1.0, 'settled', ?)", (100 + i, f"w{i}"))
            con.commit()
            with written.get_lock():
                written.value += 1
        except sqlite3.Error:
            with errors.get_lock():
                errors.value += 1
    con.close()


def test_live_view_under_concurrent_bot_writes_never_blocks_the_writer(tmp_path):
    po = build_live_db(tmp_path / "po-data" / "po_demo.db")
    sig = build_signals_db(tmp_path / "sig" / "signals.db", [])
    c = TestClient(signed_in(create_app(_settings(tmp_path, po, sig, live_snapshot_max_age_s=0))))
    ctx = mp.get_context("spawn")
    stop, errors, written = ctx.Event(), ctx.Value("i", 0), ctx.Value("i", 0)
    p = ctx.Process(target=_writer, args=(po, stop, errors, written))
    p.start()
    try:
        deadline = time.time() + 10
        while written.value < 50 and time.time() < deadline:
            time.sleep(0.01)
        seen = []
        for _ in range(25):
            r = c.get("/api/live")
            assert r.status_code == 200
            seen.append(by_id(r.json()["running"])[1]["staked"])
            time.sleep(0.02)
    finally:
        stop.set()
        p.join(10)
    assert p.exitcode == 0
    assert errors.value == 0, "the live snapshot made the writer fail"
    assert written.value > 100
    assert seen == sorted(seen) and seen[-1] > seen[0]
    assert c.app.state.po_live.status().method == "sqlite_ro"


def test_live_reads_never_change_the_bot_files(tmp_path):
    """The database bytes never change and nothing but SQLite's own -wal/-shm appears (SQLite creates those on a
    writable dir when a WAL db is opened read-only; the live mount is read-only and the bot keeps both anyway)."""
    po = build_live_db(tmp_path / "po-data" / "po_demo.db")
    sig = build_signals_db(tmp_path / "sig" / "signals.db", [("a", NOW)])
    data = os.path.dirname(po)
    before = hashlib.sha256(open(po, "rb").read()).hexdigest()
    c = TestClient(signed_in(create_app(_settings(tmp_path, po, sig, live_snapshot_max_age_s=0))))
    for _ in range(3):
        assert c.get("/api/live").status_code == 200
    assert hashlib.sha256(open(po, "rb").read()).hexdigest() == before
    assert set(os.listdir(data)) <= {"po_demo.db", "po_demo.db-wal", "po_demo.db-shm"}
    assert not os.path.exists(po + "-wal") or os.path.getsize(po + "-wal") == 0
