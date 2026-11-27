from datetime import datetime

from pydantic import BaseModel


class EmailMessage(BaseModel):
    message_id: str
    thread_id: str
    sender: str
    subject: str
    body: str
    timestamp: datetime
    labels: list[str] = []


class ThreadMessage(BaseModel):
    """One message of a conversation, with the headers needed to reply inside the same thread."""

    message_id: str
    thread_id: str
    sender: str
    to: str = ""
    cc: str = ""
    reply_to: str = ""
    subject: str = ""
    rfc_message_id: str = ""  # the Message-ID header (not Gmail's id)
    references: str = ""
    body: str = ""
    timestamp: datetime
    from_me: bool = False  # carries Gmail's SENT label
