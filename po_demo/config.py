"""Constants and runtime settings. The demo hosts are hard-coded on purpose: no setting can point the bot at a real host."""
import dataclasses
import json
import os
from dataclasses import dataclass, field

DEMO_HOSTS = frozenset({"demo-api-eu.po.market", "try-demo-eu.po.market"})
DEMO_URLS = (
    "wss://demo-api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://try-demo-eu.po.market/socket.io/?EIO=4&transport=websocket",
)
# Real-money mode only (po_demo/real.py, docs/REAL_TRADING.md): the trading host of a REAL Pocket Option account.
# A demo client refuses it, a real client refuses every other host.
REAL_HOSTS = frozenset({"api-eu.po.market"})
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

SETTINGS_SOURCES = ("file", "dashboard")
# Epic 8 phase B: "single" = one bot as before; "supervisor" = one worker per switched-on DEMO account.
BOT_MODES = ("single", "supervisor")
# Where the supervisor's worker for the legacy account (the one whose data lives in <root>/data) gets its session:
# the old secrets/ssid file, or the dashboard. Every other account always uses the dashboard.
SESSION_SOURCES = ("file", "dashboard")
# The dashboard's internal bot API is published on loopback only (compose: 127.0.0.1:9502).
DEFAULT_DASHBOARD_URL = "http://127.0.0.1:9502"
# Money keys the dashboard sets in dashboard mode. In file mode config.json never sets the first four: they keep
# their defaults below, which are the values the bot has always run with.
DASHBOARD_MONEY_KEYS = ("base_stake", "expiry_s", "expiry_mode", "max_level", "min_payout_pct", "min_entry_payout_pct",
                        "hold_below_pct", "hold_max_s", "max_ladder_cost", "exposure_cap")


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
    # bare chat ids whose signals are traded in the OPPOSITE direction (the dashboard's per-channel Reverse switch,
    # or config.json `reversed_channels`). Read once per new ladder; a running ladder keeps its direction.
    reversed_channels: frozenset = frozenset()
    # bare chat ids whose first order goes in as soon as the bot sees the signal instead of at its entry time (the
    # dashboard's per-channel Instant entry switch, or config.json `instant_channels`). Read once per new ladder.
    instant_channels: frozenset = frozenset()
    expiry_s: int = 300
    # "fixed" keeps file mode as it always was (every ladder 5 min on 5-minute marks); dashboard mode defaults to
    # "signal" (po_demo.money_rules), where each ladder takes the signal's own expiry and aligns its entry to it.
    expiry_mode: str = "fixed"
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
    # Resend after an IncorrectExpTime rejection (nothing was opened). PO refuses orders for at least 14 s after
    # its 22:00 UTC rollover (13 rejections between 30 Nov and 18 Dec, sent 22:00:00 to 22:00:14), so keep trying
    # for about a minute: 20 x 3 s.
    exptime_retries: int = 20
    exptime_retry_s: float = 3.0
    urls: tuple = DEMO_URLS
    # Epic 8: "file" (default) = everything from config.json exactly as before; "dashboard" = channels, money
    # settings and controls pulled from the dashboard's internal bot API, with config.json as the fallback.
    settings_source: str = "file"
    dashboard_url: str = DEFAULT_DASHBOARD_URL
    dashboard_account_id: int = 0
    dashboard_poll_s: float = 30.0
    dashboard_status_s: float = 30.0
    dashboard_timeout_s: float = 10.0
    # Epic 8 phase B. The legacy account's rows and HALT file live in <root>/data (today's bot); a worker for any
    # other account gets <root>/data/accounts/<id>. Daily limits are set only for supervisor workers.
    bot_mode: str = "single"
    legacy_account_id: int = 1
    session_source: str = "file"
    supervisor_poll_s: float = 30.0
    worker_restart_min_s: float = 5.0
    worker_restart_max_s: float = 300.0
    daily_loss_stop: float | None = None
    daily_profit_target: float | None = None
    data_root: str = ""
    # Tournament mode (free Pocket Option tournaments, docs/tournament-mode.md). Global kill switch, off by default:
    # while false the supervisor starts no tournament worker of any kind. The stake ceiling can only lower the
    # code's hard maximum. The dry run replays the ladders of a DEMO account (0 = the legacy account).
    tournament_enabled: bool = False
    tournament_stake_ceiling: float = 25.0
    tournament_shadow_account_id: int = 0
    # Real-money mode (docs/REAL_TRADING.md). Host-level switch, off by default: while false the supervisor starts no
    # worker for a REAL account, whatever the dashboard says. The owner's per-account opt-in is the second switch.
    real_trading_enabled: bool = False

    @property
    def data_dir(self):
        return self.data_root or os.path.join(self.root, "data")

    @property
    def account_id(self):
        """The PO account this bot's database belongs to: the dashboard account in dashboard mode, else the
        legacy account (1 on the live server)."""
        if self.settings_source == "dashboard" and self.dashboard_account_id:
            return self.dashboard_account_id
        return self.legacy_account_id

    @property
    def supervisor_token_path(self):
        return os.path.join(self.root, "secrets", "supervisor_token")

    @property
    def secret_path(self):
        return os.path.join(self.root, "secrets", "ssid")

    @property
    def dashboard_token_path(self):
        return os.path.join(self.root, "secrets", "dashboard_token")

    @property
    def dashboard_cache_path(self):
        return os.path.join(self.data_dir, "dashboard_config.json")

    @property
    def db_path(self):
        return os.path.join(self.data_dir, "po_demo.db")

    @property
    def halt_path(self):
        return os.path.join(self.data_dir, "HALT")

    def apply(self, cfg):
        """Apply a config dict (keys: channels, reversed_channels, instant_channels, exposure_cap, min_entry_payout_pct,
        max_ladder_cost, min_running_payout_pct, hold_below_pct, hold_max_s, signals_db, the Epic 8 keys
        settings_source, dashboard_url, dashboard_account_id, and the phase B keys bot_mode, legacy_account_id,
        session_source).
        Base stake, expiry, Martingale depth and the payout floor are not read
        from config.json (their defaults are what the bot has always used); only dashboard mode sets them.
        Demo hosts are not configurable."""
        if cfg.get("channels"):
            self.channels = normalize_channels(cfg["channels"])
        if cfg.get("reversed_channels") is not None:
            self.reversed_channels = frozenset(bare_id(c) for c in cfg["reversed_channels"])
        if cfg.get("instant_channels") is not None:
            self.instant_channels = frozenset(bare_id(c) for c in cfg["instant_channels"])
        for key in ("exposure_cap", "min_entry_payout_pct", "max_ladder_cost", "min_running_payout_pct",
                    "hold_below_pct", "hold_max_s"):
            if cfg.get(key) is not None:
                setattr(self, key, float(cfg[key]))
        if cfg.get("signals_db"):
            self.signals_db = str(cfg["signals_db"])
        if cfg.get("settings_source"):
            self.settings_source = str(cfg["settings_source"]).strip().lower()
        if cfg.get("dashboard_url"):
            self.dashboard_url = str(cfg["dashboard_url"]).strip()
        if cfg.get("dashboard_account_id") is not None:
            self.dashboard_account_id = int(cfg["dashboard_account_id"])
        if cfg.get("bot_mode"):
            self.bot_mode = str(cfg["bot_mode"]).strip().lower()
        if cfg.get("legacy_account_id") is not None:
            self.legacy_account_id = int(cfg["legacy_account_id"])
        if cfg.get("session_source"):
            self.session_source = str(cfg["session_source"]).strip().lower()
        if "tournament_enabled" in cfg:
            # only a JSON true switches it on; "false", 1 or anything else leaves tournament mode off
            self.tournament_enabled = cfg["tournament_enabled"] is True
        if cfg.get("tournament_stake_ceiling") is not None:
            self.tournament_stake_ceiling = float(cfg["tournament_stake_ceiling"])
        if cfg.get("tournament_shadow_account_id") is not None:
            self.tournament_shadow_account_id = int(cfg["tournament_shadow_account_id"])
        if "real_trading_enabled" in cfg:
            # only a JSON true switches it on, as for tournament_enabled
            self.real_trading_enabled = cfg["real_trading_enabled"] is True
        return self

    def with_dashboard(self, channels, money, daily=(None, None), reversed_channels=frozenset(),
                       instant_channels=frozenset()):
        """A NEW Settings with the dashboard's channels, reversed and instant channels and money keys
        (po_demo.money_rules.to_po_config units) over this one, plus the daily (loss stop, profit target). The
        original is left untouched, so a ladder holding it keeps its settings."""
        out = dataclasses.replace(self, channels=dict(channels), reversed_channels=frozenset(reversed_channels),
                                  instant_channels=frozenset(instant_channels))
        for key in DASHBOARD_MONEY_KEYS:
            if key == "expiry_mode":
                out.expiry_mode = str(money.get(key) or "fixed")
                continue
            setattr(out, key, int(money[key]) if key in ("expiry_s", "max_level") else float(money[key]))
        out.daily_loss_stop, out.daily_profit_target = (None if v is None else float(v) for v in daily)
        return out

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
