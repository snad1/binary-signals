"""/api/analytics on the fixture db: parity with the 07:00 report (po_demo.report.plain) for all time and for ranges,
the extra figures (balance curve, skips, stopped-early reasons, per asset, feature splits with intervals and small-n
flags), time-zone math, the all-accounts merge, CSV export, parameter errors and the 60 s cache."""
import csv
import io

import pytest

from analytics_kit import render_plain
from app.analytics import compute
from app.analytics import features as fx
from app.analytics.cache import TTLCache
from app.summary import filter_range, summarize
from conftest import DAY, T0
from po_demo import mg, report

DAY1 = T0 - 8 * 3600  # 2027-01-15 00:00 UTC
DAY2 = DAY1 + DAY
NOW = T0 + 3 * DAY


@pytest.fixture
def rows(po_db):
    return report.load(po_db)


@pytest.mark.parametrize("start,end", [(None, None), (DAY1, DAY2), (DAY2, None), (None, DAY2), (T0 + 400, DAY2)])
def test_every_number_equals_the_0700_report_for_the_same_rows(rows, start, end):
    """report.plain() on the range's rows and the analytics numbers rendered the same way give the same text."""
    lad, ords, sigs = rows
    want = report.plain(*filter_range(lad, ords, sigs, start, end), now=NOW)
    got = compute.analytics(lad, ords, sigs, start, end, now=NOW)
    assert render_plain(got["summary"]) == want
    assert got["summary"]["ladders"] == summarize(lad, ords, sigs, start, end, now=NOW)["ladders"]


def test_api_matches_summary_and_report(client, rows):
    a = client.get("/api/analytics").json()
    s = client.get("/api/summary").json()
    for k in ("balance", "per_day", "ladders", "wins_per_level", "deepest", "biggest_stake", "most_in_one_ladder",
              "biggest_drop", "first_entry", "channels"):
        assert a["summary"][k] == s[k], k
    assert a["scope"] == "account" and a["account_id"] == 1 and a["min_n"] == 30
    assert render_plain(a["summary"]) == report.plain(*rows, now=NOW)


def test_extra_figures_on_the_fixture(rows):
    out = compute.analytics(*rows, now=NOW)
    curve = out["balance_curve"]
    assert len(curve) == 13 and curve[0]["balance"] == 900.85 and curve[-1]["balance"] == 473.54
    assert max(p["drawdown"] for p in curve) == pytest.approx(out["summary"]["biggest_drop"], abs=0.01)
    assert all(p["peak"] >= p["balance"] for p in curve)
    assert {(s["reason"], s["stage"], s["count"]) for s in out["skips"]} == {
        ("late", "signal", 1), ("no_equivalent", "signal", 1), ("capped", "ladder", 1)}
    st = out["stopped"]
    assert (st["count"], st["pnl"], st["by_reason"][0]["reason"]) == (1, -1.0, "aborted")
    assert st["ladders"][0]["ladder_id"] == 5
    (asset,) = [a for a in out["assets"] if a["asset"] == "EURUSD_otc"]
    assert (asset["ladders"], asset["won"], asset["full_loss"], asset["pnl"]) == (5, 2, 1, -426.46)
    assert asset["asset_class"] == "forex_otc" and asset["first_entry"]["n"] == 4
    assert out["first_entries"] == 4


def test_per_asset_rows_use_the_report_definitions(rows):
    """The one-pass per-asset rows equal report.group_stats run on each asset's ladders and orders."""
    import random
    lad, ords, sigs = rows
    rnd = random.Random(3)
    lad = [{**x, "asset": rnd.choice(["EURUSD_otc", "#AAPL_otc", "BTCUSD_otc"])} for x in lad]
    for r in compute.per_asset(lad, ords, sigs):
        group = [x for x in lad if x["asset"] == r["asset"]]
        ids = {x["id"] for x in group}
        st = report.group_stats(group, [o for o in ords if o["ladder_id"] in ids], [], NOW)
        assert (r["ladders"], r["finished"], r["won"], r["full_loss"], r["pnl"]) == (
            st["ladders"], st["finished"], st["lad_status"].get("won", 0), st["full_loss"], st["pnl"])
        assert r["deepest_level"] == report._deepest(st)[0]
        assert (r["first_entry"]["wins"], r["first_entry"]["n"]) == (st["l0_k"], st["l0_n"])
        if st["ratio"]:
            assert r["first_entry"]["break_even"] == pytest.approx(mg.break_even(st["ratio"]))


