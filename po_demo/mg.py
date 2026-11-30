"""Martingale ladder math, entry-time alignment and the statistics helpers used by the report."""
import math

MAX_LEVEL = 7


class PayoutError(Exception):
    """Payout unknown or too low to run a ladder."""


def round_cents(x):
    """Half-up rounding to cents (round() would bank-round exact halves)."""
    return math.floor(x * 100 + 0.5 + 1e-9) / 100.0


def ratio_from_pct(payout_pct, min_pct=60.0):
    """Net win per $1 stake from a payout percent. Raises PayoutError when unknown or under min_pct."""
    if payout_pct is None:
        raise PayoutError("payout unknown")
    if payout_pct < min_pct:
        raise PayoutError(f"payout {payout_pct}% under {min_pct}%")
    return payout_pct / 100.0


def next_stake_exact(lost_exact, base, r):
    """Unrounded stake that recovers lost_exact and still nets base*r on a win."""
    return (lost_exact + base * r) / r


def ladder(base, payout_pct, levels=MAX_LEVEL, min_pct=60.0):
    """Rounded stakes for levels 0..levels at a constant payout.

    Losses are carried unrounded so the ladder is base*((1+r)/r)**k per level; at 85% this gives
    1, 2.18, 4.74, 10.31, 22.44, 48.84, 106.30, 231.35.
    """
    r = ratio_from_pct(payout_pct, min_pct)
    out, lost = [], 0.0
    for lv in range(levels + 1):
        s = base if lv == 0 else next_stake_exact(lost, base, r)
        out.append(round_cents(s))
        lost += s
    return out


def ladder_cost(base, payout_pct, levels=MAX_LEVEL, min_pct=60.0):
    """What losing every level of a ladder at this payout would cost (sum of the rounded stakes)."""
    return round(sum(ladder(base, payout_pct, levels, min_pct)), 2)


def next_boundary(t, step=300, min_lead=1.0):
    """Next step-aligned UTC time strictly after t, with at least min_lead seconds left to send the order.

    Snad's rule: seen 09:16 or 09:19 -> 09:20; seen exactly 09:10:00 -> 09:15; seen 09:14:59.9 -> 09:20.
    """
    b = (math.floor(t / step) + 1) * step
    if b - t < min_lead:
        b += step
    return b


def break_even(r):
    """Win rate needed to break even at net payout ratio r."""
    return 1.0 / (1.0 + r)


def wilson(k, n, z=1.96):
    """(p, low, high) Wilson score interval; (0, 0, 1) when n is 0."""
    if n == 0:
        return (0.0, 0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (p, max(0.0, c - h), min(1.0, c + h))
