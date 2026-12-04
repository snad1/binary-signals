"""Request and response bodies of /api/alerts."""
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class RuleMeta(BaseModel):
    key: str
    label: str
    help: str
    default_on: bool
    threshold_label: str | None
    unit: str | None
    default: float | None
    min: float | None
    max: float | None
    integer: bool


class TelegramMeta(BaseModel):
    configured: bool
    bot_username: str | None


class AlertsMeta(BaseModel):
    rules: list[RuleMeta]
    telegram: TelegramMeta
    link_code_ttl_s: int
    test_min_interval_s: int
    max_per_hour: tuple[int, int]
    list_limit: int


class RuleOut(BaseModel):
    rule: str
    enabled: bool
    threshold: float | None
    is_default: bool


class RuleAccount(BaseModel):
    id: int
    label: str
    kind: str
    enabled: bool
    user_email: str
    is_mine: bool


class RulesOut(BaseModel):
    account: RuleAccount
    rules: list[RuleOut]


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule: str = Field(max_length=32)
    enabled: bool
    threshold: float | None = None


class RulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[RuleIn] = Field(min_length=1, max_length=20)


class TelegramLink(BaseModel):
    configured: bool
    bot_username: str | None
    linked: bool
    chat: str | None
    linked_at: datetime | None
    via: str | None


class PrefsOut(BaseModel):
    telegram: TelegramLink
    quiet_start: str | None
    quiet_end: str | None
    tz: str
    max_per_hour: int


class PrefsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quiet_start: str | None = None
    quiet_end: str | None = None
    tz: str = Field("UTC", max_length=64)
    max_per_hour: int = Field(20, ge=1, le=60)

    @field_validator("quiet_start", "quiet_end")
    @classmethod
    def _hhmm(cls, v: str | None) -> str | None:
        if v is not None and not HHMM.match(v):
            raise ValueError("use HH:MM, 00:00 to 23:59")
        return v


class LinkCodeOut(BaseModel):
    code: str
    expires_at: datetime
    link: str | None


class OwnerChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Telegram chat ids are signed 64-bit; a private chat is the user's positive id
    chat_id: int | None = Field(None, ge=-(2**63), le=2**63 - 1)


class AlertOut(BaseModel):
    id: int
    account_id: int | None
    rule: str | None
    kind: Literal["fire", "resolve", "test"]
    title: str
    body: str
    link: str | None
    telegram: str
    created_at: datetime
    read_at: datetime | None


class AlertList(BaseModel):
    unread: int
    items: list[AlertOut]


class ReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[int] = Field(default_factory=list, max_length=200)
    all: bool = False


class UnreadOut(BaseModel):
    unread: int
