"""Alembic migrations up and down on a throwaway Postgres, and the models match the migration."""
import os

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError

from app.db import make_engine, normalize_url
from app.main import create_app
from app.models import Base
from conftest import make_settings, signed_in

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLES_0001 = {"users", "auth_sessions", "po_accounts", "channels", "settings", "audit_log"}
TABLES_0003 = TABLES_0001 | {"invites", "recovery_codes", "login_failures"}
TABLES_0004 = TABLES_0003 | {"channel_samples", "po_account_channels"}
TABLES_0005 = TABLES_0004 | {"money_settings"}
TABLES_0006 = TABLES_0005 | {"bot_controls"}
TABLES_0007 = TABLES_0006 | {"bot_tokens", "bot_status"}
TABLES_0008 = TABLES_0007 | {"supervisor_tokens", "worker_tokens"}
TABLES_0009 = TABLES_0008 | {"recorder_tokens"}
TABLES_0010 = TABLES_0009 | {"alert_rules", "alert_state", "alerts", "alert_users", "alert_link_codes"}
TABLES_0011 = TABLES_0010 | {"ladder_controls"}
TABLES_0013 = TABLES_0011 | {"tournament_settings"}
TABLES_0014 = TABLES_0013 | {"real_trading"}
TABLES = TABLES_0014 | {"stats_epochs"}
HEAD = "0016"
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
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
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
        assert _tables(con) == TABLES_0003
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
                "INSERT INTO channels(chat_id, peer, label) VALUES ('1', '1', 'a'), ('1', '-1', 'b')",
                "INSERT INTO channels(peer, label) VALUES ('@a', 'a'), ('@a', 'b')",
                "INSERT INTO channels(peer, label, status) VALUES ('@a', 'a', 'ready')",
                "INSERT INTO channels(peer, label, format) VALUES ('@a', 'a', 'other')",
                "INSERT INTO invites(token_hash, email, expires_at, role) VALUES ('t', 'a@b.c', now(), 'admin')"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad))


def test_health_with_postgres_reachable(engine, pg_url, tmp_path, po_db, signals_db):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
    c = TestClient(signed_in(create_app(make_settings(tmp_path, po_db, signals_db, database_url=pg_url))))
    h = c.get("/api/health").json()
    assert h["status"] == "ok"
    assert h["postgres"] == {"configured": True, "reachable": True, "migration": HEAD}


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


COLS_0004 = {"peer", "templates", "expiry_s", "max_mg", "unmarked_otc", "incoming_only", "status", "nudge",
             "created_at", "ready_at", "ready_by", "archived_at"}


def test_0004_up_and_down_keeps_channels_and_accounts(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0003")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd')"), {"u": uid})
        con.execute(text("INSERT INTO channels(chat_id, label, tz) VALUES ('1940077808', 'Magic', 'UTC-3')"))
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0004")
        assert _tables(con) == TABLES_0004
        cols = _columns(con, "channels")
        assert COLS_0004 <= cols and "enabled" not in cols
        row = con.execute(text("SELECT chat_id, peer, label, tz, format, status, templates FROM channels")).one()
        assert tuple(row) == ("1940077808", "1940077808", "Magic", "UTC-3", "generic", "onboarding", [])
        cid = con.execute(text("INSERT INTO channels(peer, label, status) VALUES ('@x', 'X', 'recording') "
                               "RETURNING id")).scalar()
        aid = con.execute(text("SELECT id FROM po_accounts")).scalar()
        con.execute(text("INSERT INTO po_account_channels(account_id, channel_id) VALUES (:a, :c)"),
                    {"a": aid, "c": cid})
        con.execute(text("INSERT INTO channel_samples(channel_id, text, posted_at) VALUES (:c, 'x', now())"),
                    {"c": cid})
        con.execute(text("UPDATE channels SET status = 'recording' WHERE chat_id = '1940077808'"))
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0003")
        assert _tables(con) == TABLES_0003
        cols = _columns(con, "channels")
        assert not COLS_0004 & cols and "enabled" in cols
        # the @x channel had no numeric id, which 0003 cannot hold
        rows = con.execute(text("SELECT chat_id, label, enabled FROM channels")).all()
        assert [tuple(r) for r in rows] == [("1940077808", "Magic", True)]
        assert con.execute(text("SELECT label FROM po_accounts")).scalar() == "d"
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0005_up_and_down_keeps_accounts(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0004")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0005")
        assert _tables(con) == TABLES_0005
        assert con.execute(text("SELECT count(*) FROM money_settings")).scalar() == 0
        row = con.execute(text("INSERT INTO money_settings(account_id, version, data) VALUES (:a, 1, '{}') "
                               "RETURNING source, changed, created_at IS NOT NULL AS stamped"), {"a": aid}).one()
        assert tuple(row) == ("dashboard", [], True)
    for bad in ("INSERT INTO money_settings(account_id, version, data) VALUES (:a, 1, '{}')",
                "INSERT INTO money_settings(account_id, version, data, source) VALUES (:a, 2, '{}', 'other')"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad), {"a": aid})
    with engine.begin() as con:
        con.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
        assert con.execute(text("SELECT count(*) FROM money_settings")).scalar() == 0
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'e')"), {"u": uid})
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0004")
        assert _tables(con) == TABLES_0004
        assert con.execute(text("SELECT label FROM po_accounts")).scalar() == "e"
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0004"


