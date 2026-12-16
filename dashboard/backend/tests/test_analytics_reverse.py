"""Analytics for the channel Reverse switch: ladders traded as posted vs reversed (report figures, first-entry rate,
95% range, break-even, P&L) and the shadow comparison (every channel's settled first entries judged as posted and
as the opposite direction), from recorded rows only. Old databases without the columns count as not reversed."""
import csv
import io

import pytest
from fastapi.testclient import TestClient

from app import summary
from app.analytics import compute
from app.main import create_app
from conftest import T0, make_settings, signed_in
from po_demo import mg, report
from po_demo.store import Store

NOW = T0 + 86_400


def _ladder(s, lid, chat, rev, results, traded="CALL", payout=80.0, shared=()):
    """One ladder with its orders (level 0 first) and its signal; `shared` adds other channels' signals on it as
    (signal id, chat, reversed)."""
    posted = ({"CALL": "PUT", "PUT": "CALL"}[traded]) if rev else traded
    t = T0 + lid * 1000
    won = results[-1] == "win"
    pnl = 0.0
    for lv, r in enumerate(results):
        stake = 1.0 * (2 ** lv)
        p = round(stake * payout / 100, 2) if r == "win" else (0.0 if r == "tie" else -stake)
        pnl += p
        s.insert_order(ladder_id=lid, level=lv, attempt=0, stake=stake, payout_pct=payout, request_id=f"r{lid}-{lv}",
                       status="settled", open_utc=t + lv * 300, close_utc=t + lv * 300 + 300, result=r, pnl=p,
                       balance_before=1000.0)
    got = s.new_ladder(signal_id=lid, chat_id=chat, channel=chat.upper(), asset="EURUSD_otc", direction=traded,
                       signal_direction=posted, reversed=int(rev), aligned_entry_utc=t, seen_utc=t - 60,
                       status="won" if won else "full_loss", final_level=len(results) - 1, pnl=round(pnl, 2),
                       payout_pct=payout, ended_utc=t + 3000)
    assert got == lid
    s.add_signal(signal_id=lid, chat_id=chat, channel=chat.upper(), direction=posted, traded_direction=traded,
                 reversed=int(rev), status="scheduled", ladder_id=lid, seen_utc=t - 60)
    for sid, ch, r in shared:
        s.add_signal(signal_id=sid, chat_id=ch, channel=ch.upper(), status="shared", ladder_id=lid, seen_utc=t - 30,
                     reversed=int(r), direction=({"CALL": "PUT", "PUT": "CALL"}[traded]) if r else traded,
                     traded_direction=traded)


def build_db(path):
    """Channel a (as posted): first entries win, win, loss. Channel b (reversed): traded win, loss, loss, loss.
    Ladder 8: a's CALL, shared by b's reversed PUT."""
    s = Store(str(path))
    _ladder(s, 1, "a", False, ["win"])
    _ladder(s, 2, "a", False, ["win"])
    _ladder(s, 3, "a", False, ["loss", "win"])
    _ladder(s, 4, "b", True, ["win"], traded="PUT")
    _ladder(s, 5, "b", True, ["loss", "win"])
    _ladder(s, 6, "b", True, ["loss", "loss"])
    _ladder(s, 7, "b", True, ["loss", "win"], traded="PUT")
    _ladder(s, 8, "a", False, ["win"], shared=((108, "b", True),))
    s.db.close()
    return str(path)


@pytest.fixture
def rows(tmp_path):
    return report.load(build_db(tmp_path / "rev" / "po_demo.db"))


def _shadow(out):
    return {r["channel"]: r for r in out["reverse"]["shadow"]}


def test_shadow_judges_every_first_entry_both_ways(rows):
    sh = _shadow(compute.analytics(*rows, now=NOW))
    a, b, al = sh["A"], sh["B"], sh["All channels"]
    # a as posted: ladders 1, 2, 8 won, 3 lost
    assert (a["n"], a["reversed_n"], a["as_posted"]["wins"], a["opposite"]["wins"]) == (4, 0, 3, 1)
    # b traded the opposite: traded wins (4, 8) are as-posted losses, traded losses (5, 6, 7) as-posted wins
    assert (b["n"], b["reversed_n"], b["as_posted"]["wins"], b["opposite"]["wins"]) == (5, 5, 3, 2)
    # all channels: one row per first entry, judged by the ladder's own flag (ladder 8 counts once, as posted)
    assert (al["n"], al["reversed_n"], al["as_posted"]["wins"], al["opposite"]["wins"]) == (8, 4, 6, 2)
    assert al["all"] is True and list(sh)[0] == "All channels"
    for r in sh.values():
        assert r["as_posted"]["wins"] + r["opposite"]["wins"] == r["n"]
        p, lo, hi = mg.wilson(r["opposite"]["wins"], r["n"])
        assert (r["opposite"]["rate"], r["opposite"]["ci_low"], r["opposite"]["ci_high"]) == (p, lo, hi)
        assert r["as_posted"]["break_even"] == pytest.approx(mg.break_even(0.8))
        assert r["as_posted"]["small"] is True


