"""Admin console gate.

The console serves full conversation transcripts and the customer directory, so the
gate is the only thing between a public URL and an archive of support conversations.
It is a shared bearer token — demo-grade, documented as such — and these tests pin the
three properties that make it fail safe.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routes import admin

ROUTES = ["/admin/stats", "/admin/conversations", "/admin/customers",
          "/admin/tickets", "/admin/conversations/some-session"]


@pytest.fixture
def client():
    return TestClient(app)


@pytest.mark.parametrize("route", ROUTES)
def test_no_token_configured_hides_every_route(client, route, monkeypatch):
    """A deploy that forgets ADMIN_TOKEN must expose nothing, not everything. This is
    the whole reason the setting has no default."""
    monkeypatch.setattr(admin.settings, "admin_token", "")
    assert client.get(route).status_code == 404


@pytest.mark.parametrize("route", ROUTES)
def test_wrong_token_is_indistinguishable_from_a_missing_route(client, route, monkeypatch):
    """404 and not 401: an unauthenticated caller cannot even confirm the console is
    there, so there is nothing to come back and brute-force."""
    monkeypatch.setattr(admin.settings, "admin_token", "s3cret-token")
    for header in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret-token"},
                   {"Authorization": "Bearer "}, {"Authorization": "Bearer s3cret-toke"}):
        r = client.get(route, headers=header)
        assert r.status_code == 404, f"{route} leaked with {header}"


def test_correct_token_opens_the_console(client, monkeypatch):
    monkeypatch.setattr(admin.settings, "admin_token", "s3cret-token")
    h = {"Authorization": "Bearer s3cret-token"}

    stats = client.get("/admin/stats", headers=h)
    assert stats.status_code == 200
    assert stats.json()["customers"] == 4, "the four seeded demo accounts"

    customers = client.get("/admin/customers", headers=h).json()["customers"]
    assert {c["email"] for c in customers} >= {"ben@brightlabs.io", "ava@acme.com"}

    assert client.get("/admin/conversations", headers=h).status_code == 200
    assert client.get("/admin/tickets", headers=h).status_code == 200


def test_health_reports_whether_the_console_is_on_but_never_the_token(client, monkeypatch):
    monkeypatch.setattr(admin.settings, "admin_token", "s3cret-token")
    body = client.get("/health").text
    assert "s3cret-token" not in body
    assert '"admin_console":true' in body.replace(" ", "")
