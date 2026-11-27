import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api.deps import current_user, get_checkpointer, get_llm, get_session_factory_dep, gmail_client
from app.db.session import get_db
from app.main import create_app
from tests.agents.test_analysis import FakeLLM
from tests.agents.test_complete import BOX_ID, USER, CountingLLM, analyse, deps_for
from tests.agents.test_monitor import Mailbox


@pytest.fixture
def api(db, session_factory):
    app = create_app()
    cp = MemorySaver()
    state = {"user": USER, "llm": FakeLLM(), "box": Mailbox([BOX_ID])}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_session_factory_dep] = lambda: session_factory
    app.dependency_overrides[get_checkpointer] = lambda: cp
    app.dependency_overrides[current_user] = lambda: state["user"]
    app.dependency_overrides[get_llm] = lambda: state["llm"]
    app.dependency_overrides[gmail_client] = lambda: state["box"]
    return TestClient(app), state


def test_requires_login():
    assert TestClient(create_app()).post("/emails/m1/complete").status_code == 401


def test_unknown_email_is_404(api):
    c, _ = api
    assert c.post("/emails/never-analysed/complete").status_code == 404


def test_retry_fills_the_summary_and_the_feed_reflects_it(api, session_factory):
    c, state = api
    analyse(session_factory, FakeLLM(fail={"Summary"}))
    before = c.get("/dashboard/emails").json()[0]
    assert before["summary"] is None and before["missing"] == ["summary"] and before["errors"] == {"summary": "boom"}

    state["llm"] = CountingLLM()
    r = c.post(f"/emails/{BOX_ID}/complete")
    assert r.status_code == 200 and r.json() == {"completed": ["summary"], "still_missing": [], "errors": {}}
    assert len(state["llm"].calls) == 1

    after = c.get("/dashboard/emails").json()[0]
    assert after["summary"] == "s" and after["missing"] == [] and after["errors"] == {}


def test_retry_that_fails_again_reports_the_reason(api, session_factory):
    c, state = api
    analyse(session_factory, FakeLLM(fail={"Summary"}))
    state["llm"] = FakeLLM(fail={"Summary"})
    j = c.post(f"/emails/{BOX_ID}/complete").json()
    assert j["still_missing"] == ["summary"] and j["errors"] == {"summary": "boom"}
    assert c.get("/dashboard/emails").json()[0]["missing"] == ["summary"]


def test_retry_when_nothing_is_missing_costs_nothing(api, session_factory):
    c, state = api
    analyse(session_factory, FakeLLM())
    state["llm"] = CountingLLM()
    assert c.post(f"/emails/{BOX_ID}/complete").json() == {"completed": [], "still_missing": [], "errors": {}}
    assert state["llm"].calls == []


def test_cannot_retry_someone_elses_analysis(api, session_factory):
    c, state = api
    analyse(session_factory, FakeLLM(fail={"Summary"}))
    state["user"] = "attacker@example.com"
    assert c.post(f"/emails/{BOX_ID}/complete").status_code == 404
