"""Reply tasks are completed automatically when the user replies in their exact thread: from Gmail (the monitor sees it)
or from Mailpilot (a confirmed send). Unrelated tasks stay untouched; repeated cycles complete a task only once.
NOTHING here talks to Gmail: the mailbox and the writer are fakes, and no email is sent."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError

from app.agents import combined, task_extraction
from app.api.deps import current_user, gmail_writer
from app.db.models import AnalysisRecord, Notification, ReplyDraft, Task
from app.db.session import get_db
from app.gmail import auth
from app.main import create_app
from app.monitor import notify
from app.monitor.service import MonitorConfig, run_cycle
from app.schemas.analysis import ActionItem, Classification, Deadline, Meeting, TaskExtraction
from app.services import repo
from tests.agents.test_analysis import FakeLLM

USER, OTHER = "me@example.com", "other@example.com"
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
TODAY = date(2026, 1, 5)
DAY = timedelta(days=1)


# ------------------------------------------------------------------------------------------------ fakes and seeding
class Box:
    """Duck-typed Gmail that, like the real one, answers 'did the user write in this thread AFTER that time?'."""

    def __init__(self, replied_at=None):
        self.replied_at = replied_at or {}  # thread -> when the user wrote in it
        self.error = None
        self.checked = []

    def list_message_ids(self, n, label_ids=None, query=None):
        return []

    def thread_has_reply_since(self, thread_id, since_ms):
        if self.error:
            raise self.error
        self.checked.append(thread_id)
        at = self.replied_at.get(thread_id)
        return at is not None and int(at.timestamp() * 1000) > since_ms


def cycle(sf, box, now=NOW, user=USER):
    return run_cycle(user, sf, box, FakeLLM(), now=now, cfg=MonitorConfig(), today=TODAY)


def email(db, mid, thread, *, user=USER, needs_reply=True, received=NOW - 2 * DAY, handled=False):
    db.add(AnalysisRecord(user_email=user, message_id=mid, thread_id=thread, sender="Bob <bob@x.com>", subject="Q",
                          received_at=received, category="important", intent="question", confidence=1, needs_reply=needs_reply,
                          reply_handled=handled, analyzed_at=received))
    db.commit()


def task(db, mid, thread, desc, *, kind="action", is_reply=False, status="open", user=USER, due="2025-12-01"):
    t = Task(user_email=user, message_id=mid, thread_id=thread, kind=kind, description=desc, due=due, is_reply=is_reply, status=status)
    db.add(t)
    db.commit()
    return t


def states(db):
    db.expire_all()
    return {t.description: (t.status, t.resolution) for t in db.query(Task)}


OPEN, REPLIED, DONE_BY_HAND = ("open", None), ("done", "replied"), ("done", None)


def world(db):
    """A busy mailbox: one thread the user is about to answer, and plenty of things that must NOT change."""
    email(db, "e1", "tA")
    email(db, "e2", "tB")
    email(db, "e3", "tC", needs_reply=False)
    task(db, "e1", "tA", "Respond to the meeting request", is_reply=True)
    task(db, "e1", "tA", "Confirm attendance", is_reply=True)
    task(db, "e1", "tA", "Send the budget file", is_reply=False)  # same thread, but not a reply task
    task(db, "e1", "tA", "Budget deadline", kind="deadline")
    task(db, "e1", "tA", "Team meeting", kind="meeting")
    task(db, "e2", "tB", "Reply to Carol", is_reply=True)  # a different thread
    task(db, "e1", None, "Old reply task without a link", is_reply=True)  # created before threads were linked
    email(db, "e1", "tA", user=OTHER)  # another user with the very same thread id
    task(db, "e1", "tA", "Other user's reply task", is_reply=True, user=OTHER)
    task(db, "e1", "tA", "Already closed by hand", is_reply=True, status="done")
    task(db, "e1", "tA", "Dismissed by hand", is_reply=True, status="dismissed")


# ------------------------------------------------------------------------------------------------ Gmail reply (monitor)
def test_a_reply_from_gmail_completes_only_the_reply_tasks_of_that_thread(session_factory, db):
    world(db)
    report = cycle(session_factory, Box({"tA": NOW - timedelta(hours=1)}))
    assert report.replies_resolved == 1 and report.reply_tasks_completed == 2
    assert states(db) == {
        "Respond to the meeting request": REPLIED,
        "Confirm attendance": REPLIED,
        "Send the budget file": OPEN,  # unrelated: not classified as a reply task
        "Budget deadline": OPEN,
        "Team meeting": OPEN,
        "Reply to Carol": OPEN,  # another thread
        "Old reply task without a link": OPEN,  # no thread link, never guessed
        "Other user's reply task": OPEN,  # another user, same thread id
        "Already closed by hand": DONE_BY_HAND,  # never rewritten
        "Dismissed by hand": ("dismissed", None),
    }
    assert db.get(AnalysisRecord, (USER, "e1")).reply_handled is True
    assert db.get(AnalysisRecord, (USER, "e2")).reply_handled is False
    assert db.get(AnalysisRecord, (OTHER, "e1")).reply_handled is False


def test_repeated_monitor_cycles_complete_a_task_once_and_never_touch_it_again(session_factory, db):
    world(db)
    box = Box({"tA": NOW - timedelta(hours=1)})
    assert cycle(session_factory, box).reply_tasks_completed == 2
    before = states(db)
    for i in range(1, 4):
        r = cycle(session_factory, box, now=NOW + timedelta(minutes=5 * i))
        assert r.reply_tasks_completed == 0 and r.replies_resolved == 0
    assert states(db) == before
    assert box.checked.count("tA") == 1  # a replied thread is not even asked about again
    t = db.query(Task).filter_by(description="Confirm attendance").one()
    repo.set_task_status(db, USER, t.id, "open")  # the user re-opens it by hand: the email is no longer watched
    assert cycle(session_factory, box, now=NOW + timedelta(hours=1)).reply_tasks_completed == 0
    assert states(db)["Confirm attendance"] == OPEN


def test_no_reply_means_nothing_changes_and_the_thread_is_checked_again_next_time(session_factory, db):
    world(db)
    before = states(db)
    box = Box()
    for i in range(3):
        assert cycle(session_factory, box, now=NOW + timedelta(minutes=5 * i)).reply_tasks_completed == 0
    assert states(db) == before and box.checked.count("tA") == 3
    box.replied_at["tA"] = NOW + timedelta(minutes=20)
    assert cycle(session_factory, box, now=NOW + timedelta(minutes=30)).reply_tasks_completed == 2


def test_a_reply_task_is_completed_even_if_the_email_was_not_flagged_as_needing_a_reply(session_factory, db):
    email(db, "e1", "tA", needs_reply=False)
    task(db, "e1", "tA", "Reply to Bob", is_reply=True)
    assert cycle(session_factory, Box({"tA": NOW})).reply_tasks_completed == 1
    assert states(db) == {"Reply to Bob": REPLIED}


def test_a_reply_does_not_complete_the_reply_task_of_a_newer_email_in_the_same_thread(session_factory, db):
    email(db, "old", "tA", received=NOW - 5 * DAY)
    email(db, "new", "tA", received=NOW - 1 * DAY)  # arrived after the user's reply
    task(db, "old", "tA", "Reply to the first question", is_reply=True)
    task(db, "new", "tA", "Reply to the follow-up question", is_reply=True)
    box = Box({"tA": NOW - 3 * DAY})
    assert cycle(session_factory, box).reply_tasks_completed == 1
    assert states(db) == {"Reply to the first question": REPLIED, "Reply to the follow-up question": OPEN}
    assert db.get(AnalysisRecord, (USER, "new")).reply_handled is False
    box.replied_at["tA"] = NOW - timedelta(hours=1)  # the user answers the follow-up too
    assert cycle(session_factory, box, now=NOW + timedelta(minutes=5)).reply_tasks_completed == 1
    assert states(db)["Reply to the follow-up question"] == REPLIED


def test_a_gmail_error_leaves_the_task_open_and_the_next_cycle_completes_it(session_factory, db):
    email(db, "e1", "tA")
    task(db, "e1", "tA", "Reply to Bob", is_reply=True)
    box = Box({"tA": NOW})
    box.error = HttpError(SimpleNamespace(status=500, reason="x"), b"err")
    r = cycle(session_factory, box)
    assert r.reply_tasks_completed == 0 and states(db) == {"Reply to Bob": OPEN}
    box.error = None
    assert cycle(session_factory, box, now=NOW + timedelta(minutes=5)).reply_tasks_completed == 1


def test_the_reminder_for_a_completed_reply_task_resolves_in_the_same_cycle(session_factory, db):
    email(db, "e1", "tA")
    task(db, "e1", "tA", "Respond to the meeting request", is_reply=True, due="2026-01-01")
    notify.generate_notifications(db, USER, TODAY)
    assert {n.kind for n in db.query(Notification).filter_by(read=False)} == {"task_overdue", "reply_pending"} or db.query(Notification).filter_by(read=False).count() >= 1
    cycle(session_factory, Box({"tA": NOW}))
    db.expire_all()
    assert db.query(Notification).filter_by(read=False).count() == 0
    assert notify.list_notifications(db, USER) == []  # nothing left on the Reminders card


# ------------------------------------------------------------------------------------------------ reply sent from Mailpilot
class Writer:
    """Records what would have been sent. Nothing leaves the machine."""

    def __init__(self):
        self.sent = []

    def send_message(self, mime, thread):
        self.sent.append((mime, thread))
        return "sent-1"

    def delete_draft(self, did):
        pass


@pytest.fixture
def api(db, monkeypatch):
    app = create_app()
    st = SimpleNamespace(user=USER, writer=Writer())
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: st.user
    app.dependency_overrides[gmail_writer] = lambda: st.writer
    monkeypatch.setattr(auth, "has_write_scope", lambda d, u: True)
    return TestClient(app), st


def draft(db, mid="e1", thread="tA"):
    d = ReplyDraft(user_email=USER, message_id=mid, thread_id=thread, to_addr="Bob <bob@x.com>", subject="Re: Q", body="Will do.",
                   in_reply_to="<a@x>", references="<a@x>", status="draft")
    db.add(d)
    db.commit()
    return d


def send(c, d):
    return c.post(f"/reply-drafts/{d.id}/send", json={"confirm": True, "expected_to": d.to_addr})


def test_a_reply_sent_from_mailpilot_completes_the_reply_tasks_of_that_thread_only(api, db):
    c, st = api
    world(db)
    before = states(db)
    r = send(c, draft(db))
    assert r.status_code == 200 and len(st.writer.sent) == 1 and st.writer.sent[0][1] == "tA"
    after = states(db)
    assert {k for k in after if after[k] != before[k]} == {"Respond to the meeting request", "Confirm attendance"}
    assert after["Respond to the meeting request"] == REPLIED and after["Confirm attendance"] == REPLIED
    assert db.get(AnalysisRecord, (USER, "e1")).reply_handled is True and db.get(AnalysisRecord, (USER, "e2")).reply_handled is False


def test_sending_from_mailpilot_updates_reminders_and_tasks_immediately(api, db):
    c, _ = api
    email(db, "e1", "tA")
    task(db, "e1", "tA", "Respond to the meeting request", is_reply=True, due="2026-01-01")
    task(db, "e1", "tA", "Pay the invoice", is_reply=False, due="2026-01-01")
    notify.generate_notifications(db, USER)
    shown = c.get("/notifications").json()
    assert any("Respond to the meeting request" in n["text"] for n in shown)
    send(c, draft(db))
    left = c.get("/notifications").json()  # no monitor cycle in between
    assert not any("Respond to the meeting request" in n["text"] for n in left)
    assert any("Pay the invoice" in n["text"] for n in left)  # the unrelated task still reminds
    open_tasks = [t["description"] for t in c.get("/tasks").json()]
    assert open_tasks == ["Pay the invoice"]


def test_the_same_reply_seen_by_mailpilot_and_then_by_the_monitor_completes_it_once(api, session_factory, db):
    c, _ = api
    email(db, "e1", "tA", received=NOW - 2 * DAY)
    task(db, "e1", "tA", "Reply to Bob", is_reply=True)
    send(c, draft(db))
    assert states(db) == {"Reply to Bob": REPLIED}
    r = cycle(session_factory, Box({"tA": NOW}))
    assert r.reply_tasks_completed == 0 and states(db) == {"Reply to Bob": REPLIED}


def test_a_failed_send_completes_nothing(api, db):
    c, st = api
    email(db, "e1", "tA")
    task(db, "e1", "tA", "Reply to Bob", is_reply=True)

    def boom(mime, thread):
        raise HttpError(SimpleNamespace(status=500, reason="x"), b"err")

    st.writer.send_message = boom
    assert send(c, draft(db)).status_code == 502
    assert states(db) == {"Reply to Bob": OPEN} and db.get(AnalysisRecord, (USER, "e1")).reply_handled is False


def test_marking_an_email_as_replied_completes_its_reply_tasks_and_refreshes_reminders(api, db):
    c, _ = api
    world(db)
    notify.generate_notifications(db, USER)
    r = c.post("/replies/e1/handled")
    assert r.status_code == 200 and r.json()["tasks_completed"] == 2
    assert states(db)["Reply to Carol"] == OPEN and states(db)["Respond to the meeting request"] == REPLIED
    assert not any("Respond to the meeting request" in n["text"] for n in c.get("/notifications").json())
    assert c.post("/replies/e1/handled").json()["tasks_completed"] == 0  # a second click completes nothing more
    assert c.post("/replies/nope/handled").status_code == 404


# ------------------------------------------------------------------------------------------------ the core rule, directly
def test_completion_is_idempotent_and_needs_a_thread_link(db):
    email(db, "e1", "tA")
    task(db, "e1", "tA", "Reply to Bob", is_reply=True)
    assert repo.complete_reply_tasks(db, USER, "tA", NOW) == 1
    db.commit()
    assert repo.complete_reply_tasks(db, USER, "tA", NOW) == 0
    assert repo.complete_reply_tasks(db, USER, None, NOW) == 0 and repo.complete_reply_tasks(db, USER, "", NOW) == 0
    assert repo.complete_reply_tasks(db, USER, "tOther", NOW) == 0 and repo.complete_reply_tasks(db, OTHER, "tA", NOW) == 0


# ------------------------------------------------------------------------------------------------ classification
def meta(mid="e1", thread="tA"):
    return {"message_id": mid, "thread_id": thread, "sender": "Bob <bob@x.com>", "subject": "Q", "timestamp": NOW.isoformat()}


def analyse(db, tasks, mid="e1", thread="tA"):
    repo.save_analysis(db, USER, meta(mid, thread), Classification(category="important", intent="question", confidence=0.9, reason="r"),
                       None, tasks, None)


def test_the_ai_classifies_reply_tasks_explicitly_and_the_task_is_linked_to_its_thread(db):
    analyse(db, TaskExtraction(
        action_items=[ActionItem(description="Respond to the meeting request", is_reply=True),
                      ActionItem(description="Send the budget file")],
        deadlines=[Deadline(description="Budget due", date="2026-01-09")], meetings=[Meeting(title="Sync")]))
    rows = {t.description: t for t in db.query(Task)}
    assert (rows["Respond to the meeting request"].is_reply, rows["Send the budget file"].is_reply) == (True, False)
    assert rows["Budget due"].is_reply is False and rows["Sync"].is_reply is False
    assert {t.thread_id for t in rows.values()} == {"tA"}


def test_the_reply_flag_defaults_to_false_and_accepts_what_the_model_returns():
    assert ActionItem(description="x").is_reply is False
    assert ActionItem.model_validate({"description": "x", "is_reply": True}).is_reply is True
    assert ActionItem.model_validate_json('{"description": "x", "is_reply": "true"}').is_reply is True
    for prompt in (combined.SYSTEM, task_extraction.SYSTEM):
        assert "is_reply" in prompt and "ONLY" in prompt  # the model is told to be strict


def test_re_analysis_keeps_completed_tasks_completed_and_does_not_recreate_them(db):
    first = TaskExtraction(action_items=[ActionItem(description="Reply to Bob", is_reply=True)], deadlines=[], meetings=[])
    analyse(db, first)
    assert repo.complete_reply_tasks(db, USER, "tA", NOW) == 1
    db.commit()
    analyse(db, first)  # the email is analysed again: the completed reply task is NOT brought back
    rows = db.query(Task).order_by(Task.id).all()
    assert [(t.status, t.resolution, t.thread_id) for t in rows] == [("done", "replied", "tA")]


def test_a_stage_retry_keeps_the_thread_link_on_the_new_tasks(db):
    analyse(db, TaskExtraction(action_items=[], deadlines=[], meetings=[]))
    again = TaskExtraction(action_items=[ActionItem(description="Reply to Bob", is_reply=True)], deadlines=[], meetings=[])
    assert repo.apply_stages(db, USER, "e1", None, again, None, {}) is True
    t = db.query(Task).one()
    assert (t.thread_id, t.is_reply) == ("tA", True)


# ------------------------------------------------------------------------------------------------ existing databases
def test_an_existing_database_gets_the_new_task_columns_and_old_tasks_are_never_completed():
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.pool import StaticPool

    from app.db.session import Base, add_missing_columns

    engine_ = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine_)
    with engine_.begin() as c:
        for col in ("thread_id", "is_reply", "resolution"):
            c.execute(text(f"ALTER TABLE tasks DROP COLUMN {col}"))
        c.execute(text("INSERT INTO tasks (user_email, message_id, kind, description, priority, status, created_at) "
                       "VALUES ('old@corp.com','m1','action','Reply to Bob','medium','open','2026-01-01')"))
    added = add_missing_columns(engine_)
    assert {"tasks.thread_id", "tasks.is_reply", "tasks.resolution"} <= set(added)
    assert {"thread_id", "is_reply", "resolution"} <= {c["name"] for c in inspect(engine_).get_columns("tasks")}
    with engine_.connect() as c:
        assert c.execute(text("SELECT thread_id, is_reply, resolution FROM tasks")).one() == (None, 0, None)


def test_a_re_analysis_of_an_email_you_already_replied_to_does_not_bring_back_its_reply_task(db):
    email(db, "e1", "tA", handled=True)
    both = TaskExtraction(
        action_items=[ActionItem(description="Reply to Bob", is_reply=True), ActionItem(description="Send the file")],
        deadlines=[], meetings=[])
    repo.apply_stages(db, USER, "e1", None, both, None, {})
    assert states(db) == {"Reply to Bob": REPLIED, "Send the file": OPEN}  # only the reply task is born completed
