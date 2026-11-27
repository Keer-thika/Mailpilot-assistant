"""Optional Gmail push notifications (Google Pub/Sub). Polling always remains the fallback.

Push only WAKES the monitor: the webhook payload is never trusted for email content or analysed.
Requires a Google Cloud Pub/Sub topic + push subscription pointing at a public HTTPS URL for
POST /gmail/push; it cannot work on plain localhost.
"""
import base64
import json
from datetime import datetime, timedelta, timezone
from typing import Callable

from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from sqlalchemy.orm import Session

from app.db.models import MonitorState

RENEW_BEFORE = timedelta(hours=24)  # Gmail watches expire after ~7 days


def verify_push_token(
    authorization: str | None, audience: str, service_account: str,
    verifier: Callable[[str], dict] | None = None,
) -> bool:
    """Accept only requests carrying a Google-signed OIDC token for our configured service account."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return False
    token = authorization[7:].strip()
    try:
        claims = (verifier or (lambda t: id_token.verify_oauth2_token(t, google_requests.Request(), audience)))(token)
    except Exception:  # bad signature, expired, wrong audience, network failure -> reject
        return False
    return claims.get("email_verified") is True and str(claims.get("email", "")).lower() == service_account.lower()


def parse_push_body(body: dict) -> tuple[str, str] | None:
    """Pub/Sub envelope -> (emailAddress, historyId), or None if malformed."""
    try:
        data = json.loads(base64.b64decode(body["message"]["data"]))
        return str(data["emailAddress"]).lower(), str(data.get("historyId", ""))
    except (KeyError, ValueError, TypeError):
        return None


def ensure_watch(db: Session, user_email: str, gmail, topic: str, now: datetime | None = None) -> bool:
    """Start or renew the Gmail watch if missing or expiring within 24h. Returns True if (re)started."""
    now = now or datetime.now(timezone.utc)
    st = db.get(MonitorState, user_email) or MonitorState(user_email=user_email)
    db.add(st)
    exp = st.watch_expires_at
    if exp is not None:
        exp = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        if exp - now > RENEW_BEFORE:
            return False
    resp = gmail.start_watch(topic)
    st.watch_history_id = str(resp.get("historyId", ""))
    st.watch_expires_at = datetime.fromtimestamp(int(resp["expiration"]) / 1000, tz=timezone.utc)
    db.commit()
    return True
