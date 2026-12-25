"""Request and response models of /api/live (Epic 6)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Hold(BaseModel):
    level: int
    payout_pct: float | None
    below_pct: float
    since_utc: float | None = None


class InFlight(BaseModel):
    level: int
    attempt: int
    stake: float | None
    payout_pct: float | None
    status: str | None
    open_utc: float | None
    expected_close_utc: float | None


class NextLevel(BaseModel):
    level: int
    stake: float
    payout_pct: float | None
    # what the ladder has staked in total once this level is placed
    staked_after: float


class LadderControlState(BaseModel):
    """The newest Live page request for one ladder and whether the bot has applied it."""
    ladder_id: int
    action: str
    version: int
    created_at: datetime
    created_by: str | None = None
    applied: bool


class LiveLadder(BaseModel):
    id: int
    status: str
    asset: str | None
    direction: str | None
    channel: str | None
    created_utc: float | None
    entry_utc: float | None
    started_utc: float | None
    payout_at_entry: float | None
    level: int
    attempt: int
    max_level: int
    base_stake: float
    order: InFlight | None
    holding: Hold | None
    note: str | None
    staked: float
    lost: float
    next: NextLevel | None
    # order length of this ladder and where it came from: signal, channel (default), money (fixed or none given)
    expiry_s: int = 300
    expiry_source: str = "money"
    # first order placed as soon as the signal was seen (the channel's Instant entry switch)
    instant: bool = False
    control: LadderControlState | None = None



class RecentLadder(BaseModel):
    id: int
    status: str
    asset: str | None
    direction: str | None
    channel: str | None
    entry_utc: float | None
    ended_utc: float | None
    final_level: int | None
    pnl: float | None
    payout_at_entry: float | None
    note: str | None
    orders: int
    staked: float
    biggest_stake: float | None
    expiry_s: int = 300
    instant: bool = False


class Balance(BaseModel):
    value: float
    at: float | None


class Today(BaseModel):
    date: str
    ladders: int
    pnl: float


class SinceEpoch(BaseModel):
    """Ladders and P&L from the account's newest fresh start on (app.stats), next to the real balance."""
    started_at: float
    label: str | None = None
    ladders: int
    pnl: float


class BotStatus(BaseModel):
    last_activity_utc: float | None
    last_activity: str | None
    heartbeat_utc: float | None
    halted: bool
    balance: Balance | None
    running: int
    scheduled: int
    today: Today
    newest_signal_utc: float | None
    signals_readable: bool
    stale: bool
    stale_after_min: float
    since_epoch: SinceEpoch | None = None


class LiveOut(BaseModel):
    generated_at: float
    data_as_of: float | None
    signals_as_of: float | None
    max_age_s: float
    status: BotStatus
    running: list[LiveLadder]
    recent: list[RecentLadder]
    # Epic 8 phase B: the account shown, and whether its bot has written any data yet
    account_id: int | None = None
    has_data: bool = True


class ControlState(BaseModel):
    new_ladders: Literal["allowed", "paused"]
    stop_after_current: bool
    halt_clear_requested_at: datetime | None


class BotLink(BaseModel):
    """The newest status report of the bot running this account (Epic 8), and whether it runs the newest config."""
    received_at: datetime
    heartbeat_age_s: float
    heartbeat_stale: bool
    connected: bool
    demo_verified: bool
    balance: float | None
    state: str
    source: str
    halted: bool
    halt_reason: str | None
    applied_version: str | None
    latest_version: str
    in_sync: bool
    mismatch_since: datetime | None
    version_warning: bool
    applied_money_version: int | None
    latest_money_version: int
    applied_control_version: int | None
    running: int | None
    scheduled: int | None
    note: str | None
    bot_version: str | None
    # Epic 8 phase B: today's realised P&L as the bot reports it, which daily limit stopped new ladders (if any),
    # and the limits saved in the dashboard (None = off)
    daily_pnl: float | None = None
    daily_stop: Literal["loss_stop", "profit_target"] | None = None
    daily_loss_stop: float | None = None
    daily_profit_target: float | None = None
    # tournament workers (0012): "dry" or "live", and the tournament guard's reason when it tripped
    mode: str | None = None
    tournament_guard: str | None = None


class TournamentInfo(BaseModel):
    name: str
    ref: str | None
    start_balance: float
    max_stake: float


class RealInfo(BaseModel):
    """A REAL account's opt-in (dashboard) and the real worker's newest report (None until it has reported)."""
    opted_in: bool
    opt_in_id: int
    off_reason: str | None = None
    verified: bool | None = None
    today_pnl: float | None = None
    refusal: str | None = None
    reported_at: datetime | None = None


class AccountControl(BaseModel):
    account_id: int
    label: str
    kind: str
    enabled: bool
    user_email: str
    balance: float | None
    balance_at: datetime | None
    version: int
    state: ControlState
    updated_at: datetime | None
    updated_by: str | None
    applied_at: datetime | None
    bot: BotLink | None = None
    # a lower account id holds the same session: the supervisor does not run this one (one socket per session)
    duplicate_of: int | None = None
    # whether a bot has written data for this account yet (None when not looked up)
    has_data: bool | None = None
    # tournament accounts: their tournament, and the unit money is shown in ("T" tournament units, else "$")
    tournament: TournamentInfo | None = None
    unit: str = "$"
    # REAL accounts: the real-money opt-in and the real worker's newest report
    real: RealInfo | None = None


class ControlIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["pause", "resume", "stop_after_current", "clear_halt"]


class LadderControlIn(BaseModel):
    action: Literal["cancel", "stop_after_level", "continue"]


class ControlVersion(BaseModel):
    version: int
    action: str
    state: ControlState
    created_at: datetime
    created_by: str | None
    applied_at: datetime | None
