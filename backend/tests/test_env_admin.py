"""The administrator a multi-user server names in its environment.

``WORKBENCH_ADMIN_EMAIL`` / ``WORKBENCH_ADMIN_PASSWORD`` stand in for
``manage.py bootstrap-admin``: applied on the first request in multi-user mode,
authoritative for that one account, and never fatal when misconfigured.
"""

import pytest
from fastapi.testclient import TestClient

from app import accounts, workspaces
from app.main import create_app

EMAIL = "admin@example.com"
PASSWORD = "an-admin-password"


@pytest.fixture
def env_admin(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "multi_user")
    monkeypatch.setenv(accounts.ADMIN_EMAIL_ENV, EMAIL)
    monkeypatch.setenv(accounts.ADMIN_PASSWORD_ENV, PASSWORD)
    return monkeypatch


def _login(client, email=EMAIL, password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_the_env_admin_can_sign_in_and_keeps_the_local_workspaces(env_admin):
    # Made in single-user mode, before the switch: owned by the local account.
    env_admin.setenv("AUTH_MODE", "single_user")
    made = workspaces.create_workspace("Before the switch")
    env_admin.setenv("AUTH_MODE", "multi_user")

    client = TestClient(create_app())
    assert _login(client).status_code == 200

    user = accounts.find_by_email(EMAIL)
    assert user["id"] == accounts.LOCAL_USER_ID and user["is_admin"]
    assert [w["id"] for w in client.get("/api/workspaces").json()] == [made.uid]


def test_a_new_admin_is_created_once_the_local_account_is_taken(env_admin):
    accounts.adopt_local_account("first@example.com", "first-password")
    client = TestClient(create_app())
    assert _login(client).status_code == 200
    user = accounts.find_by_email(EMAIL)
    assert user["id"] != accounts.LOCAL_USER_ID and user["is_admin"]


def test_the_environment_puts_the_password_and_admin_flag_back(env_admin):
    user = accounts.create_user(EMAIL, "some-other-password")
    accounts.set_status(user["id"], "disabled")

    client = TestClient(create_app())
    assert _login(client).status_code == 200
    restored = accounts.find_by_email(EMAIL)
    assert restored["is_admin"] and restored["status"] == "active"
    assert _login(client, password="some-other-password").status_code != 200


def test_a_changed_password_in_the_environment_is_applied(env_admin):
    client = TestClient(create_app())
    assert _login(client).status_code == 200
    env_admin.setenv(accounts.ADMIN_PASSWORD_ENV, "a-rotated-password")
    client.get("/api/auth/me")  # any request applies it
    assert _login(client, password="a-rotated-password").status_code == 200


def test_a_bad_configuration_is_logged_not_raised(env_admin, caplog):
    env_admin.setenv(accounts.ADMIN_PASSWORD_ENV, "short")
    client = TestClient(create_app())
    assert _login(client, password="short").status_code == 401
    assert "at least 8 characters" in caplog.text
    env_admin.delenv(accounts.ADMIN_PASSWORD_ENV)
    assert accounts.ensure_env_admin() is None
    assert accounts.find_by_email(EMAIL) is None


def test_single_user_mode_ignores_it(monkeypatch):
    monkeypatch.setenv(accounts.ADMIN_EMAIL_ENV, EMAIL)
    monkeypatch.setenv(accounts.ADMIN_PASSWORD_ENV, PASSWORD)
    TestClient(create_app()).get("/api/workspaces")
    assert accounts.find_by_email(EMAIL) is None
