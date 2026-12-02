"""Server-side stake preview (Epic 5.4), computed with the bot's own po_demo.mg so it matches what the bot stakes.

Stakes per level are po_demo.mg.ladder; a full loss is po_demo.mg.ladder_cost, which the bot also uses for its
ladder cost cap. Net win at level k is the payout on that stake minus every earlier stake.
"""
from typing import Any

from po_demo import mg

COST_TABLE_PAYOUTS = (70, 80, 85, 90, 92)
SLIDER = (50, 95)


def _net(stake: float, r: float, lost: float) -> float:
    return round(stake * r - lost, 2)


def ladder_break_even(stakes: list[float], r: float) -> float:
    """First-entry win rate p at which a whole ladder breaks even, if every order wins with the same p
    independently (ties ignored): sum over k of p(1-p)^k * net_k equals (1-p)^(levels+1) * full-loss cost."""
    nets, lost = [], 0.0
    for s in stakes:
        nets.append(s * r - lost)
        lost += s

    def ev(p: float) -> float:
        q, total = 1.0, 0.0
        for n in nets:
            total += q * p * n
            q *= 1 - p
        return total - q * lost

    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if ev(mid) < 0:
            lo = mid
        else:
            hi = mid
    return round(hi, 4)


def full_loss_costs(v: dict[str, Any]) -> list[dict[str, Any]]:
    """Full-loss cost at the usual payouts; None where the hard floor refuses that payout."""
    out = []
    for p in COST_TABLE_PAYOUTS:
        try:
            cost = mg.ladder_cost(v["base_stake"], p, v["max_level"], v["min_payout_pct"])
        except mg.PayoutError:
            cost = None
        cap = v["max_ladder_cost"]
        out.append({"payout_pct": p, "cost": cost, "over_cap": cost is not None and cap is not None
                    and cost > cap + 1e-9, "below_entry": p < v["min_entry_payout_pct"]})
    return out


def preview(v: dict[str, Any], payout_pct: float, balance: float | None) -> dict[str, Any]:
    """Stake table and what would block a new ladder at `payout_pct`, for a VALID value set."""
    base, levels, floor = v["base_stake"], v["max_level"], v["min_payout_pct"]
    out: dict[str, Any] = {"payout_pct": payout_pct, "refused": None, "rows": [], "full_loss_cost": None,
                           "break_even_order": None, "break_even_ladder": None, "blocks": [],
                           "balance": balance, "balance_runs_out_at": None, "costs": full_loss_costs(v)}
    try:
        stakes = mg.ladder(base, payout_pct, levels, floor)
    except mg.PayoutError:
        out["refused"] = f"{payout_pct:g} % is under the hard payout floor ({floor:g} %): the bot refuses it."
        return out
    r = payout_pct / 100.0
    cost = mg.ladder_cost(base, payout_pct, levels, floor)
    lost = 0.0
    for k, s in enumerate(stakes):
        out["rows"].append({"level": k, "stake": s, "cumulative": round(lost + s, 2), "net_win": _net(s, r, lost)})
        lost += s
    out["full_loss_cost"] = cost
    out["break_even_order"] = round(mg.break_even(r), 4)
    out["break_even_ladder"] = ladder_break_even(stakes, r)

    blocks = []
    if payout_pct < v["min_entry_payout_pct"]:
        blocks.append(f"No new ladder starts: {payout_pct:g} % is under the minimum payout to start "
                      f"({v['min_entry_payout_pct']:g} %).")
    cap = v["max_ladder_cost"]
    if cap is not None and cost > cap + 1e-9:
        blocks.append(f"No new ladder starts: a full loss costs {cost:.2f}, over the ladder cost cap {cap:.2f}.")
    exp = v["exposure_cap"]
    if exp is not None and base > exp + 1e-9:
        blocks.append(f"No new ladder starts: the base stake is over the open exposure cap {exp:.2f}.")
    if balance is not None:
        spent = 0.0
        for k, s in enumerate(stakes):
            if balance - spent < s - 1e-9:
                out["balance_runs_out_at"] = k
                blocks.append(f"The last known balance ({balance:.2f}) cannot cover level {k} "
                              f"({s:.2f} after {spent:.2f} lost): the bot would stop the ladder there.")
                break
            spent += s
    out["blocks"] = blocks
    return out
