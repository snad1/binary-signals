"""/api/money: money and Martingale settings per PO account (Epic 5).

Scoped with `owned()` like the accounts themselves: a user reaches only their own accounts (another id answers
404), the owner reaches all. Every save appends a version (full value set, who, when, changed keys); the newest
version is what new ladders will use once the bot reads the dashboard (Epic 8); running ladders finish on the
settings they started with. DEMO accounts save with a normal session; REAL accounts need step-up 2FA, and a change
that raises risk also needs the account label typed again. Until Epic 8 the bot keeps reading its config.json.
"""
import json

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from ..accounts import tournament as tour
from ..auth.core import AuthError, audit
from ..auth.deps import DB, ClientInfo, UserAuth, check_recent_2fa, owned
from ..channels.routes import account_channel_map
from ..models import MoneySettings, PoAccount, User
from . import preview as pv
from . import rules, store
from .schemas import (
    AccountInfo,
    ExportAccount,
    ExportOut,
    MetaOut,
    MoneyOut,
    MoneyValues,
    PreviewIn,
    PreviewOut,
    SaveIn,
    VersionOut,
)

router = APIRouter(prefix="/api/money", tags=["money"])


def _load(db: Session, account_id: int, user: User, lock: bool = False) -> tuple[PoAccount, str]:
    """The account and its user's email, or 404 (also for someone else's account, so ids reveal nothing)."""
    q = owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id)
              .where(PoAccount.id == account_id), PoAccount, user)
    row = db.execute(q.with_for_update(of=PoAccount) if lock else q).first()
    if row is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    return row[0], row[1]


def _info(a: PoAccount, email: str) -> AccountInfo:
    return AccountInfo(id=a.id, label=a.label, kind=a.kind, enabled=a.enabled, user_id=a.user_id, user_email=email,
                       balance=a.last_test_balance if a.last_test_ok else None,
                       balance_at=a.last_test_at if a.last_test_ok else None)


def _email(db: Session, user_id: int | None) -> str | None:
    return db.scalar(select(User.email).where(User.id == user_id)) if user_id is not None else None


def _out(db: Session, a: PoAccount, email: str) -> MoneyOut:
    row = store.latest(db, a.id)
    return MoneyOut(account=_info(a, email), version=row.version if row else 0, values=store.current_values(row),
                    is_default=row is None, saved_at=row.created_at if row else None,
                    saved_by=_email(db, row.created_by) if row else None, source=row.source if row else None)


def _checked(values: MoneyValues) -> tuple[dict, dict[str, str]]:
    raw = values.model_dump()
    errors = rules.validate(raw)
    return (raw if errors else rules.normalize(raw)), errors


@router.get("/meta", response_model=MetaOut)
def meta(auth: UserAuth) -> MetaOut:
    return MetaOut(defaults=rules.defaults(), labels=rules.LABELS, expiries=list(rules.EXPIRIES),
                   max_levels=rules.MAX_LEVELS, min_stake=rules.MIN_STAKE, max_hold_h=rules.MAX_HOLD_H,
                   caps=list(rules.CAPS), cost_table_payouts=list(pv.COST_TABLE_PAYOUTS), slider=list(pv.SLIDER),
                   off_value=rules.OFF_VALUE)


@router.get("/export", response_model=ExportOut)
def export(auth: UserAuth, db: DB) -> ExportOut:
    """Per account (the caller's; the owner: all), the po-demo config.json its settings and channels WOULD give,
    and which of those keys the running bot reads from config.json today. Writes nothing."""
    rows = db.execute(owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id), PoAccount,
                            auth.user).order_by(User.email, PoAccount.id)).all()
    out = []
    for a, email in rows:
        last = store.latest(db, a.id)
        values = store.current_values(last)
        po_cfg = rules.to_po_config(values)
        reads, ignores = rules.bot_reads_today(po_cfg)
        extra = {k: values[k] for k in ("daily_loss_stop", "daily_profit_target")}
        full = {"channels": account_channel_map(db, a.id), **po_cfg}
        out.append(ExportAccount(account_id=a.id, account_label=a.label, kind=a.kind, user_email=email,
                                 version=last.version if last else 0, values=values, po_config=po_cfg,
                                 bot_reads_today=reads, bot_ignores_today=ignores, dashboard_only=extra,
                                 config_json=json.dumps(full, indent=2, ensure_ascii=False)))
    return ExportOut(accounts=out)


