"""Report numbers and the compact size limit for the 07:00 section."""
from conftest import T0
from po_demo import report


def _lad(i, channel, status, final, pnl, aligned=T0 + 300, chan_entry=T0 + 240):
    return {"id": i, "channel": channel, "status": status, "final_level": final, "pnl": pnl,
            "aligned_entry_utc": aligned, "channel_entry_utc": chan_entry, "ended_utc": aligned + 900}


def _ord(i, lid, level, result, stake, pnl, t):
    return {"id": i, "ladder_id": lid, "level": level, "attempt": 0, "result": result, "stake": stake,
            "pnl": pnl, "payout_pct": 85.0, "open_utc": t, "close_utc": t + 300, "balance_before": 900.0}


def _sig(sid, channel, lid, status="scheduled"):
    return {"signal_id": sid, "channel": channel, "chat_id": "x", "ladder_id": lid, "status": status}


def sample():
    ladders = [_lad(1, "A", "won", 0, 0.85), _lad(2, "A", "won", 2, 0.85), _lad(3, "B", "full_loss", 7, -427.16),
               _lad(4, "B", "capped", None, 0.0)]
    orders = [_ord(1, 1, 0, "win", 1.0, 0.85, T0),
              _ord(2, 2, 0, "loss", 1.0, -1.0, T0), _ord(3, 2, 1, "loss", 2.18, -2.18, T0 + 300),
              _ord(4, 2, 2, "win", 4.74, 4.03, T0 + 600)]
    stakes = [1.0, 2.18, 4.74, 10.31, 22.44, 48.84, 106.30, 231.35]
    for k, st in enumerate(stakes):
        orders.append(_ord(10 + k, 3, k, "loss", st, -st, T0 + 1000 + 300 * k))
    signals = [_sig(1, "A", 1), _sig(2, "A", 2), _sig(3, "B", 3), _sig(4, "B", 4), _sig(5, "B", None, "no_equivalent"),
               _sig(6, "A", 1, "shared")]
    return ladders, orders, signals


def test_group_stats_numbers():
    ladders, orders, signals = sample()
    st = report.group_stats(ladders, orders, signals, now=T0 + 10_000)
    assert st["finished"] == 3 and st["full_loss"] == 1
    assert dict(st["won_at"]) == {0: 1, 2: 1}
    assert (st["l0_k"], st["l0_n"]) == (1, 3)
    assert st["pnl"] == -425.46
    assert st["dd"] >= 427.16 - 0.85
    assert st["risk"] >= 427.16
    assert st["lad_status"]["capped"] == 1
    assert st["sig_status"]["no_equivalent"] == 1
    assert st["offset_med_min"] == 1.0


def test_compact_report_fits_and_names_channels():
    ladders, orders, signals = sample()
    text = report.build(ladders, orders, signals, compact=True, halted=True, now=T0 + 10_000)
    assert len(text) <= report.COMPACT_LIMIT
    assert "HALTED" in text and "ALL:" in text and "\nA:" in text and "\nB:" in text
    full = report.build(ladders, orders, signals, compact=False, now=T0 + 10_000)
    assert "L7: win 0 loss 1" in full


def test_compact_report_stays_under_limit_with_many_channels():
    ladders, orders, signals = sample()
    signals = signals + [_sig(100 + i, f"Channel number {i} with a long name", 1) for i in range(30)]
    text = report.build(ladders, orders, signals, compact=True, now=T0 + 10_000)
    assert len(text) <= report.COMPACT_LIMIT


def test_plain_report_says_what_snad_asked_for():
    ladders, orders, signals = sample()
    text = report.plain(ladders, orders, signals, halted=True, now=T0 + 10_000)
    assert len(text) <= report.COMPACT_LIMIT
    assert "HALTED" in text
    assert "Balance: $900.00 at start" in text
    assert "Won at: direct 1 · MG2 1" in text
    assert "1 lost all the way" in text
    assert "Deepest Martingale: MG7 (1x) | biggest stake $231.35" in text
    assert "most in one ladder $427.16" in text
    assert "Per source:" in text and "• A: 2 ladders" in text and "not on PO" in text
