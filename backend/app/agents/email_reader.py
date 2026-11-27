"""Email Reader agent: the only agent that talks to Gmail."""
from googleapiclient.errors import HttpError

from app.gmail.client import GmailClient
from app.schemas.email import EmailMessage


class ReaderError(RuntimeError):
    pass


def read_email(client: GmailClient | None, message_id: str) -> EmailMessage:
    if client is None:
        raise ReaderError("Gmail is not connected")
    try:
        return client.get_message(message_id)
    except HttpError as exc:
        status = getattr(exc.resp, "status", None)
        raise ReaderError("Message not found" if status == 404 else f"Gmail error ({status})") from exc


def read_recent(client: GmailClient | None, max_results: int = 20, query: str | None = None) -> list[EmailMessage]:
    if client is None:
        raise ReaderError("Gmail is not connected")
    try:
        return client.fetch_emails(max_results=max_results, query=query)
    except HttpError as exc:
        raise ReaderError(f"Gmail error ({getattr(exc.resp, 'status', None)})") from exc
