from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.api.deps import gmail_client
from app.db.session import get_db
from app.gmail.client import GmailClient
from app.main import create_app
from tests.conftest import raw_message
from tests.gmail.test_parser_client import FakeGmail


@pytest.fixture
def client(db):
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app, follow_redirects=False), app


def test_health(client):
    c, _ = client
    assert c.get("/health").json() == {"status": "ok"}


def test_emails_requires_auth(client):
    c, _ = client
    assert c.get("/emails").status_code == 401


def test_status_unauthenticated(client):
    c, _ = client
    assert c.get("/auth/status").json() == {"authenticated": False, "email": None, "role": None, "theme": None}


def test_login_redirects_to_google_with_read_and_compose_scopes(client):
    c, _ = client
    r = c.get("/auth/login")
    assert r.status_code in (302, 307)
    u = urlparse(r.headers["location"])
    assert u.netloc == "accounts.google.com"
    assert parse_qs(u.query)["scope"] == [
        "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose"
    ]


def test_callback_rejects_bad_state(client):
    c, _ = client
    c.get("/auth/login")
    r = c.get("/auth/callback?state=forged&code=abc")
    assert r.status_code == 400


def test_callback_without_login_rejected(client):
    c, _ = client
    assert c.get("/auth/callback?state=x&code=abc").status_code == 400


def test_callback_user_denied(client):
    c, _ = client
    assert c.get("/auth/callback?error=access_denied").status_code == 400


def test_emails_endpoint_returns_fields(client):
    c, app = client
    svc = FakeGmail([raw_message("a", "t1"), raw_message("b", "t2")])
    app.dependency_overrides[gmail_client] = lambda: GmailClient(svc)
    r = c.get("/emails?max_results=2")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 2
    assert set(body[0]) >= {"message_id", "thread_id", "sender", "subject", "body", "timestamp"}


def test_emails_max_results_validated(client):
    c, app = client
    app.dependency_overrides[gmail_client] = lambda: GmailClient(FakeGmail([]))
    assert c.get("/emails?max_results=999").status_code == 422


