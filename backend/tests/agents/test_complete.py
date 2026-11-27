"""Incomplete analyses: failures are recorded, shown, and retried for the missing stages only."""
from datetime import datetime, timedelta, timezone

import pytest
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.db.models import AnalysisRecord, Task
from app.db.session import Base, add_missing_columns
from app.monitor.service import MonitorConfig, run_cycle
from app.orchestrator.graph import Deps
from app.orchestrator.runner import run_analysis, run_complete
from app.schemas.analysis import Category
from app.services import dashboard, repo
from tests.agents.test_analysis import FakeLLM
from tests.agents.test_monitor import NOW, TODAY, USER, Mailbox

BOX_ID = "m1"


def deps_for(sf, llm, box=None):
    return Deps(session_factory=sf, llm=llm, gmail=box or Mailbox([BOX_ID]))


def analyse(sf, llm, box=None):
    return run_analysis(deps_for(sf, llm, box), MemorySaver(), USER, BOX_ID)


def record(db):
    db.expire_all()
    return db.get(AnalysisRecord, (USER, BOX_ID))


class CountingLLM(FakeLLM):
    """FakeLLM that also reports which schemas were requested."""

    @property
    def stages(self):
        return [c[2].__name__ for c in self.calls]


# ------------------------------------------------------------------ recording failures
def test_failed_summary_is_recorded_with_its_reason(session_factory, db):
    r = analyse(session_factory, FakeLLM(fail={"Summary"}))
    assert r.status == "done" and "summary" in r.errors
    rec = record(db)
    assert rec.summary is None and rec.errors["summary"] == "boom"
    assert rec.reply_reason is not None  # the other stages still ran and were saved
    assert repo.missing_stages(rec) == ["summary"]
    assert db.query(Task).count() == 1


def test_complete_analysis_has_nothing_missing(session_factory, db):
    analyse(session_factory, FakeLLM())
    rec = record(db)
    assert rec.errors == {} and repo.missing_stages(rec) == []


def test_missing_stages_rules():
    def rec(**kw):
        base = dict(category="normal", summary="s", reply_reason="r", errors=None)
        return AnalysisRecord(**{**base, **kw})

    assert repo.missing_stages(rec()) == []
    assert repo.missing_stages(rec(summary=None)) == ["summary"]  # legacy row: no error was recorded
    assert repo.missing_stages(rec(reply_reason=None)) == ["reply"]
    assert repo.missing_stages(rec(errors={"tasks": "x"})) == ["tasks"]
    assert repo.missing_stages(rec(summary=None, reply_reason=None, errors={"tasks": "x"})) == ["summary", "tasks", "reply"]
    for skipped in ("spam", "promotional"):  # deliberately never summarised
        assert repo.missing_stages(rec(category=skipped, summary=None, reply_reason=None)) == []
    assert repo.missing_stages(rec(errors={"draft": "not an analysis stage"})) == []


# ------------------------------------------------------------------ retrying only what is missing
def test_complete_reruns_only_the_missing_stage(session_factory, db):
    analyse(session_factory, FakeLLM(fail={"Summary"}))
    open_task = db.query(Task).one()
    rec = record(db)
    rec.reply_handled = True  # the user already dealt with the reply
    rec.needs_reply = True
    db.commit()

    llm = CountingLLM()
    res = run_complete(deps_for(session_factory, llm), MemorySaver(), USER, BOX_ID)

    assert llm.stages == ["Summary"]  # exactly one model call, not four
    assert res.completed == ["summary"] and res.still_missing == [] and res.errors == {}
    rec = record(db)
    assert rec.summary == "s" and rec.key_points == ["a"]
    assert rec.errors == {} and rec.completion_attempts == 0
    assert rec.reply_handled is True and rec.needs_reply is True  # untouched
    assert [t.id for t in db.query(Task)] == [open_task.id]  # tasks were not re-extracted or duplicated
    assert repo.missing_stages(rec) == []


def test_failed_retry_keeps_the_reason_and_counts_the_attempt(session_factory, db):
    analyse(session_factory, FakeLLM(fail={"Summary"}))
    res = run_complete(deps_for(session_factory, FakeLLM(fail={"Summary"})), MemorySaver(), USER, BOX_ID)
    assert res.still_missing == ["summary"] and res.completed == []
    rec = record(db)
    assert rec.summary is None and rec.errors == {"summary": "boom"} and rec.completion_attempts == 1
    run_complete(deps_for(session_factory, FakeLLM(fail={"Summary"})), MemorySaver(), USER, BOX_ID)
    assert record(db).completion_attempts == 2


