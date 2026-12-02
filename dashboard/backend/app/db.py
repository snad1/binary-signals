"""Postgres engine and the health probe."""
import logging

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger(__name__)


def normalize_url(url: str) -> str:
    """Coolify and most hosts hand out postgres:// or postgresql://; SQLAlchemy needs the psycopg 3 driver named."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_engine(url: str) -> Engine:
    return create_engine(normalize_url(url), pool_pre_ping=True, connect_args={"connect_timeout": 3})


class Database:
    def __init__(self, url: str | None):
        self.engine = make_engine(url) if url else None

    def ping(self) -> tuple[bool | None, str | None]:
        """(reachable, alembic revision); (None, None) when no DATABASE_URL is set."""
        if self.engine is None:
            return None, None
        try:
            with self.engine.connect() as con:
                con.execute(text("SELECT 1"))
                rev = None
                if con.execute(text("SELECT to_regclass('alembic_version')")).scalar() is not None:
                    rev = con.execute(text("SELECT version_num FROM alembic_version")).scalar()
                return True, rev
        except SQLAlchemyError as e:
            log.warning("postgres ping failed: %s", e)
            return False, None
