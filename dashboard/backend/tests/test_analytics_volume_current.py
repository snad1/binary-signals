"""Traded so far today, this ISO week and this month (/api/analytics/volume/current, the Live page cards): period
edges in UTC and in a zone (Monday week start, month start, a week that began last month), every Martingale level
counted, refused orders and never-started ladders adding nothing, the API on the fixture database, parameter errors,
the 60 s cache, the month-only row read, and the speed on 50k ladders. Scoping on Postgres is in
test_analytics_scoping."""
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app import clock as app_clock
from app.analytics import volume as vol
from app.main import create_app
from conftest import T0, make_settings, signed_in
from po_demo import report

D = int(datetime(2026, 12, 21, tzinfo=UTC).timestamp())  # Monday 2026-12-21 00:00 UTC
H = 3600
NOW = D + 2 * 24 * H + 14 * H  # Wednesday 2026-12-23 14:00 UTC


def utc(*a) -> float:
    return datetime(*a, tzinfo=UTC).timestamp()


def lad(i, t, status="won", pnl=0.0):
    return {"id": i, "aligned_entry_utc": t, "created_utc": t, "seen_utc": t, "status": status, "pnl": pnl,
            "channel": "Alpha", "chat_id": "alpha"}


def order(i, lid, level, stake, status="settled"):
    return {"id": i, "ladder_id": lid, "level": level, "stake": stake, "status": status}


def rows():
    """November (not this month), last Sunday (month, not week), Monday: a 3-level win whose refused repeat counts
    $0; today: a 2-level win, a direct full loss, a ladder cancelled before its first order and one whose only order
    was refused (both add nothing)."""
    ladders = [lad(1, utc(2026, 11, 30, 23), pnl=0.85), lad(2, D - 60, "full_loss", -1.0),
               lad(3, D + 10 * H, pnl=0.85), lad(4, NOW - 4 * H, pnl=0.85), lad(5, NOW - 2 * H, "full_loss", -1.0),
               lad(6, NOW - H, "cancelled_by_user"), lad(7, NOW - 30 * 60, "aborted")]
    orders = [order(1, 1, 0, 1.0), order(2, 2, 0, 1.0),
              order(3, 3, 0, 1.0), order(4, 3, 1, 2.18), order(5, 3, 1, 2.18, "failed"), order(6, 3, 2, 4.74),
              order(7, 4, 0, 1.0), order(8, 4, 1, 2.18), order(9, 5, 0, 1.0), order(10, 7, 0, 1.0, "failed")]
    return ladders, orders, []


def brief(p):
    return p["key"], p["volume"], p["orders"], p["ladders"], p["pnl"]


def test_period_starts_in_utc_monday_week_and_month():
    s = vol.period_starts(NOW)
    assert s == {"day": utc(2026, 12, 23), "week": utc(2026, 12, 21), "month": utc(2026, 12, 1)}
    monday = vol.period_starts(D + 30 * 60)
    assert monday["day"] == monday["week"] == D
    sunday = vol.period_starts(D - 1)
    assert sunday["week"] == utc(2026, 12, 14) and sunday["day"] == utc(2026, 12, 20)
    jan = vol.period_starts(utc(2027, 1, 1, 10))  # a Friday: the week began in December
    assert jan == {"day": utc(2027, 1, 1), "week": utc(2026, 12, 28), "month": utc(2027, 1, 1)}


def test_period_starts_follow_the_zone_wall_clock():
    tokyo = vol.period_starts(utc(2026, 12, 20, 16), "Asia/Tokyo")  # Monday 21st 01:00 in Tokyo
    assert tokyo["day"] == tokyo["week"] == utc(2026, 12, 20, 15)
    assert tokyo["month"] == utc(2026, 11, 30, 15)
    ny = vol.period_starts(utc(2027, 1, 1, 3), "America/New_York")  # still Thursday 31 Dec 22:00 there
    assert ny == {"day": utc(2026, 12, 31, 5), "week": utc(2026, 12, 28, 5), "month": utc(2026, 12, 1, 5)}


def test_today_week_and_month_count_every_placed_level():
    out = vol.current([(1, rows())], NOW)
    assert brief(out["day"]) == ("2026-12-23", 4.18, 3, 2, -0.15)
    assert brief(out["week"]) == ("2026-W52", round(4.18 + 7.92, 2), 6, 3, 0.7)
    assert brief(out["month"]) == ("2026-12", round(4.18 + 7.92 + 1.0, 2), 7, 4, -0.3)
    assert out["day"]["start"] == utc(2026, 12, 23) and out["day"]["return_pct"] == pytest.approx(-0.15 / 4.18)


def test_week_that_began_last_month_keeps_its_december_ladders():
    data = ([lad(1, utc(2026, 12, 28, 9), pnl=0.85), lad(2, utc(2027, 1, 1, 8), pnl=1.7)],
            [order(1, 1, 0, 1.0), order(2, 2, 0, 2.0)], [])
    out = vol.current([(1, data)], utc(2027, 1, 1, 10))
    assert brief(out["day"]) == ("2027-01-01", 2.0, 1, 1, 1.7)
    assert brief(out["week"]) == ("2026-W53", 3.0, 2, 2, 2.55)
    assert brief(out["month"]) == ("2027-01", 2.0, 1, 1, 1.7)


