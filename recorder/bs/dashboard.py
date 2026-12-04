"""Dashboard channel source (Epic 9): the recorder can read its channel list and nudge settings from the dashboard
instead of config.yaml `channels:`.

config.yaml:

    channels_source: dashboard        # default `file`: config.yaml only, the dashboard is never contacted
    dashboard:                        # all optional
      url: http://127.0.0.1:9502      # the loopback-only bot API; plain http only to loopback hosts
      token_file: /opt/binary-signals/secrets/recorder_token
      poll_s: 60
      timeout_s: 10
      cache: <dir of paths.db>/dashboard_channels.json

Order of trust: the dashboard's answer, else the last good answer cached in the data dir (written atomically), else
config.yaml `channels:` exactly as in file mode. Only a complete, valid list is used; anything else keeps the list
in use. The entries have the same shape as config.yaml `channels:` (the dashboard builds them with the Channels
export's own function), so the parser reads them through the same `store.channels()` path. The token is read from
a file, sent only as a bearer header without proxies or redirects, and never logged.
"""
import json
import logging
import os
import re
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .parser import _tz_offset_s
from .store import bare_id, channels

log = logging.getLogger("binary-signals.dashboard")

SCHEMA = 1
DEFAULT_URL = "http://127.0.0.1:9502"
DEFAULT_TOKEN_FILE = "/opt/binary-signals/secrets/recorder_token"
CACHE_NAME = "dashboard_channels.json"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SOURCES = ("file", "dashboard")
RECORDED = ("onboarding", "recording")
UNMARKED = ("never", "weekend", "always")
_VERSION_RE = re.compile(r"^[0-9a-f]{8,64}$")
_COMMAND_RE = re.compile(r"^/[A-Za-z0-9_]{1,32}$")
_KEYS = {"id", "label", "tz", "expiry_s", "max_mg", "unmarked_otc", "templates", "format", "incoming_only", "nudge",
         "status"}


class DashboardError(Exception):
    """The dashboard could not be reached or answered with an error status."""


class InvalidChannels(Exception):
    """The payload is incomplete or malformed; the recorder keeps the list it has."""


def source(cfg):
    """`file` or `dashboard`. An unknown value is logged and read as `file`, so a typo never stops the recording."""
    raw = str(cfg.get("channels_source") or "file").strip().lower()
    if raw not in SOURCES:
        log.error("channels_source %r is not one of %s; using file", raw, ", ".join(SOURCES))
        return "file"
    return raw


def options(cfg):
    """The dashboard settings with their defaults."""
    d = cfg.get("dashboard") or {}
    db = (cfg.get("paths") or {}).get("db") or "data/signals.db"
    return {
        "url": check_url(str(d.get("url") or DEFAULT_URL)),
        "token_file": str(d.get("token_file") or DEFAULT_TOKEN_FILE),
        "poll_s": max(10, int(d.get("poll_s") or 60)),
        "timeout_s": float(d.get("timeout_s") or 10),
        "cache": str(d.get("cache") or os.path.join(os.path.dirname(os.path.abspath(db)), CACHE_NAME)),
    }


def check_url(url):
    """The url without a trailing slash; https, or http on a loopback host only."""
    p = urlsplit(url)
    if p.scheme == "https" and p.hostname:
        return url.rstrip("/")
    if p.scheme == "http" and (p.hostname or "") in LOOPBACK_HOSTS:
        return url.rstrip("/")
    raise ValueError("dashboard.url must be https, or http on 127.0.0.1/localhost")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _check_entry(e):
    """Raise InvalidChannels unless `e` is one well-formed channel entry."""
    if not isinstance(e, dict) or set(e) - _KEYS:
        raise InvalidChannels("a channel entry is malformed")
    cid = e.get("id")
    if not (_is_int(cid) or (isinstance(cid, str) and cid.strip())):
        raise InvalidChannels("a channel has no id")
    if not isinstance(e.get("label"), str) or not 0 < len(e["label"]) <= 200:
        raise InvalidChannels(f"channel {cid}: bad label")
    if not isinstance(e.get("tz"), str) or _tz_offset_s(e["tz"], {}) is None:
        raise InvalidChannels(f"channel {cid}: bad timezone")
    if not _is_int(e.get("expiry_s")) or e["expiry_s"] <= 0:
        raise InvalidChannels(f"channel {cid}: bad expiry")
    if not _is_int(e.get("max_mg")) or not 0 <= e["max_mg"] <= 10:
        raise InvalidChannels(f"channel {cid}: bad Martingale levels")
    if e.get("unmarked_otc") not in UNMARKED:
        raise InvalidChannels(f"channel {cid}: bad OTC rule")
    templates = e.get("templates", [])
    if not isinstance(templates, list) or not all(isinstance(t, str) for t in templates):
        raise InvalidChannels(f"channel {cid}: bad templates")
    for t in templates:
        try:
            re.compile(t)
        except re.error:
            raise InvalidChannels(f"channel {cid}: a template does not compile") from None
    if not isinstance(e.get("format", ""), str) or not isinstance(e.get("incoming_only", False), bool):
        raise InvalidChannels(f"channel {cid}: bad format flags")
    n = e.get("nudge")
    if n is not None and not (isinstance(n, dict) and isinstance(n.get("command"), str)
                              and _COMMAND_RE.match(n["command"]) and _is_int(n.get("quiet_min"))
                              and _is_int(n.get("min_gap_min")) and n["quiet_min"] >= 1 and n["min_gap_min"] >= 1):
        raise InvalidChannels(f"channel {cid}: bad nudge settings")


