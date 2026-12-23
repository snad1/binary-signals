"""Epic 8 phase B on the throwaway Postgres: the supervisor token (CLI, scope), worker tokens (demo, switched on,
with a session; REAL refused; rotation), the session endpoint (own account only, enabled DEMO only, no-store,
audited without the frame, refused while another account's bot is connected on the same session), daily figures in
the status, and per-account Live and Overview figures scoped to the caller (the owner sees all, a user only their
own)."""
import hashlib
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_botapi import auth, issue, status_body

from app import cli
from app import clock as app_clock
from app.accounts import frames
from app.botapi import tokens
from app.botapi.app import create_internal_app
from app.models import PoAccount, SupervisorToken, WorkerToken
from app.settings import get_settings
from authkit import make_user, sign_in
from conftest import T0, make_settings
from fake_po import DEMO_FRAME, DEMO_FRAME_2, REAL_FRAME, SECRETS
from po_demo.store import Store

BOT = "/internal/bot/accounts"
SUP = "/internal/bot/supervisor/accounts"


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    aid, asec = make_user(auth_app, "alice@x.io")
    bid, bsec = make_user(auth_app, "bob@x.io")
    return {"owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec)),
            "alice": (aid, asec, sign_in(auth_app, clock, "alice@x.io", asec)),
            "bob": (bid, bsec, sign_in(auth_app, clock, "bob@x.io", bsec))}


@pytest.fixture
def internal(auth_app, tmp_path, po_db, signals_db, auth_db_url):
    app = create_internal_app(make_settings(tmp_path, po_db, signals_db, database_url=auth_db_url))
    yield TestClient(app)
    app.state.db.engine.dispose()


def account(app, user_id, label="Demo", kind="demo", enabled=True, frame=DEMO_FRAME):
    """A PO account with its session encrypted the way the PO accounts page stores it."""
    with app.state.sessionmaker() as db:
        a = PoAccount(user_id=user_id, label=label, kind=kind, enabled=enabled, endpoints={"urls": []},
                      created_at=app_clock.now())
        if frame:
            a.session_enc = app.state.po_box.encrypt(frame)
            a.session_fingerprint = frames.fingerprint(frame)
        db.add(a)
        db.commit()
        return a.id


def supervisor_token(app):
    with app.state.sessionmaker() as db:
        return tokens.issue_supervisor(db)[0]


def audit(app, like):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, detail FROM audit_log WHERE action LIKE :l ORDER BY id"),
                          {"l": like}).all()


# ---------- supervisor token ----------

