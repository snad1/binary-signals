"""Paging of the long lists on the throwaway Postgres: alerts, money history, bot control history and invites all
keep their old default page and order (existing callers see no change), accept `limit` (1-500) and walk to the last
page with `before`, and a user still sees only their own rows."""
from datetime import timedelta

from test_workers_api import account, people  # noqa: F401

from app import clock as app_clock
from app.alerts.models import Alert
from app.models import BotControl, Invite, MoneySettings


def _walk(c, url, key, limit):
    """Every page of `url` with `limit`, following `before=<key of the last row>`; returns the pages' keys."""
    pages, before = [], None
    for _ in range(20):
        params = {"limit": limit} | ({"before": before} if before is not None else {})
        r = c.get(url, params=params)
        assert r.status_code == 200, r.text
        body = r.json()
        rows = body["items"] if isinstance(body, dict) else body
        pages.append([x[key] for x in rows])
        if len(rows) < limit:
            return pages
        before = rows[-1][key]
    raise AssertionError(f"{url} never reached a short page: limit/before ignored?")


def test_alerts_page_in_time_order_and_stay_per_user(auth_app, people):  # noqa: F811
    aid, _, alice = people["alice"]
    bid, _, bob = people["bob"]
    t0 = app_clock.now()
    with auth_app.state.sessionmaker() as db:
        # ids out of time order on purpose: the list is newest first by time, then id
        for i in range(7):
            db.add(Alert(user_id=aid, kind="fire", title=f"a{i}", body="", link="", telegram="off",
                         created_at=t0 - timedelta(minutes=(i * 3) % 7)))
        db.add(Alert(user_id=bid, kind="fire", title="bob", body="", link="", telegram="off", created_at=t0))
        db.commit()
    full = alice.get("/api/alerts").json()["items"]
    assert len(full) == 7
    stamps = [a["created_at"] for a in full]
    assert stamps == sorted(stamps, reverse=True)
    pages = _walk(alice, "/api/alerts", "id", 3)
    assert [len(p) for p in pages] == [3, 3, 1]
    assert sum(pages, []) == [a["id"] for a in full]
    bob_id = bob.get("/api/alerts").json()["items"][0]["id"]
    assert alice.get("/api/alerts", params={"before": bob_id}).json()["items"] == []
    assert alice.get("/api/alerts", params={"limit": 0}).status_code == 422
    assert alice.get("/api/alerts", params={"limit": 501}).status_code == 422


def test_histories_and_invites_page_with_before(auth_app, people):  # noqa: F811
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid, "Alice demo")
    with auth_app.state.sessionmaker() as db:
        for v in range(1, 106):
            db.add(MoneySettings(account_id=acc, version=v, data={}, changed=[], source="dashboard"))
            db.add(BotControl(account_id=acc, version=v, action="pause" if v % 2 else "resume",
                              new_ladders="paused" if v % 2 else "allowed"))
        for i in range(205):
            db.add(Invite(token_hash=f"{i:064d}", email=f"p{i}@x.io", role="user",
                          expires_at=app_clock.now() + timedelta(days=7)))
        db.commit()
    for url in (f"/api/money/{acc}/history", f"/api/live/accounts/{acc}/history"):
        first = alice.get(url).json()
        assert [h["version"] for h in first] == list(range(105, 5, -1))   # default page: 100, newest first
        assert [h["version"] for h in alice.get(url, params={"before": 6}).json()] == [5, 4, 3, 2, 1]
        pages = _walk(alice, url, "version", 50)
        assert [len(p) for p in pages] == [50, 50, 5] and sum(pages, []) == list(range(105, 0, -1))
        assert alice.get(url, params={"limit": 501}).status_code == 422
        assert people["bob"][2].get(url).status_code == 404
    inv = owner.get("/api/admin/invites").json()
    assert len(inv) == 200 and inv[0]["id"] > inv[-1]["id"]
    rest = owner.get("/api/admin/invites", params={"before": inv[-1]["id"]}).json()
    assert len(rest) == 5
    assert [len(p) for p in _walk(owner, "/api/admin/invites", "id", 100)] == [100, 100, 5]
    assert alice.get("/api/admin/invites").status_code in (401, 403)
