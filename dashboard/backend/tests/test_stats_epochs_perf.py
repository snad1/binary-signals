"""Cost of the fresh-stats cut on the 50k-ladder fixture: cutting the loaded rows at an epoch is one pass over them
(cheap next to the figures), and a cut view computes fewer rows than all time. The Live page adds one SUM over
ladders. Times are printed for the report; budgets are loose for the busy shared server."""
import time

from test_analytics_perf import N_LADDERS, build_big_db

from app.analytics import compute
from app.live import status
from app.summary import filter_range
from conftest import T0
from po_demo import report

CUT_BUDGET_S = 2.0
LIVE_BUDGET_S = 2.0


def test_epoch_cut_on_50k_ladders_is_cheap(tmp_path, capsys):
    path = tmp_path / "big.db"
    build_big_db(path)
    lad, ords, sigs = report.load(str(path))
    assert len(lad) == N_LADDERS
    half = T0 + N_LADDERS * 150
    t = time.perf_counter()
    cut = filter_range(lad, ords, sigs, half, None)
    cut_s = time.perf_counter() - t
    assert 0 < len(cut[0]) < N_LADDERS
    t = time.perf_counter()
    compute.analytics(*cut, now=T0 + N_LADDERS * 400)
    cut_view_s = time.perf_counter() - t
    t = time.perf_counter()
    plain = status.read_bot(str(path), T0 + N_LADDERS * 300)
    live_s = time.perf_counter() - t
    t = time.perf_counter()
    fresh = status.read_bot(str(path), T0 + N_LADDERS * 300, since=half)
    live_epoch_s = time.perf_counter() - t
    assert fresh.since_epoch["ladders"] == len([x for x in cut[0] if x["status"] in report.FINISHED or x["pnl"]])
    assert plain.since_epoch is None
    with capsys.disabled():
        print(f"\n50k fresh-stats cut: {cut_s * 1000:.0f}ms, cut view {cut_view_s:.2f}s, "
              f"live {live_s * 1000:.0f}ms, live with since_epoch {live_epoch_s * 1000:.0f}ms")
    assert cut_s < CUT_BUDGET_S and live_epoch_s < LIVE_BUDGET_S
