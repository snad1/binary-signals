"""Runtime settings, read from environment variables only."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_SECRET_KEY_LEN = 32


class Settings(BaseSettings):
    """DATABASE_URL, PO_DEMO_DB, SIGNALS_DB, SNAPSHOT_DIR, SNAPSHOT_MAX_AGE_S, APP_ENV, DASHBOARD_SECRET_KEY,
    COOKIE_SECURE, TRUST_FORWARDED_FOR."""

    model_config = SettingsConfigDict(extra="ignore")

    database_url: str | None = None
    po_demo_db: str = "/data/po-demo/po_demo.db"
    signals_db: str = "/data/binary-signals/signals.db"
    snapshot_dir: str = "/tmp/bsdash-snapshots"
    snapshot_max_age_s: float = 60.0
    app_env: str = "production"
    # Encrypts TOTP secrets at rest (and later the PO session frames). Required in production.
    dashboard_secret_key: str | None = None
    # Only for local plain-http development; browsers drop Secure cookies on http hosts other than localhost.
    cookie_secure: bool = True
    # The backend sits behind the frontend proxy and Coolify's Traefik, so the client IP is the last
    # X-Forwarded-For entry. Turn off if the backend is ever reachable directly.
    trust_forwarded_for: bool = True

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
