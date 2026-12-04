"""Epic 9, the recorder's pull on the internal bot API (throwaway Postgres): the recorder token (CLI, hashed,
rotation, revoke), its scope (only GET /internal/recorder/channels; bot, worker and supervisor tokens refused there,
the recorder token refused everywhere else), the payload (onboarding recorded, archived left out, nudge settings,
ETag), and the list the recorder would use equal to the Channels export and, after an import, to config.yaml."""
import hashlib
import os

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_botapi import auth, issue, status_body

from app import cli
from app import clock as app_clock
from app.botapi import tokens
from app.botapi.app import create_internal_app
from app.channels.seed import import_channels
from app.models import Channel, PoAccount, RecorderToken
from app.settings import get_settings
from authkit import make_user, sign_in
from conftest import make_settings
from recorder.bs import dashboard as rec_dashboard
from recorder.bs import store as rec_store

REC = "/internal/recorder/channels"
BOT = "/internal/bot/accounts"
SUP = "/internal/bot/supervisor/accounts"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
RECORDER_YAML = os.path.join(REPO, "recorder", "config.yaml")


@pytest.fixture(autouse=True)
def no_leftover_tokens(auth_app):
    """auth_app empties the user tables only; these single-row token tables are emptied here, before and after, so
    other files (the supervisor CLI test) still see a first token as created."""
    def wipe():
        with auth_app.state.sessionmaker() as db:
            db.execute(text("DELETE FROM recorder_tokens"))
            db.execute(text("DELETE FROM supervisor_tokens"))
            db.commit()
    wipe()
    yield
    wipe()


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    return {"owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec))}


@pytest.fixture
def internal(auth_app, tmp_path, po_db, signals_db, auth_db_url):
    app = create_internal_app(make_settings(tmp_path, po_db, signals_db, database_url=auth_db_url))
    yield TestClient(app)
    app.state.db.engine.dispose()


def recorder_token(app):
    with app.state.sessionmaker() as db:
        return tokens.issue_recorder(db)[0]


def add_channel(app, peer, label, status, **kw):
    with app.state.sessionmaker() as db:
        ch = Channel(peer=peer, chat_id=peer.lstrip("-").removeprefix("100") if peer.lstrip("-").isdigit() else None,
                     label=label, status=status, created_at=app_clock.now(), **kw)
        db.add(ch)
        db.commit()
        return ch.id


def demo_account(app, user_id):
    with app.state.sessionmaker() as db:
        a = PoAccount(user_id=user_id, label="Demo", kind="demo", enabled=True, endpoints={"urls": []},
                      created_at=app_clock.now())
        db.add(a)
        db.commit()
        return a.id


def test_cli_recorder_token_is_printed_once_hashed_rotated_and_revoked(auth_app, auth_db_url, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", auth_db_url)
    get_settings.cache_clear()
    try:
        assert cli.main(["recorder-token"]) == 0
        out = capsys.readouterr()
        tok = out.out.strip()
        assert out.out == tok + "\n" and tok.startswith("bsr_") and tok not in out.err and "created" in out.err
        assert cli.main(["recorder-token"]) == 0
        out = capsys.readouterr()
        tok2 = out.out.strip()
        assert "rotated" in out.err
        with auth_app.state.sessionmaker() as db:
            assert [r.token_hash for r in db.scalars(select(RecorderToken))] == \
                [hashlib.sha256(tok2.encode()).hexdigest()]
        assert cli.main(["recorder-token", "--revoke"]) == 0
        assert "revoked" in capsys.readouterr().err
        assert cli.main(["recorder-token", "--revoke"]) == 0
        assert "no recorder token" in capsys.readouterr().err
    finally:
        get_settings.cache_clear()
    with auth_app.state.sessionmaker() as db:
        rows = db.execute(text("SELECT action, detail FROM audit_log WHERE action LIKE 'recorder_token%' ORDER BY id"))\
            .all()
    assert [a for a, _ in rows] == ["recorder_token_created", "recorder_token_rotated", "recorder_token_revoked"]
    assert tok not in str(rows) and tok2 not in str(rows)


def test_recorder_token_scope(auth_app, people, internal):
    oid, _, _ = people["owner"]
    acc = demo_account(auth_app, oid)
    add_channel(auth_app, "-1001940077808", "Magic Trader", "recording")
    rec = recorder_token(auth_app)
    assert internal.get(REC, headers=auth(rec)).status_code == 200
    # nothing else on the bot API answers to it
    for path in (f"{BOT}/{acc}/config", f"{BOT}/{acc}/session", SUP):
        assert internal.get(path, headers=auth(rec)).status_code == 401, path
    assert internal.post(f"{BOT}/{acc}/status", headers=auth(rec), json=status_body()).status_code == 401
    assert internal.post(f"{SUP}/{acc}/worker-token", headers=auth(rec)).status_code == 401
    # and no other token reads the recorder list
    with auth_app.state.sessionmaker() as db:
        sup = tokens.issue_supervisor(db)[0]
    assert internal.get(REC, headers=auth(issue(auth_app, acc))).status_code == 401
    assert internal.get(REC, headers=auth(sup)).status_code == 401
    assert internal.get(REC).status_code == 401
    assert internal.get(REC, headers={"Authorization": "Basic x"}).status_code == 401
    assert internal.get(REC, headers=auth("bsr_wrong")).status_code == 401
    with auth_app.state.sessionmaker() as db:
        tokens.revoke_recorder(db)
    assert internal.get(REC, headers=auth(rec)).status_code == 401


def test_public_app_does_not_serve_the_recorder_route(auth_app, people):
    _, _, owner = people["owner"]
    rec = recorder_token(auth_app)
    assert owner.get(REC, headers=auth(rec)).status_code == 404


def test_payload_onboarding_in_archived_out_nudge_and_etag(auth_app, people, internal):
    add_channel(auth_app, "-1001940077808", "Magic Trader", "recording", tz="UTC-3", max_mg=2,
                unmarked_otc="weekend")
    add_channel(auth_app, "-1009999999999", "New source", "onboarding")
    add_channel(auth_app, "-1001111111111", "Old source", "archived")
    bot = add_channel(auth_app, "1385109737", "PocketSignals", "recording", format="po_signal_bot",
                      incoming_only=True, max_mg=0,
                      nudge={"enabled": True, "command": "/start", "quiet_min": 60, "min_gap_min": 60})
    rec = recorder_token(auth_app)
    r = internal.get(REC, headers=auth(rec))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    labels = {c["label"]: c["status"] for c in body["channels"]}
    assert labels == {"Magic Trader": "recording", "New source": "onboarding", "PocketSignals": "recording"}
    ps = [c for c in body["channels"] if c["label"] == "PocketSignals"][0]
    assert ps["nudge"] == {"command": "/start", "quiet_min": 60, "min_gap_min": 60} and ps["incoming_only"] is True
    etag = r.headers["etag"]
    assert etag == f'"{body["version"]}"'
    assert internal.get(REC, headers={**auth(rec), "If-None-Match": etag}).status_code == 304
    # a nudge change is a new version
    with auth_app.state.sessionmaker() as db:
        ch = db.get(Channel, bot)
        ch.nudge = {"enabled": True, "command": "/start", "quiet_min": 90, "min_gap_min": 60}
        db.commit()
    r2 = internal.get(REC, headers={**auth(rec), "If-None-Match": etag})
    assert r2.status_code == 200 and r2.json()["version"] != body["version"]
    # the recorder accepts it and records the onboarding channel, never the archived one
    _, entries = rec_dashboard.parse_channels(r2.json())
    assert [e["label"] for e in entries] == ["Magic Trader", "New source", "PocketSignals"]


def test_recorder_list_equals_the_export_and_config_yaml(auth_app, people, internal, tmp_path):
    """Import the repo's recorder config.yaml (Epic 4), add an onboarding and an archived channel: the list the
    recorder takes from the bot API equals the export's recorder_yaml exactly, and the channels it reads from it
    equal what file mode reads from config.yaml plus the onboarding one."""
    oid, _, owner = people["owner"]
    demo_account(auth_app, oid)
    with auth_app.state.sessionmaker() as db:
        import_channels(db, RECORDER_YAML)
    add_channel(auth_app, "-1009999999999", "New source", "onboarding", tz="UTC+1")
    add_channel(auth_app, "-1001111111111", "Old source", "archived")
    rec = recorder_token(auth_app)
    _, entries = rec_dashboard.parse_channels(internal.get(REC, headers=auth(rec)).json())
    export = yaml.safe_load(owner.get("/api/channels/export").json()["recorder_yaml"])["channels"]
    assert entries == export
    with open(RECORDER_YAML) as f:
        file_cfg = yaml.safe_load(f)
    from_dashboard = rec_store.channels({**file_cfg, "channels": entries})
    from_file = rec_store.channels(file_cfg)
    assert from_dashboard[:len(from_file)] == from_file
    assert [c["label"] for c in from_dashboard[len(from_file):]] == ["New source"]
