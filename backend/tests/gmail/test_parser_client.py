from datetime import datetime, timezone

from app.gmail.client import GmailClient
from app.gmail.parser import parse_message
from tests.conftest import b64, raw_message


def test_parse_plain_message():
    m = parse_message(raw_message())
    assert m.message_id == "m1"
    assert m.thread_id == "t1"
    assert m.sender == "Alice <alice@example.com>"
    assert m.subject == "Test subject"
    assert m.body == "Hello world"
    assert m.timestamp == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert "INBOX" in m.labels


def test_html_fallback_strips_tags_and_scripts():
    html = "<html><style>p{}</style><body><p>Hi <b>Bob</b></p><script>evil()</script>&amp; bye</body></html>"
    m = parse_message(raw_message(plain=None, html=html))
    assert "Hi Bob" in m.body and "& bye" in m.body
    assert "evil" not in m.body and "<" not in m.body


def test_plain_preferred_over_html():
    m = parse_message(raw_message(plain="plain text", html="<p>html text</p>"))
    assert m.body == "plain text"


def test_attachments_ignored_and_nested_parts():
    attach = {
        "mimeType": "text/plain",
        "filename": "notes.txt",
        "body": {"data": b64("ATTACHMENT")},
    }
    nested = {"mimeType": "multipart/related", "parts": [
        {"mimeType": "text/plain", "body": {"data": b64("nested body")}}
    ]}
    m = parse_message(raw_message(plain=None, extra_parts=[attach, nested]))
    assert m.body == "nested body"


def test_missing_subject_and_body():
    raw = raw_message(plain=None)
    raw["payload"]["headers"] = []
    m = parse_message(raw)
    assert m.subject == "(no subject)" and m.body == "" and m.sender == ""


def test_unicode_body():
    m = parse_message(raw_message(plain="Grüße — 你好"))
    assert m.body == "Grüße — 你好"


class FakeService:
    """Records every API call so we can assert only read operations happen."""

    def __init__(self, messages):
        self.store = {m["id"]: m for m in messages}
        self.calls = []

    def users(self):
        return self

    def getProfile(self, userId):
        self.calls.append("getProfile")
        return _Exec({"emailAddress": "me@example.com"})

    def list(self, **kw):
        self.calls.append("list")
        self.list_kwargs = kw
        ids = list(self.store)[: kw["maxResults"]]
        return _Exec({"messages": [{"id": i} for i in ids]})

    def get(self, userId, id, format):
        self.calls.append(f"get:{format}")
        return _Exec(self.store[id])


class _Exec:
    def __init__(self, data):
        self.data = data

    def execute(self):
        return self.data


class FakeGmail(FakeService):
    def users(self):
        return self

    def messages(self):  # users().messages()
        return self


def test_fetch_emails_uses_only_read_calls():
    svc = FakeGmail([raw_message("a", "t1"), raw_message("b", "t2"), raw_message("c", "t3")])
    emails = GmailClient(svc).fetch_emails(max_results=2, query="is:unread")
    assert [e.message_id for e in emails] == ["a", "b"]
    assert [e.thread_id for e in emails] == ["t1", "t2"]
    assert svc.list_kwargs["q"] == "is:unread"
    assert set(svc.calls) <= {"list", "get:full"}


def test_fetch_emails_empty_inbox():
    class Empty(FakeGmail):
        def list(self, **kw):
            return _Exec({})

    assert GmailClient(Empty([])).fetch_emails() == []


def test_profile_email():
    assert GmailClient(FakeGmail([])).get_profile_email() == "me@example.com"
