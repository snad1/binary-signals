"""Martingale stake math. ratio = net payout per $1 stake (payout/stake - 1)."""
import math

BASE = 1.0
MAX_LEVEL = 7          # levels 0..7 -> up to 8 trades
MIN_STAKE = 0.35


def ceil_cents(x):
    return math.ceil(round(x * 100, 6)) / 100.0


def next_stake(lost_so_far, base, ratio):
    """Stake that recovers everything lost so far and nets base*ratio on a win."""
    if ratio <= 0:
        raise ValueError("payout ratio must be > 0")
    return max(MIN_STAKE, ceil_cents((lost_so_far + base * ratio) / ratio))


def ladder(base, ratio, levels=MAX_LEVEL):
    """Stakes for levels 0..levels assuming constant ratio."""
    out, lost = [], 0.0
    for lv in range(levels + 1):
        s = base if lv == 0 else next_stake(lost, base, ratio)
        out.append(s)
        lost += s
    return out


def break_even(ratio):
    return 1.0 / (1.0 + ratio)


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (p, max(0.0, c - h), min(1.0, c + h))
