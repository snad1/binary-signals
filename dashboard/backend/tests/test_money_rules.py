"""Money settings without a database: defaults, validation messages, risk rules, the preview against po_demo.mg
itself, and the po-demo config.json mapping both ways."""
import dataclasses

import pytest

from app.money import preview as pv
from app.money import rules
from po_demo import mg
from po_demo.config import Settings as BotSettings

LIVE_CONFIG = {"min_entry_payout_pct": 70, "max_ladder_cost": 100000, "exposure_cap": 100000,
               "channels": {"1940077808": "Magic Trader"}}


def vals(**over):
    return {**rules.defaults(), **over}


def test_defaults_equal_the_live_demo_bot():
    """The bot today: po_demo defaults plus the live config.json (min entry 70, both caps 100000 = off)."""
    bot = BotSettings().apply(LIVE_CONFIG)
    d = rules.defaults()
    # flexible expiry: the dashboard default takes each signal's own expiry; a file-mode bot always runs 5 min
    assert d["expiry_mode"] == "signal" and bot.expiry_mode == "fixed"
    d = {k: v for k, v in d.items() if k != "expiry_mode"}
    assert d == {"base_stake": 1.0, "expiry_s": 300, "max_level": 7, "min_payout_pct": 60.0,
                 "min_entry_payout_pct": 70.0, "hold_below_pct": 70.0, "hold_max_h": 24.0, "max_ladder_cost": None,
                 "exposure_cap": None, "daily_loss_stop": None, "daily_profit_target": None}
    assert (d["base_stake"], d["max_level"], d["expiry_s"], d["min_payout_pct"]) == \
        (bot.base_stake, bot.max_level, bot.expiry_s, bot.min_payout_pct)
    assert (d["min_entry_payout_pct"], d["hold_below_pct"], d["hold_max_h"] * 3600) == \
        (bot.min_entry_payout_pct, bot.hold_below_pct, bot.hold_max_s)
    assert rules.validate(rules.defaults()) == {}


@pytest.mark.parametrize("over, key, words", [
    ({"base_stake": 0}, "base_stake", "At least 1.00"),
    ({"base_stake": -5}, "base_stake", "At least 1.00"),
    ({"base_stake": 1.005}, "base_stake", "2 decimals"),
    ({"expiry_s": 240}, "expiry_s", "Pick one of"),
    ({"max_level": 11}, "max_level", "0 (no Martingale) to 10"),
    ({"max_level": -1}, "max_level", "0 (no Martingale) to 10"),
    ({"min_payout_pct": 0}, "min_payout_pct", "Between 1 and 100"),
    ({"min_entry_payout_pct": 55}, "min_entry_payout_pct", "under the hard payout floor (60 %)"),
    ({"hold_below_pct": 59.9}, "hold_below_pct", "under the hard payout floor"),
    ({"hold_below_pct": 101}, "hold_below_pct", "At most 100"),
    ({"hold_max_h": 0}, "hold_max_h", "More than 0"),
    ({"hold_max_h": 169}, "hold_max_h", "at most 168"),
    ({"max_ladder_cost": 0}, "max_ladder_cost", "more than 0 when on"),
    ({"exposure_cap": -1}, "exposure_cap", "more than 0 when on"),
    ({"daily_loss_stop": 0}, "daily_loss_stop", "more than 0 when on"),
    ({"daily_profit_target": -3}, "daily_profit_target", "more than 0 when on"),
    ({"base_stake": 5, "max_ladder_cost": 4}, "max_ladder_cost", "Below the base stake"),
    ({"base_stake": 5, "exposure_cap": 2}, "exposure_cap", "Below the base stake"),
    ({"base_stake": None}, "base_stake", "Required"),
    ({"max_level": "7"}, "max_level", "number"),
    ({"base_stake": float("nan")}, "base_stake", "number"),
])
def test_validation_messages(over, key, words):
    err = rules.validate(vals(**over))
    assert key in err and words in err[key], err


