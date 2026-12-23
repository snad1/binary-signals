"""Traded volume (/api/analytics/volume and volume.csv): stakes of every placed order summed per day, ISO week and
month, overall, per channel and per account; multi-level, stopped and never-started ladders; time-zone day edges;
paging (defaults, limits, last page); parameter errors. Scoping on Postgres is in test_analytics_scoping."""
import csv
import io
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.analytics import volume as vol
from app.main import create_app
from conftest import make_settings, signed_in
from po_demo import report

D = int(datetime(2026, 12, 21, tzinfo=UTC).timestamp())  # Monday 2026-12-21 00:00 UTC, ISO week 52
H = 3600


def lad(i, t, status="won", pnl=0.0, channel="Alpha"):
    return {"id": i, "aligned_entry_utc": t, "created_utc": t, "seen_utc": t, "status": status, "pnl": pnl,
            "channel": channel, "chat_id": channel.lower()}


def order(i, lid, level, stake, status="settled"):
    return {"id": i, "ladder_id": lid, "level": level, "stake": stake, "status": status}


def fixture_rows():
    """Alpha: a direct win (1), a 3-level win (1 + 2.18 + 4.74), an aborted ladder after one loss (1), a
    cancelled-before-first-order ladder and a refused order (both add nothing). Beta: a full loss over 2 levels on
    Tuesday, and a ladder in January."""
    ladders = [lad(1, D + 9 * H, pnl=0.85), lad(2, D + 10 * H, pnl=0.85), lad(3, D + 11 * H, "aborted", -1.0),
               lad(4, D + 12 * H, "cancelled_by_user"), lad(5, D + 13 * H, "low_payout"),
               lad(6, D + 30 * H, "full_loss", -3.18, "Beta"), lad(7, D + 12 * 24 * H, "won", 0.9, "Beta")]
    orders = [order(1, 1, 0, 1.0), order(2, 2, 0, 1.0), order(3, 2, 1, 2.18), order(4, 2, 2, 4.74),
              order(5, 3, 0, 1.0), order(6, 3, 1, 2.18, "failed"), order(7, 5, 0, 1.0, "failed"),
              order(8, 6, 0, 1.0), order(9, 6, 1, 2.18), order(10, 7, 0, 1.0)]
    return ladders, orders, []


def test_period_keys_use_iso_weeks_and_the_zone():
    from zoneinfo import ZoneInfo
    assert vol.period_key(D, None, "day") == "2026-12-21"
    assert vol.period_key(D, None, "week") == "2026-W52"
    assert vol.period_key(D + 11 * 24 * H, None, "week") == "2026-W53"  # Friday 2027-01-01: ISO year 2026
    assert vol.period_key(D, None, "month") == "2026-12"
    assert vol.period_key(D - 1, ZoneInfo("Asia/Tokyo"), "day") == "2026-12-21"
    assert vol.period_key(D + H, ZoneInfo("America/New_York"), "day") == "2026-12-20"
    assert vol.period_key(D + H, ZoneInfo("Africa/Accra"), "day") == "2026-12-21"


def test_daily_total_sums_every_level_and_skips_unplaced_orders():
    out = vol.volume([(1, fixture_rows())], period="day")
    rows = {r["period"]: r for r in out["rows"]}
    assert [r["period"] for r in out["rows"]] == ["2027-01-02", "2026-12-22", "2026-12-21"]
    mon = rows["2026-12-21"]
    assert mon["volume"] == 1.0 + (1.0 + 2.18 + 4.74) + 1.0
    assert (mon["orders"], mon["ladders"], mon["won"], mon["full_loss"], mon["stopped"]) == (5, 3, 2, 0, 1)
    assert mon["pnl"] == 0.7 and mon["return_pct"] == pytest.approx(0.7 / 9.92)
    assert (mon["deepest_level"], mon["max_ladder_volume"], mon["biggest_stake"]) == (2, 7.92, 4.74)
    assert mon["avg_ladder_volume"] == round(9.92 / 3, 2)
    assert rows["2026-12-22"]["volume"] == 3.18 and rows["2026-12-22"]["full_loss"] == 1
    t = out["totals"]
    assert t["volume"] == 14.1 and t["orders"] == 8 and t["ladders"] == 5 and t["pnl"] == round(0.7 - 3.18 + 0.9, 2)
    assert out["periods"] == 3


