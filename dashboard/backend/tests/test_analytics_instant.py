"""Analytics for the channel Instant entry switch: ladders whose first order waited for the entry time vs went in as
soon as the signal was seen (report figures, first-entry rate, P&L, average delay), the Live ladder views and the
ladders CSV. Old databases without the columns count as scheduled."""
import csv
import io

import pytest
from fastapi.testclient import TestClient

from app import summary
from app.analytics import compute
from app.live import status
from app.main import create_app
from conftest import T0, make_settings, signed_in
from po_demo import report
from po_demo.store import Store

NOW = T0 + 86_400


def _ladder(s, lid, instant, results, payout=80.0, ladder_status=None):
    t = T0 + lid * 1000
    pnl = 0.0
    for lv, r in enumerate(results):
        stake = 1.0 * (2 ** lv)
        p = round(stake * payout / 100, 2) if r == "win" else -stake
        pnl += p
        s.insert_order(ladder_id=lid, level=lv, attempt=0, stake=stake, payout_pct=payout, request_id=f"r{lid}-{lv}",
                       status="settled", open_utc=t + lv * 300, close_utc=t + lv * 300 + 300, result=r, pnl=p,
                       balance_before=1000.0)
    sched = t + 240 if instant else t
    s.new_ladder(signal_id=lid, chat_id="p", channel="PocketSignals", asset="EURUSD_otc", direction="CALL",
                 aligned_entry_utc=t, seen_utc=t if instant else t - 200, instant=int(instant),
                 scheduled_entry_utc=sched, placed_utc=t, seen_to_place_s=0.0 if instant else 200.0,
                 schedule_to_place_s=t - sched,
                 status=ladder_status or ("won" if results[-1] == "win" else "full_loss"),
                 final_level=len(results) - 1, pnl=round(pnl, 2), payout_pct=payout, ended_utc=t + 3000)
    s.add_signal(signal_id=lid, chat_id="p", channel="PocketSignals", direction="CALL", status="scheduled",
                 ladder_id=lid, seen_utc=t, instant=int(instant))


def build_db(path):
    """Scheduled: first entries win, loss (then won). Instant: win, loss, loss (full loss)."""
    s = Store(str(path))
    _ladder(s, 1, False, ["win"])
    _ladder(s, 2, False, ["loss", "win"])
    _ladder(s, 3, True, ["win"])
    _ladder(s, 4, True, ["loss", "win"])
    _ladder(s, 5, True, ["loss", "loss"])
    s.db.close()
    return str(path)


@pytest.fixture
def db(tmp_path):
    return build_db(tmp_path / "inst" / "po_demo.db")


def test_instant_and_scheduled_ladders_side_by_side(db):
    groups = {g["key"]: g for g in compute.analytics(*report.load(db), now=NOW)["instant"]["groups"]}
    sch, ins = groups["scheduled"], groups["instant"]
    assert (sch["ladders"], sch["won"], sch["full_loss"]) == (2, 2, 0)
    assert (ins["ladders"], ins["won"], ins["full_loss"]) == (3, 2, 1)
    assert (sch["first_entry"]["wins"], sch["first_entry"]["n"]) == (1, 2)
    assert (ins["first_entry"]["wins"], ins["first_entry"]["n"]) == (1, 3)
    assert ins["pnl"] == pytest.approx(0.8 + (-1 + 1.6) + (-1 - 2))
    assert (sch["avg_schedule_to_place_s"], ins["avg_schedule_to_place_s"]) == (0.0, -240.0)
    assert sch["label"] == "At the entry time" and ins["label"] == "Instant entry"


def test_instant_split_uses_the_report_definitions(db):
    lad, ords, sigs = report.load(db)
    for g in compute.instant_split(lad, ords):
        want = g["key"] == "instant"
        sub = [x for x in lad if bool(x["instant"]) == want]
        ids = {x["id"] for x in sub}
        st = report.group_stats(sub, [o for o in ords if o["ladder_id"] in ids],
                                [s for s in sigs if s["ladder_id"] in ids], NOW)
        assert (g["ladders"], g["finished"], g["won"], g["full_loss"], g["pnl"]) == (
            st["ladders"], st["finished"], st["lad_status"].get("won", 0), st["full_loss"], st["pnl"])
        assert g["first_entry"] == pytest.approx(summary._first_entry(st))


def test_database_from_before_instant_counts_as_scheduled(db):
    lad, ords, sigs = report.load(db)
    gone = ("instant", "scheduled_entry_utc", "placed_utc", "seen_to_place_s", "schedule_to_place_s")
    old = [{k: v for k, v in x.items() if k not in gone} for x in lad]
    groups = {g["key"]: g for g in compute.analytics(old, ords, sigs, now=NOW)["instant"]["groups"]}
    assert groups["instant"]["ladders"] == 0 and groups["scheduled"]["ladders"] == 5
    assert groups["scheduled"]["avg_schedule_to_place_s"] is None


def test_live_views_mark_instant_ladders(db):
    data = status.read_bot(db, NOW)
    assert {r["id"]: r["instant"] for r in data.recent} == {1: False, 2: False, 3: True, 4: True, 5: True}


def test_api_and_csv_carry_the_instant_figures(tmp_path, signals_db, db):
    c = TestClient(signed_in(create_app(make_settings(tmp_path, db, signals_db))))
    body = c.get("/api/analytics").json()
    assert [g["key"] for g in body["instant"]["groups"]] == ["scheduled", "instant"]
    assert [g["ladders"] for g in body["instant"]["groups"]] == [2, 3]
    rows = list(csv.DictReader(io.StringIO(c.get("/api/analytics/export/ladders.csv").text)))
    assert [(r["instant"], r["schedule_to_place_s"], r["seen_to_place_s"]) for r in rows] == [
        ("0", "0.0", "200.0"), ("0", "0.0", "200.0"), ("1", "-240.0", "0.0"), ("1", "-240.0", "0.0"),
        ("1", "-240.0", "0.0")]
    assert all(r["placed_utc"] for r in rows)
