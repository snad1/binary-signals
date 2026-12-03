"""The internal bot API app: `uvicorn --factory app.botapi.app:create_internal_app --port 8001`.

A separate app on purpose: the public app (app.main) never mounts /internal, and this one never mounts /api. In
compose it runs as its own service published on 127.0.0.1 only, so the bot on the host reaches it and the public
site cannot. It needs the database but not DASHBOARD_SECRET_KEY: it decrypts nothing.
"""
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy.orm import sessionmaker

from .. import __version__
from ..auth.core import AuthError
from ..auth.deps import auth_error_handler, validation_error_handler
from ..db import Database
from ..schemas import Liveness
from ..settings import Settings, get_settings
from .routes import router


def create_internal_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="binary-signals bot API", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.settings = settings
    app.state.db = Database(settings.database_url)
    app.state.sessionmaker = (sessionmaker(app.state.db.engine, expire_on_commit=False)
                              if app.state.db.engine is not None else None)
    app.add_exception_handler(AuthError, auth_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.include_router(router)

    @app.get("/internal/healthz", response_model=Liveness)
    def healthz() -> Liveness:
        return Liveness(status="ok")

    return app
