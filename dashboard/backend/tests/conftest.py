"""Fixtures: a temp po_demo.db built with the bot's own Store, and a throwaway Postgres in Docker.

Nothing here reads /opt or any live database. Postgres runs in a fresh `postgres:16-alpine` container named
`bsdash-test-pg-<random>`, bound to 127.0.0.1 on a free port and removed at the end of the session.
"""
import os
import shutil
import socket
import subprocess
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import Settings
from po_demo.store import Store

T0 = 1_800_000_000  # 2027-01-15 08:00:00 UTC, a 5-minute boundary
DAY = 86_400
PG_PREFIX = "bsdash-test-pg-"
TEST_SECRET_KEY = "test-only-secret-key-0123456789abcdefghijklmnop"
STAKES = [1.0, 2.18, 4.74, 10.31, 22.44, 48.84, 106.30, 231.35]


def _order(store, lid, level, result, stake, pnl, t, balance=None):
    store.insert_order(ladder_id=lid, level=level, attempt=0, stake=stake, payout_pct=85.0,
                       request_id=f"r{lid}-{level}", status="closed", open_utc=t, close_utc=t + 300,
                       result=result, pnl=pnl, balance_before=balance)


def build_po_db(path):
    """Day 1 (T0): two won ladders on A plus a late A signal. Day 2: a full loss and a capped one on B, a stopped
    A ladder, and a B signal with no PO equivalent."""
    s = Store(str(path))
    d2 = T0 + DAY
    lads = [
        (1, "A", "won", 0, 0.85, T0 + 300),
        (2, "A", "won", 2, 0.85, T0 + 600),
        (3, "B", "full_loss", 7, -427.16, d2 + 300),
        (4, "B", "capped", None, 0.0, d2 + 600),
        (5, "A", "aborted", None, -1.0, d2 + 900),
    ]
    for sid, ch, status, final, pnl, t in lads:
        lid = s.new_ladder(signal_id=sid, chat_id=ch.lower(), channel=ch, asset="EURUSD_otc", direction="call",
                           channel_entry_utc=t - 60, aligned_entry_utc=t, seen_utc=t - 120, status=status,
                           final_level=final, pnl=pnl, payout_pct=85.0, ended_utc=t + 2700)
        s.add_signal(signal_id=sid, chat_id=ch.lower(), channel=ch, status="scheduled", ladder_id=lid,
                     seen_utc=t - 120, aligned_entry_utc=t)
    s.add_signal(signal_id=6, chat_id="a", channel="A", status="late", ladder_id=None, seen_utc=T0 + 100)
    s.add_signal(signal_id=7, chat_id="b", channel="B", status="no_equivalent", ladder_id=None, seen_utc=d2 + 100)
    _order(s, 1, 0, "win", 1.0, 0.85, T0 + 300, balance=900.0)
    _order(s, 2, 0, "loss", 1.0, -1.0, T0 + 600, balance=900.85)
    _order(s, 2, 1, "loss", 2.18, -2.18, T0 + 900, balance=899.85)
    _order(s, 2, 2, "win", 4.74, 4.03, T0 + 1200, balance=897.67)
    for k, st in enumerate(STAKES):
        _order(s, 3, k, "loss", st, -st, d2 + 300 * (k + 1), balance=901.70 if k == 0 else None)
    _order(s, 5, 0, "loss", 1.0, -1.0, d2 + 900, balance=474.54)
    s.db.close()
    return str(path)


@pytest.fixture
def po_db(tmp_path):
    return build_po_db(tmp_path / "po-data" / "po_demo.db")


@pytest.fixture
def signals_db(tmp_path):
    p = tmp_path / "sig-data" / "signals.db"
    p.parent.mkdir()
    import sqlite3
    con = sqlite3.connect(p)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE signals(id INTEGER PRIMARY KEY, raw TEXT)")
    con.execute("INSERT INTO signals(raw) VALUES ('x')")
    con.commit()
    con.close()
    return str(p)


def make_settings(tmp_path, po_db, signals_db, database_url=None):
    return Settings(po_demo_db=po_db, signals_db=signals_db, snapshot_dir=str(tmp_path / "snap"),
                    database_url=database_url, app_env="testing", dashboard_secret_key=TEST_SECRET_KEY)


