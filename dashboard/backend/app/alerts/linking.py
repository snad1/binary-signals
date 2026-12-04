"""Linking a user's Telegram chat to their dashboard alerts with a one-time code.

The user gets a code on the Alerts page and sends it to the alerts bot (`/start CODE` through the t.me link, or the
bare code). Only the SHA-256 is stored; a code works once, within LINK_CODE_TTL, from a private chat. A new code
replaces the user's previous one. The chat id the bot learns this way is the only place it will ever write to.
"""
import re
import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..auth.core import audit
from ..auth.security import sha256_hex
from .models import AlertLinkCode, AlertUser
from .telegram import TelegramClient, TelegramError

LINK_CODE_TTL = timedelta(minutes=10)
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
CODE_RE = re.compile(r"^\s*(?:/start(?:@\w+)?\s+)?([A-Za-z0-9]{8})\s*$")

LINKED_TEXT = "Linked. Alerts from the binary-signals dashboard will arrive in this chat. Unlink any time on the " \
              "Alerts page."
BAD_CODE_TEXT = "That code is not valid or has expired. Get a new one on the dashboard's Alerts page."
HELLO_TEXT = "This bot sends binary-signals dashboard alerts. To link this chat, send the code from the Alerts page."


def _hash(code: str) -> str:
    return sha256_hex(code.strip().upper())


def mask_chat(chat_id: int | None) -> str | None:
    """A chat id as the UI and the audit log show it: only the last 4 digits."""
    if chat_id is None:
        return None
    s = str(chat_id)
    return "..." + s[-4:] if len(s) > 4 else s


def prefs(db: Session, user_id: int, lock: bool = False) -> AlertUser:
    """The user's delivery row, created with the defaults on first use."""
    row = db.get(AlertUser, user_id, with_for_update=lock)
    if row is None:
        row = AlertUser(user_id=user_id, tz="UTC", max_per_hour=20)
        db.add(row)
        db.flush()
    return row


def new_code(db: Session, user_id: int, now: datetime) -> tuple[str, datetime]:
    """A fresh one-time code for the user (the previous one stops working) and when it expires."""
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
    db.execute(delete(AlertLinkCode).where(AlertLinkCode.user_id == user_id))
    expires = now + LINK_CODE_TTL
    db.add(AlertLinkCode(user_id=user_id, code_hash=_hash(code), created_at=now, expires_at=expires))
    return code, expires


def consume(db: Session, code: str, chat_id: int, now: datetime) -> int | None:
    """Links the chat to the code's user and burns the code; the user id, or None for an unknown, used or expired
    code."""
    row = db.scalar(select(AlertLinkCode).where(AlertLinkCode.code_hash == _hash(code)).with_for_update())
    if row is None or row.used_at is not None or row.expires_at <= now:
        return None
    row.used_at = now
    p = prefs(db, row.user_id, lock=True)
    p.telegram_chat_id, p.telegram_linked_at, p.telegram_linked_via = chat_id, now, "code"
    audit(db, "alert_telegram_linked", None, row.user_id, via="code", chat=mask_chat(chat_id))
    return row.user_id


def process_updates(db: Session, client: TelegramClient, updates: list[dict[str, Any]], now: datetime
                    ) -> tuple[int | None, int]:
    """Handles getUpdates results: links chats that sent a valid code and answers private messages. Returns the
    next offset (None when there were no updates) and how many chats were linked. Commits per linked chat."""
    offset, linked = None, 0
    for u in updates:
        uid = u.get("update_id")
        if isinstance(uid, int):
            offset = max(offset or 0, uid + 1)
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        text = msg.get("text")
        if chat.get("type") != "private" or not isinstance(chat.get("id"), int) or not isinstance(text, str):
            continue
        m = CODE_RE.match(text)
        if m is None:
            reply = HELLO_TEXT if text.strip().startswith("/start") else None
        elif consume(db, m.group(1), chat["id"], now) is not None:
            db.commit()
            linked += 1
            reply = LINKED_TEXT
        else:
            db.rollback()
            reply = BAD_CODE_TEXT
        if reply:
            try:
                client.send_message(chat["id"], reply)
            except TelegramError:
                pass
    return offset, linked
