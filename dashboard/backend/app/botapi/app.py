"""The internal bot API app: `uvicorn --factory app.botapi.app:create_internal_app --port 8001`.

A separate app on purpose: the public app (app.main) never mounts /internal, and this one never mounts /api. In
compose it runs as its own service published on 127.0.0.1 only, so the bot on the host reaches it and the public
site cannot. Since Epic 8 phase B it gets DASHBOARD_SECRET_KEY too, for one purpose: decrypting an account's session
for that account's own bot or worker token (GET .../session). Without the key every other route still works and
that one answers 503.
"""
import logging

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy.orm import sessionmaker

from .. import __version__
from ..auth.core import AuthError
from ..auth.deps import auth_error_handler, validation_error_handler
from ..auth.security import SecretBox
from ..db import Database
from ..schemas import Liveness
from ..settings import MIN_SECRET_KEY_LEN, Settings, get_settings
from .recorder import router as recorder_router
from .routes import router

log = logging.getLogger(__name__)


def create_internal_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="binary-signals bot API", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.settings = settings
    key = settings.dashboard_secret_key
    if key and len(key) < MIN_SECRET_KEY_LEN:
        raise RuntimeError(f"DASHBOARD_SECRET_KEY must be at least {MIN_SECRET_KEY_LEN} characters")
    # the same derived key as the public app (SecretBox(key, "po-session")); None = sessions are not handed out
    app.state.po_box = SecretBox(key, "po-session") if key else None
    if not key:
        log.warning("DASHBOARD_SECRET_KEY not set: the bot API hands out no Pocket Option sessions")
    app.state.db = Database(settings.database_url)
    app.state.sessionmaker = (sessionmaker(app.state.db.engine, expire_on_commit=False)
                              if app.state.db.engine is not None else None)
    app.add_exception_handler(AuthError, auth_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.include_router(router)
    app.include_router(recorder_router)

    @app.get("/internal/healthz", response_model=Liveness)
    def healthz() -> Liveness:
        return Liveness(status="ok")

    return app
