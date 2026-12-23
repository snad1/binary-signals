"""Request and response models of /api/po-accounts. No response model has a field for the session frame."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Kind = Literal["demo", "real", "tournament"]


def _label(v: str) -> str:
    v = " ".join(v.split())
    if not v:
        raise ValueError("Give the account a name.")
    return v


class TournamentIn(BaseModel):
    """A tournament account's tournament. Checked in the route with po_demo.money_rules (the bot's own limits)."""
    name: str = Field(max_length=120)
    ref: str | None = Field(default=None, max_length=64)
    start_balance: float = 100.0
    max_stake: float = 25.0

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("Give the tournament a name.")
        return v

    @field_validator("ref")
    @classmethod
    def clean_ref(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None


class TournamentOut(BaseModel):
    name: str
    ref: str | None
    start_balance: float
    max_stake: float
    updated_at: datetime


class AccountCreateIn(BaseModel):
    label: str = Field(max_length=120)
    kind: Kind
    # Unconstrained on purpose: a pydantic error would echo the value back. Checked in frames.validate_frame.
    # Required for DEMO and REAL; a tournament account takes none (it runs as a dry run, with no session).
    session_frame: str | None = None
    endpoints: list[str] | None = None
    # Owner only: create the account for another user.
    user_id: int | None = None
    # Tournament only: the account name typed again, and the tournament.
    confirm: str | None = Field(default=None, max_length=200)
    tournament: TournamentIn | None = None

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
    # REAL and TOURNAMENT accounts: the account label typed again.
    confirm: str | None = Field(default=None, max_length=200)


class LastTest(BaseModel):
    at: datetime
    ok: bool | None
    balance: float | None
    is_demo: bool | None
    error: str | None


class RealOut(BaseModel):
    """A REAL account's real-money opt-in (docs/REAL_TRADING.md)."""
    enabled: bool
    opt_in_id: int
    opted_in_at: datetime | None = None
    off_at: datetime | None = None
    off_reason: str | None = None


class RealOnIn(BaseModel):
    # the account label typed again
    confirm: str = Field(max_length=200)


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
    tournament: TournamentOut | None = None
    real: RealOut | None = None


class AccountsMetaOut(BaseModel):
    default_endpoints: dict[str, list[str]]
    allowed_domains: list[str]
    # True when the backend can see the demo bot's session and refuses to test it.
    bot_session_guard: bool
    test_timeout_s: float
    test_min_interval_s: float
    # tournament accounts: the code's hard ceiling for the max stake per order, and the defaults
    tournament_stake_hard_max: float = 25.0
    tournament_defaults: dict[str, float] = {}
