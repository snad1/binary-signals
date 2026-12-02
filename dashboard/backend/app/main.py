"""FastAPI app: /api/health and /api/summary. Read-only over the bots' data; no auth yet (Epic 2)."""
import dataclasses
import logging
import os
import time

from fastapi import FastAPI, HTTPException, Query, Request

from po_demo import report

from . import __version__
from .db import Database
from .schemas import Health, Summary
from .settings import Settings, get_settings
from .snapshot import Snapshot, SourceUnavailable
from .summary import summarize
from .timeparse import BadInstant, parse_instant

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    docs = None if settings.is_production else "/api/docs"
    app = FastAPI(title="binary-signals dashboard", version=__version__, docs_url=docs, redoc_url=None,
                  openapi_url=None if settings.is_production else "/api/openapi.json")
    app.state.settings = settings
    app.state.po = Snapshot("po_demo", settings.po_demo_db, settings.snapshot_dir, settings.snapshot_max_age_s)
    app.state.signals = Snapshot("signals", settings.signals_db, settings.snapshot_dir, settings.snapshot_max_age_s)
    app.state.db = Database(settings.database_url)

    def halted() -> bool:
        return os.path.exists(os.path.join(os.path.dirname(os.path.abspath(settings.po_demo_db)), "HALT"))

    @app.get("/api/health", response_model=Health)
    def health(request: Request) -> Health:
        po = request.app.state.po.status()
        sig = request.app.state.signals.status()
        reachable, rev = request.app.state.db.ping()
        ok = po.readable and sig.readable and reachable is not False
        return Health(
            status="ok" if ok else "degraded", version=__version__, env=settings.app_env,
            po_demo=dataclasses.asdict(po), signals=dataclasses.asdict(sig),
            postgres={"configured": reachable is not None, "reachable": reachable, "migration": rev},
            halted=halted())

    @app.get("/api/summary", response_model=Summary)
    def summary(request: Request,
                from_: str | None = Query(None, alias="from", description="UTC epoch seconds/ms or ISO 8601"),
                to: str | None = Query(None, description="exclusive end; UTC epoch seconds/ms or ISO 8601")) -> Summary:
        try:
            start, end = parse_instant(from_), parse_instant(to)
        except BadInstant:
            raise HTTPException(422, "from/to must be a UTC epoch or an ISO 8601 date-time") from None
        if start is not None and end is not None and start >= end:
            raise HTTPException(422, "from must be before to")
        snap: Snapshot = request.app.state.po
        try:
            ladders, orders, signals = report.load(snap.get())
        except SourceUnavailable:
            raise HTTPException(503, "The bot data is not readable right now; see /api/health") from None
        return Summary(**summarize(ladders, orders, signals, start, end, now=time.time(), halted=halted(),
                                   data_as_of=snap.status().snapshot_at))

    return app


app = create_app()
