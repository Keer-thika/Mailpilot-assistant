import base64
import json
import threading
from datetime import date, datetime, timedelta, timezone

import pytest
from googleapiclient.errors import HttpError
from httplib2 import Response

from app.db.models import AnalysisRecord, Draft, MonitorState, Notification, OAuthToken, ProcessedMessage, Task
from app.gmail.client import GmailClient
from app.gmail.parser import parse_message
from app.monitor import notify, push, runner
from app.monitor.service import MonitorConfig, claim, escalate_priorities, finish, run_cycle
from tests.agents.test_analysis import FakeLLM
from tests.conftest import raw_message

USER = "me@example.com"
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
TODAY = date(2026, 1, 5)


class Mailbox:
    """Duck-typed Gmail: newest first, records queries, supports thread-reply lookups."""

    def __init__(self, ids=("m1",), replied_threads=()):
        self.msgs = {i: parse_message(raw_message(i, "t" + i)) for i in ids}
        self.order = list(ids)
        self.replied = set(replied_threads)
        self.queries = []
        self.list_error = None
        self.thread_error = None

    def list_message_ids(self, n, label_ids=None, query=None):
        if self.list_error:
            raise self.list_error
        self.queries.append((label_ids, query))
        return self.order[:n]

    def get_message(self, mid):
        return self.msgs[mid]

    def thread_has_reply_since(self, thread_id, since_ms):
        if self.thread_error:
            raise self.thread_error
        return thread_id in self.replied


def cycle(sf, box, llm=None, cfg=None, now=NOW, user=USER):
    return run_cycle(user, sf, box, llm if llm is not None else FakeLLM(), now=now, cfg=cfg or MonitorConfig(), today=TODAY)


def http_error(status):
    return HttpError(Response({"status": status}), b"")


# ------------------------------------------------------------------ detection + analysis
def test_new_mail_is_analyzed_and_stored(session_factory, db):
    box = Mailbox(["m1", "m2"])
    r = cycle(session_factory, box)
    assert (r.found_new, r.analyzed, r.failed) == (2, 2, 0)
    assert {a.message_id for a in db.query(AnalysisRecord)} == {"m1", "m2"}
    assert {p.status for p in db.query(ProcessedMessage)} == {"done"}
    assert box.queries == [(["INBOX"], "newer_than:3d")]  # only recent inbox mail is considered


def test_second_cycle_does_not_reprocess(session_factory):
    box, llm = Mailbox(["m1", "m2"]), FakeLLM()
    cycle(session_factory, box, llm)
    calls = len(llm.calls)
    r = cycle(session_factory, box, llm)
    assert (r.found_new, r.analyzed, r.already_known) == (0, 0, 2)
    assert len(llm.calls) == calls  # no extra model calls


def test_new_mail_arriving_later_is_picked_up_alone(session_factory):
    box, llm = Mailbox(["m1"]), FakeLLM()
    cycle(session_factory, box, llm)
    box.msgs["m2"] = parse_message(raw_message("m2", "tm2"))
    box.order.insert(0, "m2")
    r = cycle(session_factory, box, llm)
    assert (r.found_new, r.analyzed, r.already_known) == (1, 1, 1)


def test_mail_analysed_manually_is_not_redone(session_factory):
    from app.orchestrator.graph import Deps
    from app.orchestrator.runner import run_analysis
    from langgraph.checkpoint.memory import MemorySaver

    box, llm = Mailbox(["m1"]), FakeLLM()
    run_analysis(Deps(session_factory=session_factory, llm=llm, gmail=box), MemorySaver(), USER, "m1")
    calls = len(llm.calls)
    r = cycle(session_factory, box, llm)
    assert r.analyzed == 0 and r.already_known == 1 and len(llm.calls) == calls