def test_partial_retry_success(session_factory, db):
    analyse(session_factory, FakeLLM(fail={"Summary", "TaskExtraction"}))
    assert repo.missing_stages(record(db)) == ["summary", "tasks"]
    res = run_complete(deps_for(session_factory, FakeLLM(fail={"TaskExtraction"})), MemorySaver(), USER, BOX_ID)
    assert res.completed == ["summary"] and res.still_missing == ["tasks"]
    assert repo.missing_stages(record(db)) == ["tasks"]


def test_legacy_row_without_recorded_errors_can_be_completed(session_factory, db):
    """The exact state of the email that prompted this fix: summary blank, no error stored."""
    analyse(session_factory, FakeLLM())
    rec = record(db)
    rec.summary, rec.key_points, rec.errors = None, [], None
    db.commit()
    assert repo.missing_stages(record(db)) == ["summary"]
    res = run_complete(deps_for(session_factory, CountingLLM()), MemorySaver(), USER, BOX_ID)
    assert res.completed == ["summary"] and record(db).summary == "s"


def test_nothing_to_do_or_unknown_email(session_factory):
    analyse(session_factory, FakeLLM())
    llm = CountingLLM()
    assert run_complete(deps_for(session_factory, llm), MemorySaver(), USER, BOX_ID).completed == []
    assert llm.calls == []  # no model call when nothing is missing
    assert run_complete(deps_for(session_factory, llm), MemorySaver(), USER, "never-analysed") is None


def test_promotional_mail_is_never_retried(session_factory, db):
    analyse(session_factory, FakeLLM(category=Category.promotional))
    llm = CountingLLM()
    res = run_complete(deps_for(session_factory, llm), MemorySaver(), USER, BOX_ID)
    assert res.completed == [] and res.still_missing == [] and llm.calls == []


def test_unreadable_email_reports_failure_without_changing_anything(session_factory, db):
    analyse(session_factory, FakeLLM(fail={"Summary"}))

    class Gone(Mailbox):
        def get_message(self, mid):
            from googleapiclient.errors import HttpError
            from httplib2 import Response
            raise HttpError(Response({"status": 404}), b"")

    res = run_complete(deps_for(session_factory, FakeLLM(), Gone([BOX_ID])), MemorySaver(), USER, BOX_ID)
    assert res.still_missing == ["summary"] and "not found" in res.errors["read"].lower()
    assert record(db).summary is None


def test_reanalysis_resets_failure_state(session_factory, db):
    analyse(session_factory, FakeLLM(fail={"Summary"}))
    run_complete(deps_for(session_factory, FakeLLM(fail={"Summary"})), MemorySaver(), USER, BOX_ID)
    analyse(session_factory, FakeLLM())  # a full re-run replaces everything
    rec = record(db)
    assert rec.errors == {} and rec.completion_attempts == 0 and rec.summary == "s"


# ------------------------------------------------------------------ dashboard read side
def test_dashboard_reports_missing_stages_and_reasons(session_factory, db):
    analyse(session_factory, FakeLLM(fail={"Summary"}))
    out = dashboard.to_out(record(db))
    assert out.missing == ["summary"] and out.errors == {"summary": "boom"}


def test_dashboard_handles_rows_with_null_errors(session_factory, db):
    analyse(session_factory, FakeLLM())
    rec = record(db)
    rec.errors, rec.summary = None, None  # row as saved by the previous version of the app
    db.commit()
    out = dashboard.to_out(record(db))
    assert out.errors == {} and out.missing == ["summary"]


