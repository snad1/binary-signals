"""Request and response models of /api/po-accounts. No response model has a field for the session frame."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Kind = Literal["demo", "real"]


def _label(v: str) -> str:
    v = " ".join(v.split())
    if not v:
        raise ValueError("Give the account a name.")
    return v


class AccountCreateIn(BaseModel):
    label: str = Field(max_length=120)
    kind: Kind
    # Unconstrained on purpose: a pydantic error would echo the value back. Checked in frames.validate_frame.
    session_frame: str
    endpoints: list[str] | None = None
    # Owner only: create the account for another user.
    user_id: int | None = None

    @field_validator("label")
    @classmethod
    def clean_label(cls, v: str) -> str:
        return _label(v)


class SessionIn(BaseModel):
    session_frame: str


class AccountPatchIn(BaseModel):
    label: str | None = Field(default=None, max_length=120)
    endpoints: list[str] | None = None

    @field_validator("label")
    @classmethod
    def clean_label(cls, v: str | None) -> str | None:
        return None if v is None else _label(v)


class EnableIn(BaseModel):
    # REAL accounts only: the account label typed again.
    confirm: str | None = Field(default=None, max_length=200)


class LastTest(BaseModel):
    at: datetime
    ok: bool | None
    balance: float | None
    is_demo: bool | None
    error: str | None


class AccountOut(BaseModel):
    id: int
    user_id: int
    user_email: str
    label: str
    kind: Kind
    enabled: bool
    has_session: bool
    session_fingerprint: str | None
    session_updated_at: datetime | None
    endpoints: list[str]
    created_at: datetime
    last_test: LastTest | None


class AccountsMetaOut(BaseModel):
    default_endpoints: dict[str, list[str]]
    allowed_domains: list[str]
    # True when the backend can see the demo bot's session and refuses to test it.
    bot_session_guard: bool
    test_timeout_s: float
    test_min_interval_s: float
