"""Alembic migrations up and down on a throwaway Postgres, and the models match the migration."""
import os

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.db import make_engine, normalize_url
from app.main import create_app
from app.models import Base
from conftest import make_settings

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLES = {"users", "auth_sessions", "po_accounts", "channels", "settings", "audit_log"}


def _cfg(con):
    cfg = Config(os.path.join(HERE, "alembic.ini"))
    cfg.attributes["connection"] = con
    cfg.attributes["configure_logging"] = False
    return cfg


def _tables(con):
    return set(inspect(con).get_table_names()) - {"alembic_version"}


@pytest.fixture
def engine(pg_url):
    eng = make_engine(pg_url)
    yield eng
    with eng.begin() as con:
        command.downgrade(_cfg(con), "base")
    eng.dispose()


def test_normalize_url():
    assert normalize_url("postgres://u:p@h/d") == "postgresql+psycopg://u:p@h/d"
    assert normalize_url("postgresql://u:p@h/d") == "postgresql+psycopg://u:p@h/d"
    assert normalize_url("postgresql+psycopg://u@h/d") == "postgresql+psycopg://u@h/d"


def test_migrations_up_down_up(engine):
    with engine.begin() as con:
        assert _tables(con) == set()
        command.upgrade(_cfg(con), "head")
        assert _tables(con) == TABLES
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001"
    with engine.begin() as con:
        command.downgrade(_cfg(con), "base")
        assert _tables(con) == set()
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert _tables(con) == TABLES


def test_models_match_migration(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        diff = compare_metadata(MigrationContext.configure(con), Base.metadata)
    assert diff == []


def test_schema_defaults_and_constraints(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
    with engine.begin() as con:
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        assert con.execute(text("SELECT role FROM users WHERE id=:i"), {"i": uid}).scalar() == "user"
        acc = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'demo 1') "
                               "RETURNING id, kind, enabled, endpoints"), {"u": uid}).one()
        assert (acc.kind, acc.enabled, acc.endpoints) == ("demo", False, {})
        con.execute(text("INSERT INTO settings(account_id, key, value) VALUES (:a, 'base_stake', '1.0')"),
                    {"a": acc.id})
        sid = con.execute(text("INSERT INTO auth_sessions(user_id, expires_at, absolute_expires_at) "
                               "VALUES (:u, now() + interval '30 days', now() + interval '90 days') RETURNING id"),
                          {"u": uid}).scalar()
        assert len(str(sid)) == 36
        con.execute(text("INSERT INTO audit_log(user_id, action) VALUES (:u, 'login')"), {"u": uid})
        con.execute(text("DELETE FROM users WHERE id=:u"), {"u": uid})
        assert con.execute(text("SELECT count(*) FROM po_accounts")).scalar() == 0
        assert con.execute(text("SELECT count(*) FROM settings")).scalar() == 0
        assert con.execute(text("SELECT user_id FROM audit_log")).scalar() is None
    for bad in ("INSERT INTO users(email, password_hash, role) VALUES ('x@y.z', 'h', 'admin')",
                "INSERT INTO channels(chat_id, label) VALUES ('1', 'a'), ('1', 'b')"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad))


def test_health_with_postgres_reachable(engine, pg_url, tmp_path, po_db, signals_db):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
    c = TestClient(create_app(make_settings(tmp_path, po_db, signals_db, database_url=pg_url)))
    h = c.get("/api/health").json()
    assert h["status"] == "ok"
    assert h["postgres"] == {"configured": True, "reachable": True, "migration": "0001"}
