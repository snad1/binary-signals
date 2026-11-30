"""The bot's own SQLite: signals seen, ladders, orders. Only the asyncio thread touches it."""
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals_seen(
  signal_id INTEGER PRIMARY KEY, chat_id TEXT, channel TEXT, asset_raw TEXT, asset TEXT, source TEXT,
  po_asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, mg_entries TEXT,
  status TEXT, ladder_id INTEGER, seen_utc REAL, note TEXT);
CREATE TABLE IF NOT EXISTS ladders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER UNIQUE, chat_id TEXT, channel TEXT,
  asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, seen_utc REAL,
  status TEXT, final_level INTEGER, pnl REAL DEFAULT 0, payout_pct REAL,
  created_utc REAL, started_utc REAL, ended_utc REAL, note TEXT);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ladder_id INTEGER NOT NULL, level INTEGER NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0, stake REAL, payout_pct REAL, request_id TEXT UNIQUE, deal_id TEXT,
  status TEXT, open_utc REAL, expected_close_utc REAL, close_utc REAL, result TEXT, pnl REAL,
  raw_profit REAL, balance_before REAL, note TEXT,
  UNIQUE(ladder_id, level, attempt));
CREATE INDEX IF NOT EXISTS ix_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS ix_ladders_key ON ladders(asset, direction, channel_entry_utc);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""

OPEN_ORDER_STATES = ("sending", "open", "unconfirmed")


class Store:
    """Thin helper over sqlite3; every write commits so a crash loses at most the in-flight call."""

    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def _ins(self, table, **kw):
        cols = ",".join(kw)
        q = ",".join("?" * len(kw))
        cur = self.db.execute(f"INSERT INTO {table}({cols}) VALUES({q})", list(kw.values()))
        self.db.commit()
        return cur.lastrowid

    def _upd(self, table, key, rid, **kw):
        sets = ",".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", list(kw.values()) + [rid])
        self.db.commit()

    # signals
    def add_signal(self, **kw):
        """Record a recorder signal once (INSERT OR IGNORE keeps the first verdict)."""
        cols = ",".join(kw)
        q = ",".join("?" * len(kw))
        self.db.execute(f"INSERT OR IGNORE INTO signals_seen({cols}) VALUES({q})", list(kw.values()))
        self.db.commit()

    def signal(self, signal_id):
        return self.db.execute("SELECT * FROM signals_seen WHERE signal_id=?", (signal_id,)).fetchone()

    # ladders
    def new_ladder(self, **kw):
        kw.setdefault("created_utc", time.time())
        return self._ins("ladders", **kw)

    def set_ladder(self, lid, **kw):
        self._upd("ladders", "id", lid, **kw)

    def ladder(self, lid):
        return self.db.execute("SELECT * FROM ladders WHERE id=?", (lid,)).fetchone()

    def ladders(self, status):
        return self.db.execute("SELECT * FROM ladders WHERE status=? ORDER BY id", (status,)).fetchall()

    def find_ladder(self, asset, direction, channel_entry_utc, aligned_entry_utc=None):
        """Same trade already taken: same PO asset and direction, and either the same channel time (a repost),
        the same aligned entry, or a ladder on it still scheduled/running. Two channels posting one pair at
        different stated times (e.g. a late repost) must not open two ladders side by side."""
        r = self.db.execute("SELECT id FROM ladders WHERE asset=? AND direction=? AND (channel_entry_utc=? "
                            "OR aligned_entry_utc=? OR status IN ('scheduled', 'running')) ORDER BY id LIMIT 1",
                            (asset, direction, channel_entry_utc, aligned_entry_utc)).fetchone()
        return r[0] if r else None

    # orders
    def insert_order(self, **kw):
        """Write-ahead insert before sending; UNIQUE(ladder_id, level, attempt) blocks a second placement."""
        return self._ins("orders", **kw)

    def set_order(self, oid, **kw):
        self._upd("orders", "id", oid, **kw)

    def orders(self, lid):
        return self.db.execute("SELECT * FROM orders WHERE ladder_id=? ORDER BY level, attempt", (lid,)).fetchall()

    def unsettled_orders(self):
        q = ",".join("?" * len(OPEN_ORDER_STATES))
        return self.db.execute(f"SELECT * FROM orders WHERE status IN ({q}) ORDER BY id", OPEN_ORDER_STATES).fetchall()

    # meta
    def meta(self, k, v=None):
        """Get meta k, or set it when v is given."""
        if v is None:
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return r[0] if r else None
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
        self.db.commit()
        return None
