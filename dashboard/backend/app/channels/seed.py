"""One-off, idempotent import of the channels the recorder and the demo bot read today (Epic 4.6).

`python -m app.cli import-channels --recorder-config <config.yaml> [--po-config <config.json>] [--account-id N]`

Every recorder channel not yet in the dashboard is added as ready (`recording`): these are live sources that have
been recorded for weeks, so they skip onboarding. Channels already present (same peer or bare id) are left exactly as
they are, so a second run changes nothing. With --po-config, the channels in its `channels` map are switched on for
the owner's PO account (the only one, or --account-id); switches are only added, never removed.
Reads the given files only; run it on copies, never on the live /opt files.
"""
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..auth.core import audit
from ..models import AccountChannel, Channel, PoAccount, User
from . import fields, recorder_config


@dataclass
class ImportReport:
    added: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    trading_added: list[str] = field(default_factory=list)
    trading_kept: list[str] = field(default_factory=list)
    account: str | None = None
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"channels added: {len(self.added)} {self.added}", f"channels already there: {len(self.kept)} "
               f"{self.kept}"]
        if self.account:
            out.append(f"account {self.account}: trading switched on for {self.trading_added}, already on for "
                       f"{self.trading_kept}")
        out += [f"warning: {w}" for w in self.warnings]
        return out


def _find(db: Session, peer: str, chat_id: str | None) -> Channel | None:
    cond = Channel.peer == peer if chat_id is None else (Channel.peer == peer) | (Channel.chat_id == chat_id)
    return db.scalar(select(Channel).where(cond))


def _owner_account(db: Session, owner: User, account_id: int | None) -> PoAccount:
    q = select(PoAccount).where(PoAccount.user_id == owner.id)
    if account_id is not None:
        a = db.scalar(q.where(PoAccount.id == account_id))
        if a is None:
            raise SystemExit(f"The owner has no PO account with id {account_id}.")
        return a
    accounts = list(db.scalars(q.order_by(PoAccount.id)))
    if len(accounts) != 1:
        raise SystemExit(f"The owner has {len(accounts)} PO accounts; pick one with --account-id.")
    return accounts[0]


def import_channels(db: Session, recorder_path: str, po_path: str | None = None,
                    account_id: int | None = None) -> ImportReport:
    """Commits on success. Raises SystemExit (nothing written) on a bad file or a missing owner/account."""
    owner = db.scalar(select(User).where(User.role == "owner"))
    if owner is None:
        raise SystemExit("Create the owner first (create-owner).")
    try:
        entries, parser = recorder_config.read_recorder_config(recorder_path)
        rows = [recorder_config.from_recorder(e, str(parser.get("default_tz") or "UTC+0")) for e in entries]
        po_channels = recorder_config.read_po_channels(po_path) if po_path else None
    except (OSError, ValueError) as e:
        raise SystemExit(f"Cannot import: {e}") from None
    rep = ImportReport()
    now = clock.now()
    for r in rows:
        ch = _find(db, r["peer"], r["chat_id"])
        if ch is not None:
            rep.kept.append(ch.label)
            continue
        ch = Channel(**r, status="recording", created_at=now, ready_at=now, ready_by=owner.id)
        db.add(ch)
        db.flush()
        rep.added.append(ch.label)
    if po_channels is not None:
        a = _owner_account(db, owner, account_id)
        rep.account = f"{a.label} (id {a.id})"
        for bare, label in po_channels.items():
            ch = _find(db, fields.parse_target(bare).peer, bare)
            if ch is None or ch.status != "recording" or ch.chat_id is None:
                rep.warnings.append(f"{label} ({bare}) from the po-demo config is not a ready channel; not switched on")
                continue
            if db.get(AccountChannel, (a.id, ch.id)) is not None:
                rep.trading_kept.append(ch.label)
                continue
            db.add(AccountChannel(account_id=a.id, channel_id=ch.id, created_at=now))
            rep.trading_added.append(ch.label)
    if rep.added or rep.trading_added:
        audit(db, "channels_imported", None, owner.id, via="cli", added=rep.added, trading_added=rep.trading_added,
              account=rep.account)
    db.commit()
    return rep