def signed_in(app):
    """The report/health tests run without Postgres; they stand in a signed-in owner for the auth dependency."""
    from types import SimpleNamespace

    from app.auth.deps import require_owner, require_user
    owner = SimpleNamespace(user=SimpleNamespace(id=1, role="owner"), session=None, token="")
    app.dependency_overrides[require_user] = lambda: owner
    app.dependency_overrides[require_owner] = lambda: owner
    return app


@pytest.fixture
def client(tmp_path, po_db, signals_db):
    return TestClient(signed_in(create_app(make_settings(tmp_path, po_db, signals_db))))


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_pg(url, deadline):
    import psycopg
    last = None
    ok_in_a_row = 0
    while time.time() < deadline:
        try:
            with psycopg.connect(url, connect_timeout=2) as c:
                c.execute("SELECT 1")
            ok_in_a_row += 1
            # the image restarts postgres once after init; two good probes a second apart means it is up for real
            if ok_in_a_row >= 2:
                return
        except psycopg.Error as e:
            last, ok_in_a_row = e, 0
        time.sleep(1)
    raise RuntimeError(f"throwaway postgres did not start: {last}")


@pytest.fixture(scope="session")
def pg_url():
    """postgresql URL of an empty throwaway database (TEST_DATABASE_URL wins if set)."""
    if os.environ.get("TEST_DATABASE_URL"):
        yield os.environ["TEST_DATABASE_URL"]
        return
    if not shutil.which("docker"):
        pytest.skip("docker not available for the throwaway postgres")
    name = PG_PREFIX + uuid.uuid4().hex[:10]
    port = _free_port()
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=test",
                    "-e", "POSTGRES_DB=bsdash_test", "-p", f"127.0.0.1:{port}:5432", "postgres:16-alpine"],
                   check=True, capture_output=True)
    try:
        url = f"postgresql://postgres:test@127.0.0.1:{port}/bsdash_test"
        _wait_for_pg(url, time.time() + 60)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@pytest.fixture(scope="session")
def auth_db_url(pg_url):
    """A second database in the same throwaway server, migrated to head once; the migration tests keep theirs."""
    import psycopg
    from alembic import command
    from alembic.config import Config

    from app.db import make_engine
    dbname = "bsdash_auth_" + uuid.uuid4().hex[:8]
    with psycopg.connect(pg_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {dbname}")
    url = pg_url.rsplit("/", 1)[0] + "/" + dbname
    eng = make_engine(url)
    with eng.begin() as con:
        cfg = Config(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alembic.ini"))
        cfg.attributes["connection"] = con
        cfg.attributes["configure_logging"] = False
        command.upgrade(cfg, "head")
    eng.dispose()
    yield url
    with psycopg.connect(pg_url, autocommit=True) as c:
        c.execute(f"DROP DATABASE {dbname} WITH (FORCE)")


class FakeClock:
    """Replaces app.clock.now; tests move time with `advance`."""

    def __init__(self, start):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, **kw):
        from datetime import timedelta
        self.t += timedelta(**kw)


@pytest.fixture
def clock(monkeypatch):
    from datetime import UTC, datetime

    from app import clock as app_clock
    fc = FakeClock(datetime(2027, 1, 15, 8, 0, 0, tzinfo=UTC))
    monkeypatch.setattr(app_clock, "now", fc)
    return fc


@pytest.fixture
def auth_app(auth_db_url, tmp_path, po_db, signals_db, clock):
    """App on the migrated auth database, emptied before each test."""
    from sqlalchemy import text

    from app.db import make_engine
    eng = make_engine(auth_db_url)
    with eng.begin() as con:
        con.execute(text("TRUNCATE users, auth_sessions, invites, recovery_codes, login_failures, audit_log, "
                         "po_accounts, channels RESTART IDENTITY CASCADE"))
    eng.dispose()
    app = create_app(make_settings(tmp_path, po_db, signals_db, database_url=auth_db_url))
    yield app
    app.state.db.engine.dispose()


def browser(app, csrf=True):
    """A cookie-keeping client over https (the session cookie is Secure), sending the CSRF header by default."""
    headers = {"X-Requested-With": "bsdash"} if csrf else {}
    return TestClient(app, base_url="https://testserver", headers=headers)
