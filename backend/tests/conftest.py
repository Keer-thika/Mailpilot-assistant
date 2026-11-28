import base64
import os

from cryptography.fernet import Fernet

# Must be set before the app modules read settings.
os.environ["TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["GOOGLE_CLIENT_ID"] = "test-client-id.apps.googleusercontent.com"
os.environ["GOOGLE_CLIENT_SECRET"] = "test-secret"
os.environ["SESSION_SECRET"] = "test-session-secret"
os.environ["DATABASE_URL"] = "sqlite://"  # in-memory
# Pin settings the developer's real .env would otherwise leak into the tests.
for _k, _v in {"GEMINI_API_KEY": "", "GEMINI_MODEL": "test-model", "MONITOR_POLL_MINUTES": "5",
               "MONITOR_MAX_PER_CYCLE": "5", "GMAIL_PUSH_TOPIC": "", "PUBSUB_AUDIENCE": "",
               "PUBSUB_SERVICE_ACCOUNT": "", "BOOTSTRAP_ADMIN_EMAIL": "", "ALLOWED_EMAIL_DOMAINS": ""}.items():
    os.environ[_k] = _v
os.environ["COMBINED_ANALYSIS"] = "false"  # existing tests exercise the 4-call chain; new tests opt in
os.environ["MONITOR_ENABLED"] = "false"  # tests never start the background scheduler
os.environ["NOTIFICATIONS_ENABLED"] = "false"
os.environ["VAPID_PUBLIC_KEY"] = ""
os.environ["VAPID_PRIVATE_KEY"] = ""

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db.session import Base  # noqa: E402
from app.db import models  # noqa: E402,F401


# Set TEST_DATABASE_URL to a PostgreSQL URL to run the whole suite against real PostgreSQL (each test gets
# freshly created tables, so the database must be a throwaway one). Unset = fast in-memory SQLite.
TEST_PG_URL = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture
def db():
    if TEST_PG_URL:
        from app.db.session import make_engine

        engine = make_engine(TEST_PG_URL)
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine, expire_on_commit=False)()
        yield session
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()
        return
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    yield session
    session.close()


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def raw_message(msg_id="m1", thread="t1", plain="Hello world", html=None, extra_parts=None):
    parts = []
    if plain is not None:
        parts.append({"mimeType": "text/plain", "body": {"data": b64(plain)}})
    if html is not None:
        parts.append({"mimeType": "text/html", "body": {"data": b64(html)}})
    parts += extra_parts or []
    return {
        "id": msg_id,
        "threadId": thread,
        "internalDate": "1767225600000",  # 2026-01-01T00:00:00Z
        "labelIds": ["INBOX", "UNREAD"],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": "Alice <alice@example.com>"},
                {"name": "Subject", "value": "Test subject"},
            ],
            "parts": parts,
        },
    }


@pytest.fixture
def session_factory(db):
    return sessionmaker(bind=db.get_bind(), expire_on_commit=False)
