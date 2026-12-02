"""Pure checks for channel fields: Telegram link or id, timezone, parser templates, nudge command.

Ids follow the recorder: `peer` is what Telethon resolves (`-100...` for channels, a positive id for user/bot chats,
`@name` for a public username) and `chat_id` is the recorder's bare id (`recorder/bs/store.py: bare_id`), the key
the recorder stores messages under and the demo bot matches sources by.
"""
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones


class BadField(ValueError):
    """A field value the dashboard refuses, with a plain message for people."""


@dataclass(frozen=True)
class Target:
    peer: str
    chat_id: str | None   # None for a @username until the numeric id is known


RE_LINK = re.compile(r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?P<path>[^?#]*)", re.I)
RE_USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,30}[A-Za-z0-9]$")
RE_ID = re.compile(r"^-?\d{1,20}$")
MAX_ID_LEN = 20


def _username(name: str) -> Target:
    if not RE_USERNAME.match(name):
        raise BadField("That is not a Telegram username (5 to 32 letters, digits or _, starting with a letter).")
    return Target(peer="@" + name.lower(), chat_id=None)


def _numeric(s: str) -> Target:
    if s.startswith("-100") and len(s) > 4:
        return Target(peer=s, chat_id=s[4:])
    if s.startswith("-"):
        return Target(peer=s, chat_id=s[1:])
    return Target(peer=s, chat_id=s)


def parse_target(raw: str) -> Target:
    """t.me/name, t.me/c/<id>[/msg], @name, -100<id> (channel), -<id> (group) or <id> (user or bot chat)."""
    s = (raw or "").strip()
    if not s:
        raise BadField("Paste a Telegram link, @username or numeric id.")
    m = RE_LINK.match(s)
    if m:
        parts = [p for p in m.group("path").split("/") if p]
        if not parts:
            raise BadField("That link has no channel in it.")
        if parts[0].startswith("+") or parts[0].lower() == "joinchat":
            raise BadField("Invite links cannot be resolved without Telegram. Paste the channel's -100 id or "
                           "t.me/c/<id> link instead.")
        if parts[0].lower() == "c":
            if len(parts) < 2 or not parts[1].isdigit() or len(parts[1]) > MAX_ID_LEN:
                raise BadField("A t.me/c/ link needs the channel number after c/.")
            return Target(peer="-100" + parts[1], chat_id=parts[1])
        if parts[0].lower() == "s" and len(parts) > 1:
            return _username(parts[1])
        return _username(parts[0])
    if s.startswith("@"):
        return _username(s[1:])
    if RE_ID.match(s):
        if int(s.lstrip("-")) == 0:
            raise BadField("0 is not a Telegram id.")
        return _numeric(s)
    return _username(s)


def target_from_id(chat_id: str) -> Target:
    """A numeric id given later for a @username channel. Same rules as parse_target, digits only."""
    s = (chat_id or "").strip()
    if not RE_ID.match(s) or int(s.lstrip("-")) == 0:
        raise BadField("Give the numeric id (-100... for a channel, a plain number for a bot chat).")
    return _numeric(s)


def is_bot_chat(peer: str) -> bool:
    """User or bot chats: a positive id, or a username ending in 'bot'. Only these can take a nudge command."""
    return peer.isdigit() or (peer.startswith("@") and peer.lower().endswith("bot"))


def recorder_id(peer: str) -> int | str:
    """The `id:` value of recorder/config.yaml: an integer for numeric peers, '@name' otherwise."""
    return int(peer) if RE_ID.match(peer) else peer


RE_OFFSET = re.compile(r"^(?:UTC|GMT)?\s*([+\-])\s*(\d{1,2})(?::?(\d{2}))?$", re.I)


@lru_cache(maxsize=1)
def _zones() -> dict[str, str]:
    return {z.lower(): z for z in available_timezones()}


def normalize_tz(raw: str) -> str:
    """'utc-4' / '-03:00' / 'GMT+5:30' -> 'UTC-4' / 'UTC-3' / 'UTC+5:30'; 'UTC' -> 'UTC+0'; IANA names kept."""
    s = (raw or "").strip().replace("\u2212", "-")
    if s.upper() in ("UTC", "GMT", "Z"):
        return "UTC+0"
    m = RE_OFFSET.match(s)
    if m:
        h, mins = int(m.group(2)), int(m.group(3) or 0)
        sign = "-" if m.group(1) == "-" and (h or mins) else "+"
        if mins not in (0, 15, 30, 45) or h > 14 or (h == 14 and mins) or (sign == "-" and h > 12):
            raise BadField("UTC offsets run from UTC-12 to UTC+14, in quarter hours.")
        return f"UTC{sign}{h}" + (f":{mins:02d}" if mins else "")
    zone = _zones().get(s.lower())
    if zone is None:
        raise BadField("Use a UTC offset like UTC-4 or UTC+5:30, or a zone name like America/New_York.")
    return zone


def is_fixed(tz: str) -> bool:
    return tz.startswith("UTC") and bool(RE_OFFSET.match(tz))


def offset_s(tz: str, at: datetime) -> int:
    """Offset from UTC in seconds at the instant `at` (IANA zones follow daylight saving)."""
    m = RE_OFFSET.match(tz)
    if m and tz.startswith("UTC"):
        sign = -1 if m.group(1) == "-" else 1
        return sign * (int(m.group(2)) * 3600 + int(m.group(3) or 0) * 60)
    off = at.astimezone(ZoneInfo(tz)).utcoffset()
    return int(off.total_seconds()) if off else 0


def fixed_label(off: int) -> str:
    """Seconds -> the recorder's offset form ('UTC-4', 'UTC+5:30', 'UTC+0')."""
    sign = "-" if off < 0 else "+"
    h, rem = divmod(abs(off), 3600)
    return f"UTC{sign}{h}" + (f":{rem // 60:02d}" if rem else "")


def recorder_tz(tz: str, at: datetime) -> str:
    """The timezone as the recorder's parser understands it (it reads fixed offsets only)."""
    return tz if is_fixed(tz) else fixed_label(offset_s(tz, at))


def local_time(epoch: int, tz: str) -> datetime:
    """An epoch shown in the channel's own time."""
    at = datetime.fromtimestamp(epoch, UTC)
    if is_fixed(tz):
        return at.astimezone(timezone(timedelta(seconds=offset_s(tz, at))))
    return at.astimezone(ZoneInfo(tz))


TEMPLATE_GROUPS = {"asset", "direction", "time", "expiry", "tz"}
TEMPLATE_NEEDS = {"asset", "direction", "time"}
MAX_TEMPLATES = 5
MAX_TEMPLATE_LEN = 400


def check_templates(templates: list[str]) -> list[str]:
    """Line regexes for the recorder's `_try_templates`: they must compile and name asset, direction and time."""
    out = []
    if len(templates) > MAX_TEMPLATES:
        raise BadField(f"At most {MAX_TEMPLATES} templates per channel.")
    for t in templates:
        t = t.strip()
        if not t:
            continue
        if len(t) > MAX_TEMPLATE_LEN:
            raise BadField(f"A template can be at most {MAX_TEMPLATE_LEN} characters.")
        try:
            rx = re.compile(t)
        except re.error as e:
            raise BadField(f"Template does not compile: {e.msg}.") from None
        names = set(rx.groupindex)
        if not TEMPLATE_NEEDS <= names:
            raise BadField("A template needs the named groups (?P<asset>...), (?P<direction>...) and (?P<time>...).")
        if names - TEMPLATE_GROUPS:
            raise BadField("Template groups can only be asset, direction, time, expiry and tz.")
        out.append(t)
    return out


RE_COMMAND = re.compile(r"^/[A-Za-z0-9_]{1,32}$")


def check_command(cmd: str) -> str:
    cmd = (cmd or "").strip()
    if not RE_COMMAND.match(cmd):
        raise BadField("The nudge command is a bot command like /start (letters, digits, _).")
    return cmd