def test_feature_rows_have_wilson_intervals_break_even_and_small_n_flags(rows):
    out = compute.analytics(*rows, now=NOW)
    tables = {t["key"]: t for t in out["features"]}
    assert list(tables) == ["payout", "hour", "weekday", "direction", "asset_class", "channel", "accuracy", "lead"]
    (row,) = tables["payout"]["rows"]
    p, lo, hi = mg.wilson(1, 4)
    assert (row["label"], row["wins"], row["n"], row["rate"]) == ("85-89%", 1, 4, 0.25)
    assert (row["ci_low"], row["ci_high"]) == (pytest.approx(lo), pytest.approx(hi))
    assert row["break_even"] == pytest.approx(mg.break_even(0.85)) and row["small"] is True
    chans = {r["key"]: (r["wins"], r["n"]) for r in tables["channel"]["rows"]}
    assert chans == {"A": (1, 3), "B": (0, 1)}
    assert [r["key"] for r in tables["accuracy"]["rows"]] == ["no claim"]
    assert {r["key"] for r in tables["lead"]["rows"]} == {"2-5 min"}
    assert [r["key"] for r in tables["hour"]["rows"]] == ["08"]


def test_rate_row_small_n_boundary_and_empty():
    assert fx.rate_row("x", "x", 15, 29)["small"] is True
    assert fx.rate_row("x", "x", 15, 30)["small"] is False
    empty = fx.rate_row("x", "x", 0, 0)
    assert (empty["rate"], empty["ci_low"], empty["break_even"]) == (None, None, None)


def test_accuracy_claim_and_hour_split_with_a_time_zone(rows):
    lad, ords, sigs = rows
    acc = {lad[0]["signal_id"]: 87, lad[1]["signal_id"]: 92}
    out = compute.analytics(lad, ords, sigs, now=NOW, tz="Asia/Kolkata", accuracy=acc)
    tables = {t["key"]: t for t in out["features"]}
    assert {r["key"]: r["n"] for r in tables["accuracy"]["rows"]} == {"85-89%": 1, "90% and up": 1, "no claim": 2}
    assert [r["key"] for r in tables["hour"]["rows"]] == ["13"]  # 08:05-08:15 UTC = 13:35-13:45 IST
    assert out["tz"] == "Asia/Kolkata"


def test_per_day_follows_the_chosen_time_zone(rows):
    """UTC is the report's day; America/Los_Angeles (UTC-8) moves the 08:xx UTC entries to the previous day."""
    lad, ords, sigs = rows
    utc = compute.analytics(lad, ords, sigs, now=NOW)["summary"]["per_day"]
    la = compute.analytics(lad, ords, sigs, now=NOW, tz="America/Los_Angeles")["summary"]["per_day"]
    assert [d["date"] for d in utc] == ["2027-01-15", "2027-01-16"]
    assert [d["date"] for d in la] == ["2027-01-15", "2027-01-16"]
    late = compute.analytics(lad, ords, sigs, now=NOW, tz="Pacific/Kiritimati")["summary"]["per_day"]  # UTC+14
    assert [d["date"] for d in late] == ["2027-01-15", "2027-01-16"]
    early = compute.analytics(lad, ords, sigs, now=NOW, tz="Etc/GMT+10")["summary"]["per_day"]  # UTC-10
    assert [d["date"] for d in early] == ["2027-01-14", "2027-01-15"]
    assert [d["pnl"] for d in early] == [d["pnl"] for d in utc]


@pytest.mark.parametrize("asset,cls", [
    ("EURUSD_otc", "forex_otc"), ("EURUSD", "forex"), ("USDPKR_otc", "forex_otc"), ("BTCUSD_otc", "crypto"),
    ("TON-USD_otc", "crypto"), ("BNB-USD_otc", "crypto"), ("#AAPL_otc", "stocks"), ("Facebook_OTC", "stocks"),
    ("GME_otc", "stocks"), ("UKBrent_otc", "commodities"), ("XAUUSD_otc", "commodities"),
    ("USCrude_otc", "commodities"),
    ("SP500_otc", "indices"), ("", "other"), (None, "other")])
def test_asset_classes(asset, cls):
    assert fx.asset_class(asset) == cls


def test_buckets():
    assert fx.bucket(69.9, fx.PAYOUT_BUCKETS) == "under 70%"
    assert fx.bucket(70, fx.PAYOUT_BUCKETS) == "70-74%"
    assert fx.bucket(92, fx.PAYOUT_BUCKETS) == "90% and up"
    assert fx.bucket(None, fx.PAYOUT_BUCKETS) == "unknown"
    assert fx.bucket(59, fx.LEAD_BUCKETS) == "under 1 min" and fx.bucket(900, fx.LEAD_BUCKETS) == "15 min and more"


def test_balance_curve_is_thinned_but_keeps_the_low_and_the_end():
    orders = [{"id": i, "close_utc": 1000 + i, "open_utc": 1000 + i, "pnl": -1.0 if i == 2500 else 0.01}
              for i in range(5000)]
    pts = compute.balance_curve(orders, 100.0)
    assert len(pts) <= compute.CURVE_MAX_POINTS
    full = compute.balance_curve(orders[:1000], 100.0)
    assert len(full) == 1000
    every = compute.balance_curve(orders, 100.0, thin=False)
    assert pts[-1] == every[-1]
    assert every[2500] in pts  # the dip survives the thinning


