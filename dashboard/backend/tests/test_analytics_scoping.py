"""Analytics scoping on the throwaway Postgres: the owner sees every account and an all-accounts total, a user only
their own accounts (their 'all' is their own total), other people's accounts answer 404, and the CSV export follows
the same rules."""
import csv
import io

from test_workers_api import _account_db, account, people  # noqa: F401

from fake_po import DEMO_FRAME_2


def _setup(auth_app, people):  # noqa: F811
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    bid, _, bob = people["bob"]
    legacy = account(auth_app, oid, "Snad demo")
    a1 = account(auth_app, aid, "Alice one", frame=DEMO_FRAME_2)
    a2 = account(auth_app, aid, "Alice two", frame=None)
    b1 = account(auth_app, bid, "Bob demo", frame=None)
    _account_db(auth_app, a1, 0.85)
    _account_db(auth_app, a2, 0.50)
    _account_db(auth_app, b1, 1.70)
    return owner, alice, bob, legacy, a1, a2, b1


def test_owner_sees_each_account_and_the_total(auth_app, people):  # noqa: F811
    owner, _, _, legacy, a1, a2, b1 = _setup(auth_app, people)
    tot = owner.get("/api/analytics", params={"account_id": "all"}).json()
    assert tot["scope"] == "all" and tot["account_id"] is None
    assert [r["account_id"] for r in tot["accounts"]] == [legacy, a1, a2, b1]
    assert [r["label"] for r in tot["accounts"]] == ["Snad demo", "Alice one", "Alice two", "Bob demo"]
    legacy_pnl = owner.get("/api/analytics", params={"account_id": legacy}).json()["summary"]["ladders"]["pnl"]
    assert tot["summary"]["ladders"]["pnl"] == round(legacy_pnl + 0.85 + 0.50 + 1.70, 2)
    assert tot["summary"]["balance"]["start"] == 900.0 + (1000.0 + a1) + (1000.0 + a2) + (1000.0 + b1)
    assert owner.get("/api/analytics", params={"account_id": b1}).json()["summary"]["ladders"]["pnl"] == 1.70


def test_user_sees_only_their_own_accounts(auth_app, people):  # noqa: F811
    _, alice, bob, legacy, a1, a2, b1 = _setup(auth_app, people)
    mine = alice.get("/api/analytics", params={"account_id": "all"}).json()
    assert [r["account_id"] for r in mine["accounts"]] == [a1, a2]
    assert mine["summary"]["ladders"]["pnl"] == 1.35
    assert alice.get("/api/analytics").json()["account_id"] == a1
    for acc in (legacy, b1):
        r = alice.get("/api/analytics", params={"account_id": acc})
        assert r.status_code == 404 and r.json()["code"] == "not_found"
        assert alice.get("/api/analytics/export/ladders.csv", params={"account_id": acc}).status_code == 404
    assert bob.get("/api/analytics", params={"account_id": "all"}).json()["summary"]["ladders"]["pnl"] == 1.70


def test_csv_export_is_scoped(auth_app, people):  # noqa: F811
    owner, alice, _, legacy, a1, a2, b1 = _setup(auth_app, people)
    rows = list(csv.DictReader(io.StringIO(
        alice.get("/api/analytics/export/orders.csv", params={"account_id": "all"}).text)))
    assert {r["account_id"] for r in rows} == {str(a1), str(a2)}
    every = list(csv.DictReader(io.StringIO(
        owner.get("/api/analytics/export/ladders.csv", params={"account_id": "all"}).text)))
    assert {r["account_id"] for r in every} == {str(legacy), str(a1), str(a2), str(b1)}


def test_user_without_accounts_gets_no_accounts(auth_app, people):  # noqa: F811
    _, _, bob = people["bob"]
    r = bob.get("/api/analytics", params={"account_id": "all"})
    assert r.status_code == 403 and r.json()["code"] == "no_accounts"


def test_volume_is_scoped_like_the_page(auth_app, people):  # noqa: F811
    owner, alice, bob, legacy, a1, a2, b1 = _setup(auth_app, people)
    mine = alice.get("/api/analytics/volume", params={"account_id": "all", "group": "account", "period": "month"})
    assert mine.status_code == 200
    body = mine.json()
    assert {r["key"] for r in body["rows"]} == {str(a1), str(a2)} and body["totals"]["volume"] == 2.0
    assert {r["label"] for r in body["rows"]} == {"Alice one", "Alice two"}
    assert alice.get("/api/analytics/volume", params={"account_id": a1}).json()["totals"]["volume"] == 1.0
    for acc in (legacy, b1):
        r = alice.get("/api/analytics/volume", params={"account_id": acc})
        assert r.status_code == 404 and r.json()["code"] == "not_found"
        assert alice.get("/api/analytics/export/volume.csv", params={"account_id": acc}).status_code == 404
    assert bob.get("/api/analytics/volume", params={"account_id": "all"}).json()["totals"]["volume"] == 1.0
    every = owner.get("/api/analytics/volume", params={"account_id": "all", "group": "account"}).json()
    assert {r["key"] for r in every["rows"]} >= {str(a1), str(a2), str(b1)}
    rows = list(csv.DictReader(io.StringIO(alice.get(
        "/api/analytics/export/volume.csv", params={"account_id": "all", "group": "account"}).text)))
    assert {r["key"] for r in rows[:-1]} == {str(a1), str(a2)} and rows[-1]["volume"] == "2.0"


def test_traded_so_far_cards_are_scoped_like_the_live_page(auth_app, people):  # noqa: F811
    from conftest import browser
    url = "/api/analytics/volume/current"
    assert browser(auth_app).get(url).status_code == 401
    r = people["bob"][2].get(url)
    assert r.status_code == 403 and r.json()["code"] == "no_accounts"
    owner, alice, bob, legacy, a1, a2, b1 = _setup(auth_app, people)
    mine = alice.get(url).json()
    assert (mine["scope"], mine["account_id"]) == ("account", a1)
    assert (mine["day"]["volume"], mine["week"]["orders"], mine["month"]["pnl"]) == (1.0, 1, 0.85)
    both = alice.get(url, params={"account_id": "all"}).json()
    assert both["scope"] == "all" and both["day"]["volume"] == 2.0 and both["month"]["pnl"] == 1.35
    for acc in (legacy, b1):
        r = alice.get(url, params={"account_id": acc})
        assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert bob.get(url, params={"account_id": b1}).json()["day"]["pnl"] == 1.70
    own = owner.get(url, params={"account_id": legacy}).json()["day"]["volume"]
    assert own > 0 and owner.get(url).json()["day"]["volume"] == own
    assert owner.get(url, params={"account_id": "all"}).json()["day"]["volume"] == round(own + 3.0, 2)
