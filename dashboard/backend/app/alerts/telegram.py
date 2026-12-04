"""The dashboard's own Telegram alerts bot: a minimal Bot API client (stdlib urllib, verified TLS).

The token lives only in this object (from the TELEGRAM_BOT_TOKEN env var, a SecretStr) and in the request URL, so
no error raised from here carries the URL or the original exception: callers log `TelegramError` text only. The bot
only ever writes to a chat that linked itself with a one-time code (linking.py) or that the owner set with 2FA.
"""
import json
import logging
import ssl
import urllib.error
import urllib.request
from typing import Any

from ..settings import Settings

log = logging.getLogger(__name__)

MAX_TEXT = 4000
OFFICIAL_BASE = "https://api.telegram.org"


class TelegramError(Exception):
    """A failed Bot API call: Telegram's error code and description, or the local error class name."""

    def __init__(self, code: int | None, message: str):
        super().__init__(f"telegram error {code}: {message}" if code else f"telegram error: {message}")
        self.code = code


class TelegramClient:
    def __init__(self, token: str, base_url: str = OFFICIAL_BASE, timeout: float = 10.0):
        self._token = token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._ssl = ssl.create_default_context()

    def __repr__(self) -> str:
        return f"TelegramClient(base_url={self.base_url!r})"

    def call(self, method: str, payload: dict[str, Any], timeout: float | None = None) -> Any:
        req = urllib.request.Request(f"{self.base_url}/bot{self._token}/{method}", method="POST",
                                     data=json.dumps(payload).encode(), headers={"content-type": "application/json"})
        ctx = self._ssl if self.base_url.startswith("https://") else None
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout, context=ctx) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read())
            except (ValueError, OSError):
                raise TelegramError(e.code, "unreadable error body") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TelegramError(None, type(e).__name__) from None
        if not isinstance(body, dict) or not body.get("ok"):
            desc = str(body.get("description", "")) if isinstance(body, dict) else ""
            raise TelegramError(body.get("error_code") if isinstance(body, dict) else None, desc[:200])
        return body.get("result")

    def send_message(self, chat_id: int, text: str) -> None:
        self.call("sendMessage", {"chat_id": chat_id, "text": text[:MAX_TEXT], "disable_web_page_preview": True})

    def get_updates(self, offset: int | None, timeout: int = 0) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        result = self.call("getUpdates", payload, timeout=self.timeout + timeout)
        return result if isinstance(result, list) else []


def from_settings(settings: Settings) -> TelegramClient | None:
    """The client when TELEGRAM_BOT_TOKEN is set, else None (alerts stay in the dashboard). In production only the
    official https endpoint is accepted."""
    if settings.telegram_bot_token is None:
        return None
    token = settings.telegram_bot_token.get_secret_value().strip()
    if not token:
        return None
    base = settings.telegram_api_base.rstrip("/")
    if settings.is_production and base != OFFICIAL_BASE:
        raise RuntimeError(f"TELEGRAM_API_BASE must be {OFFICIAL_BASE} in production")
    return TelegramClient(token, base)
