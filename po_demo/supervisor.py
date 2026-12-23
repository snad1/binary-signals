"""Supervisor (Epic 8 phase B): one Pocket Option DEMO worker per switched-on dashboard account.

    config.json: "settings_source": "dashboard", "bot_mode": "supervisor"   (+ secrets/supervisor_token)

Every `supervisor_poll_s` it lists the accounts on the internal bot API (supervisor token: list accounts and get
worker tokens, nothing else) and:
- starts a worker for each switched-on DEMO account with a session, after getting that account's worker token;
- refuses accounts without a session, and a second account on a session that is already in use
  (same fingerprint, also across accounts): Pocket Option allows one socket per session, so two workers on one
  session would knock each other off;
- refuses REAL accounts unless real-money mode is on for the host (config.json `real_trading_enabled`) and the
  account's owner opted in with 2FA; such an account gets the hard-limited real worker (real.py,
  docs/REAL_TRADING.md), and switching the opt-in off drains it like a switched-off account;
- tells a worker to stop when its account is switched off, deleted or gets a new session: no new ladders, running
  ladders finish, then the worker ends (a new session starts a new worker afterwards);
- restarts a crashed worker after a back-off (5 s doubling to 5 min); a worker refused for its session (Pocket
  Option refused it, the demo lock, a REAL config) is not restarted until the account's session changes.
A dashboard that cannot be reached changes nothing: running workers carry on with their cached config.

Workers are asyncio tasks in this one process, each the dashboard-mode bot (bot.amain_dashboard) with its own data
dir (database, HALT file, config cache), its own Pocket Option socket and its own token. The legacy account keeps
<root>/data (today's database) and, with "session_source": "file", the secrets/ssid file; every other account gets
<root>/data/accounts/<id> and its session from the dashboard, fetched with its own worker token, held in memory only
and never logged or written anywhere.
"""
import asyncio
import dataclasses
import logging
import os
import time
import traceback

from .client import AuthRefused
from .dashboard import DashboardError, RealAccountRefused, SupervisorClient, Sync, read_token
from .guard import GuardError, session_fingerprint
from .real import RealOff, amain_real
from .signals import SignalSource
from .store import ForeignDatabase
from .tournament import TournamentOff, amain_tournament

log = logging.getLogger("po_demo.supervisor")

# a worker that ran this long before crashing starts its back-off from the beginning again
STABLE_S = 600.0
REFUSALS = (AuthRefused, GuardError, RealAccountRefused, ForeignDatabase, TournamentOff, RealOff)
TOURNAMENT = "tournament"
REAL = "real"


class SessionChanged(Exception):
    """The session the worker got is not the one the supervisor planned with; it is listed again."""


class SupervisorTokenRefused(Exception):
    """The supervisor token is missing or refused by the dashboard."""


@dataclasses.dataclass(eq=False)
class WorkerControl:
    """One running worker. `drain_reason` set = no new ladders, running ones finish, then the worker returns."""
    account_id: int
    fingerprint: str
    started: float
    drain_reason: str | None = None
    bot: object = None
    task: asyncio.Task | None = None


def worker_settings(base, account_id):
    """The dashboard-mode settings of one worker: its account, its own data dir, daily limits on."""
    legacy = account_id == base.legacy_account_id
    data_root = base.data_dir if legacy else os.path.join(base.data_dir, "accounts", str(account_id))
    return dataclasses.replace(base, settings_source="dashboard", bot_mode="supervisor",
                               dashboard_account_id=account_id, data_root=data_root)


def uses_session_file(base, account_id):
    return account_id == base.legacy_account_id and base.session_source == "file"


def file_fingerprint(path):
    """Fingerprint of the session in the legacy secrets/ssid file, or None when it cannot be read."""
    try:
        with open(path) as f:
            return session_fingerprint(f.read())
    except (OSError, GuardError):
        return None


