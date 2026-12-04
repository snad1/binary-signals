"""Runs the alerts evaluator inside the backend process.

Why here and not in bot-api or a new service: the evaluator needs the read-only bot data mounts and the snapshot
copies, which only the backend has; bot-api has no data mounts on purpose. A daemon thread keeps it in the one
backend container. A Postgres advisory lock makes sure only one evaluator runs even if the backend ever gets a
second worker or replica (the others wait and take over if it stops). Off unless ALERTS_ENABLED is set.
"""
import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from .. import clock
from . import linking, telegram
from .engine import Evaluator
from .routes import router

log = logging.getLogger(__name__)

# pg advisory lock key: "bsalerts" as a number, so it cannot clash with another app on the same server
LOCK_KEY = 0x6273616C65727473
PRUNE_EVERY_S = 3600.0


class Runner:
    def __init__(self, app: FastAPI):
        st = app.state
        self.app = app
        self.interval = max(5.0, st.settings.alerts_interval_s)
        self.evaluator = Evaluator(st.settings, st.sessionmaker, st.po_accounts, st.signals, st.telegram)
        self.client = st.telegram
        self.offset: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="alerts", daemon=True)
        self._lock_con: Connection | None = None
        self._pruned_at = 0.0

    def start(self) -> None:
        self._thread.start()
        log.info("alerts evaluator started (every %.0f s, telegram %s)", self.interval,
                 "on" if self.client else "off")

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=15)
        self._release()

    def _release(self) -> None:
        if self._lock_con is not None:
            try:
                self._lock_con.close()
            except SQLAlchemyError:
                pass
            self._lock_con = None

    def _leader(self) -> bool:
        """Holds the advisory lock on a dedicated connection for as long as this process runs."""
        if self._lock_con is not None:
            try:
                self._lock_con.execute(text("SELECT 1"))
                self._lock_con.commit()
                return True
            except SQLAlchemyError:
                self._release()
        try:
            con = self.app.state.db.engine.connect()
            got = con.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar()
            con.commit()
        except SQLAlchemyError as e:
            log.warning("alerts: cannot reach postgres: %s", type(e).__name__)
            return False
        if not got:
            con.close()
            return False
        self._lock_con = con
        return True

    def poll_telegram(self) -> None:
        if self.client is None:
            return
        try:
            updates = self.client.get_updates(self.offset, timeout=0)
        except telegram.TelegramError as e:
            log.warning("alerts: getUpdates failed: %s", e)
            return
        if not updates:
            return
        with self.app.state.sessionmaker() as db:
            offset, linked = linking.process_updates(db, self.client, updates, clock.now())
        if offset is not None:
            self.offset = offset
        if linked:
            log.info("alerts: %d Telegram chat(s) linked", linked)

    def tick(self) -> None:
        if not self._leader():
            return
        self.poll_telegram()
        stats = self.evaluator.run_once()
        if stats.get("alerts"):
            log.info("alerts round: %s", stats)
        if time.monotonic() - self._pruned_at >= PRUNE_EVERY_S:
            self.evaluator.prune()
            self._pruned_at = time.monotonic()

    def _loop(self) -> None:
        # first round after one interval, so a restart does not race the snapshot copies being made
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception:  # a failed round must never stop the loop; the next one retries
                log.exception("alerts round failed")


def install(app: FastAPI) -> None:
    """Adds the /api/alerts routes and the Telegram client (None without TELEGRAM_BOT_TOKEN) to the public app."""
    app.state.telegram = telegram.from_settings(app.state.settings)
    app.state.alerts_runner = None
    app.include_router(router)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Starts the evaluator thread when ALERTS_ENABLED is set and a database is configured."""
    runner = None
    if app.state.settings.alerts_enabled and app.state.sessionmaker is not None:
        runner = Runner(app)
        runner.start()
    app.state.alerts_runner = runner
    try:
        yield
    finally:
        if runner is not None:
            runner.stop()
