"""Request and response models of /api/channels."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Format = Literal["generic", "po_signal_bot", "custom"]
Status = Literal["onboarding", "recording", "archived"]
Unmarked = Literal["never", "weekend", "always"]

MAX_SAMPLE_LEN = 4000
MAX_SAMPLES_PER_REQUEST = 20


def _label(v: str) -> str:
    v = " ".join(v.split())
    if not v:
        raise ValueError("Give the channel a name.")
    return v


class Nudge(BaseModel):
    enabled: bool
    command: str = Field(default="/start", max_length=40)
    quiet_min: int = Field(default=60, ge=5, le=1440)
    min_gap_min: int = Field(default=60, ge=5, le=1440)


class ChannelCreateIn(BaseModel):
    # Telegram link (t.me/name, t.me/c/<id>), @username or numeric id; checked in fields.parse_target
    link: str = Field(max_length=200)
    label: str = Field(max_length=120)
    tz: str = Field(max_length=64)
    format: Format = "generic"
    templates: list[str] = Field(default_factory=list, max_length=5)
    expiry_s: int = Field(default=300, ge=5, le=14_400)
    max_mg: int = Field(default=3, ge=0, le=10)
    unmarked_otc: Unmarked = "never"
    incoming_only: bool | None = None

    @field_validator("label")
    @classmethod
    def clean_label(cls, v: str) -> str:
        return _label(v)


class ChannelPatchIn(BaseModel):
    label: str | None = Field(default=None, max_length=120)
    tz: str | None = Field(default=None, max_length=64)
    format: Format | None = None
    templates: list[str] | None = Field(default=None, max_length=5)
    expiry_s: int | None = Field(default=None, ge=5, le=14_400)
    max_mg: int | None = Field(default=None, ge=0, le=10)
    unmarked_otc: Unmarked | None = None
    incoming_only: bool | None = None
    # numeric id for a channel added by @username (onboarding only)
    chat_id: str | None = Field(default=None, max_length=24)

    @field_validator("label")
    @classmethod
    def clean_label(cls, v: str | None) -> str | None:
        return None if v is None else _label(v)


class ChannelOut(BaseModel):
    id: int
    peer: str
    chat_id: str | None
    label: str
    tz: str
    format: Format
    templates: list[str]
    expiry_s: int
    max_mg: int
    unmarked_otc: Unmarked
    incoming_only: bool
    status: Status
    is_bot_chat: bool
    tradeable: bool
    nudge: Nudge | None
    samples: int
    created_at: datetime
    ready_at: datetime | None
    archived_at: datetime | None


class SampleIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_SAMPLE_LEN)
    # when the message was posted (UTC); entry times without a date are resolved against it. Default: now.
    posted_at: datetime | None = None


class SamplesIn(BaseModel):
    samples: list[SampleIn] = Field(min_length=1, max_length=MAX_SAMPLES_PER_REQUEST)


class PreviewIn(SamplesIn):
    """Parse without saving, optionally with settings not saved yet (the onboarding form's current values)."""
    tz: str | None = Field(default=None, max_length=64)
    format: Format | None = None
    templates: list[str] | None = Field(default=None, max_length=5)
    expiry_s: int | None = Field(default=None, ge=5, le=14_400)
    max_mg: int | None = Field(default=None, ge=0, le=10)
    unmarked_otc: Unmarked | None = None


class When(BaseModel):
    utc: str
    channel: str


class ParsedSignal(BaseModel):
    asset: str
    asset_raw: str
    otc: bool
    direction: str
    expiry_s: int
    entry: When
    tz_used: str
    martingale: list[When]
    flags: list[str]


class ParsedResult(BaseModel):
    claim: str
    step: int | None
    asset: str | None


class Parsed(BaseModel):
    ok: bool
    kind: str
    note: str
    signals: list[ParsedSignal]
    result: ParsedResult | None
    why: str | None


class SampleOut(BaseModel):
    id: int | None
    text: str
    posted_at: datetime
    parsed: Parsed


class SamplesOut(BaseModel):
    channel_id: int
    samples: list[SampleOut]
    parsed_ok: int
    needed: int
    can_mark_ready: bool
    blockers: list[str]


class ToggleIn(BaseModel):
    enabled: bool


class TradingAccount(BaseModel):
    id: int
    label: str
    kind: str
    enabled: bool
    user_id: int
    user_email: str
    channel_ids: list[int]
    # the subset of channel_ids this account trades in the opposite direction (the owner's Reverse switch)
    reversed_channel_ids: list[int] = []
    # the subset of channel_ids whose first order goes in as soon as the signal is seen (the owner's Instant switch)
    instant_channel_ids: list[int] = []


class TradingOut(BaseModel):
    accounts: list[TradingAccount]


class ChannelsMetaOut(BaseModel):
    formats: list[str]
    statuses: list[str]
    min_ready_samples: int
    max_sample_len: int
    max_samples_per_request: int


class PoExport(BaseModel):
    account_id: int
    account_label: str
    user_email: str
    channels: dict[str, str]
    config_json: str


class ExportOut(BaseModel):
    recorder_yaml: str
    po_demo: list[PoExport]
    warnings: list[str]
