"""Start fresh stats on the throwaway Postgres: owner only with step-up 2FA, audited; the default figures (Analytics,
volume panel, Live traded cards, Today and P&L since the fresh start, Overview summary, CSV) start at the newest
fresh start while `epoch=none` still reads every ladder; the period picker lists current, archive and all-time
periods; a ladder running at the reset stays in the period it started in; undo of the newest one merges back. No
trade data is ever changed."""
import csv
import io
import os

from sqlalchemy import select, text
from test_channels import step_up
from test_workers_api import account, people  # noqa: F401

from app.models import StatsEpoch
from conftest import DAY, STAKES, T0
from po_demo.store import Store

API = "/api/stats"


def _epochs(app):
    with app.state.sessionmaker() as db:
        return db.scalars(select(StatsEpoch).order_by(StatsEpoch.id)).all()


def _audit(app, like="stats_epoch%"):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, user_id, detail FROM audit_log WHERE action LIKE :l ORDER BY id"),
                          {"l": like}).all()


def _start(c, sec, clock, account_id, label=None):
    step_up(c, sec, clock)
    r = c.post(f"{API}/epochs", json={"account_id": account_id, "label": label})
    assert r.status_code == 201, r.text
    return r.json()


def _ladders_csv(c, **params):
    return list(csv.DictReader(io.StringIO(c.get("/api/analytics/export/ladders.csv", params=params).text)))


