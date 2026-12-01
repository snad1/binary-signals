"""Config + SQLite storage + events.jsonl."""
import json
import os
import sqlite3
import time

import yaml

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG = os.path.join(BASE, "config.yaml")


def load_config(path=None):
    with open(path or os.environ.get("BS_CONFIG", DEFAULT_CONFIG)) as f:
        return yaml.safe_load(f)


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT, msg_id INTEGER, revision INTEGER DEFAULT 0,
  date_utc INTEGER, edit_utc INTEGER, reply_to INTEGER,
  text TEXT, kind TEXT, note TEXT, created_utc INTEGER,
  UNIQUE(chat_id, msg_id, revision)
);
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id INTEGER, chat_id TEXT, msg_id INTEGER, idx INTEGER,
  asset_raw TEXT, asset TEXT, source TEXT, symbol TEXT,
  direction TEXT, expiry_s INTEGER, entry_utc INTEGER, tz TEXT,
  mg_entries TEXT, flags TEXT,
  status TEXT,                -- pending | checked | unverifiable | no_data | error
  status_note TEXT,
  claimed TEXT, claimed_step INTEGER, claimed_msg_id INTEGER,
  verified TEXT, verified_step INTEGER, mismatch INTEGER,
  UNIQUE(chat_id, msg_id, idx)
);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal_id INTEGER, step INTEGER, direction TEXT,
  entry_utc INTEGER, expiry_utc INTEGER,
  entry_price REAL, exit_price REAL, entry_data_ms INTEGER, exit_data_ms INTEGER,
  precision TEXT, outcome TEXT,
  UNIQUE(signal_id, step)
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  variant TEXT, signal_id INTEGER, step INTEGER, day TEXT, entry_utc INTEGER,
  stake REAL, outcome TEXT, pnl REAL, balance REAL, note TEXT
);
CREATE INDEX IF NOT EXISTS ix_sig_status ON signals(status);
CREATE INDEX IF NOT EXISTS ix_sig_chat ON signals(chat_id, entry_utc);
CREATE TABLE IF NOT EXISTS channels (      -- written by reader.py from config.yaml (read by deriv-demo)
  chat_id TEXT PRIMARY KEY, peer_id INTEGER, label TEXT, title TEXT, tz TEXT,
  expiry_s INTEGER, max_mg INTEGER, unmarked_otc TEXT, updated_utc INTEGER
);
"""


def connect(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


class Events:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)

    def emit(self, event_name, **kw):
        rec = {"ts": int(time.time()), "event": event_name}
        rec.update(kw)
        with open(self.path, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


# ---------------- channels ----------------
def bare_id(peer):
    """Telethon peer id (-1001234567890) or bare channel id -> bare id string ('1234567890')."""
    s = str(peer).strip()
    if s.startswith("-100"):
        return s[4:]
    return s.lstrip("-")


def channels(cfg):
    """List of channel dicts from config.yaml. Backward compatible with a single telegram.channel."""
    p = cfg.get("parser") or {}
    out = []
    raw = cfg.get("channels")
    if not raw and (cfg.get("telegram") or {}).get("channel"):
        raw = [{"id": cfg["telegram"]["channel"]}]
    for c in raw or []:
        c = dict(c)
        cid = c.get("id")
        out.append({
            "id": cid,
            "chat_id": bare_id(cid) if str(cid).lstrip("-").isdigit() else None,  # @name resolved by reader
            "label": c.get("label") or str(cid),
            "tz": c.get("tz") or p.get("default_tz", "UTC+0"),
            "expiry_s": int(c.get("expiry_s") or p.get("default_expiry_s", 300)),
            "max_mg": int(c.get("max_mg") if c.get("max_mg") is not None else p.get("max_mg_steps", 3)),
            "unmarked_otc": c.get("unmarked_otc", "never"),
            "templates": c.get("templates") or [],
            "format": c.get("format") or "",
            "incoming_only": bool(c.get("incoming_only")),
            "nudge": c.get("nudge") or None,
        })
    return out


def channel_for(cfg, chat_id):
    chat_id = str(chat_id)
    for c in channels(cfg):
        if c["chat_id"] == chat_id:
            return c
    return None


def parser_cfg(cfg, chat_id=None):
    """Global parser settings overridden by the channel's own timezone / expiry / MG levels / templates."""
    p = dict(cfg.get("parser") or {})
    c = channel_for(cfg, chat_id) if chat_id is not None else None
    if c:
        p["default_tz"] = c["tz"]
        p["default_expiry_s"] = c["expiry_s"]
        p["max_mg_steps"] = c["max_mg"]
        p["unmarked_otc"] = c["unmarked_otc"]
        p["templates"] = list(c["templates"]) + list(p.get("templates") or [])
        p["format"] = c["format"]
    return p


def label_map(con, cfg=None):
    """chat_id -> label, from config (preferred) then the channels table."""
    m = {}
    try:
        for r in con.execute("SELECT chat_id, label FROM channels"):
            m[str(r[0])] = r[1]
    except Exception:
        pass
    for c in channels(cfg or {}):
        if c["chat_id"]:
            m[c["chat_id"]] = c["label"]
    return m


def save_channel(con, c, title=None):
    con.execute("INSERT OR REPLACE INTO channels(chat_id,peer_id,label,title,tz,expiry_s,max_mg,unmarked_otc,updated_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (c["chat_id"], int(c["id"]) if str(c["id"]).lstrip("-").isdigit() else None, c["label"], title,
                 c["tz"], c["expiry_s"], c["max_mg"], c["unmarked_otc"], int(time.time())))
    con.commit()
