"""Hard demo lock. Nothing in config can switch it off.

Every incoming event payload and every outgoing frame passes through DemoGuard. Any sign of a real
account writes a persistent HALT file and raises GuardError; the bot then exits with HALT_EXIT and
refuses to start again until Snad deletes the file by hand.
"""
import hashlib
import json
import logging
import os
import time
from urllib.parse import urlsplit

from .config import DEMO_HOSTS

log = logging.getLogger("po_demo.guard")

ORDER_EVENTS = ("openOrder", "openPendingOrder")


class GuardError(Exception):
    """A demo-safety check failed; the bot must stop."""


def is_demo_flag(v):
    """Only an explicit 1 (or JSON true) counts as demo; anything else, including missing, does not."""
    return v is True or (not isinstance(v, bool) and v in (1, "1"))


def check_url(url):
    """Raise GuardError unless url is wss:// on a known demo host. Returns the host."""
    p = urlsplit(url)
    host = p.hostname or ""
    if p.scheme != "wss" or host not in DEMO_HOSTS:
        raise GuardError(f"endpoint {host or url!r} is not a Pocket Option demo host")
    return host


def parse_auth_frame(frame):
    """Validate the browser auth frame without ever echoing it.

    Returns a dict with only non-secret fields. Raises GuardError if it is not a demo session frame.
    """
    frame = (frame or "").strip()
    if not frame.startswith("42"):
        raise GuardError("auth frame is not a socket.io event")
    try:
        arr = json.loads(frame[2:])
    except ValueError:
        raise GuardError("auth frame is not valid JSON") from None
    if not (isinstance(arr, list) and len(arr) == 2 and arr[0] == "auth" and isinstance(arr[1], dict)):
        raise GuardError("auth frame is not an auth event")
    d = arr[1]
    if not is_demo_flag(d.get("isDemo")):
        raise GuardError("auth frame is not a demo session (isDemo != 1)")
    if not d.get("session"):
        raise GuardError("auth frame has no session")
    return {"isDemo": 1, "uid": d.get("uid"), "platform": d.get("platform")}


def session_fingerprint(frame):
    """SHA-256 hex of the frame's session value, the same fingerprint the dashboard stores for an account
    (dashboard/backend/app/accounts/frames.py). Tells sessions apart without keeping anything reversible.
    Raises GuardError when the frame has no session."""
    try:
        arr = json.loads((frame or "").strip()[2:])
        session = arr[1]["session"]
    except (ValueError, TypeError, KeyError, IndexError):
        raise GuardError("auth frame has no session") from None
    if not isinstance(session, str) or not session.strip():
        raise GuardError("auth frame has no session")
    return hashlib.sha256(session.encode()).hexdigest()


def find_real_marker(payload, depth=0):
    """Return a short reason if any dict inside payload carries isDemo other than 1, else None."""
    if depth > 4:
        return None
    if isinstance(payload, dict):
        for key in ("isDemo", "is_demo"):
            if key in payload and not is_demo_flag(payload[key]):
                return f"{key}={payload[key]!r}"
        children = payload.values()
    elif isinstance(payload, list):
        children = payload
    else:
        return None
    for v in children:
        if isinstance(v, (dict, list)):
            r = find_real_marker(v, depth + 1)
            if r:
                return r
    return None


class DemoGuard:
    """Owns the HALT file and the incoming/outgoing checks."""

    def __init__(self, halt_path):
        self.halt_path = halt_path

    def refuse_if_halted(self):
        """Raise GuardError while a HALT file exists (removed by hand only)."""
        if os.path.exists(self.halt_path):
            raise GuardError(f"HALT file present at {self.halt_path}; check the account, then delete it by hand")

    def halt(self, reason):
        """Write the persistent HALT file and raise GuardError."""
        try:
            os.makedirs(os.path.dirname(self.halt_path), exist_ok=True)
            with open(self.halt_path, "a") as f:
                f.write(f"{int(time.time())} {reason}\n")
        except OSError as e:
            log.critical("could not write HALT file: %s", e)
        log.critical("DEMO GUARD HALT: %s", reason)
        raise GuardError(reason)

    def check_incoming(self, event, payload):
        """Halt on any server message that indicates a real account."""
        # A balance event must prove demo explicitly: the observed demo balance always carries isDemo 1.
        is_balance = "balance" in str(event).lower()
        if is_balance and not (isinstance(payload, dict) and is_demo_flag(payload.get("isDemo"))):
            flag = payload.get("isDemo", "missing") if isinstance(payload, dict) else "missing"
            self.halt(f"balance event {event!r} without isDemo 1 (isDemo={flag!r})")
        reason = find_real_marker(payload)
        if reason:
            self.halt(f"event {event!r} carries {reason}")

    def check_outgoing(self, frame):
        """Send-side guard: any order frame must be a parseable event with isDemo exactly 1."""
        if not any(e in frame for e in ORDER_EVENTS):
            return
        try:
            arr = json.loads(frame[2:]) if frame.startswith("42") else None
        except ValueError:
            arr = None
        if not (isinstance(arr, list) and len(arr) >= 2 and isinstance(arr[1], dict)):
            self.halt("refusing to send an unparseable order frame")
        d = arr[1]
        v = d.get("isDemo")
        if isinstance(v, bool) or v != 1:
            self.halt(f"refusing to send {arr[0]!r} with isDemo={v!r}")