# ------------------------------------------------------------------ database upgrade for existing installs
def test_existing_database_gains_the_new_columns_without_losing_data(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path/'old.db'}")
    with engine.begin() as conn:  # the table exactly as the previous version created it
        conn.execute(text(
            "CREATE TABLE analyses (user_email VARCHAR(320) NOT NULL, message_id VARCHAR(64) NOT NULL, "
            "thread_id VARCHAR(64) NOT NULL, sender VARCHAR(400) NOT NULL, subject VARCHAR(400) NOT NULL, "
            "received_at DATETIME NOT NULL, category VARCHAR(20) NOT NULL, intent VARCHAR(20) NOT NULL, "
            "confidence FLOAT NOT NULL, summary TEXT, key_points JSON NOT NULL, needs_reply BOOLEAN NOT NULL, "
            "reply_reason TEXT, reply_by VARCHAR(10), reply_handled BOOLEAN NOT NULL, analyzed_at DATETIME NOT NULL, "
            "PRIMARY KEY (user_email, message_id))"))
        conn.execute(text(
            "INSERT INTO analyses VALUES ('me@example.com','old1','t','Bob','Old subject','2026-01-01 00:00:00',"
            "'important','notification',0.95,NULL,'[]',0,'r',NULL,0,'2026-01-01 00:00:00')"))

    assert add_missing_columns(engine) == ["analyses.errors", "analyses.completion_attempts"]
    assert add_missing_columns(engine) == []  # idempotent

    rec = sessionmaker(bind=engine)().get(AnalysisRecord, ("me@example.com", "old1"))
    assert rec.subject == "Old subject" and rec.category == "important"  # data preserved
    assert rec.errors is None and rec.completion_attempts == 0
    assert repo.missing_stages(rec) == ["summary"]


def test_non_nullable_column_without_default_is_refused_not_guessed(tmp_path, monkeypatch):
    from sqlalchemy import Column, Integer, String, Table

    engine = create_engine(f"sqlite:///{tmp_path/'x.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE probe (id INTEGER PRIMARY KEY)"))
    probe = Table("probe", Base.metadata, Column("id", Integer, primary_key=True), Column("must", String, nullable=False))
    try:
        with pytest.raises(RuntimeError, match="NOT NULL"):
            add_missing_columns(engine)
    finally:
        Base.metadata.remove(probe)


# ------------------------------------------------------------------ monitor retries incomplete analyses
def cycle(sf, box, llm, cfg=None):
    return run_cycle(USER, sf, box, llm, now=NOW, cfg=cfg or MonitorConfig(), today=TODAY)


def test_monitor_fills_in_a_missing_summary_automatically(session_factory, db):
    box = Mailbox([BOX_ID])
    analyse(session_factory, FakeLLM(fail={"Summary"}), box)
    llm = CountingLLM()
    r = cycle(session_factory, box, llm)
    assert r.completed == 1 and r.analyzed == 0
    assert llm.stages == ["Summary"]  # only the failed stage was paid for
    assert record(db).summary == "s"


def test_monitor_gives_up_after_max_attempts(session_factory, db):
    box = Mailbox([BOX_ID])
    analyse(session_factory, FakeLLM(fail={"Summary"}), box)
    bad = CountingLLM(fail={"Summary"})
    cfg = MonitorConfig(max_attempts=3)
    for _ in range(3):
        cycle(session_factory, box, bad, cfg)
    assert record(db).completion_attempts == 3
    calls = len(bad.calls)
    cycle(session_factory, box, bad, cfg)
    assert len(bad.calls) == calls  # no more automatic retries: the user can still press Retry


def test_monitor_failed_completion_is_reported_not_raised(session_factory, db):
    box = Mailbox([BOX_ID])
    analyse(session_factory, FakeLLM(fail={"Summary"}), box)
    r = cycle(session_factory, box, FakeLLM(fail={"Summary"}))
    assert r.completed == 0 and any("summary: boom" in e for e in r.errors)


def test_monitor_retries_share_the_per_cycle_budget(session_factory, db):
    ids = [f"m{i}" for i in range(4)]
    box = Mailbox(ids)
    for i in ids:
        run_analysis(deps_for(session_factory, FakeLLM(fail={"Summary"}), box), MemorySaver(), USER, i)
    llm = CountingLLM()
    r = cycle(session_factory, box, llm, MonitorConfig(max_per_cycle=2))
    assert r.completed == 2 and llm.stages == ["Summary", "Summary"]


def test_monitor_stops_retrying_after_consecutive_failures(session_factory, db):
    ids = [f"m{i}" for i in range(4)]
    box = Mailbox(ids)
    for i in ids:
        run_analysis(deps_for(session_factory, FakeLLM(fail={"Summary"}), box), MemorySaver(), USER, i)
    llm = CountingLLM(fail={"Summary"})
    r = cycle(session_factory, box, llm, MonitorConfig(max_per_cycle=4))
    assert len(llm.calls) == 2 and any("Stopped retrying" in n for n in r.notes)


def test_monitor_without_llm_does_not_touch_incomplete_rows(session_factory, db):
    box = Mailbox([BOX_ID])
    analyse(session_factory, FakeLLM(fail={"Summary"}), box)
    r = run_cycle(USER, session_factory, box, None, now=NOW, today=TODAY)
    assert r.completed == 0 and record(db).completion_attempts == 0
