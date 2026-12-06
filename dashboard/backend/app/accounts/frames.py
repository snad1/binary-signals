"""Pocket Option session frames and socket URLs: validation and fingerprints. Never echoes a frame.

The demo rules come from the bot (`po_demo.guard.parse_auth_frame`), so the dashboard accepts exactly the frames the
bot would accept for a DEMO account.
"""
import hashlib
import json
from urllib.parse import urlsplit

from po_demo.config import DEMO_URLS
from po_demo.guard import GuardError, parse_auth_frame

MAX_FRAME_LEN = 8192
MAX_ENDPOINTS = 8
MAX_URL_LEN = 300
FINGERPRINT_SHOWN = 8

DEFAULT_ENDPOINTS: dict[str, tuple[str, ...]] = {"demo": DEMO_URLS, "real": (), "tournament": ()}


class BadFrame(ValueError):
    """The pasted text is not a usable auth frame. The message never contains the frame."""


class BadEndpoint(ValueError):
    """A socket URL is not wss:// on an allowed Pocket Option domain."""


def _auth_payload(frame: str) -> dict:
    if len(frame) > MAX_FRAME_LEN:
        raise BadFrame(f"The session frame is longer than {MAX_FRAME_LEN} characters.")
    if not frame.startswith("42"):
        raise BadFrame('The session frame must start with 42["auth",{...}].')
    try:
        arr = json.loads(frame[2:])
    except ValueError:
        raise BadFrame("The session frame is not valid JSON after the 42 prefix.") from None
    if not (isinstance(arr, list) and len(arr) == 2 and arr[0] == "auth" and isinstance(arr[1], dict)):
        raise BadFrame('The session frame must be an auth event: 42["auth",{...}].')
    session = arr[1].get("session")
    if not isinstance(session, str) or not session.strip():
        raise BadFrame("The session frame has no session field.")
    return arr[1]


def _is_zero(v: object) -> bool:
    return not isinstance(v, bool) and v in (0, "0")


def validate_frame(frame: str, kind: str) -> str:
    """Checks a pasted frame for an account of `kind` and returns it stripped.

    DEMO: the bot's own check (isDemo exactly 1, a session). REAL: isDemo must be 0 or absent, so a demo session
    cannot be stored as REAL and the other way round.
    """
    frame = (frame or "").strip()
    payload = _auth_payload(frame)
    if kind == "demo":
        try:
            parse_auth_frame(frame)
        except GuardError:
            raise BadFrame("A DEMO account needs a demo session frame (isDemo 1).") from None
    elif "isDemo" in payload and not _is_zero(payload["isDemo"]):
        raise BadFrame("A REAL account needs a real session frame (isDemo 0 or no isDemo).")
    return frame


def fingerprint(frame: str) -> str:
    """SHA-256 hex of the frame's session value: the same session gives the same fingerprint whatever the other
    fields (uid, platform) are. Only the first FINGERPRINT_SHOWN characters are ever shown."""
    return hashlib.sha256(_auth_payload(frame.strip())["session"].encode()).hexdigest()


def file_fingerprint(path: str) -> str:
    """Fingerprint of the session frame in a file (the demo bot's, mounted read-only). Raises OSError or BadFrame."""
    with open(path, encoding="utf-8") as f:
        return fingerprint(f.read())


def host_allowed(host: str, domains: tuple[str, ...]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def validate_endpoints(urls: list[str], domains: tuple[str, ...]) -> list[str]:
    """Stripped, de-duplicated list of wss:// URLs whose host is on an allowed domain; BadEndpoint otherwise."""
    out: list[str] = []
    if len(urls) > MAX_ENDPOINTS:
        raise BadEndpoint(f"At most {MAX_ENDPOINTS} socket URLs.")
    for raw in urls:
        url = (raw or "").strip()
        if not url:
            continue
        if len(url) > MAX_URL_LEN:
            raise BadEndpoint(f"A socket URL is longer than {MAX_URL_LEN} characters.")
        try:
            p = urlsplit(url)
            host = p.hostname or ""
            p.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            raise BadEndpoint("A socket URL could not be read.") from None
        if p.scheme != "wss":
            raise BadEndpoint("Socket URLs must start with wss://.")
        if p.username or p.password:
            raise BadEndpoint("Socket URLs cannot carry a user name or password.")
        if not host_allowed(host, domains):
            raise BadEndpoint(f"{host or 'This host'} is not a Pocket Option host (allowed: {', '.join(domains)}).")
        if url not in out:
            out.append(url)
    return out
