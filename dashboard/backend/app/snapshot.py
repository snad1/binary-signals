"""Point-in-time copies of the bots' live SQLite files.

The bots own their databases (WAL mode, written all the time). The dashboard never writes to them and never holds
a lock longer than one backup step: it copies a source into its own temp file at most every `max_age_s` and every
query reads that copy.

Two ways to copy, tried in order:
1. `sqlite_ro`: open the source with `mode=ro` and use the online backup API (one consistent read transaction).
   On a read-only mount this can fail for a WAL database (the -shm file must exist and be usable).
2. `file_copy`: copy the raw db and -wal files into the temp dir and open that copy, which replays the WAL. A copy
   torn by a concurrent checkpoint fails the integrity check and is retried.
"""
import logging
import os
import pathlib
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

METHOD_RO = "sqlite_ro"
METHOD_FILE_COPY = "file_copy"
FAILED_RETRY_S = 10.0
COPY_ATTEMPTS = 3


class SourceUnavailable(Exception):
    """No snapshot of the source could be made, and there is no earlier one to fall back on."""


def ro_uri(path: str) -> str:
    return pathlib.Path(path).absolute().as_uri() + "?mode=ro"


def _quick_check(con: sqlite3.Connection) -> None:
    res = con.execute("PRAGMA quick_check").fetchone()[0]
    if res != "ok":
        raise sqlite3.DatabaseError(f"quick_check: {res}")


def _backup_into(src: sqlite3.Connection, dst_path: str) -> None:
    """Copy src into a fresh file at dst_path as a plain rollback-journal db (no -shm needed to read it)."""
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        _quick_check(dst)
    finally:
        dst.close()


@dataclass
class SnapshotStatus:
    source: str
    exists: bool
    readable: bool
    method: str | None
    snapshot_at: float | None
    age_s: float | None
    stale: bool
    error: str | None


class Snapshot:
    """A throttled, thread-safe snapshot of one SQLite source file."""

    def __init__(self, name: str, source: str, workdir: str, max_age_s: float = 60.0,
                 clock: Callable[[], float] = time.time):
        self.name = name
        self.source = source
        self.workdir = workdir
        self.max_age_s = max_age_s
        self.clock = clock
        self.path = os.path.join(workdir, f"{name}.snapshot.db")
        self._lock = threading.Lock()
        self._made_at: float | None = None
        self._attempt_at: float | None = None
        self._method: str | None = None
        self._error: str | None = None

    def _due(self, now: float) -> bool:
        if self._attempt_at is None:
            return True
        wait = self.max_age_s if self._error is None else min(self.max_age_s, FAILED_RETRY_S)
        return now - self._attempt_at >= wait

    def get(self) -> str:
        """Path of a snapshot no older than max_age_s, or the last good one if a refresh failed."""
        with self._lock:
            now = self.clock()
            if self._due(now):
                self._refresh(now)
            if self._made_at is None:
                raise SourceUnavailable(self._error or "no snapshot")
            return self.path

    def status(self) -> SnapshotStatus:
        """Refresh if due, then report; never raises."""
        try:
            self.get()
        except SourceUnavailable:
            pass
        now = self.clock()
        return SnapshotStatus(
            source=self.source, exists=os.path.exists(self.source), readable=self._made_at is not None,
            method=self._method, snapshot_at=self._made_at,
            age_s=None if self._made_at is None else round(now - self._made_at, 1),
            stale=self._error is not None and self._made_at is not None, error=self._error)

    def _refresh(self, now: float) -> None:
        self._attempt_at = now
        if not os.path.exists(self.source):
            self._error = "missing"
            return
        os.makedirs(self.workdir, exist_ok=True)
        for method, fn in ((METHOD_RO, self._via_ro), (METHOD_FILE_COPY, self._via_file_copy)):
            fd, tmp = tempfile.mkstemp(prefix=f".{self.name}-", suffix=".db", dir=self.workdir)
            os.close(fd)
            try:
                fn(tmp)
                os.replace(tmp, self.path)
            except (sqlite3.Error, OSError) as e:
                log.warning("snapshot %s via %s failed: %s", self.name, method, e)
                self._error = f"{method}_failed"
                continue
            finally:
                for p in (tmp, tmp + "-journal"):
                    if os.path.exists(p):
                        os.unlink(p)
            self._made_at, self._method, self._error = now, method, None
            return

    def _via_ro(self, tmp: str) -> None:
        src = sqlite3.connect(ro_uri(self.source), uri=True, timeout=5)
        try:
            _backup_into(src, tmp)
        finally:
            src.close()

    def _via_file_copy(self, tmp: str) -> None:
        raw_dir = tempfile.mkdtemp(prefix=f".{self.name}-raw-", dir=self.workdir)
        try:
            last: Exception | None = None
            for _ in range(COPY_ATTEMPTS):
                raw = os.path.join(raw_dir, "raw.db")
                for p in (raw, raw + "-wal", raw + "-shm"):
                    if os.path.exists(p):
                        os.unlink(p)
                shutil.copyfile(self.source, raw)
                if os.path.exists(self.source + "-wal"):
                    shutil.copyfile(self.source + "-wal", raw + "-wal")
                try:
                    con = sqlite3.connect(raw, timeout=5)
                    try:
                        _quick_check(con)
                        _backup_into(con, tmp)
                    finally:
                        con.close()
                    return
                except sqlite3.DatabaseError as e:
                    last = e
            assert last is not None
            raise last
        finally:
            shutil.rmtree(raw_dir, ignore_errors=True)
