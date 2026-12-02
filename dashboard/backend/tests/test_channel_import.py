"""`python -m app.cli import-channels` against COPIES of the repo's recorder/config.yaml and a po-demo config.json
(never the live /opt files): it imports the 5 live channels as ready, is idempotent, switches the bot's channels on
for the owner's PO account, and the export gives back the recorder's channel block unchanged."""
import json
import os
import shutil
import sys

import pytest
import yaml
from sqlalchemy import select

from app import cli
from app import clock as app_clock
from app.channels.seed import import_channels
from app.models import AccountChannel, AuditLog, Channel, PoAccount
from app.settings import get_settings
from authkit import make_user, sign_in
from po_demo.config import normalize_channels

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
LIVE = {  # what the recorder reads today (chat_id: label, peer, tz, format)
    "3669697680": ("Evelyn TYL Private", "-1003669697680", "UTC-4", "generic"),
    "1940077808": ("Magic Trader", "-1001940077808", "UTC-3", "custom"),
    "3180705668": ("Evelyn Smart Trades", "-1003180705668", "UTC-4", "generic"),
    "2074799242": ("Lorenzo Free", "-1002074799242", "UTC+0", "generic"),
    "1385109737": ("PocketSignals", "1385109737", "UTC+0", "po_signal_bot"),
}
BOT_TRADES = {"1385109737": "PocketSignals", "1940077808": "Magic Trader"}


@pytest.fixture
def files(tmp_path):
    rec = tmp_path / "config.yaml"
    shutil.copy(os.path.join(REPO, "recorder", "config.yaml"), rec)
    po = tmp_path / "config.json"
    po.write_text(json.dumps({"channels": BOT_TRADES, "exposure_cap": 100000}))
    return str(rec), str(po)


def owner_with_account(app, accounts=1):
    oid, sec = make_user(app, "owner@x.io", role="owner")
    ids = []
    with app.state.sessionmaker() as db:
        for i in range(accounts):
            a = PoAccount(user_id=oid, label=f"Snad demo {i}", kind="demo", endpoints={"urls": []},
                          created_at=app_clock.now())
            db.add(a)
            db.flush()
            ids.append(a.id)
        db.commit()
    return oid, sec, ids


def snapshot(app):
    with app.state.sessionmaker() as db:
        chans = {c.chat_id: (c.label, c.peer, c.tz, c.format, c.status, c.max_mg, c.unmarked_otc, c.incoming_only,
                             c.nudge, tuple(c.templates)) for c in db.scalars(select(Channel))}
        links = {(a, c) for a, c in db.execute(select(AccountChannel.account_id, AccountChannel.channel_id))}
    return chans, links


def test_import_matches_the_five_live_channels_and_is_idempotent(auth_app, files):
    rec, po = files
    oid, _, (acc,) = owner_with_account(auth_app)
    with auth_app.state.sessionmaker() as db:
        rep = import_channels(db, rec, po)
    assert sorted(rep.added) == sorted(v[0] for v in LIVE.values()) and rep.kept == []
    assert sorted(rep.trading_added) == ["Magic Trader", "PocketSignals"] and rep.warnings == []
    chans, links = snapshot(auth_app)
    assert {k: v[:4] for k, v in chans.items()} == LIVE
    assert {v[4] for v in chans.values()} == {"recording"}
    magic, pocket = chans["1940077808"], chans["1385109737"]
    assert (magic[5], magic[6], len(magic[9])) == (2, "weekend", 1)
    assert pocket[7] is True and pocket[8] == {"enabled": True, "command": "/start", "quiet_min": 60,
                                                "min_gap_min": 60}
    with auth_app.state.sessionmaker() as db:
        traded = set(db.scalars(select(Channel.chat_id).join(AccountChannel, AccountChannel.channel_id == Channel.id)
                                .where(AccountChannel.account_id == acc)))
        assert traded == set(BOT_TRADES)
        assert [a.action for a in db.scalars(select(AuditLog).where(AuditLog.action == "channels_imported"))] == [
            "channels_imported"]
    with auth_app.state.sessionmaker() as db:
        again = import_channels(db, rec, po)
    assert again.added == [] and sorted(again.kept) == sorted(v[0] for v in LIVE.values())
    assert again.trading_added == [] and sorted(again.trading_kept) == ["Magic Trader", "PocketSignals"]
    assert snapshot(auth_app) == (chans, links)
    with auth_app.state.sessionmaker() as db:
        assert len(db.scalars(select(AuditLog).where(AuditLog.action == "channels_imported")).all()) == 1


