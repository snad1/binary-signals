"""/api/summary numbers on the fixture db, range filtering, parameter errors, and parity with the 07:00 report."""
import pytest

from app.summary import summarize
from conftest import DAY, T0
from po_demo import report

DAY1 = T0 - 8 * 3600  # 2027-01-15 00:00 UTC
DAY2 = DAY1 + DAY


def test_summary_all_time_numbers(client):
    r = client.get("/api/summary")
    assert r.status_code == 200
    s = r.json()
    assert s["balance"] == {"start": 900.0, "end": 473.54, "pnl": -426.46, "pnl_pct": pytest.approx(-426.46 / 900)}
    assert s["per_day"] == [{"date": "2027-01-15", "ladders": 2, "pnl": 1.7},
                            {"date": "2027-01-16", "ladders": 2, "pnl": -428.16}]
    lad = s["ladders"]
    assert (lad["total"], lad["finished"], lad["won"], lad["full_loss"]) == (5, 3, 2, 1)
    assert (lad["stopped_early"], lad["stopped_early_pnl"]) == (1, -1.0)
    assert lad["by_status"] == {"won": 2, "full_loss": 1, "capped": 1, "aborted": 1}
    assert s["wins_per_level"] == [{"level": 0, "label": "direct", "count": 1},
                                   {"level": 2, "label": "MG2", "count": 1}]
    assert s["deepest"] == {"level": 7, "count": 1}
    assert s["biggest_stake"] == 231.35
    assert s["most_in_one_ladder"] == 427.16
    assert s["biggest_drop"] == pytest.approx(428.16, abs=0.01)
    fe = s["first_entry"]
    assert (fe["wins"], fe["n"], fe["rate"]) == (1, 4, 0.25)
    assert fe["break_even"] == pytest.approx(1 / 1.85)
    assert fe["verdict"] == "not_significant"
    assert s["signals"] == 7
    assert s["halted"] is False and s["data_as_of"] is not None
    chans = {c["name"]: c for c in s["channels"]}
    assert set(chans) == {"A", "B"}
    assert (chans["A"]["ladders"], chans["A"]["won"], chans["A"]["skipped_late"]) == (3, 2, 1)
    assert (chans["B"]["full_loss"], chans["B"]["skipped_no_equivalent"], chans["B"]["deepest_level"]) == (1, 1, 7)
    assert chans["B"]["pnl"] == -427.16


def test_summary_matches_the_0700_report_text(po_db):
    """Same definitions as po_demo.report.plain(): every number it prints shows up the same here."""
    ladders, orders, signals = report.load(po_db)
    now = T0 + 3 * DAY
    text = report.plain(ladders, orders, signals, now=now)
    s = summarize(ladders, orders, signals, now=now)
    b = s["balance"]
    assert f"Balance: ${b['start']:,.2f} at start -> ${b['end']:,.2f} now" in text
    lad = s["ladders"]
    assert (f"Ladders: {lad['finished']} finished, {lad['won']} won, {lad['full_loss']} lost all the way, "
            f"{lad['stopped_early']} stopped early") in text
    assert "Won at: " + " · ".join(f"{w['label']} {w['count']}" for w in s["wins_per_level"]) in text
    assert (f"Deepest Martingale: MG{s['deepest']['level']} ({s['deepest']['count']}x) | biggest stake "
            f"${s['biggest_stake']:,.2f} | most in one ladder ${s['most_in_one_ladder']:,.2f}") in text
    assert f"Biggest drop in balance: -${s['biggest_drop']:,.2f}" in text
    fe = s["first_entry"]
    assert f"First entry right: {fe['rate']:.0%} of {fe['n']} (break-even {fe['break_even']:.0%})" in text


def test_summary_range_day1_only(client):
    s = client.get("/api/summary", params={"from": DAY1, "to": DAY2}).json()
    assert s["range"] == {"start": DAY1, "end": DAY2}
    assert s["balance"] == {"start": 900.0, "end": 901.7, "pnl": 1.7, "pnl_pct": pytest.approx(1.7 / 900)}
    assert s["ladders"]["total"] == 2 and s["ladders"]["full_loss"] == 0
    assert s["deepest"]["level"] == 2
    assert [c["name"] for c in s["channels"]] == ["A"]
    assert s["channels"][0]["skipped_late"] == 1
    assert s["signals"] == 3


def test_summary_range_day2_iso_params(client):
    s = client.get("/api/summary", params={"from": "2027-01-16T00:00:00Z", "to": "2027-01-17"}).json()
    assert s["range"]["start"] == DAY2
    assert s["balance"]["start"] == 901.7
    assert s["balance"]["pnl"] == -428.16
    assert s["ladders"]["total"] == 3 and s["ladders"]["stopped_early"] == 1
    chans = {c["name"]: c for c in s["channels"]}
    assert chans["B"]["skipped_no_equivalent"] == 1
    assert chans["A"]["skipped_late"] == 0


def test_summary_accepts_millisecond_epochs(client):
    s = client.get("/api/summary", params={"from": DAY1 * 1000, "to": DAY2 * 1000}).json()
    assert s["range"] == {"start": DAY1, "end": DAY2}


def test_summary_empty_range_is_zeroes_not_an_error(client):
    s = client.get("/api/summary", params={"from": T0 + 30 * DAY}).json()
    assert s["ladders"]["total"] == 0
    assert s["balance"] == {"start": None, "end": None, "pnl": 0.0, "pnl_pct": None}
    assert s["biggest_stake"] is None and s["channels"] == []


@pytest.mark.parametrize("params", [{"from": "yesterday"}, {"to": "2027-13-01"}])
def test_summary_rejects_bad_times(client, params):
    r = client.get("/api/summary", params=params)
    assert r.status_code == 422
    assert "epoch" in r.json()["detail"]


def test_summary_rejects_inverted_range(client):
    r = client.get("/api/summary", params={"from": DAY2, "to": DAY1})
    assert r.status_code == 422


def test_summary_503_when_bot_db_missing(tmp_path, signals_db):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from conftest import make_settings, signed_in
    c = TestClient(signed_in(create_app(make_settings(tmp_path, str(tmp_path / "nope.db"), signals_db))))
    r = c.get("/api/summary")
    assert r.status_code == 503
    assert "not readable" in r.json()["detail"]
