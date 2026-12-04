"""The Alerts epic on the throwaway Postgres: the evaluator fires once, de-duplicates, resolves, honours minimum
times, rate limits and quiet hours, keeps users apart, never resolves on unreadable data; the API (rules, prefs,
list, read, test alert, linking codes, owner chat id with step-up) with audit rows; delivery through a fake
Telegram Bot API on 127.0.0.1 (no real Telegram call anywhere); the runner's leader lock."""
import logging
import os
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from test_botapi import step_up
from test_live import NOW, build_live_db
from test_workers_api import account

from app.alerts import engine, linking
from app.alerts.conditions import Facts
from app.alerts.engine import Evaluator, add_alert
from app.alerts.models import Alert, AlertLinkCode, AlertState, AlertUser
from app.alerts.runner import Runner
from app.alerts.telegram import TelegramClient, TelegramError, from_settings
from app.live.data import AccountSnapshots
from app.models import BotStatus
from app.settings import Settings
from app.snapshot import Snapshot
from authkit import make_user, sign_in
from fake_telegram import TOKEN, FakeTelegram

AT = datetime.fromtimestamp(NOW, UTC)  # 2027-01-15 08:50 UTC, the fixture ladders' "now"


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    aid, asec = make_user(auth_app, "alice@x.io")
    bid, bsec = make_user(auth_app, "bob@x.io")
    return {"owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec)),
            "alice": (aid, asec, sign_in(auth_app, clock, "alice@x.io", asec)),
            "bob": (bid, bsec, sign_in(auth_app, clock, "bob@x.io", bsec))}


@pytest.fixture
def tg():
    with FakeTelegram() as fake:
        yield fake


def bot_db(app, account_id, now=NOW):
    """The fixture bot database (MG3 ladder #1 in flight, #2 holding at MG2) as this account's worker database."""
    root = os.path.dirname(app.state.settings.po_demo_db)
    path = os.path.join(root, "accounts", str(account_id), "po_demo.db")
    build_live_db(path, now=now)
    con = sqlite3.connect(path)
    con.execute("UPDATE meta SET v = ? WHERE k = 'account_id'", (str(account_id),))
    con.commit()
    con.close()
    return path


def sql(path, q, *args):
    con = sqlite3.connect(path)
    con.execute(q, args)
    con.commit()
    con.close()


def evaluator(app, client=None):
    """An evaluator on the app's database whose snapshot copies refresh on every round."""
    s = app.state.settings
    legacy = Snapshot("t_legacy", s.po_demo_db, s.snapshot_dir, 0.0)
    return Evaluator(s, app.state.sessionmaker, AccountSnapshots(s, "t_alerts", 0.0, legacy),
                     Snapshot("t_sig", s.signals_db, s.snapshot_dir, 0.0), client)


def alerts(app, user_id=None, rule=None):
    with app.state.sessionmaker() as db:
        q = select(Alert).order_by(Alert.id)
        if user_id is not None:
            q = q.where(Alert.user_id == user_id)
        if rule is not None:
            q = q.where(Alert.rule == rule)
        return db.scalars(q).all()


def audit_rows(app, like):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, user_id, detail FROM audit_log WHERE action LIKE :l ORDER BY id"),
                          {"l": like}).all()


def link_chat(app, user_id, chat_id, **prefs):
    with app.state.sessionmaker() as db:
        p = linking.prefs(db, user_id)
        p.telegram_chat_id, p.telegram_linked_via, p.telegram_linked_at = chat_id, "code", AT
        for k, v in prefs.items():
            setattr(p, k, v)
        db.commit()


def put_rules(c, account_id, **rules):
    body = {"rules": [{"rule": k, "enabled": v is not False, "threshold": None if isinstance(v, bool) else v}
                      for k, v in rules.items()]}
    return c.put(f"/api/alerts/rules/{account_id}", json=body)


def client_for(tg):
    return TelegramClient(TOKEN, tg.base_url, timeout=5)


# ---------- evaluator ----------