def parse_channels(payload):
    """(version, entries) from a dashboard payload or the cache, checked as a whole. Entries come back in the shape
    of config.yaml `channels:` (the status key removed). Archived entries are dropped (the dashboard never sends
    them; this is a second guard). Raises InvalidChannels; nothing partial is ever returned."""
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise InvalidChannels("unknown payload schema")
    version = payload.get("version")
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise InvalidChannels("missing or malformed version")
    raw = payload.get("channels")
    if not isinstance(raw, list):
        raise InvalidChannels("channels missing")
    entries, seen = [], set()
    for e in raw:
        _check_entry(e)
        status = e.get("status", "recording")
        if status not in RECORDED:
            continue
        key = bare_id(e["id"]) if str(e["id"]).lstrip("-").isdigit() else str(e["id"]).lower()
        if key in seen:
            raise InvalidChannels(f"channel {e['id']} is listed twice")
        seen.add(key)
        entries.append({k: v for k, v in e.items() if k != "status"})
    if not entries:
        raise InvalidChannels("the list is empty")
    channels({"channels": entries})
    return version, entries


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def read_token(path):
    """The recorder token, or None when the file is missing or empty. Never logged."""
    try:
        with open(path) as f:
            tok = f.read().strip()
    except OSError:
        return None
    return tok or None


class Client:
    """Blocking HTTP client for GET /internal/recorder/channels (call it from a thread)."""

    def __init__(self, url, token, timeout=10.0):
        self.base = check_url(url)
        self._token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def fetch(self, etag=None):
        """(payload, etag), or (None, etag) when unchanged (304). Raises DashboardError."""
        req = urllib.request.Request(f"{self.base}/internal/recorder/channels", method="GET")
        req.add_header("Authorization", f"Bearer {self._token}")
        req.add_header("Accept", "application/json")
        if etag:
            req.add_header("If-None-Match", f'"{etag}"')
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                body, headers = r.read(), r.headers
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None, etag
            raise DashboardError(f"dashboard answered {e.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise DashboardError(f"dashboard unreachable ({type(e).__name__})") from None
        try:
            payload = json.loads(body)
        except ValueError:
            raise DashboardError("dashboard answered with invalid JSON") from None
        return payload, (headers.get("ETag") or "").strip('"') or None


def save_cache(path, payload):
    """Write the last good payload atomically (temp file in the same dir, fsync, rename)."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".dashboard_channels.", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f, sort_keys=True, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_cache(path):
    """(version, entries) from the cache if present and valid, else None."""
    try:
        with open(path) as f:
            payload = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning("dashboard channel cache unreadable (%s); ignoring it", type(e).__name__)
        return None
    try:
        return parse_channels(payload)
    except InvalidChannels as e:
        log.warning("dashboard channel cache refused: %s", e)
        return None


class ChannelSource:
    """Where the recorder's channel list comes from in dashboard mode, and its refresh.

    `start()` picks the list to begin with (dashboard, else cache, else config.yaml); `poll()` returns a new list
    when the dashboard has a different valid one, else None (unchanged, unreachable or invalid: the list in use
    stays). `source` is `dashboard`, `cache` or `file`; `version` is the dashboard version in use (None for file).
    """

    def __init__(self, cfg, client=None):
        self.opts = options(cfg)
        self.file_entries = cfg.get("channels")
        self._client = client
        self.source, self.version, self._etag, self._last_error = "file", None, None, None

    def _get_client(self):
        if self._client is None:
            token = read_token(self.opts["token_file"])
            if token is None:
                raise DashboardError(f"no recorder token in {self.opts['token_file']}")
            self._client = Client(self.opts["url"], token, self.opts["timeout_s"])
        return self._client

    def _fetch(self):
        """(version, entries) of a new valid list, or None when unchanged. Raises DashboardError/InvalidChannels."""
        payload, etag = self._get_client().fetch(self._etag if self.source == "dashboard" else None)
        if payload is None:
            return None
        version, entries = parse_channels(payload)
        save_cache(self.opts["cache"], payload)
        self._etag = etag or version
        return version, entries

    def _failed(self, why):
        if why != self._last_error:
            log.warning("dashboard channels: %s; keeping %s list%s", why, self.source,
                        f" {self.version}" if self.version else "")
            self._last_error = why

    def start(self):
        """The entries to begin with (None = config.yaml as in file mode, including the old telegram.channel)."""
        try:
            got = self._fetch()
            if got is not None:
                self.version, entries = got
                self.source, self._last_error = "dashboard", None
                log.info("channels from the dashboard, version %s (%d channels)", self.version, len(entries))
                return entries
        except (DashboardError, InvalidChannels, OSError) as e:
            self._failed(str(e))
        cached = load_cache(self.opts["cache"])
        if cached is not None:
            self.version, entries = cached
            self.source = "cache"
            log.warning("channels from the cache %s, version %s (%d channels)", self.opts["cache"], self.version,
                        len(entries))
            return entries
        self.source, self.version = "file", None
        log.warning("no dashboard and no cache: channels from config.yaml")
        return self.file_entries

    def poll(self):
        """A new list of entries, or None to keep the current one."""
        try:
            got = self._fetch()
        except (DashboardError, InvalidChannels, OSError) as e:
            self._failed(str(e))
            return None
        if self._last_error is not None:
            log.info("dashboard channels reachable again")
            self._last_error = None
        if got is None or got[0] == self.version:
            self.source = "dashboard"
            return None
        self.version, entries = got
        self.source = "dashboard"
        return entries
