"""The set of channels the running recorder listens to, changeable without restarting the Telegram client (Epic 9).

Telethon lets the handlers stay registered while the list changes: the reader's handlers check `active` on every
event, so adding, removing or editing a channel needs no reconnect. A new channel's entity is resolved read-only
(get_entity, or get_dialogs once when the id is not cached yet); one that cannot be resolved is skipped with a
warning and tried again on the next refresh. A removed (archived) channel is simply no longer read; its rows and its
`channels` table row stay. New channels are recorded from the moment they are added (no backfill).
"""
import logging

from .store import bare_id, channels, save_channel

log = logging.getLogger("binary-signals")


def resolve_target(raw):
    """A config id as Telethon wants it: an int for numeric ids, else the bare @name / t.me name."""
    raw = str(raw).strip()
    if raw.lstrip("-").isdigit():
        return int(raw)
    return raw.replace("https://t.me/", "").replace("t.me/", "")


def key_of(c):
    """Stable identity of a configured channel: its bare id, or its lower-cased @name."""
    return bare_id(c["id"]) if str(c["id"]).lstrip("-").isdigit() else str(c["id"]).lower()


class LiveChannels:
    """Resolved channels by key: (entity, channel dict with chat_id filled)."""

    def __init__(self, resolved=()):
        self.by_key = {key_of(c): (ent, c) for ent, c in resolved}
        self.pending = False

    @property
    def resolved(self):
        return list(self.by_key.values())

    @property
    def active(self):
        """Bare chat ids the handlers store messages for."""
        return {c["chat_id"] for _, c in self.by_key.values()}

    @property
    def incoming_only(self):
        return {c["chat_id"] for _, c in self.by_key.values() if c.get("incoming_only")}

    @property
    def labels(self):
        return {c["chat_id"]: c["label"] for _, c in self.by_key.values()}

    def nudge_targets(self):
        return [(ent, c) for ent, c in self.by_key.values() if c.get("nudge")]


async def resolve_one(client, c, dialogs_loaded):
    """(entity, channel with chat_id). Loads dialogs once (read-only) when a private id is not cached yet;
    `dialogs_loaded` is a one-item list shared by a batch so that happens at most once."""
    target = resolve_target(c["id"])
    try:
        ent = await client.get_entity(target)
    except ValueError:
        if dialogs_loaded[0]:
            raise
        await client.get_dialogs()
        dialogs_loaded[0] = True
        ent = await client.get_entity(target)
    return ent, dict(c, chat_id=str(ent.id))


async def apply(client, con, cfg, live, entries, ev=None, version=None):
    """Switch the running recorder to `entries` (config.yaml `channels:` shape). Updates `live` and
    `cfg["channels"]` (the parser reads per-channel settings from it). Returns (added, removed, changed) labels;
    `live.pending` is True when a channel could not be resolved, so the caller applies the same list again later."""
    wanted = {key_of(c): c for c in channels({**cfg, "channels": entries})}
    added, removed, changed, skipped = [], [], [], []
    for k in list(live.by_key):
        if k not in wanted:
            removed.append(live.by_key.pop(k)[1]["label"])
    loaded = [False]
    for k, c in wanted.items():
        if k in live.by_key:
            ent, old = live.by_key[k]
            new = dict(c, chat_id=old["chat_id"])
            if new != old:
                live.by_key[k] = (ent, new)
                save_channel(con, new, getattr(ent, "title", None))
                changed.append(new["label"])
            continue
        try:
            ent, new = await resolve_one(client, c, loaded)
        except Exception as ex:  # noqa: BLE001 - one bad id must not stop the others
            log.warning("cannot resolve channel %s [%s] (%s); trying again on the next refresh", c["id"], c["label"],
                        type(ex).__name__)
            skipped.append(c["label"])
            continue
        live.by_key[k] = (ent, new)
        save_channel(con, new, getattr(ent, "title", None))
        added.append(new["label"])
    cfg["channels"] = entries
    live.pending = bool(skipped)
    if added or removed or changed:
        log.info("channels updated (version %s): added %s, removed %s, changed %s", version, added or "-",
                 removed or "-", changed or "-")
        if ev is not None:
            ev.emit("channels_update", version=version, added=added, removed=removed, changed=changed,
                    channels=live.labels)
    return added, removed, changed
