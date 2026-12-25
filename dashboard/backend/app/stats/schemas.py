"""Stats epoch API shapes."""
from pydantic import BaseModel, Field


class EpochOut(BaseModel):
    """One fresh start: when, its label, who started it; `account_id` None = every account."""
    id: int
    account_id: int | None
    started_at: float
    label: str | None = None
    created_by: str | None = None


class Period(BaseModel):
    """One choice of the period picker. `start`/`end` are UTC epoch seconds (`end` exclusive), None = open. The
    figures endpoints take them as from/to with `epoch=none` (archive, all time), or `epoch=current` (the default)."""
    key: str
    kind: str
    label: str
    start: float | None
    end: float | None
    epoch_id: int | None
    epoch_label: str | None


class PeriodsOut(BaseModel):
    scope: str
    account_id: int | None
    # the epochs in force for the scope, oldest first (the all-accounts view: the all-accounts ones only)
    epochs: list[EpochOut]
    current: EpochOut | None
    periods: list[Period]
    # the epoch the owner may undo now (the newest of its own scope), per scope
    undo: EpochOut | None = None


class EpochIn(BaseModel):
    # None (or "all" from the client, sent as null) = every account
    account_id: int | None = None
    label: str | None = Field(None, max_length=80)
