"""Read-only Gmail API wrapper. Never sends, modifies or deletes mail.
(Writing lives in app/gmail/writer.py and is deliberately kept out of this class.)"""
from googleapiclient.discovery import build

from app.gmail.parser import parse_message, parse_thread_message
from app.schemas.email import EmailMessage, ThreadMessage


class GmailClient:
    def __init__(self, service):
        self._svc = service

    @classmethod
    def from_credentials(cls, creds) -> "GmailClient":
        return cls(build("gmail", "v1", credentials=creds, cache_discovery=False))

    def get_profile_email(self) -> str:
        return self._svc.users().getProfile(userId="me").execute()["emailAddress"]

    def get_message(self, message_id: str) -> EmailMessage:
        raw = self._svc.users().messages().get(userId="me", id=message_id, format="full").execute()
        return parse_message(raw)

    def fetch_emails(
        self, max_results: int = 20, query: str | None = None, label_ids: list[str] | None = None
    ) -> list[EmailMessage]:
        resp = (
            self._svc.users()
            .messages()
            .list(userId="me", maxResults=max_results, q=query, labelIds=label_ids)
            .execute()
        )
        return [self.get_message(m["id"]) for m in resp.get("messages", [])]

    def list_message_ids(
        self, max_results: int = 10, label_ids: list[str] | None = None, query: str | None = None
    ) -> list[str]:
        """Newest first."""
        resp = (
            self._svc.users().messages()
            .list(userId="me", maxResults=max_results, labelIds=label_ids, q=query)
            .execute()
        )
        return [m["id"] for m in resp.get("messages", [])]

    def thread_has_reply_since(self, thread_id: str, since_ms: int) -> bool:
        """True if the user sent a message in this thread after `since_ms` (epoch millis)."""
        thread = (
            self._svc.users().threads()
            .get(userId="me", id=thread_id, format="metadata", metadataHeaders=["From"])
            .execute()
        )
        return any(
            "SENT" in m.get("labelIds", []) and int(m.get("internalDate", 0)) > since_ms
            for m in thread.get("messages", [])
        )

    def start_watch(self, topic: str) -> dict:
        """Ask Gmail to publish inbox changes to a Pub/Sub topic. Returns {historyId, expiration}."""
        return self._svc.users().watch(userId="me", body={"topicName": topic, "labelIds": ["INBOX"]}).execute()

    # ---- conversation ---------------------------------------------------------------------------
    def get_thread(self, thread_id: str) -> list[ThreadMessage]:
        """All messages of a conversation, oldest first."""
        raw = self._svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
        msgs = [parse_thread_message(m) for m in raw.get("messages", [])]
        return sorted(msgs, key=lambda m: m.timestamp)

    def list_sent(self, max_results: int = 25) -> list[ThreadMessage]:
        """The user's own sent mail, newest first (used only to learn writing style)."""
        resp = self._svc.users().messages().list(userId="me", maxResults=max_results, labelIds=["SENT"]).execute()
        out = []
        for m in resp.get("messages", []):
            raw = self._svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
            out.append(parse_thread_message(raw))
        return out

    # ---- follow-up intelligence (read-only) ---------------------------------------------------------
    def list_sent_thread_ids(self, max_results: int = 10, query: str | None = None) -> list[str]:
        """Conversations the user recently wrote in, newest first."""
        resp = (
            self._svc.users().threads()
            .list(userId="me", maxResults=max_results, labelIds=["SENT"], q=query)
            .execute()
        )
        return [t["id"] for t in resp.get("threads", [])]

    def thread_has_incoming_since(self, thread_id: str, since_ms: int) -> bool:
        """True if someone ELSE wrote in this thread after `since_ms` (epoch millis). Metadata only."""
        thread = (
            self._svc.users().threads()
            .get(userId="me", id=thread_id, format="metadata", metadataHeaders=["From"])
            .execute()
        )
        return any(
            "SENT" not in m.get("labelIds", []) and int(m.get("internalDate", 0)) > since_ms
            for m in thread.get("messages", [])
        )
