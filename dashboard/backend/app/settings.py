"""Runtime settings, read from environment variables only."""
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_SECRET_KEY_LEN = 32


class Settings(BaseSettings):
    """DATABASE_URL, PO_DEMO_DB, PO_DEMO_LEGACY_ACCOUNT_ID, SIGNALS_DB, SNAPSHOT_DIR, SNAPSHOT_MAX_AGE_S, APP_ENV,
    DASHBOARD_SECRET_KEY, COOKIE_SECURE, TRUST_FORWARDED_FOR, PO_ENDPOINT_DOMAINS, PO_DEMO_SSID_PATH, PO_TEST_TIMEOUT_S,
    PO_TEST_MIN_INTERVAL_S, CHANNEL_READY_MIN_SAMPLES, CHANNEL_MAX_SAMPLES, LIVE_SNAPSHOT_MAX_AGE_S,
    LIVE_STALE_AFTER_MIN, ALERTS_ENABLED, ALERTS_INTERVAL_S, TELEGRAM_BOT_TOKEN, TELEGRAM_BOT_USERNAME,
    TELEGRAM_API_BASE, DASHBOARD_URL."""

    model_config = SettingsConfigDict(extra="ignore")

    database_url: str | None = None
    po_demo_db: str = "/data/po-demo/po_demo.db"
    # Epic 8 phase B: the account whose rows live in PO_DEMO_DB (today's bot); every other account's worker writes
    # <dir of PO_DEMO_DB>/accounts/<id>/po_demo.db. Must match the bot's legacy_account_id (default 1 on both).
    po_demo_legacy_account_id: int = 1
    signals_db: str = "/data/binary-signals/signals.db"
    snapshot_dir: str = "/tmp/bsdash-snapshots"
    snapshot_max_age_s: float = 60.0
    # The Live page keeps its own copy of po_demo.db, refreshed this often; the summary copy stays on the 60 s one.
    live_snapshot_max_age_s: float = 10.0
    # The Live page warns when the bot did nothing for this long while a signal it should have seen is waiting.
    live_stale_after_min: float = 15.0
    app_env: str = "production"
    # Encrypts TOTP secrets at rest (and later the PO session frames). Required in production.
    dashboard_secret_key: str | None = None
    # Only for local plain-http development; browsers drop Secure cookies on http hosts other than localhost.
    cookie_secure: bool = True
    # The backend sits behind the frontend proxy and Coolify's Traefik, so the client IP is the last
    # X-Forwarded-For entry. Turn off if the backend is ever reachable directly.
    trust_forwarded_for: bool = True
    # Pocket Option socket URLs must be wss:// on one of these domains (or a subdomain), so a stored session can
    # only ever be sent to Pocket Option. Comma separated.
    po_endpoint_domains: str = "po.market,pocketoption.com"
    # Read-only mount of the live demo bot's session file. When set, "Test connection" refuses that session, because
    # Pocket Option allows one socket per session and the test would kick the bot off.
    po_demo_ssid_path: str | None = None
    po_test_timeout_s: float = 30.0
    po_test_min_interval_s: float = 60.0
    # A channel can be marked ready (tradeable) once this many of its stored samples parse as signals.
    channel_ready_min_samples: int = 3
    # Stored onboarding samples per channel.
    channel_max_samples: int = 100
    # Alerts epic: the evaluator loop runs inside the backend (it needs the read-only bot data mounts) when on.
    alerts_enabled: bool = False
    alerts_interval_s: float = 30.0
    # Telegram Bot API token of the dashboard's own alerts bot (Coolify env var set by the owner; never logged).
    # Unset = alerts stay in the dashboard only.
    telegram_bot_token: SecretStr | None = None
    # The bot's @username without the @, for the t.me link on the Alerts page (not secret).
    telegram_bot_username: str | None = None
    # Only tests point this at a fake server; production refuses anything but https.
    telegram_api_base: str = "https://api.telegram.org"
    # Links in alert messages.
    dashboard_url: str = "https://binary.snadstudio.com"

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def po_domains(self) -> tuple[str, ...]:
        return tuple(d.strip().lower().lstrip(".") for d in self.po_endpoint_domains.split(",") if d.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
