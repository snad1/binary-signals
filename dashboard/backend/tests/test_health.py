"""/api/health: data sources, Postgres probe, HALT flag, docs hidden in production."""
from fastapi.testclient import TestClient

from app import __version__
from app.main import create_app
from app.settings import Settings
from conftest import make_settings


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
    c = TestClient(create_app(make_settings(tmp_path, po_db, str(tmp_path / "gone" / "signals.db"))))
    h = c.get("/api/health").json()
    assert h["status"] == "degraded"
    assert h["signals"]["exists"] is False and h["signals"]["error"] == "missing"
    assert h["po_demo"]["readable"] is True


def test_health_degraded_when_postgres_unreachable(tmp_path, po_db, signals_db):
    url = "postgresql://nobody:x@127.0.0.1:1/none"
    c = TestClient(create_app(make_settings(tmp_path, po_db, signals_db, database_url=url)))
    h = c.get("/api/health").json()
    assert h["status"] == "degraded"
    assert h["postgres"] == {"configured": True, "reachable": False, "migration": None}


def test_health_shows_halt_file(tmp_path, po_db, client):
    open(tmp_path / "po-data" / "HALT", "w").close()
    assert client.get("/api/health").json()["halted"] is True
    assert client.get("/api/summary").json()["halted"] is True


def test_docs_hidden_in_production(tmp_path, po_db, signals_db):
    prod = Settings(po_demo_db=po_db, signals_db=signals_db, snapshot_dir=str(tmp_path / "s"), app_env="production")
    c = TestClient(create_app(prod))
    assert c.get("/api/docs").status_code == 404
    assert c.get("/api/openapi.json").status_code == 404
    dev = TestClient(create_app(make_settings(tmp_path, po_db, signals_db)))
    assert dev.get("/api/openapi.json").status_code == 200