def test_validation_accepts_edges_and_caps_on():
    ok = vals(base_stake=2.5, max_level=0, min_payout_pct=60, min_entry_payout_pct=60, hold_below_pct=60,
              hold_max_h=168, expiry_s=60, max_ladder_cost=2.5, exposure_cap=1000, daily_loss_stop=50,
              daily_profit_target=25)
    assert rules.validate(ok) == {}
    assert rules.validate(vals(max_level=10, expiry_s=3600)) == {}
    assert rules.validate({k: v for k, v in vals().items() if k != "base_stake"}) == {"base_stake": "Missing."}


@pytest.mark.parametrize("key, old, new, risky", [
    ("base_stake", 1.0, 2.0, True),
    ("base_stake", 2.0, 1.0, False),
    ("max_level", 7, 8, True),
    ("max_level", 7, 5, False),
    ("min_payout_pct", 60, 55, True),
    ("min_entry_payout_pct", 70, 65, True),
    ("min_entry_payout_pct", 70, 80, False),
    ("hold_below_pct", 70, 60, True),
    ("max_ladder_cost", 500, None, True),
    ("max_ladder_cost", 500, 600, True),
    ("max_ladder_cost", None, 600, False),
    ("max_ladder_cost", 600, 500, False),
    ("exposure_cap", 100, None, True),
    ("daily_loss_stop", 50, 80, True),
    ("daily_loss_stop", 50, None, True),
    ("daily_loss_stop", None, 50, False),
    ("daily_profit_target", 20, 40, True),
    ("daily_profit_target", 20, None, True),
    ("expiry_s", 300, 60, False),
    ("hold_max_h", 24, 48, False),
])
def test_risk_direction(key, old, new, risky):
    assert rules.raises_risk(key, old, new) is risky


def test_diff_lists_changed_keys_only_with_risk_flags():
    d = rules.diff(vals(), vals(base_stake=2.0, max_ladder_cost=300.0, expiry_s=600))
    assert [(r["key"], r["old"], r["new"], r["raises_risk"]) for r in d] == [
        ("base_stake", 1.0, 2.0, True), ("expiry_s", 300, 600, False), ("max_ladder_cost", None, 300.0, False)]
    assert rules.risky_keys(vals(), vals()) == []


@pytest.mark.parametrize("payout", [60, 70, 77.5, 80, 85, 90, 92, 95])
@pytest.mark.parametrize("base, levels", [(1.0, 7), (2.5, 10), (1.0, 0), (13.37, 4)])
def test_preview_matches_po_demo_mg_exactly(payout, base, levels):
    v = rules.normalize(vals(base_stake=base, max_level=levels))
    p = pv.preview(v, payout, None)
    stakes = mg.ladder(base, payout, levels, 60.0)
    assert [r["stake"] for r in p["rows"]] == stakes
    assert [r["level"] for r in p["rows"]] == list(range(levels + 1))
    assert p["full_loss_cost"] == mg.ladder_cost(base, payout, levels, 60.0)
    assert p["rows"][-1]["cumulative"] == pytest.approx(p["full_loss_cost"], abs=0.011)
    assert p["break_even_order"] == round(mg.break_even(payout / 100), 4)
    r = payout / 100
    for k, row in enumerate(p["rows"]):
        assert row["net_win"] == round(stakes[k] * r - sum(stakes[:k]), 2)
        # the rule: any win recovers every earlier loss and nets about base x payout
        assert row["net_win"] == pytest.approx(base * r, abs=0.01 * (k + 1))


def test_preview_known_ladder_at_85():
    """The ladder documented in po_demo.mg: 1, 2.18, 4.74, 10.31, 22.44, 48.84, 106.30, 231.35."""
    p = pv.preview(rules.normalize(vals()), 85, None)
    assert [r["stake"] for r in p["rows"]] == [1, 2.18, 4.74, 10.31, 22.44, 48.84, 106.3, 231.35]
    assert p["full_loss_cost"] == 427.16
    assert p["blocks"] == [] and p["refused"] is None


def test_preview_break_even_of_the_whole_ladder():
    """Exact recovery keeps the ladder's break-even at the single order's 1/(1+r); a check by expected value."""
    v = rules.normalize(vals())
    for payout in (70, 85, 92):
        p = pv.preview(v, payout, None)
        be, r = p["break_even_ladder"], payout / 100
        stakes = [row["stake"] for row in p["rows"]]
        ev = sum(be * (1 - be) ** k * (s * r - sum(stakes[:k])) for k, s in enumerate(stakes))
        ev -= (1 - be) ** len(stakes) * sum(stakes)
        assert abs(ev) < 1e-3
        assert be == pytest.approx(mg.break_even(r), abs=0.002)


