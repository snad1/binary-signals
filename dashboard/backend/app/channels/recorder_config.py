"""Converting between dashboard channels and the files the recorder and the demo bot read today.

Until Epic 8 the recorder reads `channels:` in recorder/config.yaml and the bot reads `channels` in
/opt/po-demo/config.json. Import fills the dashboard from those files; export writes what they WOULD hold, so the
owner can compare before the bot switches to the database.
"""
import json
from datetime import datetime
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from po_demo.config import normalize_channels

from ..models import Channel
from . import fields

UNMARKED = ("never", "weekend", "always")


class BadConfig(ValueError):
    pass


def from_recorder(entry: dict[str, Any], default_tz: str) -> dict[str, Any]:
    """One `channels:` entry of recorder/config.yaml -> Channel column values (status left to the caller)."""
    if not isinstance(entry, dict) or entry.get("id") is None:
        raise BadConfig("a channel entry has no id")
    target = fields.parse_target(str(entry["id"]))
    templates = fields.check_templates([str(t) for t in entry.get("templates") or []])
    fmt = "po_signal_bot" if entry.get("format") == "po_signal_bot" else ("custom" if templates else "generic")
    unmarked = str(entry.get("unmarked_otc") or "never")
    if unmarked not in UNMARKED:
        raise BadConfig(f"unmarked_otc {unmarked!r} is not one of {', '.join(UNMARKED)}")
    nudge = None
    if entry.get("nudge"):
        n = entry["nudge"]
        nudge = {"enabled": True, "command": fields.check_command(str(n.get("command", "/start"))),
                 "quiet_min": int(n.get("quiet_min", 60)), "min_gap_min": int(n.get("min_gap_min", 60))}
    return {
        "peer": target.peer, "chat_id": target.chat_id,
        "label": str(entry.get("label") or entry["id"])[:120],
        "tz": fields.normalize_tz(str(entry.get("tz") or default_tz)),
        "format": fmt, "templates": templates if fmt == "custom" else [],
        "expiry_s": int(entry.get("expiry_s") or 300),
        "max_mg": int(entry["max_mg"]) if entry.get("max_mg") is not None else 3,
        "unmarked_otc": unmarked, "incoming_only": bool(entry.get("incoming_only")), "nudge": nudge,
    }


def read_recorder_config(path: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(channel entries, parser section) of a recorder config.yaml."""
    with open(path) as f:
        cfg = yaml.safe_load(f) or {}
    raw = cfg.get("channels")
    if not isinstance(raw, list) or not raw:
        raise BadConfig(f"{path} has no channels: list")
    return raw, dict(cfg.get("parser") or {})


def read_po_channels(path: str) -> dict[str, str]:
    """{bare id: label} from a po-demo config.json, with the bot's own normalisation."""
    with open(path) as f:
        cfg = json.load(f)
    if not cfg.get("channels"):
        raise BadConfig(f"{path} has no channels")
    return normalize_channels(cfg["channels"])


def to_recorder(ch: Channel, now: datetime) -> tuple[dict[str, Any], list[str]]:
    """The recorder/config.yaml entry for one channel, keys in the order the live file uses, defaults left out the
    way the live file leaves them out. Returns warnings for what the recorder cannot express."""
    warnings = []
    tz = ch.tz
    if not fields.is_fixed(tz):
        tz = fields.recorder_tz(tz, now)
        warnings.append(f"{ch.label}: the recorder reads fixed offsets only, so {ch.tz} is written as {tz} (today's "
                        f"offset); it will be wrong after the next daylight-saving change.")
    entry: dict[str, Any] = {"id": fields.recorder_id(ch.peer), "label": ch.label, "tz": tz,
                             "expiry_s": ch.expiry_s, "max_mg": ch.max_mg, "unmarked_otc": ch.unmarked_otc}
    if ch.format == "custom" and ch.templates:
        entry["templates"] = list(ch.templates)
    if ch.format == "po_signal_bot":
        entry["format"] = "po_signal_bot"
    if ch.incoming_only:
        entry["incoming_only"] = True
    if ch.nudge and ch.nudge.get("enabled"):
        entry["nudge"] = {"command": ch.nudge["command"], "quiet_min": int(ch.nudge["quiet_min"]),
                          "min_gap_min": int(ch.nudge["min_gap_min"])}
    if ch.chat_id is None:
        warnings.append(f"{ch.label}: no numeric id yet; the recorder resolves {ch.peer} itself, the bot cannot "
                        f"trade it until the id is added.")
    return entry, warnings


def recorder_channels(db: Session, now: datetime) -> list[tuple[Channel, dict[str, Any], list[str]]]:
    """(channel, recorder entry, warnings) for every channel the recorder reads: onboarding and recording ones (an
    onboarding channel is recorded, never traded), archived ones left out. The Channels export and the recorder's
    pull (GET /internal/recorder/channels) both use this, so they cannot drift apart."""
    out = []
    for ch in db.scalars(select(Channel).where(Channel.status != "archived").order_by(Channel.id)):
        entry, warn = to_recorder(ch, now)
        out.append((ch, entry, warn))
    return out


def dump_yaml(entries: list[dict[str, Any]]) -> str:
    return yaml.safe_dump({"channels": entries}, sort_keys=False, allow_unicode=True, default_flow_style=False,
                          width=4096)
