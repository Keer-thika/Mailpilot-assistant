"""Mailpilot's own summary email is never analysed; duplicates between an action and a deadline are merged; a reply entry
is not repeated next to its reply task; a meeting that already happened is not "overdue"."""
from datetime import date, datetime, timedelta, timezone

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.agents.reminder import build_reminders, task_reminder
from app.db.models import AnalysisRecord, Notification, ProcessedMessage, Task
from app.monitor.service import MonitorConfig, run_cycle
from app.orchestrator.graph import Deps
from app.orchestrator.runner import run_analysis
from app.schemas.analysis import ActionItem, Classification, Deadline, Meeting, TaskExtraction
from app.schemas.email import EmailMessage
from app.services import dashboard, repo
from app.services.own_digest import is_own_digest
from tests.agents.test_analysis import FakeLLM

USER, OTHER = "me@example.com", "other@example.com"
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
TODAY = date(2026, 1, 5)
DIGEST = "Mailpilot weekly summary · week of 28 Nov"


def mail(mid, subject, sender, thread=None):
    return EmailMessage(message_id=mid, thread_id=thread or mid, sender=sender, subject=subject, body="Respond to the meeting request (overdue)",
                        timestamp=NOW)


class Box:
    def __init__(self, *mails):
        self.mails = {m.message_id: m for m in mails}
        self.reads = []

    def list_message_ids(self, n, label_ids=None, query=None):
        return list(self.mails)[:n]

    def get_message(self, mid):
        self.reads.append(mid)
        return self.mails[mid]

    def thread_has_reply_since(self, thread_id, since_ms):
        return False


def deps(sf, box, llm=None):
    return Deps(session_factory=sf, llm=llm or FakeLLM(), gmail=box)


# ------------------------------------------------------------------------------------------------ own summary email
def test_only_a_summary_from_you_to_you_counts_as_mailpilots_own():
    assert is_own_digest(DIGEST, f"Keerthika <{USER}>", USER) and is_own_digest(DIGEST, USER.upper(), USER)
    assert not is_own_digest(DIGEST, "Eve <eve@evil.com>", USER)  # someone copying the subject must still be analysed
    assert not is_own_digest("Weekly summary", USER, USER) and not is_own_digest(None, None, USER)


def test_the_summary_email_is_skipped_by_the_analysis_and_recorded_as_processed(session_factory, db):
    box, llm = Box(mail("d1", DIGEST, USER)), FakeLLM()
    r = run_analysis(deps(session_factory, box, llm), MemorySaver(), USER, "d1")
    assert r.skipped is True and r.status == "done" and r.analysis is None
    assert llm.calls == [] and db.query(AnalysisRecord).count() == 0 and db.query(Task).count() == 0  # nothing is created from it
    assert db.get(ProcessedMessage, (USER, "d1")).status == "done"
    assert "d1" in dashboard.analyzed_ids(db, USER, ["d1", "x"]) and "x" not in dashboard.analyzed_ids(db, USER, ["d1", "x"])


def test_a_lookalike_from_someone_else_is_analysed_normally(session_factory, db):
    box, llm = Box(mail("e1", DIGEST, "Eve <eve@evil.com>")), FakeLLM()
    r = run_analysis(deps(session_factory, box, llm), MemorySaver(), USER, "e1")
    assert r.skipped is False and llm.calls and db.query(AnalysisRecord).count() == 1


def test_the_monitor_skips_the_summary_and_still_analyses_real_mail(session_factory, db):
    box, llm = Box(mail("d1", DIGEST, USER), mail("n1", "Budget", "Bob <bob@x.com>")), FakeLLM()
    report = run_cycle(USER, session_factory, box, llm, now=NOW, cfg=MonitorConfig(), today=TODAY)
    assert (report.found_new, report.analyzed, report.already_known, report.failed) == (2, 1, 1, 0)
    assert {a.message_id for a in db.query(AnalysisRecord)} == {"n1"}
    again = run_cycle(USER, session_factory, box, llm, now=NOW + timedelta(minutes=5), cfg=MonitorConfig(), today=TODAY)
    assert (again.found_new, again.analyzed) == (0, 0) and box.reads.count("d1") == 1  # not even read a second time