def test_per_cycle_cap_defers_the_rest(session_factory):
    box = Mailbox([f"m{i}" for i in range(8)])
    cfg = MonitorConfig(max_per_cycle=5)
    r1 = cycle(session_factory, box, cfg=cfg)
    assert (r1.analyzed, r1.deferred, r1.found_new) == (5, 3, 8)
    r2 = cycle(session_factory, box, cfg=cfg)
    assert (r2.analyzed, r2.already_known) == (3, 5)


def test_monitor_never_drafts_or_sends(session_factory, db):
    cycle(session_factory, Mailbox(["m1", "m2"]))
    assert db.query(Draft).count() == 0
    banned = [n for n in dir(GmailClient) if any(w in n.lower() for w in ("send", "delete", "trash", "modify"))]
    assert banned == []


# ------------------------------------------------------------------ duplicate protection
def test_claim_is_exclusive_and_done_is_final(session_factory):
    cfg = MonitorConfig()
    with session_factory() as db:
        assert claim(db, USER, "x", NOW, cfg) is True
        assert claim(db, USER, "x", NOW, cfg) is False  # already processing
        finish(db, USER, "x", True, None, NOW, cfg)
        assert claim(db, USER, "x", NOW + timedelta(days=9), cfg) is False  # done is final


def test_stale_claim_from_a_crash_is_reclaimed(session_factory):
    cfg = MonitorConfig(stale_claim_minutes=15)
    with session_factory() as db:
        assert claim(db, USER, "x", NOW, cfg)
        assert not claim(db, USER, "x", NOW + timedelta(minutes=14), cfg)
        assert claim(db, USER, "x", NOW + timedelta(minutes=16), cfg)


def test_second_claim_attempt_loses(session_factory):
    """Of two reclaim attempts on the same stale row only one wins."""
    cfg = MonitorConfig(stale_claim_minutes=1)
    with session_factory() as db:
        claim(db, USER, "x", NOW, cfg)
    later = NOW + timedelta(minutes=5)
    results = []
    for _ in range(2):  # the second attempt sees the first one's fresh claim
        with session_factory() as db:
            results.append(claim(db, USER, "x", later, cfg))
    assert results == [True, False]


def test_overlapping_run_for_same_user_is_skipped(session_factory):
    lock = runner._lock_for("busy@example.com")
    assert lock.acquire(blocking=False)
    try:
        assert runner.run_for_user("busy@example.com", session_factory=session_factory, gmail=Mailbox([]), llm=FakeLLM()) is None
    finally:
        lock.release()
    assert runner.run_for_user("busy@example.com", session_factory=session_factory, gmail=Mailbox([]), llm=FakeLLM()) is not None


# ------------------------------------------------------------------ failures, retries, backoff
def test_failure_is_retried_after_backoff_then_abandoned(session_factory, db):
    box, bad = Mailbox(["m1"]), FakeLLM(fail={"Classification"})
    cfg = MonitorConfig(backoff_minutes=10, max_attempts=3)

    r = cycle(session_factory, box, bad, cfg, now=NOW)
    assert (r.failed, r.analyzed) == (1, 0)
    row = db.get(ProcessedMessage, (USER, "m1"))
    assert row.status == "failed" and row.attempts == 1

    r = cycle(session_factory, box, bad, cfg, now=NOW + timedelta(minutes=5))  # still backing off
    assert (r.failed, r.deferred) == (0, 1)

    r = cycle(session_factory, box, bad, cfg, now=NOW + timedelta(minutes=11))
    db.expire_all()
    assert r.failed == 1 and db.get(ProcessedMessage, (USER, "m1")).attempts == 2

    r = cycle(session_factory, box, bad, cfg, now=NOW + timedelta(minutes=40))
    assert r.gave_up == 1
    db.expire_all()
    assert db.get(ProcessedMessage, (USER, "m1")).status == "gave_up"

    calls = len(bad.calls)
    r = cycle(session_factory, box, bad, cfg, now=NOW + timedelta(days=2))  # never retried again
    assert r.failed == 0 and len(bad.calls) == calls


