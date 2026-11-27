"""Google OAuth 2.0 (authorization code flow with PKCE) and encrypted token storage."""
import json
import os

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from sqlalchemy.orm import Session

from app.core import security
from app.core.config import get_settings
from app.db.models import OAuthToken


class NotAuthenticated(Exception):
    pass


def build_flow(state: str | None = None, code_verifier: str | None = None) -> Flow:
    s = get_settings()
    if not (s.google_client_id and s.google_client_secret):
        raise RuntimeError("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not set")
    if s.allow_insecure_transport:
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
    # Google may return a superset of scopes if previously granted; don't fail on that.
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
    config = {
        "web": {
            "client_id": s.google_client_id,
            "client_secret": s.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [s.google_redirect_uri],
        }
    }
    return Flow.from_client_config(
        config,
        scopes=list(s.gmail_scopes),
        state=state,
        redirect_uri=s.google_redirect_uri,
        code_verifier=code_verifier,
        autogenerate_code_verifier=code_verifier is None,
    )


def start_login() -> tuple[str, str, str]:
    """Returns (authorization_url, state, code_verifier)."""
    flow = build_flow()
    url, state = flow.authorization_url(
        access_type="offline", prompt="consent", include_granted_scopes="true"
    )
    return url, state, flow.code_verifier


def _revoke_at_google(creds: Credentials) -> None:
    """Best effort: an account that was refused should not keep an authorization for Mailpilot at Google."""
    try:
        import requests

        requests.post(
            "https://oauth2.googleapis.com/revoke",
            params={"token": creds.refresh_token or creds.token},
            timeout=5,
        )
    except Exception:  # noqa: BLE001  (never let cleanup mask the real outcome)
        pass


def finish_login(db: Session, authorization_response: str, state: str, code_verifier: str, authorize=None) -> str:
    """Exchange the code, look up the account email, store encrypted credentials.

    `authorize(email)` runs BEFORE anything is stored and may raise to refuse the account
    (uninvited / deactivated); in that case no credentials are saved.
    """
    from app.gmail.client import GmailClient

    flow = build_flow(state=state, code_verifier=code_verifier)
    flow.fetch_token(authorization_response=authorization_response)
    creds = flow.credentials
    email = GmailClient.from_credentials(creds).get_profile_email().strip().lower()
    if authorize is not None:
        try:
            authorize(email)
        except Exception:
            _revoke_at_google(creds)
            raise
    save_credentials(db, email, creds)
    return email


def save_credentials(db: Session, email: str, creds: Credentials) -> None:
    blob = security.encrypt(creds.to_json())
    row = db.get(OAuthToken, email)
    if row:
        row.encrypted_credentials = blob
    else:
        db.add(OAuthToken(user_email=email, encrypted_credentials=blob))
    db.commit()


def load_credentials(db: Session, email: str) -> Credentials:
    """Load stored credentials, refreshing (and re-saving) if expired."""
    row = db.get(OAuthToken, email)
    if not row:
        raise NotAuthenticated(email)
    info = json.loads(security.decrypt(row.encrypted_credentials))
    try:
        # Refresh with the scopes that were actually GRANTED: asking a read-only authorisation to refresh with
        # newer scopes would fail with invalid_scope and lock existing users out until they sign in again.
        creds = Credentials.from_authorized_user_info(info, info.get("scopes") or list(get_settings().gmail_scopes))
    except ValueError:  # e.g. no refresh_token stored; user must log in again
        raise NotAuthenticated(email)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError:  # revoked or expired refresh token
            raise NotAuthenticated(email)
        save_credentials(db, email, creds)
    return creds


WRITE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"


def has_write_scope(db: Session, email: str) -> bool:
    """True if the stored authorisation includes permission to create drafts / send (granted at sign-in)."""
    row = db.get(OAuthToken, email)
    if not row:
        return False
    try:
        info = json.loads(security.decrypt(row.encrypted_credentials))
    except Exception:  # noqa: BLE001
        return False
    return WRITE_SCOPE in (info.get("scopes") or [])


def revoke_local(db: Session, email: str) -> None:
    row = db.get(OAuthToken, email)
    if row:
        db.delete(row)
        db.commit()
