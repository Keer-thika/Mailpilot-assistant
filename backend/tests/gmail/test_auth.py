import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import pytest
from google.oauth2.credentials import Credentials

from app.core import security
from app.db.models import OAuthToken
from app.gmail import auth

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]  # what a stored read-only token holds
LOGIN_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose"]


def make_creds(expired=False, refresh="refresh-secret-xyz"):
    expiry = datetime.now(timezone.utc) + timedelta(hours=-1 if expired else 1)
    return Credentials(
        token="access-secret-abc",
        refresh_token=refresh,
        token_uri="https://oauth2.googleapis.com/token",
        client_id="cid",
        client_secret="csecret",
        scopes=SCOPES,
        expiry=expiry.replace(tzinfo=None),  # google-auth uses naive UTC
    )


def test_login_url_requests_read_and_compose_only_with_pkce_and_state():
    url, state, verifier = auth.start_login()
    q = parse_qs(urlparse(url).query)
    assert q["scope"] == [" ".join(LOGIN_SCOPES)]  # read + drafts/send; nothing that modifies or deletes mail
    assert q["state"] == [state]
    assert q["code_challenge_method"] == ["S256"]
    assert q["access_type"] == ["offline"]
    assert verifier


def test_tokens_are_encrypted_at_rest(db):
    auth.save_credentials(db, "me@example.com", make_creds())
    row = db.get(OAuthToken, "me@example.com")
    assert "access-secret-abc" not in row.encrypted_credentials
    assert "refresh-secret-xyz" not in row.encrypted_credentials
    assert json.loads(security.decrypt(row.encrypted_credentials))["refresh_token"] == "refresh-secret-xyz"


def test_save_then_load_roundtrip_and_upsert(db):
    auth.save_credentials(db, "me@example.com", make_creds())
    auth.save_credentials(db, "me@example.com", make_creds())
    assert db.query(OAuthToken).count() == 1
    creds = auth.load_credentials(db, "me@example.com")
    assert creds.token == "access-secret-abc" and creds.valid


def test_load_unknown_user_raises(db):
    with pytest.raises(auth.NotAuthenticated):
        auth.load_credentials(db, "nobody@example.com")


def test_expired_credentials_are_refreshed_and_saved(db):
    auth.save_credentials(db, "me@example.com", make_creds(expired=True))

    def fake_refresh(self, request):
        self.token = "new-access-token"
        self.expiry = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)

    with patch.object(Credentials, "refresh", fake_refresh):
        creds = auth.load_credentials(db, "me@example.com")
    assert creds.token == "new-access-token"
    stored = json.loads(security.decrypt(db.get(OAuthToken, "me@example.com").encrypted_credentials))
    assert stored["token"] == "new-access-token"


def test_expired_without_refresh_token_requires_login(db):
    auth.save_credentials(db, "me@example.com", make_creds(expired=True, refresh=None))
    with pytest.raises(auth.NotAuthenticated):
        auth.load_credentials(db, "me@example.com")


def test_tampered_or_wrong_key_ciphertext_fails(db):
    auth.save_credentials(db, "me@example.com", make_creds())
    row = db.get(OAuthToken, "me@example.com")
    row.encrypted_credentials = row.encrypted_credentials[:-4] + "AAAA"
    db.commit()
    with pytest.raises(security.TokenCryptoError):
        auth.load_credentials(db, "me@example.com")


def test_revoke_local_deletes_row(db):
    auth.save_credentials(db, "me@example.com", make_creds())
    auth.revoke_local(db, "me@example.com")
    assert db.get(OAuthToken, "me@example.com") is None


def test_revoked_refresh_token_requires_login(db):
    from google.auth.exceptions import RefreshError

    auth.save_credentials(db, "me@example.com", make_creds(expired=True))

    def boom(self, request):
        raise RefreshError("invalid_grant")

    with patch.object(Credentials, "refresh", boom):
        with pytest.raises(auth.NotAuthenticated):
            auth.load_credentials(db, "me@example.com")