def test_fires_once_dedupes_then_resolves(auth_app, people, tg):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid, "Alice demo")
    path = bot_db(auth_app, acc)
    assert put_rules(alice, acc, deep_mg=3).status_code == 200
    link_chat(auth_app, aid, 4242)
    ev = evaluator(auth_app, client_for(tg))

    ev.run_once(AT)
    got = alerts(auth_app, aid, "deep_mg")
    assert [(a.kind, a.key, a.telegram) for a in got] == [("fire", "ladder:1", "sent")]
    assert got[0].title == "Alice demo: ladder at MG3" and got[0].link.endswith("/live")
    assert tg.sent()[-1]["chat_id"] == 4242 and "Alice demo: ladder at MG3" in tg.sent()[-1]["text"]

    for k in range(1, 4):
        ev.run_once(AT + timedelta(seconds=30 * k))
    assert len(alerts(auth_app, aid, "deep_mg")) == 1

    sql(path, "UPDATE ladders SET status = 'won', ended_utc = ? WHERE id = 1", NOW + 100)
    ev.run_once(AT + timedelta(minutes=3))
    got = alerts(auth_app, aid, "deep_mg")
    assert [(a.kind, a.key) for a in got] == [("fire", "ladder:1"), ("resolve", "ladder:1")]
    assert got[1].body.startswith("Ladder #1 is no longer that deep")
    ev.run_once(AT + timedelta(minutes=4))
    assert len(alerts(auth_app, aid, "deep_mg")) == 2


def test_minimum_time_and_a_condition_that_clears_before_it_fires(auth_app, people):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    path = bot_db(auth_app, acc)
    assert put_rules(alice, acc, long_hold=30).status_code == 200
    ev = evaluator(auth_app)
    ev.run_once(AT)
    ev.run_once(AT + timedelta(minutes=29))
    assert alerts(auth_app, aid, "long_hold") == []
    ev.run_once(AT + timedelta(minutes=30, seconds=5))
    assert [a.kind for a in alerts(auth_app, aid, "long_hold")] == ["fire"]
    assert alerts(auth_app, aid, "long_hold")[0].telegram == "off"   # no bot token on this dashboard

    # a second hold that ends before 30 min never alerts, and leaves no state behind
    sql(path, "UPDATE ladders SET note = 'holding at level 1: payout 50.0% < 70%' WHERE id = 1")
    sql(path, "UPDATE orders SET status = 'settled', result = 'loss', pnl = -stake WHERE ladder_id = 1")
    ev.run_once(AT + timedelta(minutes=31))
    sql(path, "UPDATE ladders SET status = 'won', note = NULL WHERE id = 1")
    ev.run_once(AT + timedelta(minutes=32))
    with auth_app.state.sessionmaker() as db:
        keys = db.scalars(select(AlertState.key).where(AlertState.rule == "long_hold")).all()
    assert keys == ["ladder:2"]
    assert [a.key for a in alerts(auth_app, aid, "long_hold")] == ["ladder:2"]


def test_status_rules_fire_and_resolve_from_bot_status_rows(auth_app, people):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid, "Alice demo")
    bot_db(auth_app, acc)
    ev = evaluator(auth_app)
    with auth_app.state.sessionmaker() as db:
        db.add(BotStatus(account_id=acc, received_at=AT, connected=True, demo_verified=True, balance=900.0,
                         state="running", source="dashboard", halted=True, halt_reason="real account sign",
                         daily_stop="loss_stop", daily_pnl=-60.0))
        db.commit()
    ev.run_once(AT)
    got = {a.rule: a for a in alerts(auth_app, aid)}
    assert {"halt", "daily_stop"} <= set(got)
    assert "real account sign" in got["halt"].body and got["daily_stop"].key == "2027-01-15:loss_stop"
    with auth_app.state.sessionmaker() as db:
        row = db.get(BotStatus, acc)
        row.halted, row.halt_reason, row.daily_stop = False, None, None
        row.received_at = AT + timedelta(minutes=1)
        db.commit()
    ev.run_once(AT + timedelta(minutes=1))
    kinds = {(a.rule, a.kind) for a in alerts(auth_app, aid)}
    assert {("halt", "resolve"), ("daily_stop", "resolve")} <= kinds


def test_full_loss_is_sent_once_and_never_resolves(auth_app, people):
    aid, _, _ = people["alice"]
    acc = account(auth_app, aid)
    path = bot_db(auth_app, acc)
    sql(path, "UPDATE ladders SET ended_utc = ? WHERE id = 7", NOW - 60)
    ev = evaluator(auth_app)
    for k in range(3):
        ev.run_once(AT + timedelta(seconds=30 * k))
    assert [(a.kind, a.key) for a in alerts(auth_app, aid, "full_loss")] == [("fire", "ladder:7")]
    ev.run_once(AT + timedelta(hours=2))   # out of the window: still no resolve, no repeat
    assert len(alerts(auth_app, aid, "full_loss")) == 1


