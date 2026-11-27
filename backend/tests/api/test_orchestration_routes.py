import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api.deps import (
    current_user, get_checkpointer, get_llm, get_session_factory_dep, gmail_client,
)
from app.db.session import get_db
from app.gmail.client import GmailClient
from app.main import create_app
from tests.agents.test_analysis import FakeLLM
from tests.conftest import raw_message
from tests.gmail.test_parser_client import FakeGmail

USER = "me@example.com"


@pytest.fixture
def api(db, session_factory):
    app = create_app()
    cp = MemorySaver()
    state = {"user": USER}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_session_factory_dep] = lambda: session_factory
    app.dependency_overrides[get_checkpointer] = lambda: cp
    app.dependency_overrides[current_user] = lambda: state["user"]
    app.dependency_overrides[gmail_client] = lambda: GmailClient(FakeGmail([raw_message("m1", "t1")]))
    app.dependency_overrides[get_llm] = lambda: FakeLLM()
    return TestClient(app), state


def test_analyze_endpoint(api):
    c, _ = api
    r = c.post("/emails/m1/analyze")
    assert r.status_code == 200
    j = r.json()
    assert j["status"] == "done" and j["analysis"]["classification"]["category"] == "normal"
    assert j["analysis"]["summary"] and j["analysis"]["tasks"] and j["analysis"]["reply"]


def test_analyze_requires_login():
    c = TestClient(create_app())
    assert c.post("/emails/m1/analyze").status_code == 401
    assert c.post("/drafts/1/decision", json={"decision": "approve"}).status_code == 401
    assert c.get("/tasks").status_code == 401
    assert c.get("/reminders").status_code == 401


def test_analyze_unknown_message_returns_404(api):
    from googleapiclient.errors import HttpError
    from httplib2 import Response

    class Missing(FakeGmail):
        def get(self, userId, id, format):
            raise HttpError(Response({"status": 404}), b"")

    c, _ = api
    c.app.dependency_overrides[gmail_client] = lambda: GmailClient(Missing([]))
    assert c.post("/emails/zzz/analyze").status_code == 404


def test_draft_approval_flow_over_http(api):
    c, _ = api
    r = c.post("/emails/m1/analyze?draft=true&instructions=be+brief")
    assert r.json()["status"] == "awaiting_approval"
    did = r.json()["draft"]["id"]
    assert [d["status"] for d in c.get("/drafts").json()] == ["pending_approval"]

    r = c.post(f"/drafts/{did}/decision", json={"decision": "edit", "body": "Final text"})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["body"] == "Final text"
    # a second decision is refused
    assert c.post(f"/drafts/{did}/decision", json={"decision": "reject"}).status_code == 409


def test_invalid_decisions_rejected_by_validation(api):
    c, _ = api
    did = c.post("/emails/m1/analyze?draft=true").json()["draft"]["id"]
    assert c.post(f"/drafts/{did}/decision", json={"decision": "send-now"}).status_code == 422
    assert c.post(f"/drafts/{did}/decision", json={"decision": "edit"}).status_code == 422
    assert c.get("/drafts").json()[0]["status"] == "pending_approval"  # still untouched


def test_cannot_decide_someone_elses_draft(api):
    c, state = api
    did = c.post("/emails/m1/analyze?draft=true").json()["draft"]["id"]
    state["user"] = "attacker@example.com"
    assert c.post(f"/drafts/{did}/decision", json={"decision": "approve"}).status_code == 404
    assert c.get("/drafts").json() == []


def test_tasks_and_reminders_endpoints(api):
    c, state = api
    c.post("/emails/m1/analyze")
    tasks = c.get("/tasks").json()
    assert len(tasks) == 1 and tasks[0]["description"] == "Send report"
    assert c.patch(f"/tasks/{tasks[0]['id']}", json={"status": "done"}).json()["status"] == "done"
    assert c.get("/tasks").json() == []
    assert c.patch(f"/tasks/{tasks[0]['id']}", json={"status": "bogus"}).status_code == 422
    state["user"] = "other@example.com"
    assert c.patch(f"/tasks/{tasks[0]['id']}", json={"status": "open"}).status_code == 404
    state["user"] = USER
    assert c.post("/replies/m1/handled").status_code == 200
    assert c.post("/replies/unknown/handled").status_code == 404
    assert c.get("/reminders").status_code == 200
