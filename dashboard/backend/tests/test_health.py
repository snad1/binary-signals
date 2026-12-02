"""/api/health: data sources, Postgres probe, HALT flag, docs hidden in production, login and secret key rules."""
import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.main import create_app
from app.settings import Settings
from conftest import TEST_SECRET_KEY, make_settings, signed_in


def test_health_reports_sources_readable(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    h = r.json()
    assert h["status"] == "ok" and h["version"] == __version__ and h["env"] == "testing"
    for src in ("po_demo", "signals"):
        assert h[src]["readable"] is True and h[src]["method"] == "sqlite_ro" and h[src]["error"] is None
    assert h["postgres"] == {"configured": False, "reachable": None, "migration": None}
    assert h["halted"] is False


def test_health_degraded_when_a_source_is_missing(tmp_path, po_db):
    c = TestClient(signed_in(create_app(make_settings(tmp_path, po_db, str(tmp_path / "gone" / "signals.db")))))
    h = c.get("/api/health").json()
    assert h["status"] == "degraded"
    assert h["signals"]["exists"] is False and h["signals"]["error"] == "missing"
    assert h["po_demo"]["readable"] is True


def test_health_degraded_when_postgres_unreachable(tmp_path, po_db, signals_db):
    url = "postgresql://nobody:x@127.0.0.1:1/none"
    c = TestClient(signed_in(create_app(make_settings(tmp_path, po_db, signals_db, database_url=url))))
    h = c.get("/api/health").json()
    assert h["status"] == "degraded"
    assert h["postgres"] == {"configured": True, "reachable": False, "migration": None}


def test_health_shows_halt_file(tmp_path, po_db, client):
    open(tmp_path / "po-data" / "HALT", "w").close()
    assert client.get("/api/health").json()["halted"] is True
    assert client.get("/api/summary").json()["halted"] is True


def test_docs_hidden_in_production(tmp_path, po_db, signals_db):
    prod = Settings(po_demo_db=po_db, signals_db=signals_db, snapshot_dir=str(tmp_path / "s"), app_env="production",
                    dashboard_secret_key=TEST_SECRET_KEY)
    c = TestClient(create_app(prod))
    assert c.get("/api/docs").status_code == 404
    assert c.get("/api/openapi.json").status_code == 404
    dev = TestClient(create_app(make_settings(tmp_path, po_db, signals_db)))
    assert dev.get("/api/openapi.json").status_code == 200


def test_production_refuses_to_start_without_secret_key(tmp_path, po_db, signals_db):
    base = dict(po_demo_db=po_db, signals_db=signals_db, snapshot_dir=str(tmp_path / "s"), app_env="production")
    with pytest.raises(RuntimeError, match="DASHBOARD_SECRET_KEY"):
        create_app(Settings(**base))
    with pytest.raises(RuntimeError, match="at least 32"):
        create_app(Settings(**base, dashboard_secret_key="short"))
    # outside production a temporary key is used, so local runs and tests still start
    assert create_app(Settings(**{**base, "app_env": "development"})).state.totp_box is not None


def test_health_and_summary_need_login_but_healthz_does_not(tmp_path, po_db, signals_db):
    c = TestClient(create_app(make_settings(tmp_path, po_db, signals_db)))
    for path in ("/api/health", "/api/summary"):
        r = c.get(path)
        assert r.status_code == 401 and r.json()["code"] == "not_authenticated"
    r = c.get("/api/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