def test_unreadable_data_never_resolves_and_switching_off_closes_silently(auth_app, people, monkeypatch):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    bot_db(auth_app, acc)
    assert put_rules(alice, acc, deep_mg=3).status_code == 200
    ev = evaluator(auth_app)
    ev.run_once(AT)
    assert len(alerts(auth_app, aid, "deep_mg")) == 1
    real = ev.facts
    monkeypatch.setattr(ev, "facts", lambda db, a, now: Facts(account_id=a.id, label=a.label,
                                                               bot_state="unreadable"))
    ev.run_once(AT + timedelta(minutes=1))
    assert len(alerts(auth_app, aid, "deep_mg")) == 1
    monkeypatch.setattr(ev, "facts", real)
    # rule switched off: the open condition closes without a message
    assert put_rules(alice, acc, deep_mg=False).status_code == 200
    ev.run_once(AT + timedelta(minutes=2))
    assert len(alerts(auth_app, aid, "deep_mg")) == 1
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(AlertState.resolved_at).where(AlertState.rule == "deep_mg")) is not None
    # back on: it fires again (a new episode), then the account is switched off: closed silently too
    assert put_rules(alice, acc, deep_mg=3).status_code == 200
    ev.run_once(AT + timedelta(minutes=3))
    assert len(alerts(auth_app, aid, "deep_mg")) == 2
    with auth_app.state.sessionmaker() as db:
        db.execute(text("UPDATE po_accounts SET enabled = false WHERE id = :a"), {"a": acc})
        db.commit()
    ev.run_once(AT + timedelta(minutes=4))
    assert len(alerts(auth_app, aid, "deep_mg")) == 2
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(AlertState.id).where(AlertState.resolved_at.is_(None))) is None


def test_users_are_kept_apart(auth_app, people):
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    bid, _, bob = people["bob"]
    acc = account(auth_app, aid, "Alice demo")
    bacc = account(auth_app, bid, "Bob demo")
    bot_db(auth_app, acc)
    assert put_rules(alice, acc, deep_mg=3).status_code == 200
    ev = evaluator(auth_app)
    ev.run_once(AT)
    # the owner gets nothing on alice's account by default, bob never
    assert alerts(auth_app, oid) == [] and alerts(auth_app, bid) == []
    # bob cannot see or set rules on alice's account; the owner can, for himself
    assert bob.get(f"/api/alerts/rules?account_id={acc}").status_code == 404
    assert put_rules(bob, acc, deep_mg=3).status_code == 404
    r = owner.get(f"/api/alerts/rules?account_id={acc}").json()
    assert r["account"]["is_mine"] is False and not any(x["enabled"] for x in r["rules"])
    assert put_rules(owner, acc, deep_mg=3).status_code == 200
    ev.run_once(AT + timedelta(minutes=1))
    assert [a.rule for a in alerts(auth_app, oid)] == ["deep_mg"]
    assert len(alerts(auth_app, aid, "deep_mg")) == 1
    # lists and read marks are per user
    mine = alice.get("/api/alerts").json()
    assert mine["unread"] == len(mine["items"]) >= 1
    assert bob.get("/api/alerts").json() == {"unread": 0, "items": []}
    ids = [x["id"] for x in mine["items"]]
    assert bob.post("/api/alerts/read", json={"ids": ids}).json() == {"unread": 0}
    assert alice.get("/api/alerts").json()["unread"] == len(ids)
    assert alice.post("/api/alerts/read", json={"ids": ids[:1]}).json() == {"unread": len(ids) - 1}
    assert alice.post("/api/alerts/read", json={"all": True}).json() == {"unread": 0}
    # bob's own account (no bot data yet) gives him nothing
    assert bacc and alerts(auth_app, bid) == []


