"""Delivery channels. A channel turns a payload into a message on one device.

Web Push (VAPID) is implemented: it is free, needs no Firebase project, and works on desktop browsers, Android
Chrome and iPhone (iOS 16.4+, once the site is added to the Home Screen). FCM can be added later as another class
with the same `send` method; the dispatcher only knows the `Channel` protocol.
"""
import json
from typing import Protocol

from app.core.config import get_settings
from app.db.models import NotificationEvent, PushSubscription


class PushGone(Exception):
    """The device's subscription no longer exists (uninstalled, permission revoked, expired)."""


class PushFailed(Exception):
    """A temporary or unknown failure: worth retrying later."""


class Channel(Protocol):
    def send(self, sub: PushSubscription, payload: dict, urgent: bool = False) -> None: ...


def build_payload(ev: NotificationEvent, show_details: bool) -> dict:
    """What is sent to the phone. Generic by default: no sender, subject or message text unless the user opted in."""
    return {
        "title": ev.title,
        "body": (ev.detail if show_details and ev.detail else ev.body),
        "url": ev.url,
        "tag": ev.dedupe_key,  # a repeated event replaces the earlier banner instead of stacking
        "kind": ev.kind,
        "id": ev.id,
    }


class WebPushChannel:
    def __init__(self, private_key: str | None = None, subject: str | None = None, timeout: int = 10):
        s = get_settings()
        self.private_key = private_key or s.vapid_private_key
        self.subject = subject or s.vapid_subject
        self.timeout = timeout

    def send(self, sub: PushSubscription, payload: dict, urgent: bool = False) -> None:
        from pywebpush import WebPushException, webpush

        try:
            webpush(
                subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
                data=json.dumps(payload),
                vapid_private_key=self.private_key,
                vapid_claims={"sub": self.subject},
                ttl=4 * 3600 if urgent else 3600,
                headers={"Urgency": "high" if urgent else "normal"},
                timeout=self.timeout,
            )
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                raise PushGone(str(status)) from exc
            raise PushFailed(f"push service answered {status}" if status else f"{type(exc).__name__}") from exc
        except Exception as exc:  # network errors, bad keys...: never crash the scheduler
            raise PushFailed(type(exc).__name__) from exc


def get_channel() -> Channel | None:
    """The configured channel, or None when Web Push is not set up (events are then kept in-app only)."""
    return WebPushChannel() if get_settings().webpush_enabled else None