@router.get("/{account_id}", response_model=MoneyOut)
def get_settings(account_id: int, auth: UserAuth, db: DB) -> MoneyOut:
    a, email = _load(db, account_id, auth.user)
    return _out(db, a, email)


@router.get("/{account_id}/history", response_model=list[VersionOut])
def history(account_id: int, auth: UserAuth, db: DB, limit: int = Query(100, ge=1, le=500),
            before: int | None = Query(None, ge=1)) -> list[VersionOut]:
    """Saved versions, newest first, `limit` at a time; page with `before=<smallest version seen>`."""
    a, _ = _load(db, account_id, auth.user)
    by = aliased(User)
    q = (select(MoneySettings, by.email).outerjoin(by, by.id == MoneySettings.created_by)
         .where(MoneySettings.account_id == a.id))
    if before is not None:
        q = q.where(MoneySettings.version < before)
    rows = db.execute(q.order_by(MoneySettings.version.desc()).limit(limit)).all()
    return [VersionOut(version=r.version, values=store.current_values(r), changed=list(r.changed), source=r.source,
                       created_at=r.created_at, created_by=email) for r, email in rows]


@router.post("/{account_id}/preview", response_model=PreviewOut)
def preview(account_id: int, body: PreviewIn, auth: UserAuth, db: DB) -> PreviewOut:
    """Validation, stake preview (po_demo.mg) and the diff against the saved set, for unsaved form values."""
    a, _ = _load(db, account_id, auth.user)
    new, errors = _checked(body.values)
    old = store.current_values(store.latest(db, a.id))
    if errors:
        return PreviewOut(errors=errors, preview=None, diff=[], risk_raising=[], needs_step_up=False,
                          needs_confirm=False)
    changes = rules.diff(old, new)
    risky = [d["key"] for d in changes if d["raises_risk"]]
    balance = a.last_test_balance if a.last_test_ok else None
    guarded = a.kind != "demo"
    return PreviewOut(errors=tour.money_errors(db, a, new), preview=pv.preview(new, body.payout_pct, balance),
                      diff=changes, risk_raising=risky, needs_step_up=guarded and bool(changes),
                      needs_confirm=guarded and bool(risky))


@router.put("/{account_id}", response_model=MoneyOut)
def save(account_id: int, body: SaveIn, auth: UserAuth, db: DB, client: ClientInfo) -> MoneyOut:
    """Appends a version. REAL and TOURNAMENT: step-up 2FA; a risk-raising change also needs `confirm` equal to the
    account label. A tournament set must also keep the cost cap on and within the start balance, and the base stake
    within the max stake per order. `expected_version` must be the current version (409 `stale` otherwise), so two
    open forms cannot overwrite each other silently. Saving the same values again changes nothing."""
    a, email = _load(db, account_id, auth.user, lock=True)
    new, errors = _checked(body.values)
    if not errors:
        errors = tour.money_errors(db, a, new)
    if errors:
        msg = " ".join(f"{rules.LABELS[k]}: {m}" for k, m in errors.items())
        raise AuthError(400, "invalid_settings", msg)
    last = store.latest(db, a.id)
    if body.expected_version != (last.version if last else 0):
        raise AuthError(409, "stale", "These settings were changed since you opened them. Reload and try again.")
    old = store.current_values(last)
    changes = rules.diff(old, new)
    if not changes:
        return _out(db, a, email)
    risky = [d["key"] for d in changes if d["raises_risk"]]
    if a.kind != "demo":
        check_recent_2fa(auth)
        if risky and (body.confirm or "").strip() != a.label:
            what = "a REAL" if a.kind == "real" else "a tournament"
            raise AuthError(400, "confirmation_mismatch",
                            f"This change raises the risk on {what} account: type the account name exactly to save it.")
    row = store.add_version(db, a.id, old, new, auth.user.id, "dashboard")
    audit(db, "money_settings_saved", client, auth.user.id, account=a.id, kind=a.kind, account_user=a.user_id,
          version=row.version, changed=row.changed, risk_raising=risky,
          before={d["key"]: d["old"] for d in changes}, after={d["key"]: d["new"] for d in changes})
    db.commit()
    return _out(db, a, email)
