"""Small thread-safe caches: computed results per key (60 s, then served stale while one background refresh runs),
and loaded rows per snapshot file version."""
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from po_demo import report

log = logging.getLogger(__name__)


def _thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="analytics-refresh", daemon=True).start()


class TTLCache:
    """Values fresh for `ttl_s` seconds, `max_items` newest kept. An expired value is still returned when
    `stale_ok` is set, while one background refresh per key replaces it, so only the very first request for a key
    pays for the computation. `clock` and `spawn` are injectable for tests."""

    def __init__(self, ttl_s: float = 60.0, max_items: int = 64, clock: Callable[[], float] = time.monotonic,
                 spawn: Callable[[Callable[[], None]], None] = _thread):
        self.ttl_s = ttl_s
        self.max_items = max_items
        self.clock = clock
        self.spawn = spawn
        self._items: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._refreshing: set = set()
        self._lock = threading.Lock()
        self.hits = self.misses = self.stale = 0

    def _store(self, key: Any, at: float, value: Any) -> None:
        with self._lock:
            self._items[key] = (at, value)
            self._items.move_to_end(key)
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)

    def _refresh(self, key: Any, make: Callable[[], Any]) -> None:
        try:
            self._store(key, self.clock(), make())
        except Exception:
            log.exception("analytics cache refresh failed; the old value stays until the next try")
        finally:
            with self._lock:
                self._refreshing.discard(key)

    def get_or_make(self, key: Any, make: Callable[[], Any], stale_ok: bool = False) -> Any:
        now = self.clock()
        with self._lock:
            hit = self._items.get(key)
            if hit is not None and now - hit[0] < self.ttl_s:
                self._items.move_to_end(key)
                self.hits += 1
                return hit[1]
            if hit is not None and stale_ok:
                self.stale += 1
                start = key not in self._refreshing
                self._refreshing.add(key)
            else:
                start = None
        if start is not None:
            if start:
                self.spawn(lambda: self._refresh(key, make))
            return hit[1]
        value = make()
        with self._lock:
            self.misses += 1
        self._store(key, now, value)
        return value


class RowsCache:
    """po_demo.report.load() rows per snapshot file. A snapshot refresh replaces the file (new mtime/inode), so the
    rows are read once per refresh, not once per request."""

    def __init__(self, max_items: int = 16):
        self._items: OrderedDict[str, tuple[tuple, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self.max_items = max_items

    def load(self, path: str) -> tuple[list, list, list]:
        st = os.stat(path)
        version = (st.st_ino, st.st_mtime_ns, st.st_size)
        with self._lock:
            hit = self._items.get(path)
            if hit is not None and hit[0] == version:
                return hit[1]
        rows = report.load(path)
        with self._lock:
            self._items[path] = (version, rows)
            self._items.move_to_end(path)
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)
        return rows
