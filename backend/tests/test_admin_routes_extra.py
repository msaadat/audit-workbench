"""Administration page endpoints: roles, last sign-in, and the activity log."""

import pytest
from fastapi.testclient import TestClient

from app import accounts
from app.main import create_app

PASSWORD = "a-good-password"


@pytest.fixture
def admin_client(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "multi_user")
    admin = accounts.create_user("boss@example.com", PASSWORD, is_admin=True)
    client = TestClient(create_app())
    signed = client.post("/api/auth/login", json={"email": admin["email"], "password": PASSWORD})
    assert signed.status_code == 200, signed.text
    return client, admin


def test_users_carry_last_sign_in_and_env_management(admin_client, monkeypatch):
    client, admin = admin_client
    monkeypatch.setenv(accounts.ADMIN_EMAIL_ENV, admin["email"])
    users = {u["email"]: u for u in client.get("/api/admin/users").json()}
    assert users[admin["email"]]["last_sign_in"]
    assert users[admin["email"]]["managed_by_env"] is True


def test_roles_can_be_granted_and_withdrawn(admin_client):
    client, _admin = admin_client
    other = accounts.create_user("helper@example.com", PASSWORD)

    granted = client.post(f"/api/admin/users/{other['id']}/role", json={"is_admin": True})
    assert granted.status_code == 200, granted.text
    assert granted.json()["is_admin"] is True

    withdrawn = client.post(f"/api/admin/users/{other['id']}/role", json={"is_admin": False})
    assert withdrawn.json()["is_admin"] is False

    events = [e["event"] for e in client.get("/api/admin/events").json()]
    assert "user.admin_granted" in events and "user.admin_revoked" in events


def test_an_admin_cannot_withdraw_their_own_role(admin_client):
    client, admin = admin_client
    refused = client.post(f"/api/admin/users/{admin['id']}/role", json={"is_admin": False})
    assert refused.status_code >= 400


def test_the_last_active_admin_keeps_the_role():
    only = accounts.create_user("only@example.com", PASSWORD, is_admin=True)
    # The built-in local account is an administrator too; take it out of play.
    accounts.set_status(accounts.LOCAL_USER_ID, "disabled")
    with pytest.raises(accounts.AccountError, match="must remain"):
        accounts.set_admin(only["id"], False)


def test_the_activity_log_is_admin_only(admin_client):
    client, _admin = admin_client
    accounts.create_user("plain@example.com", PASSWORD)
    plain = TestClient(create_app())
    plain.post("/api/auth/login", json={"email": "plain@example.com", "password": PASSWORD})
    assert plain.get("/api/admin/events").status_code == 403
    events = client.get("/api/admin/events?limit=5").json()
    assert events and events[0]["event"] in {"login", "login.failed"}
