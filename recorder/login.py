#!/usr/bin/env python3
"""One-time interactive Telegram login (run by Snad himself via ./login.sh).

Phone, login code and 2FA password are typed by Snad in this terminal; they are passed straight
to Telegram by Telethon and never stored or printed. Only the session file is written (0600).
  login.py          log in (or confirm an existing session)
  login.py --list   list channels/groups this account is in (title + id) to fill config.yaml
"""
import asyncio
import getpass
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bs.store import load_config  # noqa


def ask_phone():
    raw = input("Phone number (e.g. +233XXXXXXXXX or 0XXXXXXXXX): ").strip().replace(" ", "").replace("-", "")
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    if not raw.startswith("+"):
        raw = "+233" + raw.lstrip("0")  # Ghana default
    print(f"Using {raw}")
    return raw


async def main():
    cfg = load_config()["telegram"]
    sec = json.load(open(cfg["secrets_file"]))
    from telethon import TelegramClient
    os.umask(0o077)
    client = TelegramClient(cfg["session"], int(sec["api_id"]), sec["api_hash"], device_model="binary-signals-recorder")
    await client.start(phone=ask_phone,
                       code_callback=lambda: input("Login code Telegram sent you: ").strip(),
                       password=lambda: getpass.getpass("2FA password (hidden, Enter if none): "))
    os.chmod(cfg["session"] + ".session", 0o600)
    me = await client.get_me()
    print(f"Logged in as {me.first_name} (session saved, mode 600).")
    if "--list" in sys.argv:
        print("\nChannels / groups you are in:")
        async for d in client.iter_dialogs():
            if d.is_channel or d.is_group:
                uname = getattr(d.entity, "username", None)
                print(f"  {d.entity.id if not d.is_channel else int('-100' + str(d.entity.id))}\t"
                      f"{'@' + uname if uname else '(private)'}\t{d.name}")
        print("\nPut the id (e.g. -100123...) or @username in config.yaml -> telegram.channel")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