def test_rate_limit_per_user_and_quiet_hours(auth_app, people, tg):
    aid, _, _ = people["alice"]
    bid, _, _ = people["bob"]
    link_chat(auth_app, aid, 1001, max_per_hour=2)
    link_chat(auth_app, bid, 1002, quiet_start=22 * 60, quiet_end=7 * 60, tz="UTC")
    c = client_for(tg)
    with auth_app.state.sessionmaker() as db:
        routes = [add_alert(db, c, aid, None, "halt", f"k{i}", "fire", "t", "b", "", AT).telegram for i in range(3)]
        night = add_alert(db, c, bid, None, "halt", "k", "fire", "t", "b", "", AT.replace(hour=23)).telegram
        day = add_alert(db, c, bid, None, "halt", "k", "fire", "t", "b", "", AT).telegram
        later = add_alert(db, c, aid, None, "halt", "k9", "fire", "t", "b", "", AT + timedelta(minutes=61)).telegram
        db.commit()
    assert routes == ["pending", "pending", "rate_limited"]
    assert (night, day, later) == ("quiet", "pending", "pending")
    out = engine.deliver(auth_app.state.sessionmaker, c, AT + timedelta(minutes=1))
    assert out == {"sent": 4, "failed": 0}
    assert sorted(p["chat_id"] for p in tg.sent()) == [1001, 1001, 1001, 1002]
    # a copy left pending for longer than PENDING_MAX_AGE (a crash between commit and send) is not sent late
    with auth_app.state.sessionmaker() as db:
        stale = add_alert(db, c, bid, None, "halt", "k2", "fire", "t", "b", "", AT).id
        db.commit()
    assert engine.deliver_one(auth_app.state.sessionmaker, c, stale, AT + timedelta(minutes=11)) == "failed"
    assert len(tg.sent()) == 4


def test_rate_limit_through_the_evaluator(auth_app, people, tg):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    path = bot_db(auth_app, acc)
    link_chat(auth_app, aid, 77, max_per_hour=1)
    assert put_rules(alice, acc, deep_mg=1, halt=True).status_code == 200
    open(os.path.join(os.path.dirname(path), "HALT"), "w").close()
    evaluator(auth_app, client_for(tg)).run_once(AT)
    got = [a.telegram for a in alerts(auth_app, aid)]
    assert got.count("sent") == 1 and got.count("rate_limited") == len(got) - 1 >= 2
    assert len(tg.sent()) == 1


def test_sender_failure_is_recorded_and_the_token_never_logged(auth_app, people, tg, caplog):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    bot_db(auth_app, acc)
    link_chat(auth_app, aid, 4242)
    assert put_rules(alice, acc, deep_mg=3).status_code == 200
    tg.fail_send = (403, "Forbidden: bot was blocked by the user")
    with caplog.at_level(logging.DEBUG):
        evaluator(auth_app, client_for(tg)).run_once(AT)
    assert [a.telegram for a in alerts(auth_app, aid, "deep_mg")] == ["failed"]
    assert "bot was blocked" in caplog.text and TOKEN not in caplog.text
    assert all(tok == TOKEN for tok, _, _ in tg.calls)


def test_client_errors_carry_no_token(tg):
    c = TelegramClient(TOKEN, "http://127.0.0.1:9", timeout=1)   # nothing listens on port 9
    with pytest.raises(TelegramError) as e:
        c.send_message(1, "x")
    assert TOKEN not in str(e.value) and e.value.__cause__ is None and e.value.__suppress_context__
    assert TOKEN not in repr(c)


def test_client_from_settings():
    assert from_settings(Settings(app_env="testing")) is None
    assert from_settings(Settings(app_env="testing", telegram_bot_token=" ")) is None
    c = from_settings(Settings(app_env="testing", telegram_bot_token=TOKEN, telegram_api_base="http://127.0.0.1:1"))
    assert c is not None and c.base_url == "http://127.0.0.1:1"
    with pytest.raises(RuntimeError):
        from_settings(Settings(app_env="production", telegram_bot_token=TOKEN, telegram_api_base="http://evil"))
    s = Settings(app_env="production", telegram_bot_token=TOKEN)
    assert from_settings(s).base_url == "https://api.telegram.org" and TOKEN not in repr(s)


# ---------- linking ----------