def test_0006_up_and_down_keeps_accounts_and_money_settings(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0005")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        con.execute(text("INSERT INTO money_settings(account_id, version, data) VALUES (:a, 1, '{}')"), {"a": aid})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0006")
        assert _tables(con) == TABLES_0006
        assert con.execute(text("SELECT count(*) FROM bot_controls")).scalar() == 0
        row = con.execute(text("INSERT INTO bot_controls(account_id, version, action) VALUES (:a, 1, 'pause') "
                               "RETURNING new_ladders, stop_after_current, halt_clear_requested_at, applied_at, "
                               "created_at IS NOT NULL AS stamped"), {"a": aid}).one()
        assert tuple(row) == ("allowed", False, None, None, True)
    for bad in ("INSERT INTO bot_controls(account_id, version, action) VALUES (:a, 1, 'pause')",
                "INSERT INTO bot_controls(account_id, version, action) VALUES (:a, 2, 'reboot')",
                "INSERT INTO bot_controls(account_id, version, action, new_ladders) VALUES (:a, 3, 'pause', 'off')"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad), {"a": aid})
    with engine.begin() as con:
        con.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
        assert con.execute(text("SELECT count(*) FROM bot_controls")).scalar() == 0
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'e') RETURNING id"),
                          {"u": uid}).scalar()
        con.execute(text("INSERT INTO money_settings(account_id, version, data) VALUES (:a, 1, '{}')"), {"a": aid})
        con.execute(text("INSERT INTO bot_controls(account_id, version, action) VALUES (:a, 1, 'resume')"),
                    {"a": aid})
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0005")
        assert _tables(con) == TABLES_0005
        assert con.execute(text("SELECT label FROM po_accounts")).scalar() == "e"
        assert con.execute(text("SELECT count(*) FROM money_settings")).scalar() == 1
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0005"
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0007_up_and_down_keeps_accounts_and_controls(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0006")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        con.execute(text("INSERT INTO bot_controls(account_id, version, action, halt_clear_requested_at) "
                         "VALUES (:a, 1, 'clear_halt', now())"), {"a": aid})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0007")
        assert _tables(con) == TABLES_0007
        # a clear-HALT request from before 0007 has no step-up time, so the bot never acts on it
        assert con.execute(text("SELECT step_up_at FROM bot_controls")).one() == (None,)
        con.execute(text("INSERT INTO bot_tokens(account_id, token_hash) VALUES (:a, repeat('a', 64))"), {"a": aid})
        con.execute(text("INSERT INTO bot_status(account_id, received_at, connected, demo_verified, state, source, "
                         "halted) VALUES (:a, now(), true, true, 'running', 'dashboard', false)"), {"a": aid})
    for bad in ("INSERT INTO bot_tokens(account_id, token_hash) VALUES (:a, repeat('b', 64))",
                "INSERT INTO bot_status(account_id, received_at, connected, demo_verified, state, source, halted) "
                "VALUES (:a, now(), true, true, 'running', 'file', false)"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad), {"a": aid})
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0006")
        assert _tables(con) == TABLES_0006
        assert "step_up_at" not in _columns(con, "bot_controls")
        assert con.execute(text("SELECT action FROM bot_controls")).scalar() == "clear_halt"
        assert con.execute(text("SELECT label FROM po_accounts")).scalar() == "d"
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0008_up_and_down_keeps_accounts_and_bot_status(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0007")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id"))\
            .scalar()
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        con.execute(text("INSERT INTO bot_status(account_id, received_at, connected, demo_verified, state, source, "
                         "halted) VALUES (:a, now(), true, true, 'running', 'dashboard', false)"), {"a": aid})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0008")
        assert _tables(con) == TABLES_0008
        assert con.execute(text("SELECT daily_pnl, daily_stop, state FROM bot_status")).one() == \
            (None, None, "running")
        con.execute(text("INSERT INTO supervisor_tokens(token_hash) VALUES (repeat('s', 64))"))
        con.execute(text("INSERT INTO worker_tokens(account_id, token_hash) VALUES (:a, repeat('w', 64))"),
                    {"a": aid})
    with pytest.raises(IntegrityError), engine.begin() as con:
        con.execute(text("INSERT INTO worker_tokens(account_id, token_hash) VALUES (:a, repeat('x', 64))"),
                    {"a": aid})
    with engine.begin() as con:
        con.execute(text("DELETE FROM po_accounts WHERE id = :a"), {"a": aid})
        assert con.execute(text("SELECT count(*) FROM worker_tokens")).scalar() == 0
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd2') RETURNING id"),
                          {"u": uid}).scalar()
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0007")
        assert _tables(con) == TABLES_0007
        assert not {"daily_pnl", "daily_stop"} & _columns(con, "bot_status")
        assert con.execute(text("SELECT label FROM po_accounts")).scalar() == "d2"
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0009_up_and_down_only_adds_recorder_tokens(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0008")
        con.execute(text("INSERT INTO supervisor_tokens(token_hash) VALUES (repeat('s', 64))"))
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0009")
        assert _tables(con) == TABLES_0009
        con.execute(text("INSERT INTO recorder_tokens(token_hash) VALUES (repeat('r', 64))"))
    with pytest.raises(IntegrityError), engine.begin() as con:
        con.execute(text("INSERT INTO recorder_tokens(token_hash) VALUES (repeat('r', 64))"))
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0008")
        assert _tables(con) == TABLES_0008
        assert con.execute(text("SELECT count(*) FROM supervisor_tokens")).scalar() == 1
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0010_up_and_down_keeps_users_accounts_and_audit(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0009")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id"))\
            .scalar()
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        con.execute(text("INSERT INTO audit_log(user_id, action) VALUES (:u, 'login')"), {"u": uid})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0010")
        assert _tables(con) == TABLES_0010
        con.execute(text("INSERT INTO alert_rules(user_id, account_id, rule, enabled, threshold) "
                         "VALUES (:u, :a, 'deep_mg', true, 5)"), {"u": uid, "a": aid})
        con.execute(text("INSERT INTO alert_state(user_id, account_id, rule, key, first_seen_at, last_seen_at) "
                         "VALUES (:u, :a, 'halt', 'halt', now(), now())"), {"u": uid, "a": aid})
        row = con.execute(text("INSERT INTO alerts(user_id, account_id, rule, kind, title, body, telegram) "
                               "VALUES (:u, :a, 'halt', 'fire', 't', 'b', 'sent') RETURNING read_at, "
                               "created_at IS NOT NULL"), {"u": uid, "a": aid}).one()
        assert tuple(row) == (None, True)
        con.execute(text("INSERT INTO alert_users(user_id) VALUES (:u)"), {"u": uid})
        assert tuple(con.execute(text("SELECT tz, max_per_hour, telegram_chat_id FROM alert_users")).one()) == \
            ("UTC", 20, None)
        con.execute(text("INSERT INTO alert_link_codes(user_id, code_hash, expires_at) "
                         "VALUES (:u, repeat('c', 64), now())"), {"u": uid})
    for bad in ("INSERT INTO alert_state(user_id, account_id, rule, key, first_seen_at, last_seen_at) "
                "VALUES (:u, :a, 'halt', 'halt', now(), now())",
                "INSERT INTO alerts(user_id, kind, title, body, telegram) VALUES (:u, 'boom', 't', 'b', 'sent')",
                "INSERT INTO alerts(user_id, kind, title, body, telegram) VALUES (:u, 'fire', 't', 'b', 'maybe')",
                "INSERT INTO alert_users(user_id, telegram_linked_via) VALUES (:u, 'guess')",
                "INSERT INTO alert_link_codes(user_id, code_hash, expires_at) VALUES (:u, repeat('d', 64), now())"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad), {"u": uid, "a": aid})
    with engine.begin() as con:
        # deleting the account keeps the alert (account id cleared) and drops its rules and state
        con.execute(text("DELETE FROM po_accounts WHERE id = :a"), {"a": aid})
        assert con.execute(text("SELECT count(*) FROM alert_rules")).scalar() == 0
        assert con.execute(text("SELECT count(*) FROM alert_state")).scalar() == 0
        assert con.execute(text("SELECT account_id FROM alerts")).one() == (None,)
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0009")
        assert _tables(con) == TABLES_0009
        assert con.execute(text("SELECT email FROM users")).scalar() == "a@b.c"
        assert con.execute(text("SELECT count(*) FROM audit_log")).scalar() == 1
    with engine.begin() as con:
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert con.execute(text("SELECT count(*) FROM alerts")).scalar() == 0


