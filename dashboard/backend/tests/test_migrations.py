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
from conftest import make_settings, signed_in

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLES_0001 = {"users", "auth_sessions", "po_accounts", "channels", "settings", "audit_log"}
TABLES = TABLES_0001 | {"invites", "recovery_codes", "login_failures"}
COLS_0002 = {"users": {"totp_confirmed_at", "totp_last_step", "disabled_at"},
             "auth_sessions": {"token_hash", "stage", "last_2fa_at", "ip", "user_agent"},
             "audit_log": {"ip", "user_agent"}}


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
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0003"
    with engine.begin() as con:
        command.downgrade(_cfg(con), "base")
        assert _tables(con) == set()
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert _tables(con) == TABLES


def _columns(con, table):
    return {c["name"] for c in inspect(con).get_columns(table)}


def test_0002_up_and_down_keeps_users_and_drops_old_sessions(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0001")
        assert _tables(con) == TABLES_0001
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        con.execute(text("INSERT INTO auth_sessions(user_id, expires_at, absolute_expires_at) "
                         "VALUES (:u, now() + interval '1 day', now() + interval '2 days')"), {"u": uid})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0002")
        assert _tables(con) == TABLES
        for table, cols in COLS_0002.items():
            assert cols <= _columns(con, table)
        # a session from before 0002 has no token hash, so it cannot survive the upgrade
        assert con.execute(text("SELECT count(*) FROM auth_sessions")).scalar() == 0
        assert con.execute(text("SELECT email FROM users")).scalar() == "a@b.c"
        names = set(con.execute(text("SELECT conname FROM pg_constraint")).scalars())
        assert {"uq_auth_sessions_token_hash", "ck_auth_sessions_stage", "uq_invites_token_hash",
                "ck_invites_role"} <= names
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0001")
        assert _tables(con) == TABLES_0001
        for table, cols in COLS_0002.items():
            assert not cols & _columns(con, table)
        assert con.execute(text("SELECT email FROM users")).scalar() == "a@b.c"
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001"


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
        sid = con.execute(text("INSERT INTO auth_sessions(user_id, token_hash, expires_at, absolute_expires_at) "
                               "VALUES (:u, repeat('a', 64), now() + interval '30 days', now() + interval '90 days') "
                               "RETURNING id"),
                          {"u": uid}).scalar()
        assert len(str(sid)) == 36
        assert con.execute(text("SELECT stage FROM auth_sessions")).scalar() == "full"
        con.execute(text("INSERT INTO audit_log(user_id, action) VALUES (:u, 'login')"), {"u": uid})
        con.execute(text("DELETE FROM users WHERE id=:u"), {"u": uid})
        assert con.execute(text("SELECT count(*) FROM po_accounts")).scalar() == 0
        assert con.execute(text("SELECT count(*) FROM settings")).scalar() == 0
        assert con.execute(text("SELECT user_id FROM audit_log")).scalar() is None
    for bad in ("INSERT INTO users(email, password_hash, role) VALUES ('x@y.z', 'h', 'admin')",
                "INSERT INTO channels(chat_id, label) VALUES ('1', 'a'), ('1', 'b')",
                "INSERT INTO invites(token_hash, email, expires_at, role) VALUES ('t', 'a@b.c', now(), 'admin')"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad))


def test_health_with_postgres_reachable(engine, pg_url, tmp_path, po_db, signals_db):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
    c = TestClient(signed_in(create_app(make_settings(tmp_path, po_db, signals_db, database_url=pg_url))))
    h = c.get("/api/health").json()
    assert h["status"] == "ok"
    assert h["postgres"] == {"configured": True, "reachable": True, "migration": "0003"}


COLS_0003 = {"session_fingerprint", "session_updated_at", "last_test_at", "last_test_ok", "last_test_balance",
             "last_test_is_demo", "last_test_error"}


def test_0003_up_and_down_keeps_accounts(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0002")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        con.execute(text("INSERT INTO po_accounts(user_id, label, session_enc) VALUES (:u, 'd', 'x')"), {"u": uid})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0003")
        assert COLS_0003 <= _columns(con, "po_accounts")
        row = con.execute(text("SELECT label, session_fingerprint, last_test_at FROM po_accounts")).one()
        assert tuple(row) == ("d", None, None)
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0002")
        assert not COLS_0003 & _columns(con, "po_accounts")
        assert con.execute(text("SELECT label FROM po_accounts")).scalar() == "d"
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0002"