def test_preview_blocks_cap_entry_exposure_and_balance():
    v = rules.normalize(vals(max_ladder_cost=400, exposure_cap=500))
    p = pv.preview(v, 85, 100.0)
    text = " ".join(p["blocks"])
    assert "over the ladder cost cap 400.00" in text
    assert p["balance_runs_out_at"] == 6       # 1+2.18+4.74+10.31+22.44+48.84 = 89.51 spent, 106.30 > 10.49 left
    assert "cannot cover level 6" in text
    p = pv.preview(v, 65, None)
    assert any("under the minimum payout to start (70 %)" in b for b in p["blocks"])
    p = pv.preview(rules.normalize(vals(base_stake=5, exposure_cap=5)), 85, None)
    assert not any("exposure" in b for b in p["blocks"])
    assert pv.preview(v, 85, 10_000.0)["balance_runs_out_at"] is None


def test_preview_under_the_floor_is_refused_like_the_bot():
    p = pv.preview(rules.normalize(vals()), 55, None)
    assert p["refused"] and "hard payout floor (60 %)" in p["refused"]
    assert p["rows"] == [] and p["full_loss_cost"] is None
    with pytest.raises(mg.PayoutError):
        mg.ladder(1.0, 55, 7, 60.0)


def test_full_loss_cost_table():
    v = rules.normalize(vals(max_ladder_cost=500, min_payout_pct=75, min_entry_payout_pct=80, hold_below_pct=75))
    rows = {r["payout_pct"]: r for r in pv.full_loss_costs(v)}
    assert list(rows) == [70, 80, 85, 90, 92]
    assert rows[70]["cost"] is None and rows[70]["below_entry"]
    for p in (80, 85, 90, 92):
        assert rows[p]["cost"] == mg.ladder_cost(1.0, p, 7, 75)
    assert rows[80]["over_cap"] and not rows[85]["over_cap"]


def test_po_config_mapping_round_trip_and_bot_fields():
    po = rules.to_po_config(rules.normalize(vals()))
    bot_fields = {f.name for f in dataclasses.fields(BotSettings)}
    assert set(po) <= bot_fields
    assert po["max_ladder_cost"] == po["exposure_cap"] == rules.OFF_VALUE
    assert po["hold_max_s"] == 86400
    back, warnings = rules.from_po_config(po)
    assert rules.normalize(back) == rules.normalize({**vals(), "expiry_mode": "fixed"}) and len(warnings) == 5
    reads, ignores = rules.bot_reads_today(po)
    assert set(reads) == {"min_entry_payout_pct", "hold_below_pct", "hold_max_s", "max_ladder_cost", "exposure_cap"}
    assert set(ignores) == {"base_stake", "expiry_s", "expiry_mode", "max_level", "min_payout_pct"}


def test_from_po_config_uses_the_bots_own_loader():
    v, warnings = rules.from_po_config(LIVE_CONFIG)
    assert rules.normalize(v) == {**rules.defaults(), "expiry_mode": "fixed"} and warnings == []
    v, _ = rules.from_po_config({"min_entry_payout_pct": 85, "max_ladder_cost": 300, "exposure_cap": 99999.99,
                                 "hold_below_pct": 75, "hold_max_s": 7200})
    assert (v["min_entry_payout_pct"], v["max_ladder_cost"], v["exposure_cap"], v["hold_below_pct"],
            v["hold_max_h"]) == (85.0, 300.0, 99999.99, 75.0, 2.0)
    # po_demo defaults (entry 80, caps 500) when the file sets nothing
    v, _ = rules.from_po_config({})
    assert (v["min_entry_payout_pct"], v["max_ladder_cost"], v["exposure_cap"]) == (80.0, 500.0, 500.0)
    _, warnings = rules.from_po_config({"base_stake": 5, "min_running_payout_pct": 50})
    assert any("base_stake" in w and "does not read" in w for w in warnings)
    assert any("min_running_payout_pct" in w for w in warnings)
