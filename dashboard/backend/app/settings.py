"""Runtime settings, read from environment variables only."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """DATABASE_URL, PO_DEMO_DB, SIGNALS_DB, SNAPSHOT_DIR, SNAPSHOT_MAX_AGE_S, APP_ENV."""

    model_config = SettingsConfigDict(extra="ignore")

    database_url: str | None = None
    po_demo_db: str = "/data/po-demo/po_demo.db"
    signals_db: str = "/data/binary-signals/signals.db"
    snapshot_dir: str = "/tmp/bsdash-snapshots"
    snapshot_max_age_s: float = 60.0
    app_env: str = "production"

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
