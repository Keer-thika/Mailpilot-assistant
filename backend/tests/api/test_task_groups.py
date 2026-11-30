"""Tasks and reminders grouped per email/conversation: duplicates merged, re-analysis never duplicates, old duplicate
records tidied safely, reminder status carried on the task, each subtask completed on its own."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agents.reminder import build_reminders, task_reminder
from app.api.deps import current_user
from app.db.models import AnalysisRecord, Notification, Task
from app.db.session import get_db
from app.main import create_app
from app.monitor import notify
from app.schemas.analysis import ActionItem, Classification, Deadline, Meeting, TaskExtraction
from app.services import repo
from app.services import task_dedupe as dd

USER, OTHER = "me@example.com", "other@example.com"
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------------------------------------ helpers
def meta(mid="e1", thread="tA", ts=NOW):
    return {"message_id": mid, "thread_id": thread, "sender": "Bob <bob@x.com>", "subject": "Mail pilot meeting", "timestamp": ts.isoformat()}


def analyse(db, actions=(), deadlines=(), meetings=(), mid="e1", thread="tA", ts=NOW, user=USER):
    ex = TaskExtraction(action_items=list(actions), deadlines=list(deadlines), meetings=list(meetings))
    repo.save_analysis(db, user, meta(mid, thread, ts), Classification(category="important", intent="request", confidence=0.9, reason="r"),
                       None, ex, None)
    return ex


def A(text, due=None, reply=False, priority="medium"):
    return ActionItem(description=text, due_date=due, is_reply=reply, priority=priority)


def rows(db, user=USER):
    db.expire_all()
    return sorted(db.query(Task).filter_by(user_email=user).all(), key=lambda t: t.id)


def texts(db, status="open"):
    return sorted(t.description for t in rows(db) if t.status == status)


# ------------------------------------------------------------------------------------------------ the matching rules
def test_normalising_makes_the_same_request_look_the_same():
    assert dd.tokens("Respond to the meeting request") == dd.tokens("Replying to the meeting request")
    assert dd.task_key("action", False, "Pay the invoice") == dd.task_key("action", False, "Please pay invoice!")
    assert dd.task_key("action", False, "Pay the invoice") != dd.task_key("action", False, "Pay the deposit")
    assert dd.task_key("action", True, "anything") == dd.task_key("action", True, "something else") == "reply"
    assert dd.similar("Send the budget file", "Send budget file") and not dd.similar("Send the budget file", "Send the budget report")
    assert dd.due_compatible("2026-01-09", None) and dd.due_compatible("2026-01-09", "2026-01-09T10:00") and not dd.due_compatible("2026-01-09", "2026-01-10")


def test_reply_wording_detection_is_only_a_tidy_up_for_old_records():
    assert dd.looks_like_reply("Respond to the meeting request") and dd.looks_like_reply("Confirm attendance by replying")
    assert dd.looks_like_reply("Get back to Ann") and not dd.looks_like_reply("Send the budget file")


# ------------------------------------------------------------------------------------------------ one email, one set of tasks
def test_duplicate_reply_actions_become_one_task_and_the_other_wording_is_kept_as_history(db):
    analyse(db, [A("Respond to the meeting request", reply=True), A("Confirm attendance by replying", reply=True)])
    [t] = rows(db)
    assert t.is_reply is True and t.description == "Respond to the meeting request"
    assert t.alt_descriptions == ["Confirm attendance by replying"]  # nothing useful is thrown away
    assert t.thread_id == "tA" and t.key == "reply"


def test_genuinely_different_actions_stay_separate_subtasks(db):
    analyse(db, [A("Reply to confirm the meeting", reply=True), A("Send the budget file"), A("Send the budget report"),
                 A("Prepare the slides", due="2026-01-09")],
            deadlines=[Deadline(description="Budget due", date="2026-01-09")], meetings=[Meeting(title="Mail pilot meeting", start="2026-01-05T14:30:00")])
    assert texts(db) == ["Budget due", "Mail pilot meeting", "Prepare the slides", "Reply to confirm the meeting",
                         "Send the budget file", "Send the budget report"]


def test_near_identical_non_reply_actions_merge_but_different_dates_do_not(db):
    analyse(db, [A("Pay the invoice", due="2026-01-09"), A("Please pay invoice", due="2026-01-09", priority="high"),
                 A("Pay the invoice", due="2026-01-20")])
    got = rows(db)
    assert len(got) == 2
    merged = next(t for t in got if t.due == "2026-01-09")
    assert merged.priority == "high" and merged.alt_descriptions == ["Please pay invoice"]
    assert next(t for t in got if t.due == "2026-01-20").alt_descriptions in (None, [])


def test_the_earliest_date_and_highest_priority_survive_a_merge(db):
    analyse(db, [A("Reply to Ann", reply=True, priority="low"), A("Confirm by replying", due="2026-01-07", reply=True, priority="high")])
    [t] = rows(db)
    assert (t.due, t.priority) == ("2026-01-07", "high")


# ------------------------------------------------------------------------------------------------ re-analysis never duplicates
def test_analysing_the_same_email_again_keeps_one_task_per_thing_and_the_same_ids(db):
    first = [A("Reply to confirm the meeting", reply=True), A("Send the budget file", due="2026-01-09")]
    analyse(db, first)
    ids = [t.id for t in rows(db)]
    for _ in range(3):
        analyse(db, first)
    assert [t.id for t in rows(db)] == ids and len(rows(db)) == 2


def test_re_analysis_refreshes_the_wording_and_drops_what_the_email_no_longer_asks(db):
    analyse(db, [A("Send the budget file"), A("Book the room")])
    analyse(db, [A("Send the budget file now", due="2026-01-08")])
    got = rows(db)
    assert [t.description for t in got] == ["Send the budget file now"] and got[0].due == "2026-01-08"


def test_priority_escalation_survives_re_analysis(db):
    analyse(db, [A("Send the budget file", priority="low")])
    rows(db)[0].priority = "high"
    db.commit()
    analyse(db, [A("Send the budget file", priority="low")])
    assert rows(db)[0].priority == "high"


def test_finished_tasks_are_never_recreated_by_re_analysis(db):
    analyse(db, [A("Reply to confirm the meeting", reply=True), A("Send the budget file"), A("Book the room")])
    done, dismissed = rows(db)[0], rows(db)[1]
    done.status, dismissed.status = "done", "dismissed"
    db.commit()
    analyse(db, [A("Reply to confirm the meeting", reply=True), A("Send the budget file"), A("Book the room")])
    assert [(t.description, t.status) for t in rows(db)] == [
        ("Reply to confirm the meeting", "done"), ("Send the budget file", "dismissed"), ("Book the room", "open")]


def test_an_old_done_reply_task_without_the_flag_is_still_recognised_as_the_same_reply(db):
    db.add(Task(user_email=USER, message_id="e1", thread_id="tA", kind="action", description="Respond to the meeting request", status="done"))
    db.commit()
    analyse(db, [A("Reply to confirm the meeting", reply=True)])
    assert [(t.description, t.status) for t in rows(db)] == [("Respond to the meeting request", "done")]


def test_a_stage_retry_does_not_duplicate_either(db):
    ex = analyse(db, [A("Reply to confirm the meeting", reply=True), A("Send the budget file")])
    assert repo.apply_stages(db, USER, "e1", None, ex, None, {}) is True
    assert repo.apply_stages(db, USER, "e1", None, ex, None, {}) is True
    assert len(rows(db)) == 2


# ------------------------------------------------------------------------------------------------ one conversation
def test_a_later_email_asking_the_same_thing_joins_the_open_task_instead_of_adding_a_copy(db):
    analyse(db, [A("Reply to confirm the meeting", reply=True), A("Send the budget file")], mid="e1", ts=NOW - timedelta(days=2))
    analyse(db, [A("Please respond to the meeting request", reply=True), A("Book the room")], mid="e2", ts=NOW)
    got = rows(db)
    assert texts(db) == ["Book the room", "Reply to confirm the meeting", "Send the budget file"]
    reply = next(t for t in got if t.is_reply)
    assert reply.message_id == "e2" and "Please respond to the meeting request" in reply.alt_descriptions  # answers the newest email
    assert {t.thread_id for t in got} == {"tA"}


def test_a_completed_reply_from_an_older_email_does_not_swallow_a_new_request(db):
    analyse(db, [A("Reply to confirm the meeting", reply=True)], mid="e1", ts=NOW - timedelta(days=2))
    rows(db)[0].status = "done"
    db.commit()
    analyse(db, [A("Reply to confirm the new time", reply=True)], mid="e2", ts=NOW)
    assert [(t.description, t.status) for t in rows(db)] == [("Reply to confirm the meeting", "done"), ("Reply to confirm the new time", "open")]


def test_other_threads_and_other_users_are_never_merged(db):
    analyse(db, [A("Reply to confirm the meeting", reply=True)], mid="e1", thread="tA")
    analyse(db, [A("Reply to confirm the meeting", reply=True)], mid="e2", thread="tB")
    analyse(db, [A("Reply to confirm the meeting", reply=True)], mid="e1", thread="tA", user=OTHER)
    assert len(rows(db)) == 2 and len(rows(db, OTHER)) == 1


def test_a_merged_reply_task_still_completes_when_you_reply_after_the_newest_email(db):
    for mid, days in (("e1", 3), ("e2", 1)):
        db.add(AnalysisRecord(user_email=USER, message_id=mid, thread_id="tA", sender="Bob", subject="Q", received_at=NOW - timedelta(days=days),
                              category="important", intent="request", confidence=1, needs_reply=True, analyzed_at=NOW))
    db.commit()
    analyse(db, [A("Reply to confirm the meeting", reply=True)], mid="e1", ts=NOW - timedelta(days=3))
    analyse(db, [A("Respond to the meeting request", reply=True)], mid="e2", ts=NOW - timedelta(days=1))
    assert repo.complete_reply_tasks(db, USER, "tA", NOW - timedelta(days=2)) == 0  # a reply before the newest email does not close it
    assert repo.complete_reply_tasks(db, USER, "tA", NOW) == 1


# ------------------------------------------------------------------------------------------------ old duplicate records
def legacy(db, mid, desc, *, thread=None, kind="action", due=None, status="open", priority="medium", user=USER):
    t = Task(user_email=user, message_id=mid, thread_id=thread, kind=kind, description=desc, due=due, status=status, priority=priority)
    db.add(t)
    db.commit()
    return t


def test_old_duplicates_are_merged_keeping_state_history_and_different_tasks(db):
    db.add(AnalysisRecord(user_email=USER, message_id="e1", thread_id="tA", sender="Bob", subject="Q", received_at=NOW, category="important",
                          intent="request", confidence=1, analyzed_at=NOW))
    db.commit()
    a = legacy(db, "e1", "Respond to the meeting request regarding the 3:30 PM team meeting", due="2026-01-08")
    b = legacy(db, "e1", "Confirm attendance by replying", due="2026-01-06", priority="high")
    c = legacy(db, "e1", "Send the budget file", due="2026-01-09")
    d = legacy(db, "e1", "Send the budget report", due="2026-01-09")  # different thing: stays
    e = legacy(db, "e1", "Pay the invoice", due="2026-01-09")
    f = legacy(db, "e1", "Please pay invoice", due="2026-01-09")  # duplicate of the one above
    done = legacy(db, "e1", "Respond to the meeting request", status="done")  # finished: never touched
    gone = legacy(db, "e1", "Reply to Ann", status="dismissed")
    other_thread = legacy(db, "e9", "Respond to the meeting request", thread="tZ")
    result = repo.consolidate_tasks(db)
    assert result == {"linked": 8, "merged": 2}
    left = {t.id: t for t in rows(db)}
    assert set(left) == {a.id, c.id, d.id, e.id, done.id, gone.id, other_thread.id}  # the oldest of each duplicate set survives
    assert (left[a.id].due, left[a.id].priority) == ("2026-01-06", "high")  # earliest date, highest priority
    assert left[a.id].alt_descriptions == ["Confirm attendance by replying"] and left[e.id].alt_descriptions == ["Please pay invoice"]
    assert (left[done.id].status, left[gone.id].status) == ("done", "dismissed")
    assert left[a.id].is_reply is False  # tidying never turns an old task into an auto-completing reply task
    assert {t.thread_id for t in left.values() if t.message_id == "e1"} == {"tA"} and all(t.key for t in left.values())
    assert repo.consolidate_tasks(db) == {"linked": 0, "merged": 0}  # safe to run again


def test_consolidation_leaves_other_users_alone_when_asked_for_one(db):
    legacy(db, "e1", "Pay the invoice", due="2026-01-09")
    legacy(db, "e1", "Pay invoice", due="2026-01-09")
    legacy(db, "e1", "Pay the invoice", due="2026-01-09", user=OTHER)
    legacy(db, "e1", "Pay invoice", due="2026-01-09", user=OTHER)
    assert repo.consolidate_tasks(db, USER)["merged"] == 1 and len(rows(db, OTHER)) == 2


# ------------------------------------------------------------------------------------------------ reminder status on the task
def test_the_task_carries_the_same_reminder_status_the_reminders_list_uses():
    today = date(2026, 1, 5)
    assert task_reminder("2026-01-04", today) == ("overdue", "high")
    assert task_reminder("2026-01-05", today) == ("due_soon", "high") and task_reminder("2026-01-06", today) == ("due_soon", "high")
    assert task_reminder("2026-01-07", today) == ("due_soon", "medium")
    assert task_reminder("2026-01-08", today) is None and task_reminder(None, today) is None and task_reminder("bad", today) is None


def test_build_reminders_is_unchanged_by_the_shared_rule(db):
    legacy(db, "e1", "late", due="2026-01-01")
    legacy(db, "e1", "soon", due="2026-01-06")
    legacy(db, "e1", "later", due="2026-02-01")
    got = [(r.kind, r.severity, r.text) for r in build_reminders(db, USER, today=date(2026, 1, 5))]
    assert got == [("task_overdue", "high", "Overdue (2026-01-01): late"), ("task_due_soon", "high", "Due 2026-01-06: soon")]


# ------------------------------------------------------------------------------------------------ the API
@pytest.fixture
def api(db):
    app = create_app()
    st = SimpleNamespace(user=USER)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: st.user
    return TestClient(app), st


def seed_group(db):
    db.add(AnalysisRecord(user_email=USER, message_id="e1", thread_id="tA", sender="Bob <bob@x.com>", subject="Mail pilot meeting",
                          received_at=NOW, category="important", intent="request", confidence=1, analyzed_at=NOW))
    db.commit()
    today = date.today()
    analyse(db, [A("Respond to the meeting request", due=(today - timedelta(days=2)).isoformat(), reply=True),
                 A("Confirm attendance by replying", reply=True), A("Send the budget file", due=(today + timedelta(days=1)).isoformat()),
                 A("Prepare the slides", due=(today + timedelta(days=30)).isoformat()), A("Book the room")])


def test_the_tasks_api_groups_by_email_and_shows_reminder_status_on_each_task(api, db):
    c, _ = api
    seed_group(db)
    got = {t["description"]: t for t in c.get("/tasks").json()}
    assert len(got) == 4  # the two reply wordings are one task
    assert {t["group_id"] for t in got.values()} == {"tA"}
    assert {t["subject"] for t in got.values()} == {"Mail pilot meeting"} and got["Send the budget file"]["sender"] == "Bob <bob@x.com>"
    reply = got["Respond to the meeting request"]
    assert (reply["reminder"], reply["reminder_severity"]) == ("overdue", "high") and reply["alt_descriptions"] == ["Confirm attendance by replying"]
    assert got["Send the budget file"]["reminder"] == "due_soon"
    assert got["Prepare the slides"]["reminder"] is None and got["Book the room"]["reminder"] is None


def test_completing_one_subtask_leaves_the_others_open_and_clears_only_its_reminder_at_once(api, db):
    c, _ = api
    seed_group(db)
    notify.generate_notifications(db, USER)
    before = {n["text"] for n in c.get("/notifications").json()}
    assert any("Respond to the meeting request" in t for t in before) and any("Send the budget file" in t for t in before)
    reply = next(t for t in c.get("/tasks").json() if t["description"] == "Respond to the meeting request")
    r = c.patch(f"/tasks/{reply['id']}", json={"status": "done"})
    assert r.status_code == 200 and r.json()["status"] == "done" and r.json()["reminder"] is None  # its status clears with it
    after = {n["text"] for n in c.get("/notifications").json()}  # no monitor cycle in between
    assert not any("Respond to the meeting request" in t for t in after)
    assert any("Send the budget file" in t for t in after)  # a different action's reminder is untouched
    assert sorted(t["description"] for t in c.get("/tasks").json()) == ["Book the room", "Prepare the slides", "Send the budget file"]


def test_completing_a_task_of_another_email_group_changes_nothing_else(api, db):
    c, _ = api
    seed_group(db)
    analyse(db, [A("Send the budget file", due=(date.today() + timedelta(days=1)).isoformat())], mid="e7", thread="tZ")
    other = next(t for t in c.get("/tasks").json() if t["group_id"] == "tZ")
    c.patch(f"/tasks/{other['id']}", json={"status": "done"})
    assert len([t for t in c.get("/tasks").json() if t["group_id"] == "tA"]) == 4


def test_a_task_never_shows_a_reminder_unless_it_is_open_and_dated(api, db):
    c, _ = api
    seed_group(db)
    done = next(t for t in c.get("/tasks").json() if t["description"] == "Respond to the meeting request")
    c.patch(f"/tasks/{done['id']}", json={"status": "done"})
    shown = c.get("/tasks?status=done").json()
    assert [t["reminder"] for t in shown] == [None]
    assert c.patch("/tasks/99999", json={"status": "done"}).status_code == 404


def test_tasks_without_a_thread_or_subject_still_work(api, db):
    c, _ = api
    legacy(db, "m1", "Old task", due="2999-01-01")
    [t] = c.get("/tasks").json()
    assert t["group_id"] == "m1" and t["subject"] is None and t["thread_id"] is None and t["alt_descriptions"] == []


def test_the_model_is_told_to_give_one_reply_action_and_never_repeat_an_action():
    from app.agents import combined, task_extraction

    for prompt in (combined.SYSTEM, task_extraction.SYSTEM):
        assert "at most ONE reply action" in prompt
        assert "Reply to confirm the meeting" in prompt and "twice" in prompt