def test_import_keeps_dashboard_edits(auth_app, files):
    rec, _ = files
    owner_with_account(auth_app, accounts=0)
    with auth_app.state.sessionmaker() as db:
        import_channels(db, rec)
        db.execute(Channel.__table__.update().where(Channel.chat_id == "2074799242").values(label="Lorenzo (renamed)",
                                                                                              status="archived"))
        db.commit()
    with auth_app.state.sessionmaker() as db:
        import_channels(db, rec)
        assert db.scalar(select(Channel.status).where(Channel.chat_id == "2074799242")) == "archived"
        assert db.scalar(select(Channel.label).where(Channel.chat_id == "2074799242")) == "Lorenzo (renamed)"


def test_import_needs_an_owner_and_a_clear_account(auth_app, files):
    rec, po = files
    with auth_app.state.sessionmaker() as db, pytest.raises(SystemExit, match="owner"):
        import_channels(db, rec, po)
    _, _, ids = owner_with_account(auth_app, accounts=2)
    with auth_app.state.sessionmaker() as db, pytest.raises(SystemExit, match="--account-id"):
        import_channels(db, rec, po)
    with auth_app.state.sessionmaker() as db:
        assert db.scalars(select(Channel)).all() == []   # nothing half-written
        rep = import_channels(db, rec, po, account_id=ids[1])
    assert rep.account == f"Snad demo 1 (id {ids[1]})"
    with auth_app.state.sessionmaker() as db, pytest.raises(SystemExit, match="no PO account"):
        import_channels(db, rec, po, account_id=9999)


def test_import_refuses_a_broken_file(auth_app, tmp_path):
    owner_with_account(auth_app)
    bad = tmp_path / "bad.yaml"
    bad.write_text("channels:\n  - label: no id\n")
    with auth_app.state.sessionmaker() as db, pytest.raises(SystemExit, match="Cannot import"):
        import_channels(db, str(bad))
    with auth_app.state.sessionmaker() as db, pytest.raises(SystemExit, match="Cannot import"):
        import_channels(db, str(tmp_path / "missing.yaml"))


def test_cli_command(auth_app, auth_db_url, files, monkeypatch, capsys):
    rec, po = files
    owner_with_account(auth_app)
    monkeypatch.setenv("DATABASE_URL", auth_db_url)
    get_settings.cache_clear()
    try:
        assert cli.main(["import-channels", "--recorder-config", rec, "--po-config", po]) == 0
        assert "channels added: 5" in capsys.readouterr().err
        assert cli.main(["import-channels", "--recorder-config", rec, "--po-config", po]) == 0
        assert "channels added: 0" in capsys.readouterr().err
    finally:
        get_settings.cache_clear()


def test_export_round_trip_equals_recorder_config(auth_app, files, clock):
    """Export of the imported channels gives back recorder/config.yaml's channel block, field for field, and the
    recorder's own `channels()` reads both the same; the po-demo block is what config.json holds today."""
    rec, po = files
    oid, sec, (acc,) = owner_with_account(auth_app)
    with auth_app.state.sessionmaker() as db:
        import_channels(db, rec, po)
    owner = sign_in(auth_app, clock, "owner@x.io", sec)
    out = owner.get("/api/channels/export").json()
    exported = yaml.safe_load(out["recorder_yaml"])
    cfg = yaml.safe_load(open(rec))
    assert exported["channels"] == cfg["channels"]
    assert out["warnings"] == []
    sys.path.insert(0, os.path.join(REPO, "recorder"))
    try:
        from bs.store import channels as rec_channels
    finally:
        sys.path.remove(os.path.join(REPO, "recorder"))
    assert rec_channels({**cfg, "channels": exported["channels"]}) == rec_channels(cfg)
    (po_out,) = out["po_demo"]
    assert po_out["account_id"] == acc and po_out["channels"] == BOT_TRADES
    assert normalize_channels(json.loads(po_out["config_json"])["channels"]) == BOT_TRADES