def test_weekly_monthly_and_per_channel_rows_add_up_to_the_total():
    rows = fixture_rows()
    week = vol.volume([(1, rows)], period="week")["rows"]
    assert [(r["period"], r["volume"]) for r in week] == [("2026-W53", 1.0), ("2026-W52", 13.1)]
    month = vol.volume([(1, rows)], period="month")["rows"]
    assert [(r["period"], r["volume"]) for r in month] == [("2027-01", 1.0), ("2026-12", 13.1)]
    chan = vol.volume([(1, rows)], period="month", group="channel")
    assert [(r["period"], r["label"], r["volume"]) for r in chan["rows"]] == [
        ("2027-01", "Beta", 1.0), ("2026-12", "Alpha", 9.92), ("2026-12", "Beta", 3.18)]
    assert round(sum(r["volume"] for r in chan["rows"]), 2) == chan["totals"]["volume"] == 14.1


def test_per_account_rows_and_labels():
    other = ([lad(1, D + 9 * H, pnl=1.7, channel="Gamma")], [order(1, 1, 0, 2.0)], [])
    out = vol.volume([(1, fixture_rows()), (5, other)], period="month", group="account", labels={5: "Bob"})
    dec = [r for r in out["rows"] if r["period"] == "2026-12"]
    assert [(r["key"], r["label"], r["volume"]) for r in dec] == [("1", "Account 1", 13.1), ("5", "Bob", 2.0)]
    assert out["totals"]["volume"] == 16.1


def test_range_and_time_zone_move_ladders_across_day_edges():
    rows = ([lad(1, D - 30 * 60), lad(2, D + 30 * 60)], [order(1, 1, 0, 1.0), order(2, 2, 0, 2.0)], [])
    utc = vol.volume([(1, rows)])["rows"]
    assert [(r["period"], r["volume"]) for r in utc] == [("2026-12-21", 2.0), ("2026-12-20", 1.0)]
    accra = vol.volume([(1, rows)], tz="Africa/Accra")["rows"]
    assert [(r["period"], r["volume"]) for r in accra] == [("2026-12-21", 2.0), ("2026-12-20", 1.0)]
    lagos = vol.volume([(1, rows)], tz="Africa/Lagos")["rows"]  # UTC+1: both in the 21st
    assert [(r["period"], r["volume"]) for r in lagos] == [("2026-12-21", 3.0)]
    ranged = vol.volume([(1, rows)], start=D, end=D + 24 * H)
    assert ranged["totals"]["volume"] == 2.0


def test_empty_rows_give_zero_totals():
    out = vol.volume([(1, ([], [], []))])
    assert out["rows"] == [] and out["totals"]["volume"] == 0.0 and out["totals"]["return_pct"] is None


def test_unknown_period_or_group():
    with pytest.raises(ValueError):
        vol.volume([], period="year")


def test_api_matches_a_plain_sum_of_the_fixture_db(client, po_db):
    lad_, ords, _ = report.load(po_db)
    placed = sum(o["stake"] for o in ords if o["status"] != "failed" and o["stake"])
    r = client.get("/api/analytics/volume", params={"period": "month"})
    assert r.status_code == 200
    body = r.json()
    assert body["scope"] == "account" and body["account_id"] == 1 and body["tz"] == "UTC"
    assert body["totals"]["volume"] == round(placed, 2)
    assert (body["limit"], body["offset"]) == (50, 0)