def test_link_code_is_one_time_and_expires(auth_app, people, tg, clock):
    aid, _, alice = people["alice"]
    bid, _, bob = people["bob"]
    assert alice.post("/api/alerts/telegram/code").status_code == 409   # bot not set up
    auth_app.state.telegram = client_for(tg)
    auth_app.state.settings.telegram_bot_username = "bsdash_alerts_bot"
    r = alice.post("/api/alerts/telegram/code")
    assert r.status_code == 200, r.text
    code = r.json()["code"]
    assert len(code) == 8 and r.json()["link"] == f"https://t.me/bsdash_alerts_bot?start={code}"
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(AlertLinkCode.code_hash)) != code   # only the hash is stored

    tg.push(10, -100123, f"/start {code}", chat_type="group")    # groups are ignored
    tg.push(11, 555, f"/start {code}")
    tg.push(12, 666, code)                                       # the same code again: refused
    tg.push(13, 777, "hello")                                    # chatter: no answer
    with auth_app.state.sessionmaker() as db:
        offset, linked = linking.process_updates(db, auth_app.state.telegram, tg.updates, clock())
    assert (offset, linked) == (14, 1)
    replies = {p["chat_id"]: p["text"] for p in tg.sent()}
    assert replies == {555: linking.LINKED_TEXT, 666: linking.BAD_CODE_TEXT}
    prefs = alice.get("/api/alerts/prefs").json()["telegram"]
    assert prefs["linked"] is True and prefs["chat"] == "555" and prefs["via"] == "code"

    # an expired code does nothing
    code2 = bob.post("/api/alerts/telegram/code").json()["code"]
    clock.advance(minutes=11)
    with auth_app.state.sessionmaker() as db:
        assert linking.consume(db, code2, 888, clock()) is None
    assert bob.get("/api/alerts/prefs").json()["telegram"]["linked"] is False

    # a new code replaces the previous one
    c1 = bob.post("/api/alerts/telegram/code").json()["code"]
    c2 = bob.post("/api/alerts/telegram/code").json()["code"]
    with auth_app.state.sessionmaker() as db:
        assert linking.consume(db, c1, 888, clock()) is None
        assert linking.consume(db, c2, 888, clock()) == bid
        db.commit()

    assert alice.delete("/api/alerts/telegram").json()["telegram"]["linked"] is False
    actions = [a for a, _, _ in audit_rows(auth_app, "alert_%")]
    assert actions.count("alert_link_code_created") == 4 and actions.count("alert_telegram_linked") == 2
    assert "alert_telegram_unlinked" in actions
    assert {d.get("chat") for a, _, d in audit_rows(auth_app, "alert_telegram_%")} == {"555", "888"}