def _session_loader(load, expected, sync):
    """A blocking callable for bot.amain_dashboard: the frame, only if it is the session the supervisor planned
    with and the dashboard has not turned out to hold a REAL account."""

    def get():
        if sync.real_refused:
            raise RealAccountRefused("the dashboard config is for a REAL account")
        frame = load()
        if session_fingerprint(frame) != expected:
            raise SessionChanged("the session changed since the account list was read")
        return frame

    return get


def _read_file(path):
    def load():
        try:
            with open(path) as f:
                return f.read().strip()
        except OSError as e:
            raise GuardError(f"cannot read the secret frame ({type(e).__name__})") from None
    return load


class Supervisor:
    """Starts, drains and restarts workers. Tests and the e2e run pass `connect_for` (account id -> the fake
    Pocket Option connect function), `source_for` (worker settings -> signal source) and `clock_for` (account id ->
    a fake clock)."""

    def __init__(self, settings, client, connect_for=None, source_for=None, clock_for=None, now=time.monotonic):
        self.base = settings
        self.client = client
        self.connect_for = connect_for
        self.source_for = source_for
        self.clock_for = clock_for
        self.now = now
        self.workers = {}    # account id -> WorkerControl
        self.backoff = {}    # account id -> (failures, monotonic time it may start again)
        self.refused = {}    # account id -> (fingerprint, why): not started again for that session
        self.kinds = {}      # account id -> kind from the newest account list
        self._notes = {}
        self.ticks = 0

    def _note(self, aid, text, level=logging.INFO):
        if self._notes.get(aid) != text:
            self._notes[aid] = text
            log.log(level, "account %s: %s", aid, text)

    # ---------- planning ----------
    def plan(self, rows):
        """{account id: (fingerprint or None, reason it must not run or None)}. Running workers keep their
        session first; otherwise the lowest account id wins a shared session. Tournament accounts get a dry-run
        worker of their own (no session, no socket) and only while tournament mode is on in config.json."""
        out, seen = {}, {w.fingerprint: aid for aid, w in self.workers.items()}
        for r in sorted(rows, key=lambda r: (r["id"] not in self.workers, r["id"])):
            aid, fp, why = r["id"], None, None
            self.kinds[aid] = r.get("kind")
            if r.get("kind") == TOURNAMENT:
                out[aid] = self._plan_tournament(r)
                continue
            if r.get("kind") == REAL:
                why = self._real_refusal(r)
                if why is None:
                    fp = str(r["session_fingerprint"])
            elif r.get("kind") != "demo":
                why = "unknown account kind: this bot refuses it"
            elif not r.get("enabled"):
                why = "switched off in the dashboard"
            elif uses_session_file(self.base, aid):
                fp = file_fingerprint(self.base.secret_path)
                why = None if fp else "the secrets/ssid session file cannot be read"
            elif not r.get("has_session") or not r.get("session_fingerprint"):
                why = "no session in the dashboard"
            else:
                fp = str(r["session_fingerprint"])
            if fp and seen.get(fp, aid) != aid:
                why = f"same session as account {seen[fp]}: one socket per session, not started"
            elif fp:
                seen[fp] = aid
            out[aid] = (fp, why)
        return out

    def _plan_tournament(self, r):
        aid = r["id"]
        if not self.base.tournament_enabled:
            return None, "tournament mode is off (tournament_enabled is not true in config.json)"
        if aid == self.base.legacy_account_id:
            return None, "the legacy demo account cannot be a tournament account"
        if not r.get("enabled"):
            return None, "switched off in the dashboard"
        return f"{TOURNAMENT}:{aid}", None

    def _real_refusal(self, r):
        """Why a REAL account's worker must not run, or None (docs/REAL_TRADING.md). Off unless the host kill switch
        is on, the account is switched on, its owner opted in with 2FA and it has its own session."""
        if not self.base.real_trading_enabled:
            return "REAL account: real trading is off on this host (config.json real_trading_enabled)"
        if r["id"] == self.base.legacy_account_id:
            return "REAL account: the legacy demo account can never be a real account"
        if not r.get("enabled"):
            return "REAL account: switched off in the dashboard"
        if r.get("real_trading") is not True:
            return "REAL account: real trading not opted in (dashboard, owner + 2FA)"
        if not r.get("has_session") or not r.get("session_fingerprint"):
            return "REAL account: no session in the dashboard"
        return None

    async def tick(self):
        """One pass: list the accounts, drain what must stop, start what may run. DashboardError leaves every
        worker as it is."""
        rows = await asyncio.to_thread(self.client.accounts)
        self.ticks += 1
        plan = self.plan(rows)
        for aid, w in self.workers.items():
            fp, why = plan.get(aid, (None, "account deleted from the dashboard"))
            if why is None and fp != w.fingerprint:
                why = "a new session was saved in the dashboard"
            if why and w.drain_reason != why:
                w.drain_reason = why
                self._note(aid, f"worker stopping after its running ladders ({why})")
            elif why is None and w.drain_reason:
                w.drain_reason = None
                self._note(aid, "worker carries on (account switched on again)")
        now = self.now()
        busy = {w.fingerprint for w in self.workers.values()}
        for aid, (fp, why) in plan.items():
            if aid in self.workers:
                continue
            if why:
                self._note(aid, f"not run: {why}", logging.WARNING if "session" in why or "REAL" in why
                           else logging.INFO)
                continue
            if aid in self.refused:
                if self.refused[aid][0] == fp:
                    continue
                del self.refused[aid]
            if fp in busy:
                self._note(aid, "waiting: its session is still in use by a stopping worker")
                continue
            if self.backoff.get(aid, (0, 0.0))[1] > now:
                continue
            await self.start(aid, fp)
            busy.add(fp)

    # ---------- workers ----------
    async def start(self, aid, fp):
        tournament = self.kinds.get(aid) == TOURNAMENT
        try:
            get = self.client.tournament_token if tournament else self.client.worker_token
            token = await asyncio.to_thread(get, aid)
        except DashboardError as e:
            self._note(aid, f"no worker token ({e}); trying again later", logging.WARNING)
            return
        w = WorkerControl(aid, fp, self.now())
        w.task = asyncio.create_task(self._run(w, token), name=f"po-worker-{aid}")
        self.workers[aid] = w
        if tournament:
            self._note(aid, "tournament worker started (dry run: no session, no Pocket Option socket)")
            return
        self._note(aid, "worker started" + (" (session from secrets/ssid)" if uses_session_file(self.base, aid)
                                            else " (session from the dashboard)"))

    async def _run(self, w, token):
        from .bot import amain_dashboard  # here, not at the top: bot.py imports this module

        s = worker_settings(self.base, w.account_id)
        if self.kinds.get(w.account_id) == TOURNAMENT:
            clock = self.clock_for(w.account_id) if self.clock_for else None
            return await amain_tournament(self.base, s, token, worker=w, clock=clock.now if clock else time.time)
        src = self.source_for(s) if self.source_for else SignalSource(s.signals_db, s.channels)
        connect = self.connect_for(w.account_id) if self.connect_for else None
        clock = self.clock_for(w.account_id) if self.clock_for else None
        if self.kinds.get(w.account_id) == REAL:
            return await amain_real(self.base, s, token, w.fingerprint, worker=w, connect=connect, source=src,
                                    clock=clock)
        sync = Sync.from_settings(s, token=token)
        del token
        load = _read_file(s.secret_path) if uses_session_file(self.base, w.account_id) else sync.client.fetch_session
        return await amain_dashboard(s, connect=connect, source=src, sync=sync,
                                     session=_session_loader(load, w.fingerprint, sync), worker=w, clock=clock)

    def reap(self):
        """Collect finished workers: drained ones are done, refused ones wait for a new session, crashed ones get
        a back-off."""
        now = self.now()
        for aid, w in list(self.workers.items()):
            if not w.task.done():
                continue
            del self.workers[aid]
            if w.task.cancelled():
                continue
            exc = w.task.exception()
            if exc is None:
                self.backoff.pop(aid, None)
                self._note(aid, f"worker stopped ({w.drain_reason or 'ended'})")
            elif isinstance(exc, SessionChanged):
                self.backoff[aid] = (0, now + self.base.worker_restart_min_s)
                self._note(aid, "session changed while starting; planning again")
            elif isinstance(exc, REFUSALS):
                self.refused[aid] = (w.fingerprint, type(exc).__name__)
                self._note(aid, f"worker refused ({type(exc).__name__}: {str(exc)[:160]}); not restarted until "
                                "the account gets a new session", logging.ERROR)
            else:
                failures = 0 if now - w.started >= STABLE_S else self.backoff.get(aid, (0, 0.0))[0]
                failures += 1
                delay = min(self.base.worker_restart_max_s, self.base.worker_restart_min_s * 2 ** (failures - 1))
                self.backoff[aid] = (failures, now + delay)
                # the type and the code lines only: an exception text is never logged, so no secret can leak
                log.error("account %s: worker crashed (%s); restart in %.0f s\n%s", aid, type(exc).__name__, delay,
                          "".join(traceback.format_tb(exc.__traceback__))[-1500:])
                self._notes.pop(aid, None)

    async def run(self):
        """Until cancelled. Cancelling stops every worker the way a service restart stops today's bot: their
        running ladders are reconciled when they start again."""
        next_tick = 0.0
        try:
            while True:
                self.reap()
                if self.now() >= next_tick:
                    next_tick = self.now() + self.base.supervisor_poll_s
                    try:
                        await self.tick()
                    except DashboardError as e:
                        if e.status in (401, 403) and self.ticks == 0:
                            raise SupervisorTokenRefused(f"the dashboard refused the supervisor token ({e})") \
                                from None
                        self._note(0, f"dashboard: {e}; workers keep running as they are", logging.WARNING)
                await asyncio.sleep(min(1.0, self.base.supervisor_poll_s))
        finally:
            tasks = [w.task for w in self.workers.values()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def _client(settings):
    token = read_token(settings.supervisor_token_path)
    if token is None:
        raise SupervisorTokenRefused(f"no supervisor token at {settings.supervisor_token_path}")
    return SupervisorClient(settings.dashboard_url, token, settings.dashboard_timeout_s)


async def amain_supervisor(settings, connect_for=None, source_for=None, clock_for=None):
    """The service in supervisor mode. Returns 4 (no systemd restart) when the supervisor token is refused."""
    try:
        return await Supervisor(settings, _client(settings), connect_for, source_for, clock_for).run()
    except SupervisorTokenRefused as e:
        log.error("%s; create one with the dashboard CLI (supervisor-token)", e)
        return 4


def check_supervisor(settings):
    """`check` in supervisor mode: one account list, printed with what the supervisor would do. No secrets."""
    try:
        sup = Supervisor(settings, _client(settings))
        plan = sup.plan(sup.client.accounts())
    except (SupervisorTokenRefused, DashboardError) as e:
        print(f"supervisor: {e}")
        return False
    print(f"supervisor ok: {len(plan)} accounts")
    for aid, (_, why) in sorted(plan.items()):
        if sup.kinds.get(aid) == TOURNAMENT:
            print(f"  account {aid} (tournament): " + (f"not run: {why}" if why else
                  f"would run a DRY RUN (no session, no socket; data in {worker_settings(settings, aid).data_dir})"))
            continue
        where = "secrets/ssid" if uses_session_file(settings, aid) else "the dashboard"
        print(f"  account {aid}: " + (f"not run: {why}" if why else f"would run (session from {where}, data in "
                                      f"{worker_settings(settings, aid).data_dir})"))
    return True
