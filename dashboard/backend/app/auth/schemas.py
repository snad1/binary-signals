"""Request and response models of the auth and owner APIs."""
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from . import policy


def _email(v: str) -> str:
    v = v.strip().lower()
    local, _, domain = v.partition("@")
    if not local or "." not in domain or any(c.isspace() for c in v) or len(v) > 320:
        raise ValueError("Enter a valid email address.")
    return v


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=policy.PASSWORD_MAX)


class StageOut(BaseModel):
    stage: str


class CodeIn(BaseModel):
    code: str | None = Field(default=None, max_length=16)
    recovery_code: str | None = Field(default=None, max_length=40)


class EnrolStartOut(BaseModel):
    secret: str
    otpauth_uri: str
    qr_svg: str


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class MeOut(BaseModel):
    id: int
    email: str
    role: str
    stage: str
    last_2fa_at: datetime | None
    recovery_codes_left: int | None


class StepUpOut(BaseModel):
    last_2fa_at: datetime


class SessionOut(BaseModel):
    id: UUID
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    absolute_expires_at: datetime
    ip: str | None
    user_agent: str | None
    current: bool


class OkOut(BaseModel):
    ok: bool = True


class InvitePreviewOut(BaseModel):
    email: str
    expires_at: datetime


class AcceptInviteIn(BaseModel):
    token: str = Field(max_length=100)
    password: str = Field(max_length=policy.PASSWORD_MAX)

    @field_validator("password")
    @classmethod
    def long_enough(cls, v: str) -> str:
        if len(v) < policy.PASSWORD_MIN:
            raise ValueError(f"Use at least {policy.PASSWORD_MIN} characters.")
        return v


class InviteIn(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def valid_email(cls, v: str) -> str:
        return _email(v)


class InviteOut(BaseModel):
    id: int
    email: str
    role: str
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None
    revoked_at: datetime | None
    status: str


class InviteCreatedOut(InviteOut):
    # Only in the create response: the link is never retrievable again.
    path: str


class UserOut(BaseModel):
    id: int
    email: str
    role: str
    created_at: datetime
    two_factor: bool
    disabled: bool
    active_sessions: int


class AuditOut(BaseModel):
    id: int
    at: datetime
    action: str
    user_id: int | None
    email: str | None
    ip: str | None
    user_agent: str | None
    detail: dict
