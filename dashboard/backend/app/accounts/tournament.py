"""Tournament accounts (docs/tournament-mode.md): the tournament row, its checks, and the money set a new tournament
account starts with.

A tournament account belongs to the owner only, holds no session (its worker runs a dry run that never connects to
Pocket Option), and is created and switched on with step-up 2FA plus the account name typed again, like a REAL
account. The limits are po_demo.money_rules', so the dashboard saves exactly what the worker accepts.
"""
from typing import Any

from sqlalchemy.orm import Session

from po_demo import money_rules

from .. import clock
from ..auth.core import AuthError
from ..models import PoAccount, TournamentSettings
from ..money import rules as money
from ..money import store as money_store
from .schemas import TournamentIn, TournamentOut

KIND = "tournament"


def check(body: TournamentIn) -> None:
    """400 `invalid_tournament` with the plain reasons when the start balance or max stake is out of range."""
    errors = money_rules.check_tournament_limits(body.start_balance, body.max_stake)
    if errors:
        raise AuthError(400, "invalid_tournament", " ".join(f"{k.replace('_', ' ').capitalize()}: {m}"
                                                            for k, m in sorted(errors.items())))


def out(row: TournamentSettings | None) -> TournamentOut | None:
    if row is None:
        return None
    return TournamentOut(name=row.name, ref=row.ref, start_balance=row.start_balance, max_stake=row.max_stake,
                         updated_at=row.updated_at)


def create(db: Session, a: PoAccount, body: TournamentIn, user_id: int) -> TournamentSettings:
    """The tournament row and the first money version (tournament defaults) of a new tournament account."""
    check(body)
    row = TournamentSettings(account_id=a.id, name=body.name, ref=body.ref, start_balance=float(body.start_balance),
                             max_stake=round(float(body.max_stake), 2), updated_at=clock.now(), updated_by=user_id)
    db.add(row)
    values = defaults_for(float(body.start_balance), float(body.max_stake))
    money_store.add_version(db, a.id, money.defaults(), values, user_id, "dashboard")
    return row


def defaults_for(start_balance: float, max_stake: float) -> dict[str, Any]:
    """The tournament money defaults, with the cost cap and base kept inside a smaller balance or max stake."""
    v = dict(money_rules.TOURNAMENT_DEFAULTS)
    v["max_ladder_cost"] = min(v["max_ladder_cost"], start_balance)
    v["base_stake"] = min(v["base_stake"], max_stake)
    return money.normalize(v)


def money_errors(db: Session, a: PoAccount, values: dict[str, Any]) -> dict[str, str]:
    """The tournament money rules for a valid set on a tournament account (empty for other kinds)."""
    if a.kind != KIND:
        return {}
    row = db.get(TournamentSettings, a.id)
    if row is None:
        return {"max_ladder_cost": "This tournament account has no tournament settings."}
    return money_rules.validate_tournament(values, row.start_balance, row.max_stake)


def payload(db: Session, a: PoAccount) -> dict[str, Any] | None:
    """The `tournament` block of the bot config (po_demo.dashboard.parse_tournament_config checks it)."""
    if a.kind != KIND:
        return None
    row = db.get(TournamentSettings, a.id)
    if row is None:
        return None
    return {"name": row.name, "ref": row.ref, "start_balance": row.start_balance, "max_stake": row.max_stake}
