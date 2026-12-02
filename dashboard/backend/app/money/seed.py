"""Import of the live demo bot's money settings into one PO account (Epic 5.6).

`python -m app.cli import-money-settings --po-config <copy of config.json> --account-id N`

The values are what the bot actually runs with that file: po_demo's defaults, then the bot's own
Settings.apply(). Caps at or above rules.OFF_VALUE (the live file's "off") become off. When the result equals the
account's current settings nothing is written, so a second run changes nothing. Reads only the given file; run it on
a copy, never on the live /opt file.
"""
import json
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.core import audit
from ..models import PoAccount, User
from . import rules, store


@dataclass
class MoneyImport:
    account: str
    version: int
    written: bool
    changed: list[str]
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        head = (f"account {self.account}: saved as version {self.version}, changed from the defaults or the last "
                f"version: {self.changed}" if self.written
                else f"account {self.account}: already equal to the file (version {self.version}); nothing written")
        return [head] + [f"warning: {w}" for w in self.warnings]


def import_money_settings(db: Session, po_path: str, account_id: int) -> MoneyImport:
    """Commits on success. Raises SystemExit (nothing written) on a bad file, a missing account or invalid values."""
    try:
        with open(po_path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit(f"Cannot import: {e}") from None
    if not isinstance(cfg, dict):
        raise SystemExit("Cannot import: the file is not a JSON object.")
    a = db.scalar(select(PoAccount).where(PoAccount.id == account_id).with_for_update())
    if a is None:
        raise SystemExit(f"No PO account with id {account_id}.")
    try:
        values, warnings = rules.from_po_config(cfg)
    except (TypeError, ValueError) as e:
        raise SystemExit(f"Cannot import: {e}") from None
    errors = rules.validate(values)
    if errors:
        raise SystemExit("Cannot import: " + " ".join(f"{rules.LABELS[k]}: {m}" for k, m in errors.items()))
    new = rules.normalize(values)
    last = store.latest(db, a.id)
    old = store.current_values(last)
    label = f"{a.label} (id {a.id})"
    if last is not None and not rules.diff(old, new):
        return MoneyImport(account=label, version=last.version, written=False, changed=[], warnings=warnings)
    owner = db.scalar(select(User.id).where(User.role == "owner"))
    row = store.add_version(db, a.id, old, new, None, "import")
    audit(db, "money_settings_imported", None, owner, via="cli", account=a.id, kind=a.kind, account_user=a.user_id,
          version=row.version, changed=row.changed, values=new)
    db.commit()
    return MoneyImport(account=label, version=row.version, written=True, changed=list(row.changed),
                       warnings=warnings)