def test_the_manual_analyze_button_skips_the_summary_too(session_factory, db):
    from fastapi.testclient import TestClient

    from app.api.deps import current_user, get_checkpointer, orchestrator_deps
    from app.db.session import get_db
    from app.main import create_app

    box = Box(mail("d1", DIGEST, USER), mail("n1", "Budget", "Bob <bob@x.com>"))
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: USER
    app.dependency_overrides[orchestrator_deps] = lambda: deps(session_factory, box)
    app.dependency_overrides[get_checkpointer] = lambda: MemorySaver()
    c = TestClient(app)
    first = c.post("/emails/sync?max_results=5").json()
    assert (first["analyzed"], first["failed"], first["already_analyzed"]) == (1, 0, 1)
    assert {a.message_id for a in db.query(AnalysisRecord)} == {"n1"}
    second = c.post("/emails/sync?max_results=5").json()
    assert (second["analyzed"], second["already_analyzed"]) == (0, 2) and box.reads.count("d1") == 1


def test_summary_emails_already_analysed_are_cleaned_up_safely(db):
    def analysed(mid, subject, sender, user=USER):
        db.add(AnalysisRecord(user_email=user, message_id=mid, thread_id=mid, sender=sender, subject=subject, received_at=NOW, category="normal",
                              intent="information", confidence=1, analyzed_at=NOW))
        db.add(Task(user_email=user, message_id=mid, thread_id=mid, kind="action", description=f"task of {mid}", status="open"))
        db.add(Notification(user_email=user, key=f"k{mid}{user}", kind="task_overdue", severity="high", text="x", message_id=mid))

    analysed("d1", DIGEST, f"Keerthika <{USER}>")
    analysed("d2", DIGEST, USER)
    analysed("eve", DIGEST, "Eve <eve@evil.com>")  # a lookalike from someone else: kept
    analysed("real", "Budget", "Bob <bob@x.com>")
    analysed("d1", DIGEST, f"O <{OTHER}>", user=OTHER)  # another user's own summary (their id, their data)
    db.commit()
    assert repo.purge_own_digests(db, USER) == 2
    left = {(a.user_email, a.message_id) for a in db.query(AnalysisRecord)}
    assert left == {(USER, "eve"), (USER, "real"), (OTHER, "d1")}
    assert {(t.user_email, t.message_id) for t in db.query(Task)} == left
    assert {(n.user_email, n.message_id) for n in db.query(Notification)} == left
    assert {m.message_id for m in db.query(ProcessedMessage).filter_by(user_email=USER, status="done")} == {"d1", "d2"}
    assert repo.purge_own_digests(db, USER) == 0  # safe to repeat
    assert repo.purge_own_digests(db) == 1 and db.query(AnalysisRecord).count() == 2  # and for everyone


# ------------------------------------------------------------------------------------------------ action vs deadline
def meta(mid="e1", thread="tA"):
    return {"message_id": mid, "thread_id": thread, "sender": "Bob <bob@x.com>", "subject": "Mail pilot meeting", "timestamp": NOW.isoformat()}


def analyse(db, actions=(), deadlines=(), meetings=(), mid="e1", thread="tA"):
    ex = TaskExtraction(action_items=list(actions), deadlines=list(deadlines), meetings=list(meetings))
    repo.save_analysis(db, USER, meta(mid, thread), Classification(category="important", intent="request", confidence=0.9, reason="r"), None, ex, None)


def rows(db):
    db.expire_all()
    return sorted(db.query(Task).all(), key=lambda t: t.id)


def test_an_action_and_a_deadline_that_say_the_same_thing_become_one_action_with_the_date(db):
    analyse(db, [ActionItem(description="Respond to the meeting request regarding the 3:30 PM team meeting")],
            [Deadline(description="Respond to the meeting request for the 3:30 PM team meeting (overdue)", date="2026-11-25")])
    [t] = rows(db)
    assert (t.kind, t.due) == ("action", "2026-11-25")
    assert t.description == "Respond to the meeting request regarding the 3:30 PM team meeting"
    assert t.alt_descriptions == ["Respond to the meeting request for the 3:30 PM team meeting (overdue)"]
    analyse(db, [ActionItem(description="Respond to the meeting request regarding the 3:30 PM team meeting")],
            [Deadline(description="Respond to the meeting request for the 3:30 PM team meeting (overdue)", date="2026-11-25")])
    assert len(rows(db)) == 1  # and re-analysis keeps it one