def _many_days_db(tmp_path, days=30):
    from po_demo.store import Store
    path = tmp_path / "many" / "po_demo.db"
    s = Store(str(path))
    for d in range(days):
        t = D + d * 24 * H
        for ch in ("Alpha", "Beta"):
            lid = s.new_ladder(signal_id=d * 2 + (ch == "Beta"), chat_id=ch.lower(), channel=ch, asset="EURUSD_otc",
                               direction="CALL", aligned_entry_utc=t, seen_utc=t, status="won", final_level=0,
                               pnl=0.85, payout_pct=85.0, created_utc=t, ended_utc=t + 300)
            s.insert_order(ladder_id=lid, level=0, attempt=0, stake=1.0, payout_pct=85.0,
                           request_id=f"r{d}{ch}", status="settled", open_utc=t, close_utc=t + 300, result="win",
                           pnl=0.85, balance_before=1000.0)
    s.db.close()
    return str(path)


def test_paging_defaults_limits_and_last_page(tmp_path, signals_db):
    c = TestClient(signed_in(create_app(make_settings(tmp_path, _many_days_db(tmp_path), signals_db))))
    first = c.get("/api/analytics/volume", params={"group": "channel"}).json()
    assert first["total_rows"] == 60 and len(first["rows"]) == 50 and first["totals"]["volume"] == 60.0
    assert first["rows"][0]["period"] == "2027-01-19"
    last = c.get("/api/analytics/volume", params={"group": "channel", "offset": 50, "limit": 50}).json()
    assert len(last["rows"]) == 10 and last["rows"][-1]["period"] == "2026-12-21"
    keys = [(r["period"], r["key"]) for r in first["rows"] + last["rows"]]
    assert len(set(keys)) == 60
    past = c.get("/api/analytics/volume", params={"offset": 999}).json()
    assert past["rows"] == [] and past["total_rows"] == 30
    for bad in ({"limit": 0}, {"limit": 501}, {"offset": -1}, {"period": "year"}, {"group": "asset"},
                {"group": "account"}, {"tz": "Mars/Base"}):
        assert c.get("/api/analytics/volume", params=bad).status_code == 422, bad


def test_volume_csv_has_every_row_and_the_totals(tmp_path, signals_db):
    c = TestClient(signed_in(create_app(make_settings(tmp_path, _many_days_db(tmp_path), signals_db))))
    r = c.get("/api/analytics/export/volume.csv", params={"period": "week", "group": "channel"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'filename="volume_week_channel_1_start_now.csv"' in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert tuple(rows[0]) == vol.COLUMNS
    assert rows[-1]["period"] == "all" and float(rows[-1]["volume"]) == 60.0
    assert round(sum(float(x["volume"]) for x in rows[:-1]), 2) == 60.0
    assert c.get("/api/analytics/export/volume.csv", params={"period": "year"}).status_code == 422


def test_volume_on_50k_ladders_is_fast(tmp_path, signals_db, capsys):
    from test_analytics_perf import N_LADDERS, build_big_db
    db, n_orders = build_big_db(tmp_path / "big" / "po_demo.db")
    c = TestClient(signed_in(create_app(make_settings(tmp_path, db, signals_db))))
    times = {}
    for period, group in (("day", "total"), ("week", "channel"), ("month", "channel")):
        t = time.perf_counter()
        r = c.get("/api/analytics/volume", params={"period": period, "group": group})
        times[(period, group)] = time.perf_counter() - t
        assert r.status_code == 200 and r.json()["totals"]["ladders"] <= N_LADDERS
    t = time.perf_counter()
    c.get("/api/analytics/volume", params={"period": "month", "group": "channel", "offset": 3})
    cached = time.perf_counter() - t
    with capsys.disabled():
        print(f"\nvolume on 50k ladders / {n_orders} orders: "
              + ", ".join(f"{p}/{g} {s:.2f}s" for (p, g), s in times.items()) + f", cached page {cached * 1000:.0f}ms")
    # the first call also loads the rows from the snapshot; later ones only aggregate them
    assert times[("week", "channel")] < 10.0 and cached < 0.5
