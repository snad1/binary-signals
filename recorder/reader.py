#!/usr/bin/env python3
"""Telegram user-client reader (Telethon) for ALL configured channels (config.yaml `channels:`).  PAPER ONLY.

  reader.py                      run as service: live messages + edits, periodic outcome checks
  reader.py --backfill-days 7    read the last 7 days of history, check, rebuild ledger, exit
  reader.py --backfill-days 14 --only -1001940077808 -1002074799242   backfill just these channels
  reader.py --check-only         only run checker + ledger (no Telegram)

One client, one NewMessage + one MessageEdited handler with chats=[all channels]. Every stored message and
signal carries its chat_id (bare channel id); results attach only to signals of the same chat_id.
With `channels_source: dashboard` the list comes from the dashboard and may change while running: the handlers then
take every chat and store only the current list (bs/dashboard.py, bs/live_channels.py).

Reads messages only. Never sends anything to the channel, never trades.
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs import pipeline, ledger  # noqa
from bs import dashboard, live_channels  # noqa
from bs.live_channels import resolve_target  # noqa: F401 - kept importable from reader
from bs.store import load_config, connect, Events, channels, bare_id, save_channel  # noqa

log = logging.getLogger("binary-signals")


def tg_client(cfg):
    from telethon import TelegramClient
    t = cfg["telegram"]
    sec = json.load(open(t["secrets_file"]))
    if not os.path.exists(t["session"] + ".session"):
        sys.exit("No Telegram session yet. Snad must run ./login.sh once (see README).")
    return TelegramClient(t["session"], int(sec["api_id"]), sec["api_hash"],
                          device_model="binary-signals-recorder", receive_updates=True)


def _ts(dt):
    return int(dt.timestamp()) if dt else None


def run_checks(con, ev, cfg):
    n = pipeline.check_due(con, ev, cfg)
    if n:
        ledger.rebuild(con, ev, cfg)
        log.info("checked %d signals, ledger rebuilt", n)
    return n


async def resolve_channels(client, chans, strict=True):
    """-> list of (entity, channel dict with chat_id filled). Loads dialogs once if an id is not cached.
    strict (file mode): an unresolvable channel stops the start, as before. Not strict (dashboard mode): it is
    skipped with a warning, so one wrong id added in the dashboard never stops the recording."""
    out, loaded = [], [False]
    for c in chans:
        try:
            out.append(await live_channels.resolve_one(client, c, loaded))
        except Exception as ex:  # noqa: BLE001
            if strict:
                raise
            log.warning("cannot resolve channel %s [%s] (%s); skipped for now", c["id"], c["label"],
                        type(ex).__name__)
    return out


def channel_source(cfg, args):
    """The dashboard ChannelSource when config.yaml says `channels_source: dashboard`, else None (file mode).
    It fills cfg["channels"] from the dashboard, the cache or config.yaml (see bs/dashboard.py)."""
    if dashboard.source(cfg) != "dashboard":
        return None
    try:
        src = dashboard.ChannelSource(cfg)
    except ValueError as ex:
        log.error("dashboard settings invalid (%s); reading channels from config.yaml", ex)
        return None
    entries = src.start()
    cfg["channels"] = entries
    if args.only or args.backfill_days is not None:
        return None
    return src


async def main_async(args, cfg):
    con, ev = connect(cfg["paths"]["db"]), Events(cfg["paths"]["events"])
    src = channel_source(cfg, args)
    dynamic = src is not None
    chans = channels(cfg)
    if not chans:
        sys.exit("no channels configured (config.yaml channels: or telegram.channel)")
    if args.only:
        want = {bare_id(x) for x in args.only}
        chans = [c for c in chans if bare_id(c["id"]) in want]
    client = tg_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Session not authorized. Snad must run ./login.sh again.")
    os.chmod(cfg["telegram"]["session"] + ".session", 0o600)
    resolved = await resolve_channels(client, chans, strict=not dynamic)
    for ent, c in resolved:
        save_channel(con, c, getattr(ent, "title", None))
        log.info("reading channel %s [%s] (id %s, tz %s, max MG %s)", getattr(ent, "title", "?"), c["label"],
                 c["chat_id"], c["tz"], c["max_mg"])
    live = live_channels.LiveChannels(resolved)
    live.pending = dynamic and len(resolved) < len(chans)

    def store(m, chat_id, edited=False):
        if chat_id not in live.active:
            return None
        # Bot chats also hold Snad's own commands (/start, settings); only the bot's messages are signals.
        if chat_id in live.incoming_only and getattr(m, "out", False):
            return None
        reply = m.reply_to.reply_to_msg_id if getattr(m, "reply_to", None) else None
        return pipeline.ingest(con, ev, cfg, chat_id, m.id, _ts(m.date), m.message or "",
                               reply_to=reply, edit_utc=_ts(m.edit_date) if edited else None)

    days = args.backfill_days if args.backfill_days is not None else int(cfg["telegram"].get("backfill_days") or 0)
    if days:
        since = time.time() - days * 86400
        for ent, c in resolved:
            batch = []
            async for m in client.iter_messages(ent):
                if _ts(m.date) < since:
                    break
                batch.append(m)
            for m in reversed(batch):   # oldest first, so results attach to earlier signals
                store(m, c["chat_id"])
            log.info("backfilled %d messages (%d days) from %s", len(batch), days, c["label"])
            ev.emit("backfill", chat_id=c["chat_id"], label=c["label"], messages=len(batch), days=days)
        await asyncio.get_running_loop().run_in_executor(None, run_checks, con, ev, cfg)
        if args.backfill_days is not None:
            await client.disconnect()
            return

    from telethon import events
    # dashboard mode: no chats filter, `store` checks the live set, so the list can change without a reconnect
    ents = None if dynamic else [e for e, _ in resolved]

    def chat_of(e):
        return bare_id(e.chat_id)

    @client.on(events.NewMessage(chats=ents))
    async def on_new(e):
        store(e.message, chat_of(e))

    @client.on(events.MessageEdited(chats=ents))
    async def on_edit(e):
        store(e.message, chat_of(e), edited=True)

    async def checker_loop():
        loop = asyncio.get_running_loop()
        interval = int(cfg["checker"].get("interval_s", 120))
        while True:
            try:
                await loop.run_in_executor(None, run_checks, con, ev, cfg)
            except Exception as ex:  # keep running
                log.exception("checker error: %s", ex)
                ev.emit("checker_error", error=repr(ex))
            await asyncio.sleep(interval)

    async def nudge_loop():
        # Only write the recorder does: the start command to bot chats with a `nudge:` block (see bs/nudge.py).
        from bs import nudge
        sent = {}
        while True:
            targets = live.nudge_targets()
            if not targets and not dynamic:
                return
            for ent, c in targets:
                n = c["nudge"]
                try:
                    last = nudge.last_signal_utc(con, c["chat_id"])
                    if nudge.due(time.time(), last, sent.get(c["chat_id"]), int(n.get("quiet_min", 60)),
                                 int(n.get("min_gap_min", 60))):
                        await client.send_message(ent, str(n.get("command", "/start")))
                        sent[c["chat_id"]] = time.time()
                        log.info("nudged %s with %s (last signal %s)", c["label"], n.get("command", "/start"), last)
                        ev.emit("nudge", chat_id=c["chat_id"], label=c["label"], last_signal_utc=last)
                except Exception as ex:  # noqa: BLE001 - keep reading even if a send fails
                    log.warning("nudge %s failed: %s", c["label"], ex)
            await asyncio.sleep(60)

    async def channels_loop():
        """Dashboard mode: pull the list every poll_s and apply changes in place (bs/live_channels.py)."""
        assert src is not None
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(src.opts["poll_s"])
            try:
                entries = await loop.run_in_executor(None, src.poll)
                if entries is None and live.pending:
                    entries = cfg["channels"]
                if entries is not None:
                    await live_channels.apply(client, con, cfg, live, entries, ev, src.version)
            except Exception:  # noqa: BLE001 - keep recording on the list in use
                log.exception("channel refresh error")

    asyncio.create_task(checker_loop())
    asyncio.create_task(nudge_loop())
    if dynamic:
        asyncio.create_task(channels_loop())
    labels = live.labels
    extra = {"channels_source": src.source, "channels_version": src.version} if src is not None else {}
    ev.emit("service_start", channels=labels, **extra)
    log.info("listening to %d channels: %s", len(labels), ", ".join(labels.values()))
    await client.run_until_disconnected()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill-days", type=int, default=None)
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--only", nargs="*", default=None, help="limit to these channel ids")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("telethon").setLevel(logging.WARNING)
    cfg = load_config(args.config)
    if args.check_only:
        con, ev = connect(cfg["paths"]["db"]), Events(cfg["paths"]["events"])
        run_checks(con, ev, cfg)
        ledger.rebuild(con, ev, cfg)
        return
    asyncio.run(main_async(args, cfg))


if __name__ == "__main__":
    main()
