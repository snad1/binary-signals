"""Read-only access to the recorder's signals.db (URI mode=ro: this process can never write it)."""
import json
import pathlib
import sqlite3
from dataclasses import dataclass, field

from .config import DEFAULT_CHANNELS, normalize_channels


@dataclass
class Signal:
    id: int
    chat_id: str
    asset_raw: str
    asset: str
    source: str
    direction: str
    expiry_s: int
    entry_utc: int
    mg_entries: list = field(default_factory=list)
    flags: list = field(default_factory=list)

    @property
    def timeless(self):
        """Source gave no entry time (PocketSignals): the recorder set entry_utc to the next expiry mark."""
        return "entry_aligned" in self.flags or "entry_aligned_5min" in self.flags


def _mg(text):
    try:
        v = json.loads(text or "[]")
    except ValueError:
        return []
    return [int(x) for x in v if isinstance(x, (int, float))] if isinstance(v, list) else []


def _flags(text):
    try:
        v = json.loads(text or "[]")
    except ValueError:
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


class SignalSource:
    """Polls new rows from the recorder DB for the configured channels."""

    def __init__(self, path, channels=None):
        self.uri = pathlib.Path(path).absolute().as_uri() + "?mode=ro"
        self.set_channels(channels if channels is not None else DEFAULT_CHANNELS)

    def set_channels(self, channels):
        """Replace the traded chats (dashboard mode changes them at run time)."""
        self.channels = normalize_channels(channels)
        self.chats = set(self.channels)

    def _connect(self):
        return sqlite3.connect(self.uri, uri=True, timeout=10)

    def max_id(self):
        con = self._connect()
        try:
            return con.execute("SELECT COALESCE(MAX(id), 0) FROM signals").fetchone()[0]
        finally:
            con.close()

    def fetch_after(self, last_id, limit=500):
        """Signals with id > last_id from the allowed channels, oldest first."""
        con = self._connect()
        try:
            rows = con.execute(
                "SELECT id, chat_id, asset_raw, asset, source, direction, expiry_s, entry_utc, mg_entries, flags "
                "FROM signals WHERE id>? ORDER BY id LIMIT ?", (last_id, limit)).fetchall()
        finally:
            con.close()
        out = []
        for r in rows:
            out.append(Signal(r[0], str(r[1]), r[2], r[3], r[4], r[5], r[6], r[7], _mg(r[8]), _flags(r[9])))
        return out

    def allowed(self, sig):
        return sig.chat_id in self.chats

    def labels(self):
        """chat_id -> label for the configured chats; the config label wins, the recorder fills gaps."""
        out = dict(self.channels)
        con = self._connect()
        try:
            for chat_id, label in con.execute("SELECT chat_id, label FROM channels"):
                cid = str(chat_id)
                if label and cid in out and out[cid] == cid:
                    out[cid] = label
        except sqlite3.OperationalError:
            pass
        finally:
            con.close()
        return out
