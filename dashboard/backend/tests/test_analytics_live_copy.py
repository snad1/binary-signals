"""Parity on a sqlite3 .backup copy of the live databases (opt-in, never the live files): set BSDASH_LIVE_COPY_DIR to
a directory holding `po_*.db` copies of po_demo.db, `signals.db`, and `recorder_config.yaml` (a copy of the
recorder's config.yaml whose paths.db points at that signals.db). Skipped when unset.

    sqlite3 -readonly /opt/po-demo/data/po_demo.db ".backup $D/po_1.db"
    sqlite3 -readonly /opt/binary-signals/data/signals.db ".backup $D/signals.db"
"""
import glob
import os
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from analytics_kit import render_plain
from app.analytics import compute
from app.analytics.claims import claims_report
from app.main import create_app
from conftest import make_settings, signed_in
from po_demo import report

COPY = os.environ.get("BSDASH_LIVE_COPY_DIR")
pytestmark = pytest.mark.skipif(not COPY, reason="BSDASH_LIVE_COPY_DIR not set")
RECORDER = os.path.join(os.path.dirname(__file__), "..", "..", "..", "recorder")


def _po_copies():
    return sorted(glob.glob(os.path.join(COPY or "", "po_*.db")))


def test_live_copy_every_report_number_matches():
    assert _po_copies()
    for path in _po_copies():
        lad, ords, sigs = report.load(path)
        now = time.time()
        got = compute.analytics(lad, ords, sigs, now=now)
        assert render_plain(got["summary"]) == report.plain(lad, ords, sigs, now=now), path
        day = 86400
        last = max((x["aligned_entry_utc"] or 0) for x in lad) if lad else now
        start = (int(last) // day - 1) * day
        sub = compute.analytics(lad, ords, sigs, start, start + day, now=now)
        from app.summary import filter_range
        assert render_plain(sub["summary"]) == report.plain(*filter_range(lad, ords, sigs, start, start + day),
                                                            now=now), path


def test_live_copy_claims_match_the_recorder_scripts():
    cfg = os.path.join(COPY, "recorder_config.yaml")
    db = os.path.join(COPY, "signals.db")
    env = {**os.environ, "BS_CONFIG": cfg}
    now = time.time()
    want = subprocess.run([sys.executable, "claimed_strategy.py", "--days", "14", "--compact"], cwd=RECORDER,
                          env=env, capture_output=True, text=True, check=True, timeout=120).stdout.splitlines()
    got = claims_report(db, now - 14 * 86400, None, now=now)
    assert [line for ch in got["channels"] for line in ch["report_lines"]] == want[1:]
    yday = subprocess.run([sys.executable, "day_loss_check.py", "--yesterday", "--days", "3"], cwd=RECORDER,
                          env=env, capture_output=True, text=True, check=True, timeout=120).stdout.splitlines()
    assert [f"{c['label']} {c['yesterday']['day']}: {c['yesterday']['sequence'] or 'no signals'}"
            for c in got["channels"]] == yday


def test_live_copy_page_is_fast(tmp_path, capsys):
    path = _po_copies()[0]
    c = TestClient(signed_in(create_app(make_settings(tmp_path, path, os.path.join(COPY, "signals.db")))))
    t = time.perf_counter()
    r = c.get("/api/analytics")
    first = time.perf_counter() - t
    t = time.perf_counter()
    claims = c.get("/api/analytics/claims")
    claims_s = time.perf_counter() - t
    with capsys.disabled():
        print(f"\nlive copy: {r.json()['summary']['ladders']['total']} ladders, analytics {first * 1000:.0f}ms "
              f"(incl. snapshot copy), claims {claims_s * 1000:.0f}ms")
    assert r.status_code == 200 and claims.status_code == 200 and first < 1.0