def test_zone_moves_a_ladder_into_today_and_accounts_add_up():
    late = ([lad(1, utc(2026, 12, 22, 23, 30), pnl=0.85)], [order(1, 1, 0, 1.0)], [])
    assert vol.current([(1, late)], NOW)["day"]["volume"] == 0.0
    assert vol.current([(1, late)], NOW, "Africa/Lagos")["day"]["volume"] == 1.0  # 00:30 on the 23rd there
    both = vol.current([(1, rows()), (2, late)], NOW)
    assert both["week"]["volume"] == round(4.18 + 7.92 + 1.0, 2) and both["week"]["ladders"] == 4


def test_no_trades_give_zeros():
    out = vol.current([(1, ([], [], []))], NOW)
    for p in ("day", "week", "month"):
        assert (out[p]["volume"], out[p]["orders"], out[p]["ladders"], out[p]["pnl"]) == (0.0, 0, 0, 0.0)
        assert out[p]["return_pct"] is None


@pytest.fixture
def at(monkeypatch):
    """Sets the app clock to an epoch second."""
    def set_(t):
        monkeypatch.setattr(app_clock, "now", lambda: datetime.fromtimestamp(t, UTC))
    return set_


def test_api_matches_volume_since_each_start(client, po_db, at):
    at(T0 + 24 * H + H)
    r = client.get("/api/analytics/volume/current")
    assert r.status_code == 200
    body = r.json()
    assert (body["scope"], body["account_id"], body["tz"], body["unit"]) == ("account", 1, "UTC", "$")
    assert body["generated_at"] == T0 + 24 * H + H and body["data_as_of"] is not None
    parts = [(1, report.load(po_db))]
    for p, start in vol.period_starts(T0 + 24 * H + H).items():
        want = vol.volume(parts, start, None, period=p)["totals"]
        assert (body[p]["volume"], body[p]["orders"], body[p]["ladders"], body[p]["pnl"]) == (
            want["volume"], want["orders"], want["ladders"], want["pnl"]), p
        assert body[p]["start"] == start
    assert 0 < body["day"]["volume"] < body["week"]["volume"] == body["month"]["volume"]
    assert client.get("/api/analytics/volume/current", params={"tz": "Asia/Tokyo"}).json()["tz"] == "Asia/Tokyo"


def test_api_errors_and_cache(client, at):
    at(T0)
    for bad in ({"tz": "Mars/Base"}, {"account_id": "x"}):
        assert client.get("/api/analytics/volume/current", params=bad).status_code == 422, bad
    client.get("/api/analytics/volume/current")
    cache = client.app.state.analytics_cache
    hits = cache.hits
    client.get("/api/analytics/volume/current")
    assert cache.hits == hits + 1
    at(T0 + 24 * H)  # next day: a new key, so the cards never show yesterday as today
    assert client.get("/api/analytics/volume/current").json()["day"]["key"] == "2027-01-16"
    assert cache.hits == hits + 1


def test_volume_current_on_50k_ladders_is_cheap(tmp_path, signals_db, capsys, at):
    """Measures what a polling Live page costs: the first request (snapshot copy, this month's rows, compute), a
    cached one, and the per-minute refresh (rows since the earliest start plus compute); the answer equals the one
    from the whole history."""
    from test_analytics_perf import N_LADDERS, build_big_db
    db, n_orders = build_big_db(tmp_path / "big" / "po_demo.db")
    now = T0 + N_LADDERS * 300
    at(now)
    c = TestClient(signed_in(create_app(make_settings(tmp_path, db, signals_db))))
    t = time.perf_counter()
    first = c.get("/api/analytics/volume/current")
    t_first = time.perf_counter() - t
    body = first.json()
    assert first.status_code == 200 and 0 < body["month"]["ladders"] < N_LADDERS
    t = time.perf_counter()
    c.get("/api/analytics/volume/current")
    t_cached = time.perf_counter() - t
    copy = c.app.state.po_accounts.for_path(1, db).get()
    t = time.perf_counter()
    recent = vol.load_recent(copy, min(vol.period_starts(now).values()))
    vol.current([(1, recent)], now)
    t_refresh = time.perf_counter() - t
    whole = vol.current([(1, report.load(copy))], now)
    assert {p: body[p] for p in ("day", "week", "month")} == whole
    with capsys.disabled():
        print(f"\nvolume/current on 50k ladders / {n_orders} orders: first {t_first:.2f}s, cached "
              f"{t_cached * 1000:.0f}ms, refresh {t_refresh * 1000:.0f}ms ({len(recent[0])} ladders read)")
    assert t_refresh < 2.0 and t_cached < 0.5


def test_load_recent_keeps_ladders_timed_by_any_field(tmp_path):
    from po_demo.store import Store
    path = str(tmp_path / "po_demo.db")
    s = Store(path)
    old = s.new_ladder(signal_id=1, chat_id="a", channel="A", asset="EURUSD_otc", direction="CALL",
                       aligned_entry_utc=D - 600, seen_utc=D - 700, status="won", created_utc=D - 700)
    new = s.new_ladder(signal_id=2, chat_id="a", channel="A", asset="EURUSD_otc", direction="CALL",
                       aligned_entry_utc=None, seen_utc=D + 50, status="won", created_utc=D + 60)
    for i, lid in enumerate((old, new)):
        s.insert_order(ladder_id=lid, level=0, attempt=0, stake=1.0 + i, payout_pct=85.0, request_id=f"r{i}",
                       status="settled", open_utc=D, close_utc=D + 300, result="win", pnl=0.85)
    s.db.close()
    lad, ords, sigs = vol.load_recent(path, D)
    assert [x["id"] for x in lad] == [new] and [o["stake"] for o in ords] == [2.0] and sigs == []
    assert vol.current([(1, (lad, ords, sigs))], D + H)["day"]["volume"] == 2.0
