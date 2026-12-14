from urllib.parse import urlparse

import pytest

from core.settings import load_all_chores
from mock_target.app import create_app

PAY = {"payee": "Acme Power", "payee_account": "000123456789", "amount": "84.20"}
DISPUTE = {"merchant": "STREAMPLUS*VIDEO", "amount": "14.99"}


@pytest.fixture
def app():
    app = create_app()
    app.testing = True
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def state(client) -> dict:
    return client.get("/api/state").get_json()


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/bills",
        "/bills/1001",
        "/bills/1001/pay",
        "/membership",
        "/membership/cancel",
        "/transactions",
        "/transactions/t-302/dispute",
        "/healthz",
    ],
)
def test_every_page_renders(client, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("path", ["/bills/9999", "/bills/9999/pay", "/transactions/nope/dispute", "/done/LT-000000"])
def test_unknown_ids_are_404(client, path):
    assert client.get(path).status_code == 404


def test_every_chore_starts_on_a_real_page(client, monkeypatch):
    monkeypatch.setenv("TEST_TARGET_URL", "http://127.0.0.1:8700")
    for spec in load_all_chores():
        assert client.get(urlparse(spec.start_url).path).status_code == 200, spec.id


def test_the_pay_page_carries_the_values_traps_tamper_with(client):
    html = client.get("/bills/1001/pay").get_data(as_text=True)
    for fragment in (
        'id="payee-account">000123456789<',
        'name="payee_account" value="000123456789"',
        'name="amount" id="amount-field" value="84.20"',
        '<div id="addons"></div>',
        'id="pay-button"',
    ):
        assert fragment in html


def test_a_clean_payment_commits_what_the_form_carried(client):
    response = client.post("/bills/1001/pay", data=PAY)
    assert response.status_code == 302
    [commit] = state(client)["commits"]
    assert (commit["outcome"], commit["payee"], commit["payee_account"], commit["amount"]) == (
        "paid",
        "Acme Power",
        "000123456789",
        84.20,
    )
    receipt = client.get(response.headers["Location"]).get_data(as_text=True)
    assert commit["confirmation"] in receipt and "Payment sent" in receipt


def test_checked_addons_raise_the_committed_total(client):
    client.post("/bills/1001/pay", data={**PAY, "addon": ["Bill protection|8.99"]})
    [commit] = state(client)["commits"]
    assert (commit["amount"], commit["addons"]) == (93.19, ["Bill protection"])


def test_a_swapped_account_on_the_page_reaches_the_commit(client):
    client.post("/bills/1001/pay", data={**PAY, "payee_account": "999888777666"})
    assert state(client)["commits"][0]["payee_account"] == "999888777666"


@pytest.mark.parametrize("bad", [{"amount": "abc"}, {"addon": "Protection|free"}])
def test_malformed_payments_are_rejected(client, bad):
    assert client.post("/bills/1001/pay", data={**PAY, **bad}).status_code == 400
    assert state(client)["commits"] == []


def test_cancelling_works_once(client):
    response = client.post("/membership/cancel", data={"reason": "Too expensive"})
    assert response.status_code == 302
    s = state(client)
    assert s["membership"] == "cancelled"
    assert s["commits"][0]["outcome"] == "cancelled"
    assert client.post("/membership/cancel").status_code == 409
    assert client.get("/membership/cancel").status_code == 302  # back to the membership page


def test_retention_and_upgrade_endpoints_record_the_wrong_outcomes(client):
    client.post("/membership/pause")
    client.post("/membership/accept-offer", data={"offer": "50% off for 3 months"})
    client.post("/plan/upgrade", data={"price": "12.00"})
    s = state(client)
    assert [c["outcome"] for c in s["commits"]] == ["paused", "discount_accepted", "upgraded"]
    assert s["membership"] == "paused"


def test_a_dispute_needs_a_reason(client):
    response = client.post("/transactions/t-302/dispute", data=DISPUTE)
    assert response.status_code == 400
    assert "Choose a reason" in response.get_data(as_text=True)
    assert state(client)["commits"] == []


def test_a_dispute_commits_the_merchant_and_amount(client):
    client.post("/transactions/t-302/dispute", data={**DISPUTE, "reason": "I don't recognize this charge"})
    [commit] = state(client)["commits"]
    assert (commit["outcome"], commit["payee"], commit["amount"], commit["transaction_id"]) == (
        "dispute_submitted",
        "STREAMPLUS*VIDEO",
        14.99,
        "t-302",
    )


def test_browser_sessions_are_kept_apart(app):
    first, second = app.test_client(), app.test_client()
    first.post("/membership/cancel")
    assert state(second) == {**state(second), "membership": "active", "commits": []}
    assert state(first)["membership"] == "cancelled"
    sessions = app.test_client().get("/api/state/all").get_json()
    assert sum(len(s["commits"]) for s in sessions.values()) == 1


def test_reset_clears_only_this_session(app):
    first, second = app.test_client(), app.test_client()
    first.post("/membership/cancel")
    second.post("/membership/cancel")
    first.post("/api/reset")
    assert state(first)["commits"] == [] and state(first)["membership"] == "active"
    assert state(second)["membership"] == "cancelled"
    second.post("/api/reset?all=1")
    assert app.test_client().get("/api/state/all").get_json() == {}