def test_owner_sets_a_chat_id_only_with_step_up(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    aid, _, alice = people["alice"]
    assert alice.put(f"/api/alerts/users/{aid}/telegram", json={"chat_id": 123456789}).status_code == 403
    clock.advance(minutes=16)   # the sign-in 2FA is older than the step-up window now
    r = owner.put(f"/api/alerts/users/{aid}/telegram", json={"chat_id": 123456789})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = owner.put(f"/api/alerts/users/{aid}/telegram", json={"chat_id": 123456789})
    assert r.status_code == 200 and r.json()["telegram"] == {
        "configured": False, "bot_username": None, "linked": True, "chat": "...6789",
        "linked_at": r.json()["telegram"]["linked_at"], "via": "owner"}
    assert owner.put("/api/alerts/users/99999/telegram", json={"chat_id": 1}).status_code == 404
    (action, uid, detail), = audit_rows(auth_app, "alert_telegram_set_by_owner")
    assert uid == oid and detail == {"target_user": aid, "before": None, "after": "...6789"}


# ---------- API ----------

def test_rules_api_validates_and_audits(auth_app, people):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    r = alice.get(f"/api/alerts/rules?account_id={acc}").json()
    by = {x["rule"]: x for x in r["rules"]}
    assert by["deep_mg"] == {"rule": "deep_mg", "enabled": True, "threshold": 5.0, "is_default": True}
    assert by["low_balance"]["enabled"] is False and r["account"]["is_mine"] is True
    assert put_rules(alice, acc, nope=True).status_code == 422
    assert put_rules(alice, acc, deep_mg=12).json()["code"] == "bad_threshold"
    assert put_rules(alice, acc, halt=3).status_code == 422
    r = alice.put(f"/api/alerts/rules/{acc}", json={"rules": [{"rule": "halt", "enabled": True},
                                                              {"rule": "halt", "enabled": False}]})
    assert r.json()["code"] == "duplicate_rule"
    r = put_rules(alice, acc, deep_mg=6, low_balance=250.5)
    assert r.status_code == 200
    by = {x["rule"]: x for x in r.json()["rules"]}
    assert by["deep_mg"]["threshold"] == 6.0 and by["low_balance"] == {
        "rule": "low_balance", "enabled": True, "threshold": 250.5, "is_default": False}
    (_, uid, detail), = audit_rows(auth_app, "alert_rules_changed")
    assert uid == aid and detail["account"] == acc
    assert {c["rule"]: c["after"] for c in detail["changes"]} == {
        "deep_mg": {"enabled": True, "threshold": 6.0}, "low_balance": {"enabled": True, "threshold": 250.5}}
    put_rules(alice, acc, deep_mg=6)      # same value again: no new audit row
    assert len(audit_rows(auth_app, "alert_rules_changed")) == 1


def test_meta_and_prefs(auth_app, people):
    aid, _, alice = people["alice"]
    m = alice.get("/api/alerts/meta").json()
    assert [x["key"] for x in m["rules"]][:3] == ["bot_quiet", "disconnected", "halt"]
    assert m["telegram"] == {"configured": False, "bot_username": None} and m["list_limit"] == 100
    p = alice.get("/api/alerts/prefs").json()
    assert (p["quiet_start"], p["quiet_end"], p["tz"], p["max_per_hour"]) == (None, None, "UTC", 20)
    assert alice.put("/api/alerts/prefs", json={"quiet_start": "22:00", "tz": "UTC"}).json()["code"] == \
        "bad_quiet_hours"
    assert alice.put("/api/alerts/prefs", json={"tz": "Mars/Olympus"}).json()["code"] == "bad_tz"
    assert alice.put("/api/alerts/prefs", json={"quiet_start": "25:00", "quiet_end": "07:00"}).status_code == 422
    assert alice.put("/api/alerts/prefs", json={"max_per_hour": 0}).status_code == 422
    r = alice.put("/api/alerts/prefs", json={"quiet_start": "22:30", "quiet_end": "07:00", "tz": "Europe/Berlin",
                                             "max_per_hour": 10}).json()
    assert (r["quiet_start"], r["quiet_end"], r["tz"], r["max_per_hour"]) == ("22:30", "07:00", "Europe/Berlin", 10)
    with auth_app.state.sessionmaker() as db:
        row = db.get(AlertUser, aid)
        assert (row.quiet_start, row.quiet_end) == (22 * 60 + 30, 7 * 60)
    assert len(audit_rows(auth_app, "alert_prefs_changed")) == 1
    assert alice.post("/api/alerts/rules/1", json={}).status_code == 405
    assert alice.put("/api/alerts/prefs", json={"tz": "UTC"}, headers={"x-requested-with": ""}).status_code == 403


def test_test_alert_is_rate_limited_and_sent_through_the_fake_bot(auth_app, people, tg, clock):
    aid, _, alice = people["alice"]
    r = alice.post("/api/alerts/test")
    assert r.status_code == 200 and r.json()["kind"] == "test" and r.json()["telegram"] == "off"
    assert alice.post("/api/alerts/test").status_code == 429
    clock.advance(seconds=61)
    auth_app.state.telegram = client_for(tg)
    link_chat(auth_app, aid, 31337)
    r = alice.post("/api/alerts/test")
    assert r.json()["telegram"] == "sent"
    assert tg.sent() == [{"chat_id": 31337, "disable_web_page_preview": True,
                          "text": "Test alert\n\nThis is a test from the binary-signals dashboard. Real alerts look "
                                  "like this.\n\nhttps://binary.snadstudio.com/alerts"}]
    assert alice.get("/api/alerts").json()["unread"] == 2


# ---------- runner ----------

def test_runner_tick_holds_the_leader_lock_and_links_chats(auth_app, people, tg):
    aid, _, alice = people["alice"]
    auth_app.state.telegram = client_for(tg)
    auth_app.state.settings.telegram_bot_username = None
    code = alice.post("/api/alerts/telegram/code").json()["code"]
    tg.push(5, 4321, code)
    first, second = Runner(auth_app), Runner(auth_app)
    try:
        first.tick()
        assert first._lock_con is not None and first.offset == 6
        second.tick()
        assert second._lock_con is None     # the lock is taken: the second evaluator stays idle
        assert alice.get("/api/alerts/prefs").json()["telegram"]["chat"] == "4321"
        first.tick()                          # the update is confirmed: nothing is processed twice
        assert [p["chat_id"] for p in tg.sent()] == [4321]
    finally:
        first.stop()
        second.stop()


def test_lifespan_starts_the_runner_only_when_enabled(auth_app):
    from fastapi.testclient import TestClient
    with TestClient(auth_app):
        assert auth_app.state.alerts_runner is None
    auth_app.state.settings.alerts_enabled = True
    auth_app.state.settings.alerts_interval_s = 3600
    with TestClient(auth_app):
        assert auth_app.state.alerts_runner is not None
    assert not auth_app.state.alerts_runner._thread.is_alive()
