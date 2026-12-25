"""Response models (B-FA-07: every route declares one)."""
from pydantic import BaseModel

from .stats.schemas import EpochOut


class Liveness(BaseModel):
    status: str


class SourceHealth(BaseModel):
    source: str
    exists: bool
    readable: bool
    method: str | None
    snapshot_at: float | None
    age_s: float | None
    stale: bool
    error: str | None


class PostgresHealth(BaseModel):
    configured: bool
    reachable: bool | None
    migration: str | None


class Health(BaseModel):
    status: str
    version: str
    env: str
    po_demo: SourceHealth
    signals: SourceHealth
    postgres: PostgresHealth
    halted: bool


class Range(BaseModel):
    start: float | None
    end: float | None


class Balance(BaseModel):
    start: float | None
    end: float | None
    pnl: float
    pnl_pct: float | None


class DayPnl(BaseModel):
    date: str
    ladders: int
    pnl: float


class LadderCounts(BaseModel):
    total: int
    finished: int
    won: int
    full_loss: int
    stopped_early: int
    stopped_early_pnl: float
    pnl: float
    by_status: dict[str, int]


class LevelWins(BaseModel):
    level: int
    label: str
    count: int


class LevelResults(BaseModel):
    level: int
    win: int
    loss: int
    tie: int


class Deepest(BaseModel):
    level: int | None
    count: int


class FirstEntry(BaseModel):
    wins: int
    n: int
    rate: float | None
    ci_low: float | None
    ci_high: float | None
    break_even: float | None
    verdict: str | None


class ChannelRow(BaseModel):
    name: str
    signals: int
    ladders: int
    finished: int
    won: int
    full_loss: int
    pnl: float
    deepest_level: int | None
    first_entry: FirstEntry
    skipped_late: int
    skipped_no_equivalent: int


class Summary(BaseModel):
    range: Range
    generated_at: float
    data_as_of: float | None
    halted: bool
    balance: Balance
    per_day: list[DayPnl]
    ladders: LadderCounts
    wins_per_level: list[LevelWins]
    per_level: list[LevelResults]
    deepest: Deepest
    biggest_stake: float | None
    most_in_one_ladder: float | None
    biggest_drop: float
    peak_at_risk: float
    first_entry: FirstEntry
    signals: int
    channels: list[ChannelRow]
    # Epic 8 phase B: which PO account these figures are for (None never comes back from the API)
    account_id: int | None = None
    # the fresh start (app.stats) the figures begin at; None = every ladder (no fresh start, or epoch=none)
    epoch: EpochOut | None = None
