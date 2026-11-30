"""Engine.io v4 / socket.io v4 framing as Pocket Option uses it, plus message builders.

Verified live (connect-only probe): open '0{sid}', client '40', server '40{sid}', ping '2' / pong '3',
plain events '42[...]', binary events '451-["name",{"_placeholder":true,"num":0}]' followed by one
binary frame whose bytes are JSON.
Taken from the vendored ChipaDevTeam library, NOT verified live: the openOrder frame, the
successopenOrder / successcloseOrder payload fields and the updateAssets row layout.
"""
import json
import re
from typing import NamedTuple

RE_BINARY = re.compile(r"^45(\d+)-(.*)$", re.DOTALL)


class Packet(NamedTuple):
    kind: str            # open | connect | disconnect | connect_error | ping | pong | event | binary_event | close | other
    event: object = None
    payload: object = None
    attachments: int = 0


def _event_array(text):
    arr = json.loads(text)
    if not isinstance(arr, list) or not arr:
        raise ValueError("event is not a non-empty array")
    return arr[0], (arr[1] if len(arr) > 1 else None)


def parse_text(raw):
    """Classify one text frame. Malformed JSON gives kind 'other' instead of raising."""
    if raw == "2":
        return Packet("ping")
    if raw == "3":
        return Packet("pong")
    if raw == "1":
        return Packet("close")
    try:
        if raw.startswith("0"):
            return Packet("open", payload=json.loads(raw[1:] or "{}"))
        if raw.startswith("40"):
            return Packet("connect", payload=json.loads(raw[2:]) if len(raw) > 2 else None)
        if raw.startswith("41"):
            return Packet("disconnect")
        if raw.startswith("44"):
            return Packet("connect_error", payload=json.loads(raw[2:]) if len(raw) > 2 else None)
        if raw.startswith("42"):
            ev, data = _event_array(raw[2:])
            return Packet("event", ev, data)
        m = RE_BINARY.match(raw)
        if m:
            ev, data = _event_array(m.group(2))
            return Packet("binary_event", ev, data, int(m.group(1)))
    except ValueError:
        return Packet("other", payload=raw[:40])
    return Packet("other", payload=raw[:40])


def _decode_attachment(b):
    try:
        return json.loads(b.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return b


def _fill(obj, buffers):
    if isinstance(obj, dict):
        if obj.get("_placeholder") is True and isinstance(obj.get("num"), int):
            n = obj["num"]
            return buffers[n] if 0 <= n < len(buffers) else None
        return {k: _fill(v, buffers) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, buffers) for v in obj]
    return obj


class Assembler:
    """Joins a binary_event header with the binary frames that follow it."""

    def __init__(self):
        self.pending = None   # (event, payload, expected, buffers)

    def start(self, event, payload, attachments):
        """Begin a binary event. Returns (event, payload) at once when it has no attachments."""
        if attachments <= 0:
            self.pending = None
            return event, payload
        self.pending = (event, payload, attachments, [])
        return None

    def feed(self, data):
        """Add one binary frame. Returns (event, payload) when complete, else None."""
        if self.pending is None:
            return None
        event, payload, expected, buffers = self.pending
        buffers.append(_decode_attachment(bytes(data)))
        if len(buffers) < expected:
            return None
        self.pending = None
        return event, _fill(payload, buffers)


def encode_event(name, data=None):
    """Build a '42[...]' frame."""
    arr = [name] if data is None else [name, data]
    return "42" + json.dumps(arr, separators=(",", ":"))


def open_order_frame(asset, amount, action, request_id, expiry_s):
    """openOrder frame in the library's format (client.py line ~837). isDemo is fixed to 1 here."""
    if action not in ("call", "put"):
        raise ValueError(f"bad action {action!r}")
    data = {"asset": asset, "amount": round(float(amount), 2), "action": action, "isDemo": 1,
            "requestId": request_id, "optionType": 100, "time": int(expiry_s)}
    return encode_event("openOrder", data)


def parse_assets(rows):
    """updateAssets rows -> {symbol: {payout, otc, tradable}} using the library's indices (1, 5, 9, 14)."""
    out = {}
    if not isinstance(rows, list):
        return out
    for a in rows:
        if not (isinstance(a, list) and len(a) > 14 and isinstance(a[1], str)):
            continue
        try:
            payout = float(a[5]) if a[5] is not None else None
        except (TypeError, ValueError):
            payout = None
        out[a[1]] = {"payout": payout, "otc": bool(a[9]), "tradable": bool(a[14])}
    return out


def close_deals(payload):
    """successcloseOrder / updateClosedDeals payload -> list of deal dicts (several shapes tolerated)."""
    if isinstance(payload, list):
        return [d for d in payload if isinstance(d, dict)]
    if isinstance(payload, dict):
        if isinstance(payload.get("deals"), list):
            return [d for d in payload["deals"] if isinstance(d, dict)]
        if "id" in payload:
            return [payload]
    return []


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def deal_result(deal, action):
    """win | loss | tie for a closed deal.

    Prices first (openPrice/closePrice against the direction), because the meaning of the deal's
    'profit' field is not verified live. Fallback follows the library: profit > 0 win, otherwise loss.
    """
    op, cp = _num(deal.get("openPrice")), _num(deal.get("closePrice"))
    if op is not None and cp is not None:
        if cp == op:
            return "tie"
        return "win" if (cp > op) == (action == "call") else "loss"
    p = _num(deal.get("profit"))
    return "win" if p is not None and p > 0 else "loss"
