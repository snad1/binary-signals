"""Dashboard mode (Epic 8 phase A): the bot pulls its channels, money settings and controls from the dashboard's
internal bot API and reports its status back.

Safety rules kept here:
- Only a complete, valid payload is ever used (the money values go through po_demo.money_rules.validate, the same
  check the dashboard saves with); anything else keeps the last good config.
- The last good config is cached in the bot's own data dir (written atomically) and used when the dashboard is
  unreachable; with no cache the bot runs on config.json, exactly like file mode.
- A REAL-kind account is refused by the demo and tournament parsers: those bots are demo only, and the demo lock in
  guard.py is never switched off. Only the real-money worker (real.py) parses a REAL account, with parse_real_config.
- The token is read from a file, sent only as a bearer header to the configured URL (no proxies, no redirects) and
  never logged. Plain http is accepted for loopback hosts only.
"""
import dataclasses
import json
import logging
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import money_rules

log = logging.getLogger("po_demo.dashboard")

SCHEMA = 1
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_VERSION_RE = re.compile(r"^[0-9a-f]{8,64}$")
_CHAT_RE = re.compile(r"^\d{1,20}$")
_HALT_LINE_RE = re.compile(r"^(\d{9,11}) +(\S.*)$")


class DashboardError(Exception):
    """The dashboard could not be reached or answered with an error status (`status`, None when unreachable)."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class InvalidConfig(Exception):
    """The payload is incomplete or breaks a rule; the bot keeps its last good config."""


class RealAccountRefused(InvalidConfig):
    """The dashboard account is REAL: this demo bot never runs on it."""


@dataclass(frozen=True)
class Controls:
    """Desired control state. The default (no dashboard) is: new ladders allowed, no stop, no HALT request."""
    version: int = 0
    new_ladders_paused: bool = False
    stop_after_current: bool = False
    halt_clear_requested_utc: float | None = None
    halt_clear_confirmed: bool = False
    # per-ladder requests from the Live page: {ladder id: "cancel" | "stop_after_level"}, and their version
    ladders: dict = field(default_factory=dict)
    ladder_version: int = 0


@dataclass(frozen=True)
class RemoteConfig:
    version: str
    account_id: int
    enabled: bool
    channels: dict
    money: dict
    money_version: int
    controls: Controls
    raw: dict = field(repr=False, compare=False)
    # tournament accounts only: {name, ref, start_balance, max_stake} (see parse_tournament_config)
    tournament: dict | None = None
    # bare chat ids (a subset of `channels`) whose signals the bot trades in the opposite direction
    reversed_channels: frozenset = frozenset()
    # bare chat ids (a subset of `channels`) whose first order goes in as soon as the signal is seen
    instant_channels: frozenset = frozenset()
    # real accounts only: {enabled, opt_in_id}, the owner's opt-in
    real: dict | None = None


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_config(payload, account_id):
    """Validate a config payload from the dashboard (or the cache) as a whole. Raises InvalidConfig with a short
    plain reason, RealAccountRefused for a REAL account. Nothing partial is ever returned. Only a DEMO account is
    accepted: a tournament or any other kind is refused here, so a demo worker can never run one."""
    return _parse(payload, account_id, "demo")


def parse_tournament_config(payload, account_id):
    """The tournament worker's parser: the same checks for a `tournament` account, plus its tournament block and
    the tournament money rules (cost cap on and within the start balance, base within the max stake)."""
    return _parse(payload, account_id, "tournament")


def parse_real_config(payload, account_id):
    """The real-money worker's parser (docs/REAL_TRADING.md): the same checks for a `real` account, plus its `real`
    block (the owner's opt-in switch and the opt-in id). A missing or malformed block is InvalidConfig: the worker then
    places no real order. Money settings, channels and Reverse are taken as they are, like on a demo account."""
    return _parse(payload, account_id, "real")


def _real_block(r):
    if not isinstance(r, dict) or not isinstance(r.get("enabled"), bool) or not _is_int(r.get("opt_in_id")) \
            or r["opt_in_id"] < 0:
        raise InvalidConfig("real trading block missing or malformed")
    return {"enabled": r["enabled"], "opt_in_id": r["opt_in_id"]}


def _tournament_block(t):
    if not isinstance(t, dict):
        raise InvalidConfig("tournament settings missing")
    name, ref = t.get("name"), t.get("ref")
    if not (isinstance(name, str) and 0 < len(name) <= 120):
        raise InvalidConfig("tournament name malformed")
    if ref is not None and not (isinstance(ref, str) and 0 < len(ref) <= 64):
        raise InvalidConfig("tournament id malformed")
    errors = money_rules.check_tournament_limits(t.get("start_balance"), t.get("max_stake"))
    if errors:
        raise InvalidConfig("tournament settings invalid: " + "; ".join(f"{k}: {m}" for k, m in sorted(errors.items())))
    return {"name": name, "ref": ref, "start_balance": float(t["start_balance"]), "max_stake": float(t["max_stake"])}


def _parse(payload, account_id, want_kind):
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise InvalidConfig("unknown payload schema")
    version = payload.get("version")
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise InvalidConfig("missing or malformed version")
    acc = payload.get("account")
    if not isinstance(acc, dict) or acc.get("id") != account_id:
        raise InvalidConfig(f"payload is not for account {account_id}")
    if acc.get("kind") == "real" and want_kind != "real":
        raise RealAccountRefused(f"account {account_id} is a REAL account; this {want_kind} bot refuses it")
    if acc.get("kind") != want_kind:
        raise InvalidConfig(f"account kind is not {want_kind}")
    tournament = _tournament_block(payload.get("tournament")) if want_kind == "tournament" else None
    if not isinstance(acc.get("enabled"), bool):
        raise InvalidConfig("account enabled flag missing")
    chans = payload.get("channels")
    if not isinstance(chans, dict):
        raise InvalidConfig("channels missing")
    for k, v in chans.items():
        if not (isinstance(k, str) and _CHAT_RE.match(k) and isinstance(v, str) and 0 < len(v) <= 200):
            raise InvalidConfig("a channel entry is malformed")
    real = _real_block(payload.get("real")) if want_kind == "real" else None
    reversed_channels = _reversed_channels(payload.get("reversed_channels"), chans)
    instant_channels = _channel_subset(payload.get("instant_channels"), chans, "instant channels")
    money = payload.get("money")
    if not isinstance(money, dict) or not _is_int(money.get("version")) or not isinstance(money.get("values"), dict):
        raise InvalidConfig("money settings missing")
    # a dashboard from before flexible expiry sends no expiry_mode: keep the fixed expiry it always meant
    values = {"expiry_mode": "fixed", **money["values"]}
    unknown = set(values) - set(money_rules.KEYS)
    if unknown:
        raise InvalidConfig(f"unknown money keys: {', '.join(sorted(unknown))}")
    errors = money_rules.validate(values)
    if tournament is not None and not errors:
        errors = money_rules.validate_tournament(values, tournament["start_balance"], tournament["max_stake"])
    if errors:
        raise InvalidConfig("money settings invalid: " + "; ".join(f"{k}: {m}" for k, m in sorted(errors.items())))
    ctl = payload.get("controls")
    if not isinstance(ctl, dict) or not _is_int(ctl.get("version")):
        raise InvalidConfig("controls missing")
    if ctl.get("new_ladders") not in ("allowed", "paused") or not isinstance(ctl.get("stop_after_current"), bool):
        raise InvalidConfig("controls malformed")
    hc = ctl.get("halt_clear")
    if hc is not None and not (isinstance(hc, dict) and _is_num(hc.get("requested_at"))
                               and isinstance(hc.get("step_up_confirmed"), bool)):
        raise InvalidConfig("halt clear request malformed")
    ladders, ladder_version = _ladder_controls(payload.get("ladder_controls"))
    controls = Controls(version=ctl["version"], new_ladders_paused=ctl["new_ladders"] == "paused",
                        stop_after_current=ctl["stop_after_current"],
                        halt_clear_requested_utc=float(hc["requested_at"]) if hc else None,
                        halt_clear_confirmed=bool(hc and hc["step_up_confirmed"]),
                        ladders=ladders, ladder_version=ladder_version)
    return RemoteConfig(version=version, account_id=account_id, enabled=acc["enabled"], channels=dict(chans),
                        money=dict(values), money_version=money["version"], controls=controls, raw=payload,
                        tournament=tournament, reversed_channels=reversed_channels, real=real,
                        instant_channels=instant_channels)


def _reversed_channels(rc, chans):
    """The optional `reversed_channels` list (a dashboard without the Reverse switch, or with none on, sends no key).
    Every entry must be one of the account's traded channels, so a typo can never reverse something unexpected."""
    return _channel_subset(rc, chans, "reversed channels")


def _channel_subset(rc, chans, what):
    """An optional list of bare chat ids that must all be traded channels (`reversed_channels`, `instant_channels`).
    A dashboard without the switch, or with none on, sends no key: an empty set."""
    if rc is None:
        return frozenset()
    if not isinstance(rc, list) or not all(isinstance(c, str) and c in chans for c in rc):
        raise InvalidConfig(f"{what} malformed")
    return frozenset(rc)


LADDER_ACTIONS = ("cancel", "stop_after_level")


def _ladder_controls(lc):
    """({ladder id: action}, version) from the optional `ladder_controls` block; a dashboard without it sends none."""
    if lc is None:
        return {}, 0
    if not isinstance(lc, dict) or not _is_int(lc.get("version")) or not isinstance(lc.get("items"), list):
        raise InvalidConfig("ladder controls malformed")
    out = {}
    for it in lc["items"]:
        if not (isinstance(it, dict) and _is_int(it.get("ladder_id")) and it.get("action") in LADDER_ACTIONS):
            raise InvalidConfig("a ladder control is malformed")
        out[it["ladder_id"]] = it["action"]
    return out, lc["version"]


def check_url(url):
    """Raise ValueError unless url is https, or http on a loopback host (the internal API is never public)."""
    p = urlsplit(url)
    if p.scheme == "https" and p.hostname:
        return url.rstrip("/")
    if p.scheme == "http" and (p.hostname or "") in LOOPBACK_HOSTS:
        return url.rstrip("/")
    raise ValueError("dashboard_url must be https, or http on 127.0.0.1/localhost")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def read_token(path):
    """The bot token, or None when the file is missing or empty. Never logged."""
    try:
        with open(path) as f:
            tok = f.read().strip()
    except OSError:
        return None
    return tok or None


class DashboardClient:
    """Blocking HTTP client for the internal bot API (call it from a thread)."""

    def __init__(self, base_url, account_id, token, timeout=10.0):
        self.base = check_url(base_url)
        self.account_id = int(account_id)
        self._token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _url(self, what):
        return f"{self.base}/internal/bot/accounts/{self.account_id}/{what}"

    def _call(self, req):
        req.add_header("Authorization", f"Bearer {self._token}")
        req.add_header("Accept", "application/json")
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return 304, e.headers, b""
            raise DashboardError(f"dashboard answered {e.code}", status=e.code) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise DashboardError(f"dashboard unreachable ({type(e).__name__})") from None

    def fetch_config(self, etag=None):
        """(payload, etag) or (None, etag) when unchanged (304). Raises DashboardError."""
        req = urllib.request.Request(self._url("config"), method="GET")
        if etag:
            req.add_header("If-None-Match", f'"{etag}"')
        status, headers, body = self._call(req)
        if status == 304:
            return None, etag
        try:
            payload = json.loads(body)
        except ValueError:
            raise DashboardError("dashboard answered with invalid JSON") from None
        return payload, (headers.get("ETag") or "").strip('"') or None

    def post_status(self, body):
        data = json.dumps(body).encode()
        req = urllib.request.Request(self._url("status"), data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        self._call(req)

    def post_real_event(self, body):
        """One finished real ladder (level, total staked, P&L, today's P&L) for the dashboard's alerts. The
        dashboard de-duplicates on the event key, so a resend after a lost reply is harmless."""
        data = json.dumps(body).encode()
        req = urllib.request.Request(self._url("real-events"), data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        self._call(req)

    def fetch_session(self):
        """The account's session frame (supervisor workers, Epic 8 phase B). Kept in memory by the caller only;
        never logged, never cached. Raises DashboardError, whose text never holds the frame."""
        _, _, body = self._call(urllib.request.Request(self._url("session"), method="GET"))
        try:
            frame = json.loads(body).get("frame")
        except (ValueError, AttributeError):
            raise DashboardError("dashboard answered with an invalid session reply") from None
        if not isinstance(frame, str) or not frame.strip():
            raise DashboardError("dashboard answered with an invalid session reply")
        return frame.strip()


class SupervisorClient(DashboardClient):
    """The supervisor's calls (Epic 8 phase B): list the accounts and get a worker token per account. Its token can
    do nothing else on the bot API."""

    def __init__(self, base_url, token, timeout=10.0):
        self.base = check_url(base_url)
        self._token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _json(self, req):
        _, _, body = self._call(req)
        try:
            return json.loads(body)
        except ValueError:
            raise DashboardError("dashboard answered with invalid JSON") from None

    def accounts(self):
        """[{id, kind, enabled, has_session, session_fingerprint, duplicate_of}, ...] for every PO account."""
        data = self._json(urllib.request.Request(f"{self.base}/internal/bot/supervisor/accounts", method="GET"))
        rows = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) and _is_int(r.get("id")) for r in rows):
            raise DashboardError("dashboard answered with an invalid account list")
        return rows

    def worker_token(self, account_id):
        """A fresh worker token for one switched-on DEMO account (the previous one stops working)."""
        url = f"{self.base}/internal/bot/supervisor/accounts/{int(account_id)}/worker-token"
        data = self._json(urllib.request.Request(url, data=b"{}", method="POST",
                                                 headers={"Content-Type": "application/json"}))
        tok = data.get("token") if isinstance(data, dict) else None
        if not isinstance(tok, str) or not tok:
            raise DashboardError("dashboard answered without a worker token")
        return tok

    def tournament_token(self, account_id):
        """A fresh worker token for one switched-on TOURNAMENT account (config and status only; the bot API never
        hands out a tournament session)."""
        url = f"{self.base}/internal/bot/supervisor/accounts/{int(account_id)}/tournament-token"
        data = self._json(urllib.request.Request(url, data=b"{}", method="POST",
                                                 headers={"Content-Type": "application/json"}))
        tok = data.get("token") if isinstance(data, dict) else None
        if not isinstance(tok, str) or not tok:
            raise DashboardError("dashboard answered without a worker token")
        return tok


def save_cache(path, payload):
    """Write the last good payload atomically (temp file in the same dir, fsync, rename)."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".dashboard_config.", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dfd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def load_cache(path, account_id, parser=None):
    """The cached config if present and still valid for this account, else None."""
    try:
        with open(path) as f:
            payload = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning("dashboard cache unreadable (%s); ignoring it", type(e).__name__)
        return None
    try:
        return (parser or parse_config)(payload, account_id)
    except InvalidConfig as e:
        log.warning("dashboard cache refused: %s", e)
        return None


def halt_cause(halt_path):
    """(time of the newest recorded cause, its reason) from the HALT file the demo guard writes
    (`<epoch> <reason>` per line), or None when the file is missing or holds no recorded cause."""
    try:
        with open(halt_path) as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    causes = [(int(m.group(1)), m.group(2)) for m in (_HALT_LINE_RE.match(x.strip()) for x in lines) if m]
    return max(causes) if causes else None


def may_clear_halt(halt_path, controls):
    """(allowed, plain reason). Allowed only when the HALT file records its cause and a 2FA-confirmed clear request
    was made after that cause was written. The demo lock itself is never touched."""
    if not os.path.exists(halt_path):
        return False, "no HALT file"
    if controls.halt_clear_requested_utc is None:
        return False, "no clear request"
    if not controls.halt_clear_confirmed:
        return False, "clear request was not confirmed with 2FA"
    cause = halt_cause(halt_path)
    if cause is None:
        return False, "HALT cause is not recorded; remove it by hand after checking"
    if controls.halt_clear_requested_utc <= cause[0]:
        return False, "clear request is older than the HALT"
    return True, f"clearing HALT ({cause[1][:120]})"


class Sync:
    """Where the bot's settings come from in dashboard mode: the dashboard, else the cached last good config, else
    config.json (`base`). Thread-safe enough for its use: one sync loop calls refresh/push."""

    def __init__(self, base, client, cache_path, parser=None):
        self.base = base
        self.client = client
        self.cache_path = cache_path
        # parse_config for the demo bot (it refuses every non-demo account); the tournament worker passes its own
        self.parser = parser or parse_config
        self.current = None
        self.source = "file"
        self.etag = None
        self.last_error = None
        self.real_refused = False
        # time.monotonic() of the last answer the dashboard gave (200 or 304): the real-money worker trades only
        # while this is recent, so a switch-off in the dashboard always reaches it or stops it
        self.last_ok = None

    @classmethod
    def from_settings(cls, settings, token=None, parser=None):
        """`token` (a supervisor worker's, held in memory only) wins over the token file."""
        token = token or read_token(settings.dashboard_token_path)
        client = None
        if token is None:
            log.error("dashboard mode: no token at %s; using the cache or config.json", settings.dashboard_token_path)
        else:
            client = DashboardClient(settings.dashboard_url, settings.dashboard_account_id, token,
                                     settings.dashboard_timeout_s)
        sync = cls(settings, client, settings.dashboard_cache_path, parser)
        if client is None:
            sync.last_error = "no dashboard token file"
        return sync

    def load_cache(self):
        cached = load_cache(self.cache_path, self.base.dashboard_account_id, self.parser)
        if cached is not None:
            self.current, self.source = cached, "cache"
            log.info("dashboard cache loaded: version %s", cached.version)
        return cached

    def refresh(self):
        """Pull the config once. True when a new valid config was taken (cached on disk as well)."""
        if self.client is None:
            return False
        try:
            payload, etag = self.client.fetch_config(self.etag if self.current is not None else None)
        except DashboardError as e:
            self._failed(str(e))
            return False
        if payload is None:
            self.source, self.last_error = "dashboard", None
            self.last_ok = time.monotonic()
            return False
        try:
            rc = self.parser(payload, self.base.dashboard_account_id)
        except RealAccountRefused as e:
            self.real_refused = True
            self._failed(f"refused: {e}", level=logging.ERROR)
            return False
        except InvalidConfig as e:
            self._failed(f"invalid config refused: {e}")
            return False
        self.real_refused = False
        self.last_ok = time.monotonic()
        self.etag, self.last_error = etag or rc.version, None
        changed = self.current is None or rc.version != self.current.version
        self.current, self.source = rc, "dashboard"
        if changed:
            try:
                save_cache(self.cache_path, payload)
            except OSError as e:
                log.warning("could not write the dashboard cache: %s", type(e).__name__)
            log.info("dashboard config %s taken: money v%s, controls v%s, %d channels (%d reversed, %d instant)%s",
                     rc.version, rc.money_version, rc.controls.version, len(rc.channels), len(rc.reversed_channels),
                     len(rc.instant_channels), "" if rc.enabled else ", account off")
        return changed

    def _failed(self, why, level=logging.WARNING):
        if why != self.last_error:
            log.log(level, "dashboard: %s; keeping %s", why,
                    f"config {self.current.version}" if self.current else "config.json")
        self.last_error = why
        if self.current is not None and self.source == "dashboard":
            self.source = "cache"

    def settings(self):
        """A fresh Settings for new ladders: config.json plus the dashboard's channels and money settings. The daily
        loss stop and profit target are taken by supervisor workers only; the single bot runs as before."""
        if self.current is None:
            return dataclasses.replace(self.base)
        m = self.current.money
        daily = ((m.get("daily_loss_stop"), m.get("daily_profit_target")) if self.base.bot_mode == "supervisor"
                 else (None, None))
        return self.base.with_dashboard(self.current.channels, money_rules.to_po_config(m), daily,
                                        self.current.reversed_channels, self.current.instant_channels)

    def controls(self):
        return self.current.controls if self.current is not None else Controls()

    def enabled(self):
        return self.current.enabled if self.current is not None else True

    def push(self, body):
        """Send one status report. False when it could not be delivered (logged once per distinct error)."""
        if self.client is None:
            return False
        try:
            self.client.post_status(body)
            return True
        except DashboardError as e:
            if str(e) != self.last_error:
                log.warning("status push: %s", e)
            return False
