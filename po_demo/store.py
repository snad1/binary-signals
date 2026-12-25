"""The bot's own SQLite: signals seen, ladders, orders. Only the asyncio thread touches it.

Epic 8 phase B: every row carries the PO account it belongs to (`account_id`). Each account has its own database
file (the supervisor gives every worker its own data dir), and a Store refuses a file that holds another account's
rows, so a mixed-up data dir can never show or settle one account's trades as another's. An older database without
the column is migrated once at open, in one transaction: existing rows become the opening account's (on the live
bot that is account 1), and opening it again changes nothing.
"""
import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals_seen(
  signal_id INTEGER PRIMARY KEY, chat_id TEXT, channel TEXT, asset_raw TEXT, asset TEXT, source TEXT,
  po_asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, mg_entries TEXT,
  status TEXT, ladder_id INTEGER, seen_utc REAL, note TEXT, account_id INTEGER NOT NULL DEFAULT {aid},
  traded_direction TEXT, reversed INTEGER NOT NULL DEFAULT 0, instant INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ladders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER UNIQUE, chat_id TEXT, channel TEXT,
  asset TEXT, direction TEXT, channel_entry_utc INTEGER, aligned_entry_utc INTEGER, seen_utc REAL,
  status TEXT, final_level INTEGER, pnl REAL DEFAULT 0, payout_pct REAL,
  created_utc REAL, started_utc REAL, ended_utc REAL, note TEXT, account_id INTEGER NOT NULL DEFAULT {aid},
  expiry_s INTEGER, expiry_source TEXT, signal_direction TEXT, reversed INTEGER NOT NULL DEFAULT 0,
  instant INTEGER NOT NULL DEFAULT 0, scheduled_entry_utc REAL, placed_utc REAL, seen_to_place_s REAL,
  schedule_to_place_s REAL);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ladder_id INTEGER NOT NULL, level INTEGER NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0, stake REAL, payout_pct REAL, request_id TEXT UNIQUE, deal_id TEXT,
  status TEXT, open_utc REAL, expected_close_utc REAL, close_utc REAL, result TEXT, pnl REAL,
  raw_profit REAL, balance_before REAL, note TEXT, account_id INTEGER NOT NULL DEFAULT {aid},
  UNIQUE(ladder_id, level, attempt));
CREATE INDEX IF NOT EXISTS ix_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS ix_ladders_key ON ladders(asset, direction, channel_entry_utc);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS real_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, body TEXT NOT NULL,
  created_utc REAL NOT NULL, sent_utc REAL);
"""

OPEN_ORDER_STATES = ("sending", "open", "unconfirmed")
ACCOUNT_TABLES = ("signals_seen", "ladders", "orders")
ACTIVE_LADDER_STATES = ("scheduled", "running")
# Columns added after the first release, created on open when missing (NULL on older rows = 300 s, "fixed").
# Channel reverse: `ladders.direction` is always the TRADED direction; `signal_direction` is what the channel posted
# and `reversed` is 1 when the bot traded the opposite. Older rows get reversed 0 and a NULL signal_direction
# (= direction, nothing was ever reversed before these columns existed).
LATE_COLUMNS = (("ladders", "expiry_s", "INTEGER"), ("ladders", "expiry_source", "TEXT"),
                ("ladders", "signal_direction", "TEXT"), ("ladders", "reversed", "INTEGER NOT NULL DEFAULT 0"),
                ("signals_seen", "traded_direction", "TEXT"),
                ("signals_seen", "reversed", "INTEGER NOT NULL DEFAULT 0"),
                # Instant entry: `instant` 1 = the first order went in when the signal was seen, not at its entry time;
                # `scheduled_entry_utc` is the time the normal rule gave (a late call: its stated time), and the two
                # delays are measured when the first order is sent. Older rows: instant 0, the rest NULL.
                ("ladders", "instant", "INTEGER NOT NULL DEFAULT 0"), ("ladders", "scheduled_entry_utc", "REAL"),
                ("ladders", "placed_utc", "REAL"), ("ladders", "seen_to_place_s", "REAL"),
                ("ladders", "schedule_to_place_s", "REAL"),
                ("signals_seen", "instant", "INTEGER NOT NULL DEFAULT 0"))


class ForeignDatabase(Exception):
    """The database holds another account's rows; the bot refuses to use it."""


