"""Request and response models of /api/money. Range checks live in rules.validate (plain per-field messages)."""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class MoneyValues(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_stake: float = Field(allow_inf_nan=False)
    expiry_s: int
    # "signal": each ladder takes its signal's own expiry (channel default when the post has none); "fixed": expiry_s
    expiry_mode: Literal["signal", "fixed"] = "signal"
    max_level: int
    min_payout_pct: float = Field(allow_inf_nan=False)
    min_entry_payout_pct: float = Field(allow_inf_nan=False)
    hold_below_pct: float = Field(allow_inf_nan=False)
    hold_max_h: float = Field(allow_inf_nan=False)
    max_ladder_cost: float | None = Field(default=None, allow_inf_nan=False)
    exposure_cap: float | None = Field(default=None, allow_inf_nan=False)
    daily_loss_stop: float | None = Field(default=None, allow_inf_nan=False)
    daily_profit_target: float | None = Field(default=None, allow_inf_nan=False)


class PreviewIn(BaseModel):
    values: MoneyValues
    payout_pct: float = Field(ge=1, le=100, allow_inf_nan=False)


class SaveIn(BaseModel):
    values: MoneyValues
    # the version the form was loaded from; a save on top of a newer one answers 409
    expected_version: int = Field(ge=0)
    confirm: str | None = Field(default=None, max_length=200)


class AccountInfo(BaseModel):
    id: int
    label: str
    kind: str
    enabled: bool
    user_id: int
    user_email: str
    balance: float | None
    balance_at: datetime | None


class MoneyOut(BaseModel):
    account: AccountInfo
    version: int
    values: dict[str, Any]
    is_default: bool
    saved_at: datetime | None
    saved_by: str | None
    source: str | None


class VersionOut(BaseModel):
    version: int
    values: dict[str, Any]
    changed: list[str]
    source: str
    created_at: datetime
    created_by: str | None


class DiffRow(BaseModel):
    key: str
    label: str
    old: Any
    new: Any
    raises_risk: bool


class LadderRow(BaseModel):
    level: int
    stake: float
    cumulative: float
    net_win: float


class CostRow(BaseModel):
    payout_pct: float
    cost: float | None
    over_cap: bool
    below_entry: bool


class Preview(BaseModel):
    payout_pct: float
    refused: str | None
    rows: list[LadderRow]
    full_loss_cost: float | None
    break_even_order: float | None
    break_even_ladder: float | None
    blocks: list[str]
    balance: float | None
    balance_runs_out_at: int | None
    costs: list[CostRow]


class PreviewOut(BaseModel):
    errors: dict[str, str]
    preview: Preview | None
    diff: list[DiffRow]
    risk_raising: list[str]
    needs_step_up: bool
    needs_confirm: bool


class MetaOut(BaseModel):
    defaults: dict[str, Any]
    labels: dict[str, str]
    expiries: list[int]
    max_levels: int
    min_stake: float
    max_hold_h: float
    caps: list[str]
    cost_table_payouts: list[int]
    slider: list[int]
    off_value: float


class ExportAccount(BaseModel):
    account_id: int
    account_label: str
    kind: str
    user_email: str
    version: int
    values: dict[str, Any]
    po_config: dict[str, Any]
    bot_reads_today: list[str]
    bot_ignores_today: list[str]
    dashboard_only: dict[str, Any]
    config_json: str


class ExportOut(BaseModel):
    accounts: list[ExportAccount]
