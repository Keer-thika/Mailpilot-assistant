"""The ONLY place that writes to Gmail: the user's own drafts and sending.

Kept apart from GmailClient on purpose: the analysis pipeline, the monitor and every AI agent only ever receive the
read-only GmailClient, so they cannot send. This class is built solely by the explicit-action reply routes
(api/routes/reply_drafts.py), the weekly summary, and the opt-in automatic follow-up. send_message() is called solely
from services.replies.send_reply(), send_to_self() solely by the weekly summary, send_followup() solely by
services.auto_followup. Nothing here modifies or deletes received mail.
"""
import base64
from email import message_from_bytes
from email.utils import getaddresses

from googleapiclient.discovery import build


class GmailWriter:
    def __init__(self, service):
        self._svc = service

    @classmethod
    def from_credentials(cls, creds) -> "GmailWriter":
        return cls(build("gmail", "v1", credentials=creds, cache_discovery=False))

    @staticmethod
    def _message(mime_bytes: bytes, thread_id: str | None) -> dict:
        body = {"raw": base64.urlsafe_b64encode(mime_bytes).decode()}
        if thread_id:
            body["threadId"] = thread_id
        return body

    def create_draft(self, mime_bytes: bytes, thread_id: str | None) -> str:
        body = {"message": self._message(mime_bytes, thread_id)}
        return self._svc.users().drafts().create(userId="me", body=body).execute()["id"]

    def update_draft(self, draft_id: str, mime_bytes: bytes, thread_id: str | None) -> str:
        body = {"message": self._message(mime_bytes, thread_id)}
        return self._svc.users().drafts().update(userId="me", id=draft_id, body=body).execute()["id"]

    def delete_draft(self, draft_id: str) -> None:
        self._svc.users().drafts().delete(userId="me", id=draft_id).execute()

    def send_message(self, mime_bytes: bytes, thread_id: str | None) -> str:
        """Send. Returns Gmail's id of the sent message."""
        return self._svc.users().messages().send(userId="me", body=self._message(mime_bytes, thread_id)).execute()["id"]

    def send_to_self(self, own_address: str, mime_bytes: bytes) -> str:
        """Send a message from the user's own account to the user's OWN address and nobody else.

        Used only by the opt-in weekly summary (notifications/weekly_email.py). The check is enforced here, in the
        writer itself: exactly one recipient, equal to `own_address`, and no Cc/Bcc. Anything else raises and nothing is sent.
        """
        msg = message_from_bytes(mime_bytes)
        if msg.get("Cc") or msg.get("Bcc") or msg.get("Resent-To"):
            raise ValueError("A self-send may not have Cc or Bcc recipients")
        to = [a.lower() for _, a in getaddresses(msg.get_all("To") or []) if a]
        if to != [own_address.strip().lower()]:
            raise ValueError("A self-send must be addressed to the account owner only")
        return self._svc.users().messages().send(userId="me", body={"raw": base64.urlsafe_b64encode(mime_bytes).decode()}).execute()["id"]

    @staticmethod
    def check_followup(mime_bytes: bytes, thread_id: str, expected_to: str) -> None:
        """Refuse anything that is not a plain one-recipient follow-up inside an existing conversation.

        Enforced in the writer itself (like send_to_self): exactly ONE recipient, equal to `expected_to`; no Cc, Bcc or
        Resent-To; an existing thread; and the X-Mailpilot-Followup marker. Raises ValueError and sends nothing otherwise.
        """
        if not thread_id:
            raise ValueError("A follow-up must be sent inside an existing conversation")
        msg = message_from_bytes(mime_bytes)
        if msg.get("Cc") or msg.get("Bcc") or msg.get("Resent-To"):
            raise ValueError("A follow-up may not have Cc or Bcc recipients")
        if not msg.get("X-Mailpilot-Followup"):
            raise ValueError("Not an automatic follow-up message")
        to = [a.lower() for _, a in getaddresses(msg.get_all("To") or []) if a]
        want = [a.lower() for _, a in getaddresses([expected_to]) if a]
        if len(to) != 1 or to != want:
            raise ValueError("A follow-up must go to the one person you originally wrote to")

    def send_followup(self, mime_bytes: bytes, thread_id: str, expected_to: str) -> str:
        """Send ONE automatic follow-up. Returns Gmail's id of the sent message once Gmail has accepted it.

        Called solely from services.auto_followup, which has already claimed the follow-up atomically so it can never
        send twice. The recipient / thread / marker checks above run again here, as the last line of defence.
        """
        self.check_followup(mime_bytes, thread_id, expected_to)
        return self._svc.users().messages().send(userId="me", body=self._message(mime_bytes, thread_id)).execute()["id"]