def test_retry_succeeds_once_the_model_recovers(session_factory, db):
    box, cfg = Mailbox(["m1"]), MonitorConfig()
    cycle(session_factory, box, FakeLLM(fail={"Classification"}), cfg, now=NOW)
    r = cycle(session_factory, box, FakeLLM(), cfg, now=NOW + timedelta(minutes=30))
    assert r.analyzed == 1
    db.expire_all()
    assert db.get(ProcessedMessage, (USER, "m1")).status == "done"
    assert db.get(AnalysisRecord, (USER, "m1")) is not None


def test_stops_after_consecutive_failures_to_protect_quota(session_factory):
    box = Mailbox([f"m{i}" for i in range(5)])
    llm = FakeLLM(fail={"Classification"})
    r = cycle(session_factory, box, llm)
    assert r.failed == 2 and r.deferred == 3
    assert any("Stopped early" in n for n in r.notes)
    assert len(llm.calls) == 2


def test_unexpected_crash_is_contained(session_factory, db):
    class Exploding(Mailbox):
        def get_message(self, mid):
            raise RuntimeError("boom")

    r = cycle(session_factory, Exploding(["m1"]))  # a bug-type error must not escape the monitor
    assert r.failed == 1 and "RuntimeError: boom" in r.errors[0]
    db.expire_all()
    assert db.get(ProcessedMessage, (USER, "m1")).status == "failed"


def test_no_llm_defers_without_claiming(session_factory, db):
    r = run_cycle(USER, session_factory, Mailbox(["m1"]), None, now=NOW, today=TODAY)
    assert r.deferred == 1 and any("GEMINI_API_KEY" in n for n in r.notes)
    assert db.query(ProcessedMessage).count() == 0  # so it is analysed as soon as a key exists


def test_no_gmail_still_runs_local_maintenance(session_factory, db):
    db.add(Task(user_email=USER, message_id="a", kind="action", description="t", due="2026-01-06", priority="low"))
    db.commit()
    r = run_cycle(USER, session_factory, None, FakeLLM(), now=NOW, today=TODAY)
    assert r.errors and "Gmail" in r.errors[0]
    assert r.tasks_escalated == 1


def test_gmail_listing_error_is_recorded_not_raised(session_factory, db):
    box = Mailbox(["m1"])
    box.list_error = http_error(503)
    r = cycle(session_factory, box)
    assert r.analyzed == 0 and "Gmail list failed (503)" in r.errors[0]
    assert db.get(MonitorState, USER).last_error.startswith("Gmail list failed")


# ------------------------------------------------------------------ priority / task status updates
def seed_pending(db, mid="p1", thread="tp1", received=NOW - timedelta(days=1)):
    db.add(AnalysisRecord(user_email=USER, message_id=mid, thread_id=thread, sender="Bob", subject="Q",
                          received_at=received, category="important", intent="question", confidence=1,
                          needs_reply=True, analyzed_at=received))
    db.commit()


def test_reply_detected_in_thread_clears_pending_flag(session_factory, db):
    seed_pending(db)
    r = cycle(session_factory, Mailbox([], replied_threads={"tp1"}))
    assert r.replies_resolved == 1
    db.expire_all()
    assert db.get(AnalysisRecord, (USER, "p1")).reply_handled is True


def test_no_reply_leaves_flag(session_factory, db):
    seed_pending(db)
    r = cycle(session_factory, Mailbox([]))
    assert r.replies_resolved == 0
    assert db.get(AnalysisRecord, (USER, "p1")).reply_handled is False


def test_old_threads_and_thread_errors_are_skipped(session_factory, db):
    seed_pending(db, "old", "told", received=NOW - timedelta(days=60))
    box = Mailbox([], replied_threads={"told"})
    assert cycle(session_factory, box).replies_resolved == 0  # outside the 14-day window
    seed_pending(db, "p2", "tp2")
    box.thread_error = http_error(500)
    r = cycle(session_factory, box)
    assert r.replies_resolved == 0 and any("thread tp2" in e for e in r.errors)


