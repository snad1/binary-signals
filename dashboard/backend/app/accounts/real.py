"""Real-money opt-in for REAL accounts (docs/REAL_TRADING.md): whether the owner opted in, what the bot is told,
and the alerts the opt-in and the real worker's ladder results raise.

Real trading is off unless a row says `enabled`; that needs the owner with step-up 2FA, and the owner (2FA) or the
account's own switch turns it off. No limit is forced: the account trades with its own Money page settings,
channels and Reverse, like a demo account. Alerts about real money always go to Telegram when the user has linked
a chat (quiet hours and the hourly cap do not hold them back), to the account's user and to every owner.
"""
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..alerts.models import Alert
from ..models import PoAccount, RealTrading, User

KIND = "real"
RULE = "real_trading"


def row(db: Session, account: PoAccount, lock: bool = False) -> RealTrading | None:
    if account.kind != KIND:
        return None
    return db.get(RealTrading, account.id, with_for_update=lock)


def is_on(db: Session, account: PoAccount) -> bool:
    """True only for a REAL account whose owner opted in."""
    r = row(db, account)
    return bool(r is not None and r.enabled)


def payload(db: Session, account: PoAccount) -> dict[str, Any] | None:
    """The `real` block of the bot config (REAL accounts only; po_demo.dashboard.parse_real_config)."""
    if account.kind != KIND:
        return None
    r = row(db, account)
    return {"enabled": is_on(db, account), "opt_in_id": r.opt_in_id if r else 0}


def money(x: float | None) -> str:
    if x is None:
        return "-"
    return f"-${abs(x):,.2f}" if x < 0 else f"${x:,.2f}"


def recipients(db: Session, account: PoAccount) -> list[int]:
    owners = db.scalars(select(User.id).where(User.role == "owner", User.disabled_at.is_(None))).all()
    return sorted({account.user_id, *owners})


def alert(db: Session, account: PoAccount, key: str, title: str, body: str, link: str, now: datetime) -> list[Alert]:
    """One alert per recipient, unless this key was already alerted on this account (the bot resends an event until
    it sees it delivered, so the same key may arrive twice)."""
    from ..alerts.engine import add_alert  # here: the engine imports the bot payload, which imports this module

    seen = db.scalar(select(Alert.id).where(Alert.account_id == account.id, Alert.rule == RULE, Alert.key == key)
                     .limit(1))
    if seen is not None:
        return []
    return [add_alert(db, None, uid, account.id, RULE, key, "fire", f"{account.label}: {title}", body, link, now,
                      force=True) for uid in recipients(db, account)]


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def result_text(e: dict[str, Any]) -> tuple[str, str]:
    """Title and body of the alert for one finished real ladder."""
    lv = e.get("final_level")
    where = "" if lv is None else (" at the direct entry" if lv == 0 else f" at MG{lv}")
    note = f" ({str(e['note'])[:160]})" if e.get("note") else ""
    status = str(e.get("status") or "-")
    return (f"REAL ladder #{e.get('ladder_id')} {status.replace('_', ' ')}",
            f"{e.get('asset') or '-'} {str(e.get('direction') or '').upper()} from {e.get('channel') or '-'}: ended "
            f"{status}{where}{note}. {e.get('orders')} order(s), staked {money(_f(e.get('staked')))} in total, P&L "
            f"{money(_f(e.get('pnl')))}. Today (UTC) {money(_f(e.get('today_pnl')))}.")
