"""Ladder stake math, the next-5-minute-boundary rule, and the stats helpers."""
import datetime as dt
import itertools

import pytest
from po_demo import mg


def test_ladder_at_85_percent_matches_snads_table():
    assert mg.ladder(1.0, 85) == [1.0, 2.18, 4.74, 10.31, 22.44, 48.84, 106.30, 231.35]
    assert sum(mg.ladder(1.0, 85)) == pytest.approx(427.16)


@pytest.mark.parametrize("pct", [60, 70, 80, 85, 90, 92, 95])
def test_win_at_any_level_nets_about_one_base_payout(pct):
    stakes = mg.ladder(1.0, pct)
    r = pct / 100.0
    assert all(b > a for a, b in itertools.pairwise(stakes))
    for k, s in enumerate(stakes):
        net = s * r - sum(stakes[:k])
        assert net == pytest.approx(r, abs=0.01 * (k + 1))


@pytest.mark.parametrize("pct", [None, 0, 59.99])
def test_unknown_or_low_payout_refused(pct):
    with pytest.raises(mg.PayoutError):
        mg.ratio_from_pct(pct)
    with pytest.raises(mg.PayoutError):
        mg.ladder(1.0, pct)


def test_payout_60_allowed():
    assert mg.ratio_from_pct(60) == pytest.approx(0.6)


def test_round_cents_half_up():
    assert mg.round_cents(2.175) == 2.18
    assert mg.round_cents(4.7370242) == 4.74


def _ts(hh, mm, ss=0.0):
    base = dt.datetime(2026, 11, 30, hh, mm, int(ss), tzinfo=dt.UTC).timestamp()
    return base + (ss - int(ss))


def _hm(t):
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%H:%M:%S")


@pytest.mark.parametrize("seen,want", [
    ((9, 16), "09:20:00"),
    ((9, 19), "09:20:00"),
    ((9, 10, 0.0), "09:15:00"),       # never the minute it arrives
    ((9, 14, 58.5), "09:15:00"),      # 1.5 s left: enough to send
    ((9, 14, 59.0), "09:15:00"),      # exactly 1 s left
    ((9, 14, 59.9), "09:20:00"),      # 0.1 s left: too late, next boundary
    ((23, 58), "00:00:00"),
])
def test_next_boundary_rule(seen, want):
    assert _hm(mg.next_boundary(_ts(*seen))) == want


def test_next_boundary_after_settle_gives_following_boundary():
    # Level 0 at 09:20 closes 09:25; the result arrives just after, so level 1 goes at 09:30.
    assert _hm(mg.next_boundary(_ts(9, 25, 1.0))) == "09:30:00"
    assert _hm(mg.next_boundary(_ts(9, 20))) == "09:25:00"


def test_wilson_and_break_even():
    p, lo, hi = mg.wilson(54, 100)
    assert p == pytest.approx(0.54)
    assert lo < 0.54 < hi
    assert mg.wilson(0, 0) == (0.0, 0.0, 1.0)
    assert mg.break_even(0.85) == pytest.approx(0.5405, abs=1e-4)


def test_ladder_cost_by_payout():
    assert mg.ladder_cost(1.0, 92) == pytest.approx(330.14, abs=0.02)
    assert mg.ladder_cost(1.0, 85) == pytest.approx(427.16, abs=0.02)
    assert mg.ladder_cost(1.0, 80) == pytest.approx(524.68, abs=0.02)
    assert mg.ladder_cost(1.0, 70) == pytest.approx(846.35, abs=0.02)
