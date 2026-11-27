from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api.deps import current_user, get_checkpointer, get_llm, get_session_factory_dep, gmail_client
from app.core.config import get_settings
from app.db.models import MonitorState
from app.db.session import get_db
from app.main import create_app
from tests.agents.test_monitor import USER, Mailbox
from tests.agents.test_quota import QuotaLLM
from tests.agents.test_analysis import FakeLLM


@pytest.fixture
def api(db, session_factory):
    app = create_app()
    state = {"llm": FakeLLM(), "box": Mailbox(["a", "b", "c"])}
    cp = MemorySaver()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_session_factory_dep] = lambda: session_factory
    app.dependency_overrides[get_checkpointer] = lambda: cp
    app.dependency_overrides[current_user] = lambda: USER
    app.dependency_overrides[get_llm] = lambda: state["llm"]
    app.dependency_overrides[gmail_client] = lambda: state["box"]
    return TestClient(app), state


def paused(db, until, model):
    db.add(MonitorState(user_email=USER, ai_paused_until=until, ai_paused_model=model))
    db.commit()


def test_status_reports_the_pause_for_the_current_model(api, db):
    c, _ = api
    until = datetime.now(timezone.utc) + timedelta(hours=5)
    paused(db, until, get_settings().gemini_model)
    j = c.get("/monitor/status").json()
    assert j["ai_paused_until"] is not None


def test_status_ignores_expired_pauses_and_other_models(api, db):
    c, _ = api
    paused(db, datetime.now(timezone.utc) - timedelta(minutes=1), get_settings().gemini_model)
    assert c.get("/monitor/status").json()["ai_paused_until"] is None
    db.query(MonitorState).delete()
    db.commit()
    paused(db, datetime.now(timezone.utc) + timedelta(hours=5), "some-other-model")
    assert c.get("/monitor/status").json()["ai_paused_until"] is None  # changing GEMINI_MODEL lifts it


def test_status_without_any_state(api):
    c, _ = api
    assert c.get("/monitor/status").json()["ai_paused_until"] is None


def test_manual_sync_stops_at_the_first_daily_quota_error_and_pauses_the_monitor(api, db):
    c, state = api
    llm = QuotaLLM()
    state["llm"] = llm
    r = c.post("/emails/sync?max_results=5").json()
    assert llm.calls == 1  # three new emails, one request: no point trying the rest
    assert r["analyzed"] == 0 and r["failed"] == 1
    assert "daily quota exceeded" in r["errors"][0].lower()
    st = db.get(MonitorState, USER)
    assert st.ai_paused_until is not None and st.ai_paused_model == get_settings().gemini_model
    assert c.get("/monitor/status").json()["ai_paused_until"] is not None


def test_manual_sync_still_stops_after_two_ordinary_failures(api):
    c, state = api
    state["llm"] = FakeLLM(fail={"Classification"})
    r = c.post("/emails/sync?max_results=5").json()
    assert r["failed"] == 2 and r["analyzed"] == 0
