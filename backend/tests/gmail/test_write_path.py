"""Guards for the write path: who can send, and that replies are built correctly."""
import base64
import pathlib
from datetime import datetime, timezone
from email import message_from_bytes

import pytest

from app.gmail.client import GmailClient
from app.gmail.compose import build_reply_mime, reply_recipient, reply_subject, threading_headers
from app.gmail.parser import parse_thread_message
from app.gmail.writer import GmailWriter
from app.schemas.email import ThreadMessage
from tests.conftest import raw_message

APP = pathlib.Path(__file__).resolve().parents[2] / "app"


def test_only_the_reply_service_ever_calls_send():
    callers = [
        str(p.relative_to(APP)).replace("\\", "/")
        for p in APP.rglob("*.py")
        if ".send_message(" in p.read_text(encoding="utf-8")
    ]
    assert callers == ["services/replies.py"]


def test_self_send_is_used_only_by_the_weekly_summary():
    callers = [
        str(p.relative_to(APP)).replace("\\", "/")
        for p in APP.rglob("*.py")
        if ".send_to_self(" in p.read_text(encoding="utf-8")
    ]
    assert callers == ["notifications/weekly_email.py"]


def test_agents_monitor_and_orchestrator_never_import_the_writer():
    for folder in ("agents", "monitor", "orchestrator", "scheduler", "llm"):
        for p in (APP / folder).rglob("*.py"):
            text = p.read_text(encoding="utf-8")
            assert "gmail.writer" not in text and "GmailWriter" not in text, p


def test_read_client_has_no_write_methods():
    assert not [n for n in dir(GmailClient) if any(w in n.lower() for w in ("send", "draft", "delete", "trash", "modify"))]


def test_writer_posts_raw_message_with_thread_id():
    calls = {}

    class Exec:
        def __init__(self, out):
            self.out = out

        def execute(self):
            return self.out

    class Messages:
        def send(self, userId, body):
            calls["send"] = body
            return Exec({"id": "g1"})

    class Svc:
        def users(self):
            return self

        def messages(self):
            return Messages()

    assert GmailWriter(Svc()).send_message(b"Subject: x\r\n\r\nhi", "t9") == "g1"
    assert calls["send"]["threadId"] == "t9"
    assert base64.urlsafe_b64decode(calls["send"]["raw"]).endswith(b"hi")


def test_parse_thread_message_reads_reply_headers():
    raw = raw_message()
    raw["labelIds"] = ["SENT"]
    raw["payload"]["headers"] += [
        {"name": "Message-ID", "value": "<abc@x>"}, {"name": "References", "value": "<r@x>"},
        {"name": "To", "value": "Bob <bob@x.com>"}, {"name": "Reply-To", "value": "support@x.com"},
    ]
    m = parse_thread_message(raw)
    assert m.rfc_message_id == "<abc@x>" and m.references == "<r@x>" and m.from_me is True
    assert m.to == "Bob <bob@x.com>" and m.reply_to == "support@x.com"


def _m(i, sender, mine=False, **kw):
    return ThreadMessage(message_id=str(i), thread_id="t", sender=sender, body="b", from_me=mine,
                         rfc_message_id=f"<{i}@x>", timestamp=datetime(2026, 1, i + 1, tzinfo=timezone.utc), **kw)


def test_recipient_prefers_reply_to_and_skips_own_messages():
    msgs = [_m(1, "Ann <ann@x.com>", reply_to="noreply-team@x.com"), _m(2, "me@x.com", mine=True)]
    assert reply_recipient(msgs, "me@x.com") == "noreply-team@x.com"


def test_followup_to_own_message_goes_to_the_original_recipient():
    msgs = [_m(1, "me@x.com", mine=True, to="Ann <ann@x.com>")]
    assert reply_recipient(msgs, "me@x.com") == "ann@x.com"


def test_subject_prefix_not_doubled():
    assert reply_subject("Budget") == "Re: Budget" and reply_subject("RE: Budget") == "RE: Budget"


def test_threading_headers_point_at_the_last_incoming_message():
    msgs = [_m(1, "ann@x.com", references="<old@x>"), _m(2, "me@x.com", mine=True)]
    assert threading_headers(msgs) == ("<1@x>", "<old@x> <1@x>")


def test_header_injection_is_refused():
    with pytest.raises(ValueError):
        build_reply_mime(to="a@x.com\r\nBcc: evil@x.com", subject="s", body="b", in_reply_to="", references="")
    with pytest.raises(ValueError):
        build_reply_mime(to="a@x.com", subject="s\nBcc: evil@x.com", body="b", in_reply_to="", references="")
    m = message_from_bytes(build_reply_mime(to="a@x.com", subject="s", body="b", in_reply_to="<i@x>", references="<i@x>"))
    assert m["Bcc"] is None and m["In-Reply-To"] == "<i@x>"
