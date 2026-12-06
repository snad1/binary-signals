"""Alert rules against fixture snapshots and status reports, without a server: each rule fires on its condition and
stays quiet otherwise, thresholds and minimum times are honoured, unreadable data is not \"checked\", plus the rule
defaults, threshold validation and quiet hours."""
import sqlite3
from datetime import UTC, datetime

import pytest
from test_live import NOW, build_live_db, build_signals_db

from app.alerts import conditions as cond
from app.alerts.conditions import Facts, StatusFacts, evaluate
from app.alerts.engine import in_quiet_hours
from app.alerts.rules import BY_KEY, RULES, Effective, check_threshold, effective
from app.live import status as st


def rules(**over) -> dict[str, Effective]:
    """Every rule off, except those given as name=threshold (True for rules without one)."""
    out = {r.key: Effective(r.key, False, r.default, True) for r in RULES}
    for k, v in over.items():
        out[k] = Effective(k, True, None if v is True else float(v), False)
    return out


def facts(path=None, sig=None, now=NOW, status=None, latest=None, halt=False, state=None) -> Facts:
    f = Facts(account_id=1, label="Demo 1", halt_file=halt, status=status, latest_version=latest)
    if path is not None:
        f.bot, f.bot_state = st.read_bot(path, now), "ok"
        if sig is not None:
            f.newest_signal, f.signals_ok = st.newest_signal(sig, f.bot.chat_ids), True
    if state:
        f.bot_state = state
    return f


def status(now=NOW, age=10.0, **over) -> StatusFacts:
    base = dict(received_at=now - age, connected=True, demo_verified=True, balance=900.0, halted=False,
                halt_reason=None, applied_version="a" * 16, mismatch_since=None, daily_stop=None, daily_pnl=-3.5)
    return StatusFacts(**{**base, **over})


def keys(res):
    return {(c.rule, c.key) for c in res.conditions}


@pytest.fixture
def live_db(tmp_path):
    return build_live_db(tmp_path / "po-data" / "po_demo.db")


# ---------- each rule ----------

def test_deep_martingale_fires_per_ladder_at_or_over_the_level(live_db):
    f = facts(live_db)
    res = evaluate(f, rules(deep_mg=3), NOW)
    assert keys(res) == {("deep_mg", "ladder:1")}
    c = res.conditions[0]
    assert c.title == "Demo 1: ladder at MG3" and "EURUSD_otc CALL" in c.body and c.min_s == 0
    assert "next level would stake" in c.body
    assert keys(evaluate(f, rules(deep_mg=4), NOW)) == set()
    # level 2 holding ladder joins at MG2
    assert keys(evaluate(f, rules(deep_mg=2), NOW)) == {("deep_mg", "ladder:1"), ("deep_mg", "ladder:2")}


def test_long_hold_needs_the_minimum_time(live_db):
    res = evaluate(facts(live_db), rules(long_hold=45), NOW)
    assert keys(res) == {("long_hold", "ladder:2")}
    c = res.conditions[0]
    assert c.min_s == 45 * 60 and c.since is None
    assert "holding for more than 45 min at MG2" in c.body and "55%" in c.body and "under 70%" in c.body


def test_long_hold_zero_alerts_as_soon_as_a_ladder_holds(live_db):
    res = evaluate(facts(live_db), rules(long_hold=0), NOW)
    assert keys(res) == {("long_hold", "ladder:2")}
    c = res.conditions[0]
    assert c.min_s == 0 and "has started holding at MG2" in c.body and "cancel it on the Live page" in c.body
    assert check_threshold("long_hold", 0) == 0


def test_bot_quiet_reuses_the_live_stale_logic(tmp_path):
    now = NOW + 30 * 60
    p = build_live_db(tmp_path / "d" / "po_demo.db", now=NOW + 60)  # last bot write at NOW
    sig = build_signals_db(tmp_path / "s" / "signals.db", [("a", now - 300)])
    f = facts(p, sig, now=now)
    res = evaluate(f, rules(bot_quiet=15), now)
    assert keys(res) == {("bot_quiet", "activity")}
    assert "done nothing for 30 min" in res.conditions[0].body
    assert keys(evaluate(f, rules(bot_quiet=45), now)) == set()
    # a signal from a channel the bot does not copy is not its job
    sig2 = build_signals_db(tmp_path / "s2" / "signals.db", [("a", NOW - 3600), ("z", now - 300)])
    assert keys(evaluate(facts(p, sig2, now=now), rules(bot_quiet=15), now)) == set()