def test_priority_escalation(db):
    db.add_all([
        Task(user_email=USER, message_id="a", kind="action", description="tomorrow", due="2026-01-06", priority="low"),
        Task(user_email=USER, message_id="a", kind="action", description="overdue", due="2025-12-01", priority="medium"),
        Task(user_email=USER, message_id="a", kind="action", description="next month", due="2026-02-01", priority="low"),
        Task(user_email=USER, message_id="a", kind="action", description="done", due="2026-01-06", priority="low", status="done"),
        Task(user_email=USER, message_id="a", kind="action", description="undated", priority="low"),
        Task(user_email="other@x.com", message_id="z", kind="action", description="theirs", due="2026-01-06", priority="low"),
    ])
    db.commit()
    assert escalate_priorities(db, USER, TODAY) == 2
    pr = {t.description: t.priority for t in db.query(Task)}
    assert pr["tomorrow"] == "high" and pr["overdue"] == "high"
    assert pr["next month"] == "low" and pr["done"] == "low" and pr["undated"] == "low" and pr["theirs"] == "low"
    assert escalate_priorities(db, USER, TODAY) == 0  # idempotent


# ------------------------------------------------------------------ reminders / notifications
def seed_overdue(db):
    db.add(Task(user_email=USER, message_id="a", kind="deadline", description="File taxes", due="2026-01-01"))
    db.commit()


def test_notification_created_once(session_factory, db):
    seed_overdue(db)
    r1 = cycle(session_factory, Mailbox([]))
    r2 = cycle(session_factory, Mailbox([]))
    assert r1.notifications_created >= 1 and r2.notifications_created == 0
    assert any("File taxes" in n.text for n in notify.list_notifications(db, USER))


def test_dismissed_notification_does_not_come_back(session_factory, db):
    seed_overdue(db)
    cycle(session_factory, Mailbox([]))
    n = notify.list_notifications(db, USER)[0]
    assert notify.mark_read(db, USER, n.id)
    cycle(session_factory, Mailbox([]))
    assert notify.list_notifications(db, USER) == []
    assert db.query(Notification).filter_by(user_email=USER, key=n.key).count() == 1


def test_notification_auto_resolves_when_task_done(session_factory, db):
    seed_overdue(db)
    cycle(session_factory, Mailbox([]))
    assert notify.list_notifications(db, USER)
    db.query(Task).update({"status": "done"})
    db.commit()
    cycle(session_factory, Mailbox([]))
    assert notify.list_notifications(db, USER) == []


def test_notifications_are_per_user(session_factory, db):
    seed_overdue(db)
    cycle(session_factory, Mailbox([]))
    assert notify.list_notifications(db, "other@x.com") == []
    n = notify.list_notifications(db, USER)[0]
    assert notify.mark_read(db, "other@x.com", n.id) is False


def test_cycle_records_monitor_state(session_factory, db):
    cycle(session_factory, Mailbox(["m1"]))
    st = db.get(MonitorState, USER)
    assert st.last_run_at is not None and st.last_ok_at is not None and st.last_error is None
    assert st.last_counts["analyzed"] == 1


# ------------------------------------------------------------------ push notifications
def claims(**over):
    return {"email": "push@proj.iam.gserviceaccount.com", "email_verified": True, **over}


def test_push_token_verification():
    ok = lambda t: claims()
    sa = "push@proj.iam.gserviceaccount.com"
    assert push.verify_push_token("Bearer abc", "aud", sa, verifier=ok)
    assert not push.verify_push_token(None, "aud", sa, verifier=ok)
    assert not push.verify_push_token("Basic abc", "aud", sa, verifier=ok)
    assert not push.verify_push_token("Bearer abc", "aud", sa, verifier=lambda t: claims(email="evil@x.com"))
    assert not push.verify_push_token("Bearer abc", "aud", sa, verifier=lambda t: claims(email_verified=False))
    assert not push.verify_push_token("Bearer abc", "aud", sa, verifier=lambda t: {})

    def bad(_):
        raise ValueError("bad signature")

    assert not push.verify_push_token("Bearer abc", "aud", sa, verifier=bad)


