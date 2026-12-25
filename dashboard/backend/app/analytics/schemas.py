"""Response models of /api/analytics (B-FA-07)."""
from pydantic import BaseModel

from ..schemas import Balance, FirstEntry, Range, Summary
from ..stats.schemas import EpochOut


class CurvePoint(BaseModel):
    t: float | None
    balance: float
    peak: float
    drawdown: float


class SkipRow(BaseModel):
    reason: str
    label: str
    stage: str
    count: int


class StopReason(BaseModel):
    reason: str
    label: str
    count: int


class StoppedLadder(BaseModel):
    ladder_id: int
    account_id: int | None
    time: float | None
    asset: str | None
    channel: str | None
    status: str
    level: int | None
    pnl: float
    note: str | None


class Stopped(BaseModel):
    count: int
    pnl: float
    by_reason: list[StopReason]
    ladders: list[StoppedLadder]


class AssetRow(BaseModel):
    asset: str
    asset_class: str
    ladders: int
    finished: int
    won: int
    full_loss: int
    pnl: float
    deepest_level: int | None
    first_entry: FirstEntry
    skipped: int


class RateRow(BaseModel):
    key: str
    label: str
    wins: int
    n: int
    rate: float | None
    ci_low: float | None
    ci_high: float | None
    break_even: float | None
    small: bool


class FeatureTable(BaseModel):
    key: str
    title: str
    rows: list[RateRow]


class AccountRow(BaseModel):
    account_id: int
    label: str | None = None
    balance: Balance
    ladders: int
    finished: int
    won: int
    full_loss: int
    pnl: float
    first_entry: FirstEntry


class ReverseGroup(BaseModel):
    """Ladders traded as posted (`normal`) or reversed, with the report's figures."""
    key: str
    label: str
    ladders: int
    finished: int
    won: int
    full_loss: int
    pnl: float
    first_entry: FirstEntry


class ShadowRow(BaseModel):
    """One channel's (or all channels', `all`) first entries judged as posted and as the opposite direction."""
    channel: str
    all: bool
    n: int
    reversed_n: int
    as_posted: RateRow
    opposite: RateRow


class Reverse(BaseModel):
    groups: list[ReverseGroup]
    shadow: list[ShadowRow]


class InstantGroup(ReverseGroup):
    """Ladders whose first order waited for the entry time (`scheduled`) or went in when the signal was seen
    (`instant`), plus the average seconds from the scheduled time to the first order (negative = earlier)."""
    avg_schedule_to_place_s: float | None = None


class Instant(BaseModel):
    groups: list[InstantGroup]


class Analytics(BaseModel):
    scope: str
    account_id: int | None
    accounts: list[AccountRow] | None = None
    unavailable: list[int] = []
    tz: str
    summary: Summary
    balance_curve: list[CurvePoint]
    skips: list[SkipRow]
    stopped: Stopped
    assets: list[AssetRow]
    features: list[FeatureTable]
    first_entries: int
    min_n: int
    # reversed vs as-posted ladders, and every channel's first entries judged both ways (channel Reverse switch)
    reverse: Reverse | None = None
    # scheduled vs instant first entries (channel Instant entry switch)
    instant: Instant | None = None
    # the single account's kind, and its money unit: "T" (tournament units) or "$"
    kind: str | None = None
    unit: str = "$"
    # the newest fresh start the figures begin at (app.stats; all accounts: each account at its own); None = all
    epoch: EpochOut | None = None


class LevelCount(BaseModel):
    level: str
    count: int


class ClaimRate(BaseModel):
    wins: int
    n: int
    rate: float | None
    ci_low: float | None
    ci_high: float | None
    break_even: float


class AfterLoss(BaseModel):
    won: int
    taken: int


class DaySequence(BaseModel):
    day: str
    sequence: str | None


class ClaimsChannel(BaseModel):
    chat_id: str
    label: str
    tz: str
    max_mg: int
    signals: int
    decided: int
    per_day: float
    span_days: float
    otc: float
    deriv: float
    late: float
    first_entry: ClaimRate
    sequences_won: ClaimRate
    break_even_l7: float
    full_loss_l7_units: float
    levels: list[LevelCount]
    no_result: int
    losses_posted: int
    cancelled: int
    pending: int
    after_first_full_loss: AfterLoss
    posts_results: bool
    days: list[DaySequence]
    yesterday: DaySequence
    report_lines: list[str]


class Claims(BaseModel):
    range: Range
    generated_at: float
    data_as_of: float | None = None
    payout: float
    channels: list[ClaimsChannel]


class VolumeRow(BaseModel):
    """Traded volume of one period and group key (or the range's totals): the stakes of every order placed."""
    period: str
    group: str
    key: str
    label: str
    volume: float
    orders: int
    ladders: int
    won: int
    full_loss: int
    stopped: int
    pnl: float
    return_pct: float | None
    avg_ladder_volume: float | None
    max_ladder_volume: float
    biggest_stake: float
    deepest_level: int | None


class Volume(BaseModel):
    scope: str
    account_id: int | None
    unavailable: list[int] = []
    tz: str
    period: str
    group: str
    totals: VolumeRow
    periods: int
    rows: list[VolumeRow]
    # rows of every page; `rows` is the page [offset, offset + limit)
    total_rows: int
    limit: int
    offset: int
    data_as_of: float | None = None
    unit: str = "$"
    epoch: EpochOut | None = None


class VolumeSoFar(BaseModel):
    """What was traded since the start of the current day, ISO week or month (`key` names it, `start` is UTC)."""
    period: str
    key: str
    start: float
    volume: float
    orders: int
    ladders: int
    pnl: float
    return_pct: float | None


class VolumeCurrent(BaseModel):
    scope: str
    account_id: int | None
    unavailable: list[int] = []
    tz: str
    generated_at: float
    data_as_of: float | None = None
    unit: str = "$"
    day: VolumeSoFar
    week: VolumeSoFar
    month: VolumeSoFar
    # the cards never count before this fresh start (calendar periods otherwise)
    epoch: EpochOut | None = None