def test_bot_quiet_heartbeat_missing_in_dashboard_mode(live_db):
    old = status(age=20 * 60)
    res = evaluate(facts(live_db, status=old), rules(bot_quiet=15), NOW)
    assert keys(res) == {("bot_quiet", "heartbeat")}
    assert "no status report for 20 min" in res.conditions[0].body
    assert keys(evaluate(facts(live_db, status=status(age=5 * 60)), rules(bot_quiet=15), NOW)) == set()


def test_disconnected_and_demo_not_verified(live_db):
    r = rules(disconnected=7)
    res = evaluate(facts(live_db, status=status(connected=False)), r, NOW)
    assert keys(res) == {("disconnected", "link")} and res.conditions[0].min_s == 7 * 60
    assert res.conditions[0].title == "Demo 1: bot disconnected"
    res = evaluate(facts(live_db, status=status(demo_verified=False)), r, NOW)
    assert res.conditions[0].title == "Demo 1: demo not verified"
    # a stale report says nothing about the connection now (bot_quiet covers a missing report)
    assert keys(evaluate(facts(live_db, status=status(connected=False, age=600)), r, NOW)) == set()
    assert keys(evaluate(facts(live_db, status=status()), r, NOW)) == set()
    assert keys(evaluate(facts(live_db), r, NOW)) == set()


def test_halt_from_the_file_or_the_bot_report(live_db):
    assert keys(evaluate(facts(live_db, halt=True), rules(halt=True), NOW)) == {("halt", "halt")}
    res = evaluate(facts(live_db, status=status(halted=True, halt_reason="real account sign")), rules(halt=True), NOW)
    assert "Reason: real account sign." in res.conditions[0].body
    assert keys(evaluate(facts(live_db), rules(halt=True), NOW)) == set()


def test_daily_stop_per_day_and_kind(live_db):
    res = evaluate(facts(live_db, status=status(daily_stop="loss_stop", daily_pnl=-50.0)), rules(daily_stop=True), NOW)
    assert keys(res) == {("daily_stop", "2027-01-15:loss_stop")}
    assert "daily loss stop" in res.conditions[0].title and "-$50.00" in res.conditions[0].body
    res = evaluate(facts(live_db, status=status(daily_stop="profit_target")), rules(daily_stop=True), NOW)
    assert res.conditions[0].title == "Demo 1: daily profit target hit"
    assert keys(evaluate(facts(live_db, status=status()), rules(daily_stop=True), NOW)) == set()


def _full_loss_db(path, ended):
    p = build_live_db(path)
    con = sqlite3.connect(p)
    con.execute("UPDATE ladders SET ended_utc = ? WHERE id = 7", (ended,))
    con.commit()
    con.close()
    return p


def test_full_loss_is_news_only_within_the_window(tmp_path):
    p = _full_loss_db(tmp_path / "a" / "po_demo.db", NOW - 600)
    res = evaluate(facts(p), rules(full_loss=True), NOW)
    assert keys(res) == {("full_loss", "ladder:7")}
    assert "lost every level: -$427.16" in res.conditions[0].body
    old = _full_loss_db(tmp_path / "b" / "po_demo.db", NOW - cond.EVENT_WINDOW_S - 60)
    assert keys(evaluate(facts(old), rules(full_loss=True), NOW)) == set()


def test_low_balance_from_the_report_else_the_snapshot(live_db):
    assert keys(evaluate(facts(live_db, status=status(balance=50.0)), rules(low_balance=100), NOW)) == \
        {("low_balance", "balance")}
    assert keys(evaluate(facts(live_db, status=status(balance=150.0)), rules(low_balance=100), NOW)) == set()
    # no report: the newest balance_before in the snapshot (880 in the fixture)
    res = evaluate(facts(live_db), rules(low_balance=1000), NOW)
    assert keys(res) == {("low_balance", "balance")} and "$880.00" in res.conditions[0].body
    assert keys(evaluate(facts(live_db), rules(low_balance=800), NOW)) == set()