def test_ties_are_not_first_entries_on_either_side():
    lad = [{"id": 1, "channel": "A", "chat_id": "a", "reversed": 1, "direction": "PUT", "asset": "X", "signal_id": 1}]
    ords = [{"ladder_id": 1, "level": 0, "result": "tie", "payout_pct": 80, "open_utc": T0},
            {"ladder_id": 1, "level": 0, "result": "win", "payout_pct": 80, "open_utc": T0 + 300}]
    entries = compute.first_entries(lad, ords[:1], [], {})
    assert entries == [] and compute.shadow_opposite(entries) == []
    (row,) = [r for r in compute.shadow_opposite(compute.first_entries(lad, ords[1:], [], {})) if not r["all"]]
    assert (row["n"], row["as_posted"]["wins"], row["opposite"]["wins"]) == (1, 0, 1)


def test_reversed_and_as_posted_ladders_side_by_side(rows):
    groups = {g["key"]: g for g in compute.analytics(*rows, now=NOW)["reverse"]["groups"]}
    norm, rev = groups["normal"], groups["reversed"]
    assert (norm["ladders"], norm["won"], norm["full_loss"]) == (4, 4, 0)
    assert (rev["ladders"], rev["won"], rev["full_loss"]) == (4, 3, 1)
    assert norm["pnl"] == pytest.approx(0.8 * 3 + (-1 + 1.6))
    assert rev["pnl"] == pytest.approx(0.8 + 2 * (-1 + 1.6) + (-1 - 2))
    assert (norm["first_entry"]["wins"], norm["first_entry"]["n"]) == (3, 4)
    assert (rev["first_entry"]["wins"], rev["first_entry"]["n"]) == (1, 4)
    assert rev["first_entry"]["break_even"] == pytest.approx(mg.break_even(0.8))
    assert norm["label"] == "As posted" and rev["label"] == "Reversed"


def test_reverse_split_uses_the_report_definitions(rows):
    """The one-pass split equals report.group_stats run on each group's own rows."""
    lad, ords, sigs = rows
    for g in compute.reverse_split(lad, ords):
        want = g["key"] == "reversed"
        sub = [x for x in lad if bool(x["reversed"]) == want]
        ids = {x["id"] for x in sub}
        st = report.group_stats(sub, [o for o in ords if o["ladder_id"] in ids],
                                [s for s in sigs if s["ladder_id"] in ids], NOW)
        assert (g["ladders"], g["finished"], g["won"], g["full_loss"], g["pnl"]) == (
            st["ladders"], st["finished"], st["lad_status"].get("won", 0), st["full_loss"], st["pnl"])
        assert g["first_entry"] == pytest.approx(summary._first_entry(st))


def test_database_from_before_reverse_counts_as_posted(rows):
    lad, ords, sigs = rows
    old = ([{k: v for k, v in x.items() if k not in ("reversed", "signal_direction")} for x in lad], ords,
           [{k: v for k, v in s.items() if k not in ("reversed", "traded_direction")} for s in sigs])
    out = compute.analytics(*old, now=NOW)
    groups = {g["key"]: g for g in out["reverse"]["groups"]}
    assert groups["reversed"]["ladders"] == 0 and groups["normal"]["ladders"] == 8
    assert all(r["reversed_n"] == 0 for r in out["reverse"]["shadow"])


def test_api_and_csv_carry_the_reverse_figures(tmp_path, signals_db):
    db = build_db(tmp_path / "rev" / "po_demo.db")
    c = TestClient(signed_in(create_app(make_settings(tmp_path, db, signals_db))))
    body = c.get("/api/analytics").json()
    assert [g["key"] for g in body["reverse"]["groups"]] == ["normal", "reversed"]
    assert {r["channel"] for r in body["reverse"]["shadow"]} == {"All channels", "A", "B"}
    rows = list(csv.DictReader(io.StringIO(c.get("/api/analytics/export/ladders.csv").text)))
    assert [(r["direction"], r["signal_direction"], r["reversed"]) for r in rows[3:5]] == [
        ("PUT", "CALL", "1"), ("CALL", "PUT", "1")]