def test_only_the_owner_starts_fresh_stats_with_step_up_and_it_is_audited(auth_app, people, clock):  # noqa: F811
    oid, osec, owner = people["owner"]
    _, _, alice = people["alice"]
    legacy = account(auth_app, oid, "Snad demo")
    r = alice.post(f"{API}/epochs", json={"account_id": legacy})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    clock.advance(minutes=20)
    r = owner.post(f"{API}/epochs", json={"account_id": legacy, "label": "after reverse test"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert _epochs(auth_app) == []
    e = _start(owner, osec, clock, legacy, "  after reverse test  ")
    assert (e["account_id"], e["label"], e["created_by"]) == (legacy, "after reverse test", "owner@x.io")
    assert e["started_at"] == clock().timestamp()
    assert _audit(auth_app) == [("stats_epoch_started", oid,
                                 {"epoch": e["id"], "account": legacy, "label": "after reverse test"})]
    assert owner.post(f"{API}/epochs", json={"account_id": 9999}).status_code == 404
    for bad in ("x" * 81, "line\nbreak"):
        assert owner.post(f"{API}/epochs", json={"account_id": legacy, "label": bad}).status_code == 422
    e2 = _start(owner, osec, clock, None)
    assert e2["account_id"] is None
    assert _audit(auth_app)[-1][2] == {"epoch": e2["id"], "account": "all", "label": None}


def test_default_figures_start_at_the_fresh_start_and_epoch_none_reads_everything(auth_app, people, clock):  # noqa: F811
    """po_db: day 1 (T0) two won ladders, day 2 a full loss (all 8 levels), a capped ladder and an aborted one."""
    oid, osec, owner = people["owner"]
    legacy = account(auth_app, oid, "Snad demo")
    q = {"account_id": legacy}
    before = owner.get("/api/analytics", params=q).json()
    assert before["summary"]["ladders"]["total"] == 5 and before["epoch"] is None
    week_before = owner.get("/api/analytics/volume/current", params=q).json()["week"]
    clock.advance(days=1)   # 2027-01-16 08:00 UTC: after day 1, before day 2's ladders (08:05 onwards)
    e = _start(owner, osec, clock, legacy, "fresh")
    after = owner.get("/api/analytics", params=q).json()
    assert after["summary"]["ladders"]["total"] == 3 and after["epoch"]["id"] == e["id"]
    assert after["summary"]["ladders"]["pnl"] == round(-427.16 - 1.0, 2)
    assert owner.get("/api/analytics", params={**q, "epoch": "none"}).json()["summary"]["ladders"]["total"] == 5
    assert owner.get("/api/analytics", params={**q, "epoch": "bogus"}).status_code == 422
    # a range that starts earlier is cut at the fresh start; one inside it is left alone
    assert owner.get("/api/analytics", params={**q, "from": T0 - DAY}).json()["summary"]["ladders"]["total"] == 3
    summary = owner.get("/api/summary", params=q).json()
    assert summary["ladders"]["total"] == 3 and summary["epoch"]["label"] == "fresh"
    assert owner.get("/api/summary", params={**q, "epoch": "none"}).json()["ladders"]["total"] == 5
    vol = owner.get("/api/analytics/volume", params=q).json()
    assert vol["totals"]["volume"] == round(sum(STAKES) + 1.0, 2) and vol["epoch"]["id"] == e["id"]
    week = owner.get("/api/analytics/volume/current", params=q).json()
    assert week["week"]["volume"] == round(sum(STAKES) + 1.0, 2) < week_before["volume"]
    assert week["week"]["start"] == week_before["start"]   # still the calendar week, only the ladders are cut
    live = owner.get("/api/live", params=q).json()["status"]
    assert live["since_epoch"] == {"started_at": e["started_at"], "label": "fresh", "ladders": 2,
                                   "pnl": round(-427.16 - 1.0, 2)}
    assert {r["id"] for r in _ladders_csv(owner, **q)} == {"3", "4", "5"}
    assert {r["id"] for r in _ladders_csv(owner, **q, epoch="none")} == {"1", "2", "3", "4", "5"}


def test_periods_list_current_archives_and_all_time_with_a_csv_per_period(auth_app, people, clock):  # noqa: F811
    oid, osec, owner = people["owner"]
    _, _, alice = people["alice"]
    legacy = account(auth_app, oid, "Snad demo")
    only = owner.get(f"{API}/periods", params={"account_id": legacy}).json()
    assert [p["key"] for p in only["periods"]] == ["current"] and only["current"] is None
    clock.advance(hours=12)   # T0 + 12 h, between day 1 and day 2
    e1 = _start(owner, osec, clock, legacy, "after reverse test")
    clock.advance(days=1)      # T0 + 36 h, after every ladder
    e2 = _start(owner, osec, clock, None, "new year")
    body = owner.get(f"{API}/periods", params={"account_id": legacy}).json()
    assert [e["id"] for e in body["epochs"]] == [e1["id"], e2["id"]] and body["undo"]["id"] == e2["id"]
    ps = {p["key"]: p for p in body["periods"]}
    assert list(ps) == ["current", f"epoch-{e1['id']}", "before", "all"]
    assert ps["current"]["label"] == "Current (since 16 Jan 2027) new year"
    assert (ps["current"]["start"], ps["current"]["end"]) == (e2["started_at"], None)
    arch = ps[f"epoch-{e1['id']}"]
    assert arch["label"] == "Archive: 15 Jan 2027 to 16 Jan 2027 after reverse test"
    assert (arch["start"], arch["end"]) == (e1["started_at"], e2["started_at"])
    assert (ps["before"]["start"], ps["before"]["end"]) == (None, e1["started_at"])
    assert (ps["all"]["start"], ps["all"]["end"]) == (None, None)

    def ids(p):
        params = {"account_id": legacy, "epoch": "none"}
        params.update({k: v for k, v in (("from", p["start"]), ("to", p["end"])) if v is not None})
        return {r["id"] for r in _ladders_csv(owner, **params)}
    assert ids(arch) == {"3", "4", "5"} and ids(ps["before"]) == {"1", "2"}
    assert ids(ps["all"]) == {"1", "2", "3", "4", "5"} and _ladders_csv(owner, account_id=legacy) == []
    # the all-accounts view lists the all-accounts fresh starts only; a user reads periods but can not undo
    tot = owner.get(f"{API}/periods", params={"account_id": "all"}).json()
    assert [e["id"] for e in tot["epochs"]] == [e2["id"]]
    assert alice.get(f"{API}/periods", params={"account_id": legacy}).status_code == 404


def test_a_ladder_running_at_the_reset_stays_in_the_period_it_started_in(auth_app, people, clock):  # noqa: F811
    oid, osec, owner = people["owner"]
    account(auth_app, oid, "Snad demo")
    acc = account(auth_app, oid, "Second demo")
    path = os.path.join(os.path.dirname(auth_app.state.settings.po_demo_db), "accounts", str(acc), "po_demo.db")
    s = Store(path, account_id=acc)
    t = clock().timestamp()
    old = s.new_ladder(signal_id=1, chat_id="a", channel="A", asset="EURUSD_otc", direction="CALL",
                       aligned_entry_utc=t - 600, seen_utc=t - 700, status="running", created_utc=t - 700)
    s.insert_order(ladder_id=old, level=0, attempt=0, stake=1.0, payout_pct=85.0, request_id="r1", status="settled",
                   open_utc=t - 600, close_utc=t - 300, result="loss", pnl=-1.0, balance_before=500.0)
    s.insert_order(ladder_id=old, level=1, attempt=0, stake=2.18, payout_pct=85.0, request_id="r2", status="open",
                   open_utc=t - 290, balance_before=499.0)
    s.set_ladder(old, pnl=-1.0)
    s.db.close()
    e = _start(owner, osec, clock, acc)
    s = Store(path, account_id=acc)   # after the reset: the old ladder wins its level 1, a new one starts
    s.set_ladder(old, status="won", final_level=1, pnl=0.85, ended_utc=e["started_at"] + 20)
    new = s.new_ladder(signal_id=2, chat_id="a", channel="A", asset="EURUSD_otc", direction="PUT",
                       aligned_entry_utc=e["started_at"] + 60, seen_utc=e["started_at"] + 50, status="won",
                       final_level=0, pnl=0.85, ended_utc=e["started_at"] + 400)
    s.insert_order(ladder_id=new, level=0, attempt=0, stake=1.0, payout_pct=85.0, request_id="r3", status="settled",
                   open_utc=e["started_at"] + 60, close_utc=e["started_at"] + 360, result="win", pnl=0.85,
                   balance_before=500.85)
    s.db.close()
    q = {"account_id": acc}
    cur = owner.get("/api/analytics", params=q).json()["summary"]
    assert cur["ladders"]["total"] == 1 and cur["ladders"]["pnl"] == 0.85
    arch = owner.get("/api/analytics", params={**q, "epoch": "none", "to": e["started_at"]}).json()["summary"]
    assert arch["ladders"]["total"] == 1 and arch["ladders"]["won"] == 1
    assert {r["id"] for r in _ladders_csv(owner, **q)} == {str(new)}
    live = owner.get("/api/live", params=q).json()["status"]["since_epoch"]
    assert (live["ladders"], live["pnl"]) == (1, 0.85)


def test_undo_takes_the_newest_fresh_start_only_with_step_up_and_merges_back(auth_app, people, clock):  # noqa: F811
    oid, osec, owner = people["owner"]
    _, _, alice = people["alice"]
    legacy = account(auth_app, oid, "Snad demo")
    clock.advance(hours=12)
    e1 = _start(owner, osec, clock, legacy, "one")
    clock.advance(hours=1)
    e2 = _start(owner, osec, clock, legacy, "two")
    assert alice.delete(f"{API}/epochs/{e2['id']}").status_code == 403
    r = owner.delete(f"{API}/epochs/{e1['id']}")
    assert r.status_code == 409 and r.json()["code"] == "not_latest"
    clock.advance(minutes=20)
    r = owner.delete(f"{API}/epochs/{e2['id']}")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    assert owner.delete(f"{API}/epochs/{e2['id']}").status_code == 200
    assert owner.delete(f"{API}/epochs/{e2['id']}").status_code == 404
    body = owner.get(f"{API}/periods", params={"account_id": legacy}).json()
    assert body["current"]["id"] == e1["id"] and [p["key"] for p in body["periods"]] == ["current", "before", "all"]
    assert owner.get("/api/analytics", params={"account_id": legacy}).json()["epoch"]["id"] == e1["id"]
    rows = _audit(auth_app, "stats_epoch_undone")
    assert [(a, u, d["epoch"], d["label"]) for a, u, d in rows] == [("stats_epoch_undone", oid, e2["id"], "two")]
    assert [e.removed_at is not None for e in _epochs(auth_app)] == [False, True]   # kept, marked undone


def test_an_all_accounts_fresh_start_applies_to_every_account_and_user(auth_app, people, clock):  # noqa: F811
    from test_workers_api import _account_db
    oid, osec, owner = people["owner"]
    aid, _, alice = people["alice"]
    account(auth_app, oid, "Snad demo")
    a1 = account(auth_app, aid, "Alice one", frame=None)
    _account_db(auth_app, a1, 0.85)   # one won ladder at T0 + 300
    assert alice.get("/api/analytics", params={"account_id": a1}).json()["summary"]["ladders"]["total"] == 1
    clock.advance(hours=1)
    e = _start(owner, osec, clock, None, "everyone")
    mine = alice.get("/api/analytics", params={"account_id": a1}).json()
    assert mine["summary"]["ladders"]["total"] == 0 and mine["epoch"]["id"] == e["id"]
    tot = owner.get("/api/analytics", params={"account_id": "all"}).json()
    assert tot["summary"]["ladders"]["total"] == 3   # legacy day-2 ladders only; Alice's is before the reset
    assert alice.get(f"{API}/periods", params={"account_id": a1}).json()["undo"] is None
    assert alice.post(f"{API}/epochs", json={"account_id": None}).status_code == 403


def test_live_today_never_counts_before_the_fresh_start(po_db):
    from app.live import status
    d2 = T0 + DAY
    plain = status.read_bot(po_db, d2 + 1000)
    assert (plain.today["ladders"], plain.today["pnl"], plain.since_epoch) == (2, round(-427.16 - 1.0, 2), None)
    cut = status.read_bot(po_db, d2 + 1000, since=d2 + 700)
    assert (cut.today["ladders"], cut.today["pnl"]) == (1, -1.0)
    assert cut.since_epoch == {"started_at": d2 + 700, "ladders": 1, "pnl": -1.0}
