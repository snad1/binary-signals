"""Channels' claims section: equal to the recorder's own 07:00 appendix scripts (claimed_strategy.py --compact and
day_loss_check.py --yesterday, run as subprocesses on the same signals.db) and to recorder.bs.claims for past
windows, plus the API wiring."""
import os
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from analytics_kit import build_signals_db, recorder_config
from app.analytics.claims import accuracy_claims, claims_report
from app.main import create_app
from conftest import make_settings, signed_in
from recorder.bs import claims as rclaims

RECORDER = os.path.join(os.path.dirname(__file__), "..", "..", "..", "recorder")


@pytest.fixture
def sig(tmp_path):
    now = time.time()
    return build_signals_db(str(tmp_path / "sig" / "signals.db"), now), now


def _run(script, cfg, *args):
    env = {**os.environ, "BS_CONFIG": cfg}
    r = subprocess.run([sys.executable, script, *args], cwd=RECORDER, env=env, capture_output=True, text=True,
                       timeout=60, check=True)
    return r.stdout.splitlines()


def test_claims_equal_the_recorder_report_scripts(sig, tmp_path):
    db, _ = sig
    cfg = recorder_config(str(tmp_path / "rc.yaml"), db)
    now = time.time()
    want = _run("claimed_strategy.py", cfg, "--days", "14", "--compact")
    assert want[0].startswith("lv:")
    got = claims_report(db, now - 14 * 86400, None, now=now)
    lines = [line for ch in got["channels"] for line in ch["report_lines"]]
    assert lines == want[1:]
    yday = _run("day_loss_check.py", cfg, "--yesterday", "--days", "3")
    for ch, line in zip(got["channels"], yday, strict=True):
        seq = ch["yesterday"]["sequence"] or "no signals"
        assert line == f"{ch['label']} {ch['yesterday']['day']}: {seq}"


def test_claims_numbers_and_flags(sig):
    db, now = sig
    got = claims_report(db, None, None, now=now)
    alpha, beta = got["channels"]
    assert (alpha["label"], alpha["tz"], alpha["max_mg"]) == ("Alpha", "UTC-3", 2)
    assert (alpha["signals"], alpha["decided"], alpha["cancelled"], alpha["no_result"]) == (12, 11, 1, 2)
    assert {lv["level"]: lv["count"] for lv in alpha["levels"]} == {"0": 4, "1": 2, "2": 1, "G": 1, "L": 1, "X": 2,
                                                                   "C": 1}
    lo, hi = rclaims.wilson(4, 11)
    assert alpha["first_entry"]["rate"] == pytest.approx(4 / 11)
    assert (alpha["first_entry"]["ci_low"], alpha["first_entry"]["ci_high"]) == (pytest.approx(lo), pytest.approx(hi))
    assert alpha["sequences_won"]["break_even"] == pytest.approx(rclaims.break_even_seq(2))
    assert alpha["posts_results"] is True and beta["posts_results"] is False
    assert beta["no_result"] == 7 and beta["first_entry"]["wins"] == 0
    assert alpha["otc"] == pytest.approx(4 / 12) and alpha["late"] == pytest.approx(3 / 12)
    assert sum(len(d["sequence"].split()) for d in alpha["days"]) == 11  # cancelled ones are not in the sequences


def test_a_past_window_equals_recorder_load_with_since_and_until(sig):
    db, now = sig
    import sqlite3
    day0 = int(now // 86400) * 86400 - 6 * 86400
    start, end = day0 + 86400, day0 + 3 * 86400
    got = claims_report(db, start, end, now=now)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    seqs, info = rclaims.load(con, "1001", {"tz": "UTC-3", "max_mg": 2, "expiry_s": 300}, 0, now=int(now),
                              since=start, until=end)
    st = rclaims.stats(seqs, info)
    alpha = got["channels"][0]
    assert alpha["signals"] == st["n"] == 4
    assert alpha["per_day"] == pytest.approx(st["per_day"]) == pytest.approx(2.0)
    assert all(start <= s["entry"] < end for s in seqs)


def test_accuracy_claims_are_read_from_the_flags(tmp_path):
    import json
    import sqlite3
    p = tmp_path / "s.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE signals(id INTEGER PRIMARY KEY, flags TEXT)")
    con.executemany("INSERT INTO signals VALUES (?,?)", [
        (1, json.dumps(["entry_aligned_5min", "payout_92", "accuracy_87"])), (2, json.dumps(["payout_80"])),
        (3, "not json accuracy_9"), (4, json.dumps(["accuracy_x"]))])
    con.commit()
    con.close()
    assert accuracy_claims(str(p)) == {1: 87}


def test_claims_endpoint(tmp_path, po_db, sig):
    db, _ = sig
    c = TestClient(signed_in(create_app(make_settings(tmp_path, po_db, db))))
    r = c.get("/api/analytics/claims")
    assert r.status_code == 200
    body = r.json()
    assert [ch["label"] for ch in body["channels"]] == ["Alpha", "Beta"] and body["data_as_of"] is not None
    assert c.get("/api/analytics/claims", params={"from": 10, "to": 5}).status_code == 422


def test_claims_endpoint_on_a_db_without_the_recorder_tables(client):
    r = client.get("/api/analytics/claims")
    assert r.status_code == 200 and r.json()["channels"] == []
