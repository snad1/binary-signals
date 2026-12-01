"""Constants and runtime settings. The demo hosts are hard-coded on purpose: no setting can point the bot at a real host."""
import json
import os
from dataclasses import dataclass, field

DEMO_HOSTS = frozenset({"demo-api-eu.po.market", "try-demo-eu.po.market"})
DEMO_URLS = (
    "wss://demo-api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://try-demo-eu.po.market/socket.io/?EIO=4&transport=websocket",
)
HEADERS = {
    "Origin": "https://pocketoption.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}

# Default signal sources, overridable by config.json. Keys use the recorder's bare id form.
DEFAULT_CHANNELS = {
    "3669697680": "Evelyn TYL Private",
    "1940077808": "Magic Trader",
    "3180705668": "Evelyn Smart Trades",
    "2074799242": "Lorenzo Free",
    "1385109737": "PocketSignals",   # Pocket Option's signal bot: a user id, not a -100 channel
}

HALT_EXIT = 3   # demo guard tripped or secret refused: needs Snad, systemd must not restart
AUTH_EXIT = 4   # server refused the session: the secret frame must be refreshed by hand


def bare_id(chat_id):
    """Recorder form of a chat id: '-1001234' -> '1234', '1385109737' stays as is."""
    s = str(chat_id).strip()
    if s.startswith("-100"):
        return s[4:]
    return s.lstrip("-")


def normalize_channels(raw):
    """{id: label} or [{"id": .., "label": ..}] -> {bare id: label}."""
    if isinstance(raw, dict):
        items = raw.items()
    else:
        items = ((c.get("id"), c.get("label")) for c in raw or [] if isinstance(c, dict))
    return {bare_id(k): (str(v) if v else bare_id(k)) for k, v in items if k is not None}


@dataclass
class Settings:
    """Runtime settings; paths derive from root so tests can point everything at a temp dir."""
    root: str = "/opt/po-demo"
    signals_db: str = "/opt/binary-signals/data/signals.db"
    channels: dict = field(default_factory=lambda: dict(DEFAULT_CHANNELS))
    expiry_s: int = 300
    boundary_s: int = 300
    min_lead_s: float = 1.0
    base_stake: float = 1.0
    max_level: int = 7
    min_payout_pct: float = 60.0
    # Snad 2026-11-30: a new ladder only starts when the asset pays at least this much and a full loss at that
    # payout would cost no more than max_ladder_cost.
    min_entry_payout_pct: float = 80.0
    # Snad 2026-11-30: never stop a running ladder over payout; the next level is sized from the payout it gets
    # (stake = (losses so far + base x payout) / payout), so any payout above this still recovers every loss.
    min_running_payout_pct: float = 1.0
    payout_wait_s: int = 15
    # Snad 2026-12-01: a running ladder pauses below this payout and resumes on a later 5-minute mark.
    hold_below_pct: float = 70.0
    hold_max_s: float = 86400.0
    max_ladder_cost: float = 500.0
    exposure_cap: float = 500.0
    poll_s: float = 5.0
    ready_timeout_s: float = 45.0
    open_timeout_s: float = 20.0
    close_grace_s: float = 120.0
    exptime_retries: int = 3       # resend after an IncorrectExpTime rejection (nothing was opened)
    exptime_retry_s: float = 3.0
    urls: tuple = DEMO_URLS

    @property
    def data_dir(self):
        return os.path.join(self.root, "data")

    @property
    def secret_path(self):
        return os.path.join(self.root, "secrets", "ssid")

    @property
    def db_path(self):
        return os.path.join(self.data_dir, "po_demo.db")

    @property
    def halt_path(self):
        return os.path.join(self.data_dir, "HALT")

    def apply(self, cfg):
        """Apply a config dict (keys: channels, exposure_cap, min_entry_payout_pct, max_ladder_cost,
        min_running_payout_pct, signals_db).
        Demo hosts are not configurable."""
        if cfg.get("channels"):
            self.channels = normalize_channels(cfg["channels"])
        for key in ("exposure_cap", "min_entry_payout_pct", "max_ladder_cost", "min_running_payout_pct",
                    "hold_below_pct", "hold_max_s"):
            if cfg.get(key) is not None:
                setattr(self, key, float(cfg[key]))
        if cfg.get("signals_db"):
            self.signals_db = str(cfg["signals_db"])
        return self

    @classmethod
    def from_env(cls):
        """Defaults, then <root>/config.json (or PO_DEMO_CONFIG), then PO_DEMO_* env overrides."""
        s = cls()
        s.root = os.environ.get("PO_DEMO_ROOT", s.root)
        path = os.environ.get("PO_DEMO_CONFIG", os.path.join(s.root, "config.json"))
        if os.path.exists(path):
            with open(path) as f:
                s.apply(json.load(f))
        s.signals_db = os.environ.get("PO_DEMO_SIGNALS_DB", s.signals_db)
        if os.environ.get("PO_DEMO_EXPOSURE_CAP"):
            s.exposure_cap = float(os.environ["PO_DEMO_EXPOSURE_CAP"])
        if os.environ.get("PO_DEMO_MIN_ENTRY_PAYOUT"):
            s.min_entry_payout_pct = float(os.environ["PO_DEMO_MIN_ENTRY_PAYOUT"])
        if os.environ.get("PO_DEMO_MAX_LADDER_COST"):
            s.max_ladder_cost = float(os.environ["PO_DEMO_MAX_LADDER_COST"])
        return s
