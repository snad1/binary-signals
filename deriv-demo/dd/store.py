import json, sqlite3, time, os

SCHEMA = """
CREATE TABLE IF NOT EXISTS sequences(
  id INTEGER PRIMARY KEY AUTOINCREMENT, arm TEXT, symbol TEXT, direction TEXT,
  signal_key TEXT, signal_id INTEGER, start_utc INTEGER, duration_s INTEGER,
  max_level INTEGER, status TEXT, won_level INTEGER, pnl REAL, note TEXT, created_utc INTEGER);
CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY AUTOINCREMENT, seq_id INTEGER, arm TEXT, symbol TEXT, direction TEXT,
  level INTEGER, stake REAL, ask_price REAL, payout REAL, ratio REAL, proposal_id TEXT,
  contract_id INTEGER, buy_utc INTEGER, expiry_utc INTEGER, duration_s INTEGER,
  entry_spot REAL, exit_spot REAL, entry_utc INTEGER, exit_utc INTEGER,
  result TEXT, profit REAL, balance_before REAL, balance_after REAL, loginid TEXT);
CREATE TABLE IF NOT EXISTS mirror_signals(
  key TEXT PRIMARY KEY, signal_id INTEGER, asset TEXT, symbol TEXT, direction TEXT,
  entry_utc INTEGER, status TEXT, note TEXT, seen_utc INTEGER);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.db = sqlite3.connect(os.path.join(data_dir, "deriv_demo.db"))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()
        self.events_path = os.path.join(data_dir, "events.jsonl")

    # columns added for multi-channel mirroring (old DBs are upgraded in place)
    MIGRATIONS = {
        "sequences": {"channel": "TEXT", "chat_id": "TEXT", "channel_max_mg": "INTEGER"},
        "mirror_signals": {"channel": "TEXT", "chat_id": "TEXT", "channel_max_mg": "INTEGER"},
    }

    def _migrate(self):
        for table, cols in self.MIGRATIONS.items():
            have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for c, t in cols.items():
                if c not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {c} {t}")
        self.db.commit()

    def event(self, kind, **kw):
        rec = {"ts": round(time.time(), 3), "kind": kind, **kw}
        with open(self.events_path, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        return rec

    def ins(self, table, **kw):
        cols = ",".join(kw)
        q = ",".join("?" * len(kw))
        cur = self.db.execute(f"INSERT INTO {table}({cols}) VALUES({q})", list(kw.values()))
        self.db.commit()
        return cur.lastrowid

    def upd(self, table, rid, key="id", **kw):
        sets = ",".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", list(kw.values()) + [rid])
        self.db.commit()

    def meta(self, k, v=None):
        if v is None:
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return r[0] if r else None
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
        self.db.commit()
