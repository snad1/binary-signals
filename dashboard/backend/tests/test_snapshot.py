"""Snapshot of a live WAL database: consistent copies, no writes to the source, never blocking a writer."""
import hashlib
import multiprocessing as mp
import os
import sqlite3
import time

import pytest

from app import snapshot as snap_mod
from app.snapshot import METHOD_FILE_COPY, METHOD_RO, Snapshot, SourceUnavailable


def _digest(path):
    return {p: hashlib.sha256(open(p, "rb").read()).hexdigest() for p in (path, path + "-wal") if os.path.exists(p)}


def _wal_db(path, rows=50):
    """A WAL db whose latest rows live only in the -wal file; the returned connection keeps it that way."""
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
    con.executemany("INSERT INTO t(v) VALUES (?)", [(f"r{i}",) for i in range(rows)])
    con.commit()
    return con


def _count(path):
    con = sqlite3.connect(snap_mod.ro_uri(path), uri=True)
    try:
        return con.execute("SELECT count(*) FROM t").fetchone()[0]
    finally:
        con.close()


@pytest.mark.parametrize("force_copy", [False, True])
def test_snapshot_sees_wal_rows_and_leaves_source_untouched(tmp_path, monkeypatch, force_copy):
    src = str(tmp_path / "src.db")
    writer = _wal_db(src)
    try:
        assert os.path.getsize(src + "-wal") > 0
        before = _digest(src)
        if force_copy:
            def fail(self, tmp):
                raise sqlite3.OperationalError("attempt to write a readonly database")
            monkeypatch.setattr(Snapshot, "_via_ro", fail)
        s = Snapshot("t", src, str(tmp_path / "snap"), max_age_s=60)
        path = s.get()
        assert _count(path) == 50
        assert _digest(src) == before
        st = s.status()
        assert st.readable and st.method == (METHOD_FILE_COPY if force_copy else METHOD_RO) and st.error is None
        # the snapshot is a plain rollback-journal file: reading it needs no -shm next to it
        assert not os.path.exists(path + "-wal") and not os.path.exists(path + "-shm")
        assert sorted(os.listdir(tmp_path / "snap")) == ["t.snapshot.db"]
    finally:
        writer.close()


def _writer(path, stop, errors, written):
    con = sqlite3.connect(path, timeout=0)  # busy timeout 0: any lock held by the reader would raise at once
    con.execute("PRAGMA journal_mode=WAL")
    while not stop.is_set():
        try:
            con.execute("INSERT INTO t(v) VALUES (?)", ("x" * 200,))
            con.commit()
            with written.get_lock():
                written.value += 1
        except sqlite3.Error:
            with errors.get_lock():
                errors.value += 1
    con.close()


def test_snapshot_under_concurrent_writes_never_blocks_the_writer(tmp_path):
    src = str(tmp_path / "live.db")
    _wal_db(src, rows=10).close()
    ctx = mp.get_context("spawn")
    stop, errors, written = ctx.Event(), ctx.Value("i", 0), ctx.Value("i", 0)
    p = ctx.Process(target=_writer, args=(src, stop, errors, written))
    p.start()
    try:
        deadline = time.time() + 10
        while written.value < 50 and time.time() < deadline:
            time.sleep(0.01)
        s = Snapshot("live", src, str(tmp_path / "snap"), max_age_s=0)
        counts = []
        for _ in range(25):
            counts.append(_count(s.get()))
            time.sleep(0.02)
    finally:
        stop.set()
        p.join(10)
    assert p.exitcode == 0
    assert errors.value == 0, "the snapshot made the writer fail"
    assert written.value > 100
    assert counts == sorted(counts) and counts[-1] > counts[0] >= 10
    assert s.status().method == METHOD_RO


def test_snapshot_is_throttled(tmp_path, monkeypatch):
    src = str(tmp_path / "src.db")
    _wal_db(src).close()
    now = [1000.0]
    s = Snapshot("t", src, str(tmp_path / "snap"), max_age_s=60, clock=lambda: now[0])
    calls = []
    real = Snapshot._via_ro
    monkeypatch.setattr(Snapshot, "_via_ro", lambda self, tmp: (calls.append(1), real(self, tmp)))
    s.get()
    s.get()
    now[0] += 59
    s.get()
    assert len(calls) == 1
    now[0] += 2
    s.get()
    assert len(calls) == 2


def test_missing_source_reports_and_raises(tmp_path):
    s = Snapshot("t", str(tmp_path / "missing.db"), str(tmp_path / "snap"))
    with pytest.raises(SourceUnavailable):
        s.get()
    st = s.status()
    assert (st.exists, st.readable, st.error) == (False, False, "missing")


def test_failed_refresh_serves_last_good_copy_as_stale(tmp_path):
    src = str(tmp_path / "src.db")
    _wal_db(src).close()
    now = [1000.0]
    s = Snapshot("t", src, str(tmp_path / "snap"), max_age_s=60, clock=lambda: now[0])
    path = s.get()
    os.unlink(src)
    for ext in ("-wal", "-shm"):
        if os.path.exists(src + ext):
            os.unlink(src + ext)
    now[0] += 61
    assert s.get() == path and _count(path) == 50
    st = s.status()
    assert st.stale and st.readable and st.error == "missing" and st.age_s == 61


def test_both_methods_failing_is_reported(tmp_path, monkeypatch):
    src = str(tmp_path / "src.db")
    _wal_db(src).close()

    def boom(self, tmp):
        raise sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(Snapshot, "_via_ro", boom)
    monkeypatch.setattr(Snapshot, "_via_file_copy", boom)
    s = Snapshot("t", src, str(tmp_path / "snap"))
    st = s.status()
    assert (st.exists, st.readable, st.error) == (True, False, "file_copy_failed")
    assert sorted(os.listdir(tmp_path / "snap")) == []