def test_out_of_sync_counts_from_the_bots_mismatch_time(live_db):
    s = status(applied_version="b" * 16, mismatch_since=NOW - 400)
    res = evaluate(facts(live_db, status=s, latest="a" * 16), rules(out_of_sync=5), NOW)
    assert keys(res) == {("out_of_sync", "version")}
    c = res.conditions[0]
    assert (c.since, c.min_s) == (NOW - 400, 300)
    assert keys(evaluate(facts(live_db, status=status(), latest="a" * 16), rules(out_of_sync=5), NOW)) == set()


# ---------- switched off, unreadable data ----------

def test_rules_that_are_off_produce_nothing(live_db):
    f = facts(live_db, status=status(connected=False, halted=True, daily_stop="loss_stop", balance=1.0), halt=True)
    res = evaluate(f, rules(), NOW)
    assert res.conditions == [] and res.checked == set()


def test_unreadable_bot_data_leaves_snapshot_rules_unchecked():
    f = facts(state="unreadable", status=status())
    res = evaluate(f, {k: Effective(k, True, BY_KEY[k].default, True) for k in BY_KEY}, NOW)
    assert {"deep_mg", "long_hold", "full_loss", "low_balance", "bot_quiet:activity"}.isdisjoint(res.checked)
    assert {"halt", "disconnected", "daily_stop", "out_of_sync", "bot_quiet:heartbeat"} <= res.checked


def test_resolved_texts():
    assert cond.resolved_text("deep_mg", "ladder:12", "Demo 1") == \
        ("Demo 1: resolved, deep martingale", "Ladder #12 is no longer that deep (it finished or was stopped).")
    assert cond.resolved_text("halt", "halt", "X")[1].startswith("The HALT is gone")


# ---------- defaults, thresholds, quiet hours ----------

def test_defaults_apply_only_to_the_accounts_own_user():
    mine = effective({}, True)
    assert {k for k, r in mine.items() if r.enabled} == {r.key for r in RULES if r.default_on}
    assert "low_balance" not in {k for k, r in mine.items() if r.enabled}
    assert not any(r.enabled for r in effective({}, False).values())
    saved = effective({"deep_mg": (True, 3.0), "halt": (False, None)}, False)
    assert saved["deep_mg"] == Effective("deep_mg", True, 3.0, False)
    assert saved["halt"].enabled is False and saved["bot_quiet"].is_default


ERR = "error"


@pytest.mark.parametrize("rule, value, expected", [
    ("deep_mg", 5, 5.0), ("deep_mg", None, 5.0), ("deep_mg", 0, ERR), ("deep_mg", 11, ERR), ("deep_mg", 2.5, ERR),
    ("low_balance", 99.5, 99.5), ("halt", None, None), ("halt", 3, ERR), ("bot_quiet", 1, ERR),
])
def test_threshold_validation(rule, value, expected):
    if expected == ERR:
        with pytest.raises(ValueError):
            check_threshold(rule, value)
    else:
        assert check_threshold(rule, value) == expected


@pytest.mark.parametrize("start, end, tz, at, quiet", [
    (22 * 60, 7 * 60, "UTC", (23, 0), True),
    (22 * 60, 7 * 60, "UTC", (6, 59), True),
    (22 * 60, 7 * 60, "UTC", (7, 0), False),
    (13 * 60, 14 * 60, "UTC", (13, 30), True),
    (13 * 60, 14 * 60, "UTC", (14, 0), False),
    (22 * 60, 7 * 60, "Europe/Berlin", (21, 30), True),  # 22:30 in Berlin in January
    (None, None, "UTC", (3, 0), False),
    (600, 600, "UTC", (10, 0), False),
])
def test_quiet_hours(start, end, tz, at, quiet):
    now = datetime(2027, 1, 15, *at, tzinfo=UTC)
    assert in_quiet_hours(start, end, tz, now) is quiet