def test_merged_accounts_add_balances_and_keep_ids_apart(rows):
    lad, ords, sigs = rows
    out = compute.analytics_for_accounts([(1, rows), (7, rows)], now=NOW)
    one = compute.analytics(lad, ords, sigs, now=NOW)["summary"]
    s = out["summary"]
    assert s["balance"]["start"] == 2 * one["balance"]["start"] and s["balance"]["pnl"] == 2 * one["balance"]["pnl"]
    assert s["ladders"]["total"] == 2 * one["ladders"]["total"]
    assert s["ladders"]["won"] == 2 * one["ladders"]["won"]
    assert s["biggest_stake"] == one["biggest_stake"]
    assert s["most_in_one_ladder"] == one["most_in_one_ladder"]  # ladder ids did not collide
    assert [r["account_id"] for r in out["accounts"]] == [1, 7]
    assert out["accounts"][1]["balance"] == one["balance"]
    assert {x["account_id"] for x in out["stopped"]["ladders"]} == {1, 7}


def test_range_and_tz_errors(client):
    assert client.get("/api/analytics", params={"from": "nope"}).status_code == 422
    assert client.get("/api/analytics", params={"from": DAY2, "to": DAY1}).status_code == 422
    assert client.get("/api/analytics", params={"tz": "Mars/Olympus"}).status_code == 422
    assert client.get("/api/analytics", params={"account_id": "x"}).status_code == 422
    assert client.get("/api/analytics", params={"tz": "Africa/Accra"}).status_code == 200


def test_owner_all_without_postgres_is_the_legacy_database(client):
    a = client.get("/api/analytics", params={"account_id": "all"}).json()
    assert a["scope"] == "all" and [r["account_id"] for r in a["accounts"]] == [1]
    assert a["summary"]["ladders"]["total"] == 5


def test_csv_export_of_ladders_and_orders_for_a_range(client):
    r = client.get("/api/analytics/export/ladders.csv", params={"from": DAY1, "to": DAY2})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'filename="ladders_1_' in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert [x["id"] for x in rows] == ["1", "2"] and rows[0]["account_id"] == "1"
    assert rows[1]["status"] == "won" and rows[1]["final_level"] == "2"
    o = list(csv.DictReader(io.StringIO(client.get("/api/analytics/export/orders.csv").text)))
    assert len(o) == 4 + 8 + 1 and {x["ladder_id"] for x in o} == {"1", "2", "3", "5"}
    assert client.get("/api/analytics/export/secrets.csv").status_code == 404


def test_csv_cells_cannot_become_formulas():
    from app.analytics.export import to_csv
    text = to_csv([{"a": "=HYPERLINK(1)", "b": -3.5, "c": None, "d": "+x"}], ("a", "b", "c", "d"))
    assert text.splitlines()[1] == "'=HYPERLINK(1),-3.5,,'+x"


def test_results_are_cached_for_60_seconds():
    t = [0.0]
    cache = TTLCache(60, clock=lambda: t[0])
    calls = []
    make = lambda: calls.append(1) or len(calls)  # noqa: E731
    assert cache.get_or_make("k", make) == 1
    t[0] = 59.9
    assert cache.get_or_make("k", make) == 1
    t[0] = 60.0
    assert cache.get_or_make("k", make) == 2
    assert (cache.hits, cache.misses) == (1, 2)


def test_an_expired_value_is_served_while_one_background_refresh_runs():
    t = [0.0]
    queued = []
    cache = TTLCache(60, clock=lambda: t[0], spawn=queued.append)
    n = [0]

    def make():
        n[0] += 1
        return n[0]

    assert cache.get_or_make("k", make, stale_ok=True) == 1
    t[0] = 61
    assert cache.get_or_make("k", make, stale_ok=True) == 1
    assert cache.get_or_make("k", make, stale_ok=True) == 1
    assert len(queued) == 1  # one refresh per key, however many requests arrive meanwhile
    queued.pop()()
    assert cache.get_or_make("k", make, stale_ok=True) == 2 and cache.stale == 2


def test_a_failed_background_refresh_keeps_the_old_value():
    t = [0.0]
    queued = []
    cache = TTLCache(60, clock=lambda: t[0], spawn=queued.append)
    cache.get_or_make("k", lambda: "old", stale_ok=True)
    t[0] = 61

    def boom():
        raise RuntimeError("snapshot gone")

    assert cache.get_or_make("k", boom, stale_ok=True) == "old"
    queued.pop()()
    assert cache.get_or_make("k", lambda: "new", stale_ok=True) == "old"
    queued.pop()()
    assert cache.get_or_make("k", lambda: "x", stale_ok=True) == "new"


def test_endpoint_uses_the_cache_and_one_row_load_per_snapshot(client, monkeypatch):
    from app.analytics import routes
    calls = []
    real = routes.compute.analytics
    monkeypatch.setattr(routes.compute, "analytics", lambda *a, **k: calls.append(1) or real(*a, **k))
    for _ in range(3):
        assert client.get("/api/analytics", params={"from": DAY1}).status_code == 200
    assert len(calls) == 1
    client.get("/api/analytics", params={"from": DAY2})
    assert len(calls) == 2