def test_0011_ladder_controls_up_and_down(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0010")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        aid = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('o@b.c', 'h') RETURNING id")).scalar()
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0011")
        assert _tables(con) == TABLES_0011
        con.execute(text("INSERT INTO ladder_controls(account_id, version, ladder_id, action, created_by) "
                         "VALUES (:a, 1, 7, 'cancel', :u)"), {"a": aid, "u": uid})
    for bad in ("INSERT INTO ladder_controls(account_id, version, ladder_id, action) VALUES (:a, 2, 7, 'sell')",
                "INSERT INTO ladder_controls(account_id, version, ladder_id, action) VALUES (:a, 1, 8, 'cancel')"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad), {"a": aid})
    with engine.begin() as con:
        con.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
        assert con.execute(text("SELECT created_by FROM ladder_controls")).one() == (None,)
        con.execute(text("DELETE FROM po_accounts WHERE id = :a"), {"a": aid})
        assert con.execute(text("SELECT count(*) FROM ladder_controls")).scalar() == 0
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0010")
        assert _tables(con) == TABLES_0010
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0012_tournament_up_and_down(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0011")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        demo = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                           {"u": uid}).scalar()
        con.execute(text("INSERT INTO bot_status(account_id, received_at, connected, demo_verified, state, source, "
                         "halted) VALUES (:a, now(), true, true, 'running', 'dashboard', false)"), {"a": demo})
    with pytest.raises((IntegrityError, DataError)), engine.begin() as con:   # 0011: varchar(8) and the old check
        con.execute(text("INSERT INTO po_accounts(user_id, label, kind) VALUES (:u, 't', 'tournament')"), {"u": uid})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0012")
        assert _tables(con) == TABLES_0013
        assert con.execute(text("SELECT kind, mode, tournament_guard FROM po_accounts JOIN bot_status ON "
                                "bot_status.account_id = po_accounts.id")).one() == ("demo", None, None)
        tid = con.execute(text("INSERT INTO po_accounts(user_id, label, kind) VALUES (:u, 't', 'tournament') "
                               "RETURNING id"), {"u": uid}).scalar()
        con.execute(text("INSERT INTO tournament_settings(account_id, name, start_balance, max_stake) "
                         "VALUES (:a, 'Daily Free', 100, 25)"), {"a": tid})
    for bad in ("INSERT INTO po_accounts(user_id, label, kind) VALUES (:u, 'x', 'contest')",
                "INSERT INTO tournament_settings(account_id, name, start_balance, max_stake) "
                "VALUES (:a, 'n', 0, 1)"):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(bad), {"u": uid, "a": demo})
    with pytest.raises(RuntimeError, match="tournament account"), engine.begin() as con:
        command.downgrade(_cfg(con), "0011")
    with engine.begin() as con:
        con.execute(text("DELETE FROM po_accounts WHERE id = :a"), {"a": tid})
        assert con.execute(text("SELECT count(*) FROM tournament_settings")).scalar() == 0
        command.downgrade(_cfg(con), "0011")
        assert _tables(con) == TABLES_0011
        assert con.execute(text("SELECT kind FROM po_accounts")).one() == ("demo",)
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0013_channel_reverse_up_and_down_keeps_the_switches(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0012")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        acc = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        ch = con.execute(text("INSERT INTO channels(peer, chat_id, label, status) VALUES ('-1001', '1', 'c', "
                              "'recording') RETURNING id")).scalar()
        con.execute(text("INSERT INTO po_account_channels(account_id, channel_id) VALUES (:a, :c)"),
                    {"a": acc, "c": ch})
        assert "reverse" not in _columns(con, "po_account_channels")
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0013")
        assert con.execute(text("SELECT account_id, channel_id, reverse FROM po_account_channels")).one() == (
            acc, ch, False)
        con.execute(text("UPDATE po_account_channels SET reverse = true"))
    with pytest.raises(IntegrityError), engine.begin() as con:
        con.execute(text("UPDATE po_account_channels SET reverse = NULL"))
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0012")
        assert "reverse" not in _columns(con, "po_account_channels")
        assert con.execute(text("SELECT account_id, channel_id FROM po_account_channels")).one() == (acc, ch)
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT reverse FROM po_account_channels")).scalar() is False
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0014_real_trading_up_and_down_keeps_accounts_and_is_off_by_default(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0013")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        acc = con.execute(text("INSERT INTO po_accounts(user_id, label, kind) VALUES (:u, 'r', 'real') RETURNING id"),
                          {"u": uid}).scalar()
        con.execute(text("INSERT INTO bot_status(account_id, received_at, connected, demo_verified, state, source, "
                         "halted) VALUES (:a, now(), true, false, 'running', 'dashboard', false)"), {"a": acc})
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0014")
        assert _tables(con) == TABLES_0014
        assert con.execute(text("SELECT real FROM bot_status")).scalar() is None
        con.execute(text("INSERT INTO real_trading(account_id) VALUES (:a)"), {"a": acc})
        assert con.execute(text("SELECT enabled, opt_in_id FROM real_trading")).one() == (False, 0)
    for bad in ("opt_in_id = -1",):
        with pytest.raises(IntegrityError), engine.begin() as con:
            con.execute(text(f"UPDATE real_trading SET {bad}"))
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0013")
        assert _tables(con) == TABLES_0013 and "real" not in _columns(con, "bot_status")
        assert con.execute(text("SELECT kind FROM po_accounts")).scalar() == "real"
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0015_channel_instant_up_and_down_keeps_the_switches(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0014")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        acc = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        ch = con.execute(text("INSERT INTO channels(peer, chat_id, label, status) VALUES ('-1001', '1', 'c', "
                              "'recording') RETURNING id")).scalar()
        con.execute(text("INSERT INTO po_account_channels(account_id, channel_id, reverse) VALUES (:a, :c, true)"),
                    {"a": acc, "c": ch})
        assert "instant" not in _columns(con, "po_account_channels")
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0015")
        assert con.execute(text("SELECT account_id, channel_id, reverse, instant FROM po_account_channels")).one() \
            == (acc, ch, True, False)
        con.execute(text("UPDATE po_account_channels SET instant = true"))
    with pytest.raises(IntegrityError), engine.begin() as con:
        con.execute(text("UPDATE po_account_channels SET instant = NULL"))
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0014")
        assert "instant" not in _columns(con, "po_account_channels")
        assert con.execute(text("SELECT account_id, channel_id, reverse FROM po_account_channels")).one() == (
            acc, ch, True)
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT instant FROM po_account_channels")).scalar() is False
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0016_stats_epochs_up_and_down_keeps_accounts(engine):
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0015")
        uid = con.execute(text("INSERT INTO users(email, password_hash) VALUES ('a@b.c', 'h') RETURNING id")).scalar()
        acc = con.execute(text("INSERT INTO po_accounts(user_id, label) VALUES (:u, 'd') RETURNING id"),
                          {"u": uid}).scalar()
        assert _tables(con) == TABLES_0014
    with engine.begin() as con:
        command.upgrade(_cfg(con), "0016")
        assert _tables(con) == TABLES
        con.execute(text("INSERT INTO stats_epochs(account_id, started_at, label, created_by) "
                         "VALUES (:a, now(), 'x', :u), (NULL, now(), NULL, :u)"), {"a": acc, "u": uid})
        con.execute(text("DELETE FROM users"))   # who started it is forgotten, the epochs stay
        assert con.execute(text("SELECT account_id, created_by FROM stats_epochs ORDER BY id")).all() == [
            (acc, None), (None, None)]
    with pytest.raises(IntegrityError), engine.begin() as con:
        con.execute(text("INSERT INTO stats_epochs(account_id) VALUES (1)"))
    with engine.begin() as con:
        command.downgrade(_cfg(con), "0015")
        assert _tables(con) == TABLES_0014
        command.upgrade(_cfg(con), "head")
        assert con.execute(text("SELECT count(*) FROM stats_epochs")).scalar() == 0
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