def envelope(email="Me@Example.com", history="123"):
    data = base64.b64encode(json.dumps({"emailAddress": email, "historyId": history}).encode()).decode()
    return {"message": {"data": data}, "subscription": "s"}


def test_push_body_parsing():
    assert push.parse_push_body(envelope()) == ("me@example.com", "123")
    assert push.parse_push_body({}) is None
    assert push.parse_push_body({"message": {"data": "!!notbase64"}}) is None
    assert push.parse_push_body({"message": {"data": base64.b64encode(b"[]").decode()}}) is None


class WatchGmail:
    def __init__(self, expiration_ms):
        self.calls, self.exp = [], expiration_ms

    def start_watch(self, topic):
        self.calls.append(topic)
        return {"historyId": "99", "expiration": str(self.exp)}


def test_watch_started_and_renewed_only_when_needed(db):
    t0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
    exp = int((t0 + timedelta(days=7)).timestamp() * 1000)
    g = WatchGmail(exp)
    assert push.ensure_watch(db, USER, g, "projects/p/topics/t", now=t0) is True
    assert push.ensure_watch(db, USER, g, "projects/p/topics/t", now=t0 + timedelta(days=3)) is False
    assert push.ensure_watch(db, USER, g, "projects/p/topics/t", now=t0 + timedelta(days=6, hours=2)) is True
    assert len(g.calls) == 2
    assert db.get(MonitorState, USER).watch_history_id == "99"


# ------------------------------------------------------------------ scheduler
def test_scheduler_polling_and_push_intervals():
    from app.core.config import Settings
    from app.scheduler.jobs import build_scheduler, poll_interval_minutes

    poll_only = Settings(monitor_poll_minutes=5)
    assert poll_interval_minutes(poll_only) == 5
    s = build_scheduler(poll_only)
    assert [j.id for j in s.get_jobs()] == ["poll"]  # not started: no thread, no side effects

    pushy = Settings(monitor_poll_minutes=5, gmail_push_topic="projects/p/topics/t",
                     pubsub_audience="https://x/gmail/push", pubsub_service_account="sa@p.iam.gserviceaccount.com")
    assert pushy.push_enabled and poll_interval_minutes(pushy) == 15  # polling relaxes to a safety net
    assert sorted(j.id for j in build_scheduler(pushy).get_jobs()) == ["poll", "renew_watch"]
    assert not Settings(gmail_push_topic="projects/p/topics/t").push_enabled  # partial config = off


def test_concurrent_workers_never_double_claim(tmp_path):
    """Real threads racing on a real SQLite file: exactly one winner per message, every time."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.session import Base

    engine = create_engine(f"sqlite:///{tmp_path/'race.db'}", connect_args={"check_same_thread": False, "timeout": 10})
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    cfg = MonitorConfig()

    def attempt(mid, out, start):
        start.wait()
        with sf() as db:
            out.append(claim(db, USER, mid, NOW, cfg))

    for i in range(25):
        out, start = [], threading.Event()
        threads = [threading.Thread(target=attempt, args=(f"race{i}", out, start)) for _ in range(4)]
        for t in threads:
            t.start()
        start.set()
        for t in threads:
            t.join()
        assert out.count(True) == 1, f"message race{i} claimed {out.count(True)} times"


def test_unreadable_stored_credentials_are_recorded_not_raised(session_factory, db):
    """Regression: found by running the real scheduler with an undecryptable token (it only logged)."""
    db.add(OAuthToken(user_email=USER, encrypted_credentials="garbage"))
    db.commit()
    r = runner.run_for_user(USER, session_factory=session_factory, llm=FakeLLM())
    assert r is not None and "cannot be read" in r.errors[0]
    assert "cannot be read" in db.get(MonitorState, USER).last_error