def _account_id(v):
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise ValueError("account_id must be a positive integer")
    return v


class Store:
    """Thin helper over sqlite3; every write commits so a crash loses at most the in-flight call."""

    def __init__(self, path, account_id=1):
        self.account_id = _account_id(account_id)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA.format(aid=self.account_id))
        self.migrated = self._migrate()
        self._check_owner()
        self._add_late_columns()

    def _migrate(self):
        """Add account_id to the tables of an older database (rows become this account's) and record the owner in
        meta. One transaction; a second run finds nothing to do. Returns the tables changed."""
        missing = [t for t in ACCOUNT_TABLES
                   if "account_id" not in {r[1] for r in self.db.execute(f"PRAGMA table_info({t})")}]
        has_meta = self.db.execute("SELECT 1 FROM meta WHERE k='account_id'").fetchone() is not None
        if not missing and has_meta:
            return []
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for t in missing:
                self.db.execute(f"ALTER TABLE {t} ADD COLUMN account_id INTEGER NOT NULL DEFAULT {self.account_id}")
            if not has_meta:
                self.db.execute("INSERT INTO meta VALUES('account_id', ?)", (str(self.account_id),))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return missing

    def _add_late_columns(self):
        for table, col, kind in LATE_COLUMNS:
            if col not in {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        self.db.commit()

    def _check_owner(self):
        owner = self.db.execute("SELECT v FROM meta WHERE k='account_id'").fetchone()[0]
        found = {r[0] for t in ACCOUNT_TABLES for r in self.db.execute(f"SELECT DISTINCT account_id FROM {t}")}
        if owner != str(self.account_id) or found - {self.account_id}:
            self.db.close()
            raise ForeignDatabase(f"this database belongs to account {owner}, not {self.account_id}")

    def _ins(self, table, **kw):
        kw["account_id"] = self.account_id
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
        kw["account_id"] = self.account_id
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

    def realised_pnl(self, start, end):
        """P&L of the ladders that finished (any end state) with their aligned entry in [start, end): the Live
        page's per-day rule, so the daily stop and the page's Today figure agree."""
        q = ",".join("?" * len(ACTIVE_LADDER_STATES))
        r = self.db.execute(f"SELECT COALESCE(SUM(pnl), 0) FROM ladders WHERE aligned_entry_utc >= ? AND "
                            f"aligned_entry_utc < ? AND status NOT IN ({q})",
                            (start, end, *ACTIVE_LADDER_STATES)).fetchone()
        return round(r[0] or 0.0, 2)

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

    # real-money events: the outbox the real worker's sync loop posts to the dashboard's alerts (empty elsewhere)
    def add_real_event(self, key, kind, body, now):
        """Queue one event once (the key de-duplicates). True when it was new."""
        cur = self.db.execute("INSERT OR IGNORE INTO real_events(key, kind, body, created_utc) VALUES(?,?,?,?)",
                              (key, kind, json.dumps(body, sort_keys=True), now))
        self.db.commit()
        return cur.rowcount == 1

    def unsent_real_events(self, limit=50):
        return self.db.execute("SELECT * FROM real_events WHERE sent_utc IS NULL ORDER BY id LIMIT ?",
                               (limit,)).fetchall()

    def real_event_sent(self, eid, now):
        self._upd("real_events", "id", eid, sent_utc=now)

    # meta
    def meta(self, k, v=None):
        """Get meta k, or set it when v is given."""
        if v is None:
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return r[0] if r else None
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
        self.db.commit()
        return None