def test_cli_supervisor_token_is_printed_once_hashed_rotated_and_revoked(auth_app, auth_db_url, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", auth_db_url)
    get_settings.cache_clear()
    try:
        assert cli.main(["supervisor-token"]) == 0
        out = capsys.readouterr()
        tok = out.out.strip()
        assert out.out == tok + "\n" and tok.startswith("bss_") and tok not in out.err and "created" in out.err
        assert cli.main(["supervisor-token"]) == 0
        tok2 = capsys.readouterr().out.strip()
        with auth_app.state.sessionmaker() as db:
            assert [r.token_hash for r in db.scalars(select(SupervisorToken))] == \
                [hashlib.sha256(tok2.encode()).hexdigest()]
        assert cli.main(["supervisor-token", "--revoke"]) == 0
        assert "revoked" in capsys.readouterr().err
    finally:
        get_settings.cache_clear()
    acts = [a for a, _ in audit(auth_app, "supervisor_token%")]
    assert acts == ["supervisor_token_created", "supervisor_token_rotated", "supervisor_token_revoked"]
    dump = " ".join(str(d) for _, d in audit(auth_app, "%"))
    assert tok not in dump and tok2 not in dump


def test_supervisor_lists_accounts_with_fingerprints_only(auth_app, people, internal):
    oid, _, _ = people["owner"]
    aid, _, _ = people["alice"]
    a = account(auth_app, oid, "Snad demo")
    b = account(auth_app, aid, "Alice demo", frame=DEMO_FRAME_2, enabled=False)
    r_ = account(auth_app, oid, "Real", kind="real", frame=REAL_FRAME)
    n = account(auth_app, aid, "No session", frame=None)
    sup = supervisor_token(auth_app)
    r = internal.get(SUP, headers=auth(sup))
    assert r.status_code == 200
    rows = {x["id"]: x for x in r.json()["accounts"]}
    assert rows[a] == {"id": a, "kind": "demo", "enabled": True, "has_session": True,
                       "session_fingerprint": frames.fingerprint(DEMO_FRAME), "real_trading": False}
    assert (rows[b]["enabled"], rows[r_]["kind"], rows[n]["has_session"], rows[n]["session_fingerprint"]) == \
        (False, "real", False, None)
    assert not any(s in r.text for s in SECRETS) and "Snad demo" not in r.text and "alice@x.io" not in r.text
    # no token, a bot token or a wrong one: refused
    assert internal.get(SUP).status_code == 401
    assert internal.get(SUP, headers=auth(issue(auth_app, a))).status_code == 401
    assert internal.get(SUP, headers=auth("bss_wrong")).status_code == 401
    # the supervisor token reaches nothing but its own routes
    for path in (f"{BOT}/{a}/config", f"{BOT}/{a}/session"):
        assert internal.get(path, headers=auth(sup)).status_code == 401
    assert internal.post(f"{BOT}/{a}/status", headers=auth(sup), json=status_body()).status_code == 401


def test_worker_tokens_only_for_switched_on_demo_accounts_with_a_session(auth_app, people, internal):
    oid, _, _ = people["owner"]
    a = account(auth_app, oid)
    off = account(auth_app, oid, "Off", enabled=False, frame=DEMO_FRAME_2)
    real = account(auth_app, oid, "Real", kind="real", frame=REAL_FRAME)
    bare = account(auth_app, oid, "Bare", frame=None)
    sup = supervisor_token(auth_app)
    expected = {off: (409, "disabled"), real: (403, "real_refused"), bare: (409, "no_session"),
                9999: (404, "not_found")}
    for acc, (code, why) in expected.items():
        r = internal.post(f"{SUP}/{acc}/worker-token", headers=auth(sup))
        assert (r.status_code, r.json()["code"]) == (code, why), acc
    r = internal.post(f"{SUP}/{a}/worker-token", headers=auth(sup))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    w1 = r.json()["token"]
    assert w1.startswith("bsw_")
    assert internal.get(f"{BOT}/{a}/config", headers=auth(w1)).status_code == 200
    assert internal.post(f"{BOT}/{a}/status", headers=auth(w1), json=status_body()).status_code == 200
    w2 = internal.post(f"{SUP}/{a}/worker-token", headers=auth(sup)).json()["token"]
    assert internal.get(f"{BOT}/{a}/config", headers=auth(w1)).status_code == 401
    assert internal.get(f"{BOT}/{a}/config", headers=auth(w2)).status_code == 200
    with auth_app.state.sessionmaker() as db:
        rows = db.scalars(select(WorkerToken)).all()
        assert [(x.account_id, x.token_hash) for x in rows] == [(a, hashlib.sha256(w2.encode()).hexdigest())]
    acts = audit(auth_app, "worker_token_issued")
    assert len(acts) == 2 and acts[0][1]["account"] == a and w1 not in str(acts) and w2 not in str(acts)


# ---------- the session endpoint ----------

def test_session_only_for_its_own_account_with_no_store_and_audit(auth_app, people, internal):
    oid, _, _ = people["owner"]
    aid, _, _ = people["alice"]
    a = account(auth_app, oid)
    b = account(auth_app, aid, "Alice demo", frame=DEMO_FRAME_2)
    sup = supervisor_token(auth_app)
    wa = internal.post(f"{SUP}/{a}/worker-token", headers=auth(sup)).json()["token"]
    r = internal.get(f"{BOT}/{a}/session", headers=auth(wa))
    assert r.status_code == 200
    assert r.json() == {"frame": DEMO_FRAME, "fingerprint": frames.fingerprint(DEMO_FRAME)}
    assert r.headers["cache-control"] == "no-store" and r.headers["pragma"] == "no-cache"
    r = internal.get(f"{BOT}/{b}/session", headers=auth(wa))
    assert (r.status_code, r.json()["code"]) == (403, "wrong_account") and DEMO_FRAME_2 not in r.text
    assert internal.get(f"{BOT}/{b}/session").status_code == 401
    # the CLI bot token of an account may fetch it too (session_source "dashboard" for the legacy account)
    tb = issue(auth_app, b)
    assert internal.get(f"{BOT}/{b}/session", headers=auth(tb)).json()["frame"] == DEMO_FRAME_2
    rows = audit(auth_app, "bot_session_fetched")
    assert [(d["account"], d["via"]) for _, d in rows] == [(a, "worker"), (b, "bot")]
    assert not any(s in str(rows) for s in SECRETS)


def test_session_refused_for_real_off_sessionless_and_while_in_use(auth_app, people, internal, clock):
    oid, _, _ = people["owner"]
    real = account(auth_app, oid, "Real", kind="real", frame=REAL_FRAME)
    a = account(auth_app, oid, "A")
    twin = account(auth_app, oid, "Twin")               # the same session as A
    with auth_app.state.sessionmaker() as db:
        toks = {}
        for acc in (real, a, twin):
            toks[acc] = tokens.issue_worker(db, db.get(PoAccount, acc))
        db.commit()
    r = internal.get(f"{BOT}/{real}/session", headers=auth(toks[real]))
    assert (r.status_code, r.json()["code"]) == (403, "real_refused") and "real-sess" not in r.text
    # A's bot reports connected: its twin may not get the same session; A itself still may
    assert internal.post(f"{BOT}/{a}/status", headers=auth(toks[a]), json=status_body()).status_code == 200
    r = internal.get(f"{BOT}/{twin}/session", headers=auth(toks[twin]))
    assert (r.status_code, r.json()["code"]) == (409, "duplicate_session")
    assert internal.get(f"{BOT}/{a}/session", headers=auth(toks[a])).status_code == 200
    clock.advance(minutes=3)                            # A's report is stale now: nobody holds the session
    assert internal.get(f"{BOT}/{twin}/session", headers=auth(toks[twin])).status_code == 200
    with auth_app.state.sessionmaker() as db:
        db.get(PoAccount, a).enabled = False
        db.get(PoAccount, twin).session_enc = None
        db.commit()
    assert internal.get(f"{BOT}/{a}/session", headers=auth(toks[a])).json()["code"] == "disabled"
    assert internal.get(f"{BOT}/{twin}/session", headers=auth(toks[twin])).json()["code"] == "no_session"


def test_session_endpoint_without_the_secret_key_answers_503(auth_app, people, tmp_path, po_db, signals_db,
                                                              auth_db_url):
    oid, _, _ = people["owner"]
    a = account(auth_app, oid)
    s = make_settings(tmp_path, po_db, signals_db, database_url=auth_db_url)
    s.dashboard_secret_key = None
    app = create_internal_app(s)
    try:
        with auth_app.state.sessionmaker() as db:
            tok = tokens.issue_worker(db, db.get(PoAccount, a))
            db.commit()
        c = TestClient(app)
        assert c.get(f"{BOT}/{a}/session", headers=auth(tok)).json()["code"] == "session_unavailable"
        assert c.get(f"{BOT}/{a}/config", headers=auth(tok)).status_code == 200
    finally:
        app.state.db.engine.dispose()


def test_connection_test_refused_while_a_bot_is_connected_on_the_session(auth_app, people, internal):
    oid, _, owner = people["owner"]
    a = account(auth_app, oid)
    twin = account(auth_app, oid, "Twin")
    tok = issue(auth_app, a)
    assert internal.post(f"{BOT}/{a}/status", headers=auth(tok), json=status_body()).status_code == 200
    for acc in (a, twin):
        r = owner.post(f"/api/po-accounts/{acc}/test")
        assert (r.status_code, r.json()["code"]) == (409, "bot_session"), acc


# ---------- status and the Live page per account ----------

def test_daily_figures_and_duplicates_reach_the_live_rows(auth_app, people, internal):
    oid, _, owner = people["owner"]
    a = account(auth_app, oid, "A")
    twin = account(auth_app, oid, "Twin")
    tok = issue(auth_app, a)
    r = owner.put(f"/api/money/{a}", json={"values": {**owner.get(f"/api/money/{a}").json()["values"],
                                                      "daily_loss_stop": 3.0}, "expected_version": 0})
    assert r.status_code == 200, r.text
    body = status_body(state="paused", daily_pnl=-3.18, daily_stop="loss_stop")
    assert internal.post(f"{BOT}/{a}/status", headers=auth(tok), json=body).status_code == 200
    rows = {x["account_id"]: x for x in owner.get("/api/live/accounts").json()}
    bot = rows[a]["bot"]
    assert (bot["daily_pnl"], bot["daily_stop"], bot["daily_loss_stop"], bot["daily_profit_target"]) == \
        (-3.18, "loss_stop", 3.0, None)
    assert (rows[a]["duplicate_of"], rows[twin]["duplicate_of"]) == (None, a)
    bad = internal.post(f"{BOT}/{a}/status", headers=auth(tok), json=status_body(daily_stop="whenever"))
    assert bad.status_code == 422


def _account_db(app, account_id, pnl, owner=None):
    """A worker's database for one account, where the supervisor puts it: <po data>/accounts/<id>/po_demo.db."""
    root = os.path.dirname(app.state.settings.po_demo_db)
    path = os.path.join(root, "accounts", str(account_id), "po_demo.db")
    s = Store(path, account_id=owner or account_id)
    lid = s.new_ladder(signal_id=1, chat_id="a", channel=f"Chan {account_id}", asset="EURUSD_otc",
                       direction="CALL", aligned_entry_utc=T0 + 300, seen_utc=T0, status="won", final_level=0,
                       pnl=pnl, payout_pct=85.0, created_utc=T0, ended_utc=T0 + 601)
    s.insert_order(ladder_id=lid, level=0, attempt=0, stake=1.0, payout_pct=85.0, request_id=f"r{account_id}",
                   status="settled", open_utc=T0 + 300, close_utc=T0 + 600, result="win", pnl=pnl,
                   balance_before=1000.0 + account_id)
    s.add_signal(signal_id=1, chat_id="a", channel=f"Chan {account_id}", status="scheduled", ladder_id=lid,
                 seen_utc=T0, aligned_entry_utc=T0 + 300)
    s.db.close()
    return path


def test_live_and_overview_show_each_account_its_own_figures(auth_app, people):
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    bid, _, bob = people["bob"]
    legacy = account(auth_app, oid, "Snad demo")        # id 1: the legacy database (the po_db fixture)
    a1 = account(auth_app, aid, "Alice one", frame=DEMO_FRAME_2)
    a2 = account(auth_app, aid, "Alice two", frame=None)
    b1 = account(auth_app, bid, "Bob demo", frame=None)
    assert legacy == auth_app.state.settings.po_demo_legacy_account_id
    _account_db(auth_app, a1, 0.85)
    _account_db(auth_app, b1, 1.70)
    # Alice: her first account by default, her own figures only
    s = alice.get("/api/summary").json()
    assert (s["account_id"], s["balance"]["start"], s["ladders"]["pnl"]) == (a1, 1000.0 + a1, 0.85)
    assert [c["name"] for c in s["channels"]] == [f"Chan {a1}"]
    live = alice.get(f"/api/live?account_id={a1}").json()
    assert (live["account_id"], live["has_data"], [x["channel"] for x in live["recent"]]) == \
        (a1, True, [f"Chan {a1}"])
    # her second account has no bot data yet: empty, not someone else's
    s2 = alice.get(f"/api/summary?account_id={a2}").json()
    assert (s2["account_id"], s2["ladders"]["total"], s2["balance"]["start"]) == (a2, 0, None)
    assert alice.get(f"/api/live?account_id={a2}").json()["has_data"] is False
    # other people's accounts, including the owner's legacy one, do not exist for her
    for acc in (legacy, b1):
        for path in (f"/api/summary?account_id={acc}", f"/api/live?account_id={acc}"):
            r = alice.get(path)
            assert r.status_code == 404 and r.json()["code"] == "not_found", path
    assert bob.get("/api/summary").json()["ladders"]["pnl"] == 1.70
    # the owner sees every account; without an id the legacy database as before
    assert owner.get(f"/api/summary?account_id={a1}").json()["ladders"]["pnl"] == 0.85
    assert owner.get(f"/api/summary?account_id={b1}").json()["ladders"]["pnl"] == 1.70
    legacy_sum = owner.get("/api/summary").json()
    assert legacy_sum["account_id"] == legacy and legacy_sum["ladders"]["total"] == 5
    assert owner.get(f"/api/summary?account_id={legacy}").json()["ladders"] == legacy_sum["ladders"]


def test_a_database_recorded_for_another_account_is_never_shown(auth_app, people):
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    account(auth_app, oid, "Snad demo")
    hers = account(auth_app, aid, "Alice", frame=DEMO_FRAME_2)
    _account_db(auth_app, hers, 99.0, owner=hers + 50)  # a file in her dir that belongs to another account
    s = alice.get("/api/summary").json()
    assert (s["account_id"], s["ladders"]["total"]) == (hers, 0)
    assert alice.get("/api/live").json()["has_data"] is False


def test_halt_flag_and_controls_follow_the_account(auth_app, people, clock):
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    account(auth_app, oid, "Snad demo")
    hers = account(auth_app, aid, "Alice", frame=DEMO_FRAME_2)
    path = _account_db(auth_app, hers, 0.85)
    open(os.path.join(os.path.dirname(path), "HALT"), "w").close()
    assert alice.get("/api/live").json()["status"]["halted"] is True
    assert alice.get("/api/summary").json()["halted"] is True
    assert owner.get("/api/live").json()["status"]["halted"] is False
    r = alice.post(f"/api/live/accounts/{hers}/control", json={"action": "pause"})
    assert r.status_code == 200 and r.json()["state"]["new_ladders"] == "paused"
    rows = audit(auth_app, "bot_control_pause")
    assert rows[-1][1]["halt_file_present"] is True and rows[-1][1]["account"] == hers
