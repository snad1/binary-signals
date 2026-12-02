"""FastAPI app: auth (Epic 2), Pocket Option accounts (Epic 3), channels (Epic 4), money settings (Epic 5), live
view and controls (Epic 6), /api/healthz (open liveness), /api/health and /api/summary (owner only).

Read-only over the bots' data. Start with `uvicorn --factory app.main:create_app`.
"""
import dataclasses
import logging
import secrets
import time

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy.orm import sessionmaker

from po_demo import report

from . import __version__
from .accounts import routes as accounts
from .auth import admin, routes
from .auth.core import AuthError
from .auth.deps import auth_error_handler, csrf_guard, require_owner, validation_error_handler
from .auth.security import SecretBox
from .channels import routes as channels
from .db import Database
from .live import routes as live
from .live.status import halted as halt_file_exists
from .money import routes as money
from .schemas import Health, Liveness, Summary
from .settings import MIN_SECRET_KEY_LEN, Settings, get_settings
from .snapshot import Snapshot, SourceUnavailable
from .summary import summarize
from .timeparse import BadInstant, parse_instant

log = logging.getLogger(__name__)


def _secret_key(settings: Settings) -> str:
    """DASHBOARD_SECRET_KEY, mandatory in production. Elsewhere a random per-process key stands in, so 2FA set up
    in a dev run stops working after a restart."""
    key = settings.dashboard_secret_key
    if key:
        if len(key) < MIN_SECRET_KEY_LEN:
            raise RuntimeError(f"DASHBOARD_SECRET_KEY must be at least {MIN_SECRET_KEY_LEN} characters")
        return key
    if settings.is_production:
        raise RuntimeError("DASHBOARD_SECRET_KEY is not set; refusing to start in production")
    log.warning("DASHBOARD_SECRET_KEY not set: using a temporary key (APP_ENV=%s)", settings.app_env)
    return secrets.token_urlsafe(48)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    docs = None if settings.is_production else "/api/docs"
    app = FastAPI(title="binary-signals dashboard", version=__version__, docs_url=docs, redoc_url=None,
                  openapi_url=None if settings.is_production else "/api/openapi.json")
    app.state.settings = settings
    secret_key = _secret_key(settings)
    app.state.totp_box = SecretBox(secret_key, "totp")
    app.state.po_box = SecretBox(secret_key, "po-session")
    # None: po_demo's own websockets connect (verified TLS). Tests put a fake server here.
    app.state.po_connect = None
    app.state.po = Snapshot("po_demo", settings.po_demo_db, settings.snapshot_dir, settings.snapshot_max_age_s)
    app.state.signals = Snapshot("signals", settings.signals_db, settings.snapshot_dir, settings.snapshot_max_age_s)
    # the Live page's own copy, so its 10 s refresh never makes the summary copy refresh more often
    app.state.po_live = Snapshot("po_demo_live", settings.po_demo_db, settings.snapshot_dir,
                                 settings.live_snapshot_max_age_s)
    app.state.db = Database(settings.database_url)
    app.state.sessionmaker = (sessionmaker(app.state.db.engine, expire_on_commit=False)
                              if app.state.db.engine is not None else None)
    app.add_exception_handler(AuthError, auth_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.middleware("http")(csrf_guard)
    app.include_router(routes.router)
    app.include_router(routes.invites)
    app.include_router(admin.router)
    app.include_router(accounts.router)
    app.include_router(channels.router)
    app.include_router(money.router)
    app.include_router(live.router)

    def halted() -> bool:
        return halt_file_exists(settings.po_demo_db)

    @app.get("/api/healthz", response_model=Liveness)
    def healthz() -> Liveness:
        """Liveness for Docker/Coolify: no auth, no details."""
        return Liveness(status="ok")

    @app.get("/api/health", response_model=Health, dependencies=[Depends(require_owner)])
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

    @app.get("/api/summary", response_model=Summary, dependencies=[Depends(require_owner)])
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