def test_a_related_but_different_deadline_and_a_meeting_stay_separate(db):
    analyse(db, [ActionItem(description="Cancel the permanent deletion to recover the project")],
            [Deadline(description="Project will be permanently deleted unless recovered", date="2026-12-25")],
            [Meeting(title="Confirm the permanent deletion project", start="2026-12-25")])
    assert sorted((t.kind, t.description) for t in rows(db)) == [
        ("action", "Cancel the permanent deletion to recover the project"),
        ("deadline", "Project will be permanently deleted unless recovered"),
        ("meeting", "Confirm the permanent deletion project")]


def test_a_meeting_is_never_merged_into_an_action_even_with_the_same_words(db):
    analyse(db, [ActionItem(description="Mail pilot meeting")], meetings=[Meeting(title="Mail pilot meeting", start="2026-01-05T14:30:00")])
    assert sorted(t.kind for t in rows(db)) == ["action", "meeting"]


def test_old_action_and_deadline_duplicates_are_merged_by_the_startup_tidy(db):
    db.add_all([
        Task(user_email=USER, message_id="e1", thread_id="tA", kind="action", description="Respond to the meeting request regarding the 3:30 PM team meeting", due="2026-11-25"),
        Task(user_email=USER, message_id="e1", thread_id="tA", kind="deadline", description="Respond to the meeting request for the 3:30 PM team meeting (overdue)", due="2026-11-25"),
        Task(user_email=USER, message_id="e1", thread_id="tA", kind="deadline", description="Respond to the meeting request for the 3:30 PM team meeting", due="2026-11-25", status="done"),
    ])
    db.commit()
    assert repo.consolidate_tasks(db)["merged"] == 1
    assert [(t.kind, t.status) for t in rows(db)] == [("action", "open"), ("deadline", "done")]  # the finished one is untouched


# ------------------------------------------------------------------------------------------------ reminders
def pending(db, mid="e1", thread="tA"):
    db.add(AnalysisRecord(user_email=USER, message_id=mid, thread_id=thread, sender="Bob <bob@x.com>", subject="Q", received_at=NOW - timedelta(days=2),
                          category="important", intent="question", confidence=1, needs_reply=True, analyzed_at=NOW - timedelta(days=2)))
    db.commit()


def kinds(db):
    return sorted(r.kind for r in build_reminders(db, USER, today=TODAY, now=NOW))


def test_a_reply_needed_entry_is_not_repeated_when_the_email_already_has_a_reply_task(db):
    pending(db)
    assert kinds(db) == ["reply_pending"]
    db.add(Task(user_email=USER, message_id="e1", thread_id="tA", kind="action", description="Reply to confirm the meeting", is_reply=True))
    db.commit()
    assert kinds(db) == []  # the task says it already
    db.query(Task).one().status = "done"
    db.commit()
    assert kinds(db) == ["reply_pending"]  # once the task is finished the email still needs attention


def test_a_reply_task_of_another_conversation_does_not_hide_the_entry(db):
    pending(db)
    db.add(Task(user_email=USER, message_id="e9", thread_id="tZ", kind="action", description="Reply to Carol", is_reply=True))
    db.add(Task(user_email=USER, message_id="e1", thread_id="tA", kind="action", description="Send the file", is_reply=False))
    db.commit()
    assert kinds(db) == ["reply_pending"]


def test_a_meeting_that_already_happened_is_not_overdue_but_a_coming_one_is_due_soon():
    assert task_reminder("2026-01-04", TODAY, kind="meeting") is None
    assert task_reminder("2026-01-04", TODAY, kind="action") == ("overdue", "high")
    assert task_reminder("2026-01-05T14:30:00", TODAY, kind="meeting") == ("due_soon", "high")
    assert task_reminder("2026-01-06", TODAY, kind="meeting") == ("due_soon", "high")


def test_no_reminder_is_built_for_a_past_meeting(db):
    db.add(Task(user_email=USER, message_id="e1", kind="meeting", description="Team meeting", due="2026-01-02"))
    db.add(Task(user_email=USER, message_id="e1", kind="action", description="Pay", due="2026-01-02"))
    db.commit()
    assert [(r.kind, r.text) for r in build_reminders(db, USER, today=TODAY, now=NOW)] == [("task_overdue", "Overdue (2026-01-02): Pay")]
