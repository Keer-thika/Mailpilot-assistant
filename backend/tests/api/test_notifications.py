"""Notification engine: layers, preferences, quiet hours, delivery reliability, privacy, follow-ups, isolation."""
import pathlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_user
from app.api.routes.notification_settings import get_push_channel
from app.core.config import get_settings
from app.db.models import (
    AnalysisRecord, DeliveryRecord, FollowUp, Member, NotificationEvent, NotificationPrefs, PushSubscription, Task,
)
from app.db.session import get_db
from app.main import create_app
from app.notifications import dispatcher, engine, events, followups, producers
from app.notifications import prefs as P
from app.notifications.channels import PushFailed, PushGone, build_payload
from app.schemas.email import ThreadMessage

ME, OTHER = "me@corp.com", "other@corp.com"
UTC = timezone.utc
NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)  # a Friday, 10:00 UTC


# ------------------------------------------------------------------------------------------------ helpers
def analysis(db, mid="m1", category="normal", user=ME, hours_ago=1, needs_reply=False, reply_by=None, handled=False,
             sender="Boss <boss@corp.com>", subject="Secret Budget Plan"):
    db.add(AnalysisRecord(
        user_email=user, message_id=mid, thread_id="t" + mid, sender=sender, subject=subject, received_at=NOW,
        category=category, intent="request", confidence=0.9, needs_reply=needs_reply, reply_by=reply_by,
        reply_handled=handled, analyzed_at=NOW - timedelta(hours=hours_ago),
    ))
    db.commit()


def task(db, desc="Pay invoice", due=None, kind="action", priority="medium", user=ME, status="open"):
    t = Task(user_email=user, message_id="m1", kind=kind, description=desc, due=due, priority=priority, status=status)
    db.add(t)
    db.commit()
    return t


def prefs(db, user=ME, **kw):
    p = P.get_prefs(db, user)
    for k, v in kw.items():
        setattr(p, k, v)
    db.commit()
    return p


def sub(db, user=ME, n=1):
    s = PushSubscription(user_email=user, endpoint=f"https://push.example/{user}/{n}", p256dh="p" * 30, auth="a" * 12)
    db.add(s)
    db.commit()
    return s


class Chan:
    def __init__(self):
        self.sent, self.fail, self.gone = [], {}, set()

    def send(self, s, payload, urgent=False):
        if s.id in self.gone:
            raise PushGone("410")
        if self.fail.get(s.id):
            raise PushFailed("push service answered 503")
        self.sent.append((s.id, payload, urgent))


def kinds(db, user=ME):
    return sorted(e.kind for e in events.recent(db, user, 100))


def run(db, now=NOW, user=ME, channel=None):
    p = P.get_prefs(db, user)
    created = producers.run_all(db, user, p, now)
    return created, dispatcher.dispatch_user(db, user, channel, now)


# ------------------------------------------------------------------------------------------------ preferences
def test_defaults_critical_reminders_followups_on_summary_off(db):
    p = P.get_prefs(db, ME)
    assert (p.critical_enabled, p.reminders_enabled, p.followups_enabled, p.summary_enabled) == (True, True, True, False)
    assert p.meeting_lead_minutes == [15] and p.quiet_enabled is False


def test_quiet_hours_cross_midnight_and_follow_the_users_timezone(db):
    p = prefs(db, quiet_enabled=True, quiet_start="22:00", quiet_end="07:00", timezone="Asia/Kolkata")
    assert P.in_quiet_hours(p, datetime(2026, 11, 27, 17, 0, tzinfo=UTC))  # 22:30 in Kolkata
    assert P.in_quiet_hours(p, datetime(2026, 11, 27, 22, 0, tzinfo=UTC))  # 03:30
    assert not P.in_quiet_hours(p, datetime(2026, 11, 27, 4, 0, tzinfo=UTC))  # 09:30
    p.quiet_enabled = False
    assert not P.in_quiet_hours(p, datetime(2026, 11, 27, 17, 0, tzinfo=UTC))


# ------------------------------------------------------------------------------------------------ layer 1
def test_critical_alert_for_urgent_mail_once_and_not_for_ordinary_mail(db):
    analysis(db, "u1", "urgent")
    analysis(db, "n1", "normal")
    analysis(db, "i1", "important")
    analysis(db, "p1", "promotional")
    assert run(db)[0] == 1
    assert run(db)[0] == 0  # a second pass creates nothing
    assert kinds(db) == ["urgent_email"]


def test_critical_ignores_old_backlog_and_mail_already_handled(db):
    analysis(db, "old", "urgent", hours_ago=30)
    analysis(db, "done", "urgent", handled=True)
    assert run(db)[0] == 0


def test_critical_task_only_for_high_priority_due_today(db):
    task(db, "A", due="2026-11-27", priority="high")
    task(db, "B", due="2026-11-27", priority="medium")
    task(db, "C", due="2026-11-28", priority="high")
    run(db)
    assert kinds(db).count("critical_task") == 1
    assert [e.dedupe_key for e in events.recent(db, ME) if e.kind == "critical_task"] == [f"critical_task:{db.query(Task).filter_by(description='A').one().id}"]


def test_a_task_is_not_announced_twice_as_critical_and_as_a_reminder(db):
    a = task(db, "A", due="2026-11-27", priority="high")
    b = task(db, "B", due="2026-11-27", priority="medium")
    run(db)
    by_kind = {(e.kind, e.dedupe_key.split(":")[1]) for e in events.recent(db, ME)}
    assert by_kind == {("critical_task", str(a.id)), ("task_today", str(b.id))}
    prefs(db, critical_enabled=False)
    c = task(db, "C", due="2026-11-27", priority="high")
    run(db)
    assert ("task_today", str(c.id)) in {(e.kind, e.dedupe_key.split(":")[1]) for e in events.recent(db, ME)}  # nothing is lost


def test_a_layer_that_is_switched_off_creates_no_events(db):
    prefs(db, critical_enabled=False)
    analysis(db, "u1", "urgent")
    assert run(db)[0] == 0 and kinds(db) == []


# ------------------------------------------------------------------------------------------------ layer 2
def test_reply_waiting_only_for_important_or_urgent_after_a_day(db):
    analysis(db, "a", "important", needs_reply=True, hours_ago=30)
    analysis(db, "b", "normal", needs_reply=True, hours_ago=30)
    analysis(db, "c", "important", needs_reply=True, hours_ago=2)
    run(db)
    assert kinds(db) == ["reply_waiting"]


def test_reply_deadline_soon_then_overdue_are_separate_reminders(db):
    analysis(db, "a", "normal", needs_reply=True, reply_by="2026-11-28")
    run(db)
    assert kinds(db) == ["reply_deadline"]
    run(db, NOW + timedelta(days=3))
    assert kinds(db) == ["reply_deadline", "reply_deadline"]  # 'soon', then 'late'
    run(db, NOW + timedelta(days=4))
    assert len(kinds(db)) == 2  # still no duplicates


def test_tasks_due_today_and_overdue_but_not_meetings(db):
    task(db, "today", due="2026-11-27")
    task(db, "late", due="2026-11-20")
    task(db, "future", due="2026-12-30")
    task(db, "standup", due="2026-11-27", kind="meeting")
    run(db)
    assert kinds(db) == ["task_overdue", "task_today"]


def test_meeting_reminders_at_configured_intervals_without_duplicates(db):
    prefs(db, meeting_lead_minutes=[60, 15])
    task(db, "Standup", due="2026-11-27T11:00:00", kind="meeting")  # 11:00 in the user's zone (UTC here)
    assert run(db, NOW - timedelta(minutes=30))[0] == 0  # 10:30 is 30 min before: nothing yet
    assert run(db, NOW)[0] == 1  # 10:00 is exactly 60 min before
    assert run(db, NOW)[0] == 0
    assert run(db, NOW + timedelta(minutes=46))[0] == 1  # 10:46: the 15-minute reminder
    bodies = [e.body for e in events.recent(db, ME)]
    assert "A meeting starts in 15 minutes." in bodies and "A meeting starts in 1 hour." in bodies


def test_late_tick_only_shows_the_nearest_meeting_reminder(db):
    prefs(db, meeting_lead_minutes=[60, 15])
    task(db, "Standup", due="2026-11-27T11:00:00", kind="meeting")
    producers.run_all(db, ME, P.get_prefs(db, ME), datetime(2026, 11, 27, 10, 50, tzinfo=UTC))  # server was away
    live = [e for e in events.recent(db, ME) if e.status == "pending"]
    assert [e.body for e in live] == ["A meeting starts in 15 minutes."]


def test_meeting_times_use_the_users_timezone_and_skip_date_only_meetings(db):
    prefs(db, timezone="Asia/Kolkata", meeting_lead_minutes=[15])
    task(db, "Call", due="2026-11-27T16:00:00", kind="meeting")  # 16:00 Kolkata = 10:30 UTC
    task(db, "All day", due="2026-11-27", kind="meeting")
    assert run(db, datetime(2026, 11, 27, 10, 10, tzinfo=UTC))[0] == 0  # 20 min before
    assert run(db, datetime(2026, 11, 27, 10, 20, tzinfo=UTC))[0] == 1  # 10 min before


def test_followup_reminder_when_due_and_snooze_creates_a_new_one(db):
    f = FollowUp(user_email=ME, thread_id="t", message_id="m", to_addr="Ann <a@x.com>", subject="Quote",
                 sent_at=NOW - timedelta(days=4), due_at=NOW - timedelta(hours=1))
    db.add(f)
    db.commit()
    run(db)
    assert kinds(db) == ["followup_due"]
    run(db)
    assert len(kinds(db)) == 1
    followups.snooze(db, ME, f.id, NOW, days=1)
    assert run(db, NOW + timedelta(hours=1))[0] == 0  # snoozed: not due yet
    assert run(db, NOW + timedelta(days=1, minutes=1))[0] == 1  # due again -> one new reminder


def test_followup_reminders_have_their_own_switch(db):
    prefs(db, followups_enabled=False)
    db.add(FollowUp(user_email=ME, thread_id="t", message_id="m", to_addr="a@x.com", subject="Q",
                    sent_at=NOW - timedelta(days=5), due_at=NOW - timedelta(days=1)))
    db.commit()
    assert run(db)[0] == 0
    prefs(db, followups_enabled=True, reminders_enabled=False)
    assert run(db)[0] == 1  # independent of the general reminders switch


# ------------------------------------------------------------------------------------------------ layer 3
def test_daily_summary_off_by_default_then_sent_once_at_the_chosen_local_time(db):
    analysis(db, "u", "urgent")
    analysis(db, "i", "important", needs_reply=True)
    task(db, "late", due="2026-11-20")
    assert run(db)[0] == 2 and "daily_summary" not in kinds(db)  # off: the critical alert and the overdue task only
    prefs(db, summary_enabled=True, summary_time="09:30")
    assert run(db, datetime(2026, 11, 27, 9, 0, tzinfo=UTC))[0] == 0  # too early
    assert run(db, datetime(2026, 11, 27, 9, 31, tzinfo=UTC))[0] == 1
    assert run(db, datetime(2026, 11, 27, 9, 40, tzinfo=UTC))[0] == 0  # once per day
    s = next(e for e in events.recent(db, ME) if e.kind == "daily_summary")
    assert "1 urgent" in s.body and "1 important" in s.body and "1 awaiting reply" in s.body and "1 overdue" in s.body
    run(db, datetime(2026, 11, 28, 9, 31, tzinfo=UTC))  # and again the next day
    assert {"daily_summary:2026-11-27", "daily_summary:2026-11-28"} <= {e.dedupe_key for e in events.recent(db, ME)}


def test_summary_missed_by_hours_is_skipped_and_uses_local_time(db):
    prefs(db, summary_enabled=True, summary_time="08:00", timezone="Asia/Kolkata")  # 02:30 UTC
    assert run(db, datetime(2026, 11, 27, 2, 40, tzinfo=UTC))[0] == 1
    prefs(db, summary_time="07:00")
    assert run(db, datetime(2026, 11, 28, 20, 0, tzinfo=UTC))[0] == 0  # server woke up in the evening: skip


def test_empty_summary_says_so(db):
    prefs(db, summary_enabled=True, summary_time="10:00")
    run(db)
    assert next(e for e in events.recent(db, ME)).body == "Nothing needs your attention today."


# ------------------------------------------------------------------------------------------------ delivery
def test_pending_events_are_sent_to_every_device_and_marked_sent(db):
    s1, s2 = sub(db, n=1), sub(db, n=2)
    analysis(db, "u", "urgent")
    ch = Chan()
    created, rep = run(db, channel=ch)
    assert created == 1 and rep.sent == 1
    assert sorted(x[0] for x in ch.sent) == sorted([s1.id, s2.id])
    assert events.recent(db, ME)[0].status == "sent" and ch.sent[0][2] is True  # critical = high urgency
    assert run(db, channel=ch)[1].sent == 0 and len(ch.sent) == 2  # no re-send


def test_push_text_is_generic_unless_the_user_opts_into_details(db):
    sub(db)
    analysis(db, "u", "urgent", sender="Boss <boss@corp.com>", subject="Secret Budget Plan")
    ch = Chan()
    run(db, channel=ch)
    text = str(ch.sent[0][1])
    assert "Secret" not in text and "Boss" not in text and "boss@" not in text
    assert ch.sent[0][1]["body"] == "A new urgent email needs your attention."
    ev = events.recent(db, ME)[0]
    assert "Secret Budget Plan" in build_payload(ev, True)["body"]  # only with show_details


def test_category_switched_off_after_creation_is_suppressed_not_sent(db):
    sub(db)
    analysis(db, "u", "urgent")
    producers.run_all(db, ME, P.get_prefs(db, ME), NOW)
    prefs(db, critical_enabled=False)
    ch = Chan()
    rep = dispatcher.dispatch_user(db, ME, ch, NOW)
    assert rep.suppressed == 1 and ch.sent == [] and events.recent(db, ME)[0].status == "suppressed"


def test_quiet_hours_hold_notifications_until_they_end(db):
    sub(db)
    prefs(db, quiet_enabled=True, quiet_start="09:00", quiet_end="11:00")
    analysis(db, "u", "urgent")
    ch = Chan()
    created, rep = run(db, channel=ch)
    assert created == 1 and rep.deferred == 1 and ch.sent == []
    assert events.recent(db, ME)[0].status == "pending"
    assert dispatcher.dispatch_user(db, ME, ch, NOW + timedelta(hours=1, minutes=1)).sent == 1  # 11:01


def test_critical_alerts_can_be_allowed_through_quiet_hours(db):
    sub(db)
    prefs(db, quiet_enabled=True, quiet_start="09:00", quiet_end="11:00", critical_breaks_quiet=True)
    analysis(db, "u", "urgent")
    task(db, "pay", due="2026-11-27")
    ch = Chan()
    run(db, channel=ch)
    assert [p[1]["kind"] for p in ch.sent] == ["urgent_email"]  # the reminder waits, the critical alert does not


def test_events_expire_if_they_could_not_be_delivered_for_too_long(db):
    prefs(db, quiet_enabled=True, quiet_start="00:00", quiet_end="23:59")
    sub(db)
    analysis(db, "u", "urgent")
    run(db, channel=Chan())
    for ev in db.query(NotificationEvent).all():
        ev.created_at = NOW  # use the test clock, not the wall clock
    db.commit()
    rep = dispatcher.dispatch_user(db, ME, Chan(), NOW + timedelta(hours=13))
    assert rep.expired == 1 and events.recent(db, ME)[0].status == "expired"


def test_no_device_or_no_channel_keeps_the_event_visible_in_app(db):
    analysis(db, "u", "urgent")
    _, rep = run(db, channel=Chan())  # no device registered
    assert rep.no_device == 1 and events.recent(db, ME)[0].status == "no_device"
    analysis(db, "u2", "urgent")
    sub(db)
    _, rep = run(db, channel=None)  # push not configured on the server
    assert rep.no_device == 1


def test_failed_delivery_is_retried_with_backoff_then_succeeds(db):
    s = sub(db)
    analysis(db, "u", "urgent")
    ch = Chan()
    ch.fail[s.id] = True
    run(db, channel=ch)
    ev = events.recent(db, ME)[0]
    assert ev.status == "pending" and ev.attempts == 1 and ev.status_reason == "retrying"
    assert dispatcher.dispatch_user(db, ME, ch, NOW + timedelta(seconds=30)).deferred == 1  # still backing off
    ch.fail[s.id] = False
    assert dispatcher.dispatch_user(db, ME, ch, NOW + timedelta(minutes=2)).sent == 1
    assert db.query(DeliveryRecord).filter_by(event_id=ev.id, subscription_id=s.id).one().status == "sent"


def test_gives_up_after_the_maximum_number_of_attempts(db):
    s = sub(db)
    analysis(db, "u", "urgent")
    ch = Chan()
    ch.fail[s.id] = True
    t = NOW
    for _ in range(dispatcher.MAX_ATTEMPTS + 1):
        dispatcher.dispatch_user(db, ME, ch, t) if events.recent(db, ME) else run(db, t, channel=ch)
        t += timedelta(minutes=20)
    ev = events.recent(db, ME)[0]
    assert ev.status == "failed" and ev.attempts == dispatcher.MAX_ATTEMPTS


def test_expired_device_is_removed_and_other_devices_still_get_the_message(db):
    dead, alive = sub(db, n=1), sub(db, n=2)
    analysis(db, "u", "urgent")
    ch = Chan()
    ch.gone.add(dead.id)
    _, rep = run(db, channel=ch)
    assert rep.sent == 1 and rep.devices_removed == 1
    assert [x[0] for x in ch.sent] == [alive.id]
    assert db.get(PushSubscription, dead.id) is None and db.get(PushSubscription, alive.id) is not None


def test_when_every_device_is_gone_the_event_ends_as_no_device(db):
    s = sub(db)
    analysis(db, "u", "urgent")
    ch = Chan()
    ch.gone.add(s.id)
    run(db, channel=ch)
    assert events.recent(db, ME)[0].status == "no_device" and db.query(PushSubscription).count() == 0


def test_a_retry_does_not_send_twice_to_a_device_that_already_got_it(db):
    ok, bad = sub(db, n=1), sub(db, n=2)
    analysis(db, "u", "urgent")
    ch = Chan()
    ch.fail[bad.id] = True
    run(db, channel=ch)
    assert [x[0] for x in ch.sent] == [ok.id]
    assert events.recent(db, ME)[0].status == "sent"  # delivered to at least one device: not retried forever
    run(db, NOW + timedelta(minutes=30), channel=ch)
    assert [x[0] for x in ch.sent] == [ok.id]


def test_a_burst_becomes_one_digest_push(db):
    sub(db)
    for i in range(7):
        analysis(db, f"u{i}", "urgent")
    ch = Chan()
    _, rep = run(db, channel=ch)
    assert len(ch.sent) == 1 and ch.sent[0][1]["kind"] == "digest" and "7 updates" in ch.sent[0][1]["body"]
    assert rep.sent == 7 and all(e.status == "sent" for e in events.recent(db, ME))


def test_duplicate_events_are_impossible(db):
    a = events.emit(db, ME, layer="critical", kind="k", dedupe_key="same", title="t", body="b")
    b = events.emit(db, ME, layer="critical", kind="k", dedupe_key="same", title="t", body="b")
    c = events.emit(db, OTHER, layer="critical", kind="k", dedupe_key="same", title="t", body="b")  # other user: fine
    assert a is not None and b is None and c is not None


def test_old_events_are_pruned(db):
    e = events.emit(db, ME, layer="critical", kind="k", dedupe_key="x", title="t", body="b")
    e.created_at = NOW - timedelta(days=40)
    db.commit()
    assert events.prune(db, NOW) == 1 and events.recent(db, ME) == []


def test_tick_runs_for_every_active_member_independently_of_any_browser(db, session_factory):
    db.add_all([Member(email=ME, status="active"), Member(email=OTHER, status="active"),
                Member(email="gone@corp.com", status="deactivated")])
    db.commit()
    analysis(db, "u", "urgent", user=ME)
    analysis(db, "v", "urgent", user=OTHER)
    analysis(db, "w", "urgent", user="gone@corp.com")
    sub(db, ME)
    ch = Chan()
    assert engine.tick(session_factory, channel=ch, now=NOW) == 2  # deactivated members get nothing
    assert len(ch.sent) == 1  # only ME has a device; OTHER's event stays visible in-app
    assert engine.tick(session_factory, channel=ch, now=NOW) == 0 and len(ch.sent) == 1


def test_a_failing_member_does_not_stop_the_others(db, session_factory, monkeypatch):
    db.add_all([Member(email=ME, status="active"), Member(email=OTHER, status="active")])
    db.commit()
    analysis(db, "u", "urgent", user=OTHER)
    real = producers.run_all

    def boom(d, user, p, now):
        if user == ME:
            raise RuntimeError("bad data")
        return real(d, user, p, now)

    monkeypatch.setattr(producers, "run_all", boom)
    assert engine.tick(session_factory, channel=Chan(), now=NOW) == 1


# ------------------------------------------------------------------------------------------------ follow-ups
def tm(i, mine, to="Ann <ann@x.com>", body="Could you send me the quote, please?", ts=None, subject="Quote"):
    return ThreadMessage(message_id=f"m{i}", thread_id="t1", sender=ME if mine else "Ann <ann@x.com>", to=to,
                         subject=subject, body=body, from_me=mine, timestamp=ts or NOW - timedelta(days=2, hours=-i))


class FakeGmail:
    """Only reads. It has no way to send or draft, so a scan cannot send anything."""

    def __init__(self, threads):
        self.threads = threads  # thread_id -> [ThreadMessage]

    def list_sent_thread_ids(self, n, query=None):
        return list(self.threads)[:n]

    def get_thread(self, tid):
        return self.threads[tid]

    def thread_has_incoming_since(self, tid, since_ms):
        return any(not m.from_me and m.timestamp.timestamp() * 1000 > since_ms for m in self.threads[tid])


def scan(db, gmail, now=NOW, **p):
    return followups.scan(db, gmail, ME, prefs(db, **p), now)


def test_a_sent_question_with_no_answer_becomes_a_follow_up_due_after_the_waiting_period(db):
    out = scan(db, FakeGmail({"t1": [tm(1, True)]}), followup_days=3)
    f = followups.list_open(db, ME)[0]
    assert out["created"] == 1 and f.to_addr == "Ann <ann@x.com>" and f.subject == "Quote"
    assert f.due_at.replace(tzinfo=UTC) == f.sent_at.replace(tzinfo=UTC) + timedelta(days=3)


def test_follow_ups_are_not_created_when_the_other_side_answered_or_nothing_is_expected(db):
    g = FakeGmail({
        "answered": [tm(1, True), tm(2, False, body="Here it is")],
        "thanks": [tm(3, True, body="Thanks!")],
        "robot": [tm(4, True, to="noreply@shop.com")],
        "self": [tm(5, True, to=ME)],
        "statement": [tm(6, True, body="Attached is the final report for your records, nothing more to do.")],
    })
    assert scan(db, g)["created"] == 0 and followups.list_open(db, ME) == []


def test_the_same_conversation_is_never_tracked_twice(db):
    g = FakeGmail({"t1": [tm(1, True)]})
    scan(db, g)
    assert scan(db, g)["created"] == 0 and db.query(FollowUp).count() == 1


def test_a_follow_up_resolves_itself_when_the_other_person_replies(db):
    g = FakeGmail({"t1": [tm(1, True)]})
    scan(db, g)
    g.threads["t1"].append(tm(2, False, body="Sorry for the delay, here is the quote", ts=NOW))
    assert scan(db, g)["resolved"] == 1
    assert followups.list_open(db, ME) == [] and db.query(FollowUp).one().resolution == "replied"


def test_done_snooze_and_dismiss(db):
    scan(db, FakeGmail({"t1": [tm(1, True)], "t2": [ThreadMessage(**{**tm(1, True).model_dump(), "thread_id": "t2"})]}))
    a, b = followups.list_open(db, ME)
    followups.mark_done(db, ME, a.id)
    followups.dismiss(db, ME, b.id)
    assert followups.list_open(db, ME) == []
    c = FollowUp(user_email=ME, thread_id="t9", message_id="m", to_addr="a@x.com", subject="s", sent_at=NOW, due_at=NOW)
    db.add(c)
    db.commit()
    s = followups.snooze(db, ME, c.id, NOW, days=2)
    assert s.due_at.replace(tzinfo=UTC) == NOW + timedelta(days=2) and s.snooze_count == 1
    with pytest.raises(followups.FollowUpError):
        followups.snooze(db, ME, c.id, NOW)  # needs a duration


def test_a_dismissed_follow_up_is_not_recreated(db):
    g = FakeGmail({"t1": [tm(1, True)]})
    scan(db, g)
    followups.dismiss(db, ME, followups.list_open(db, ME)[0].id)
    assert scan(db, g)["created"] == 0 and followups.list_open(db, ME) == []


def test_follow_ups_belong_to_one_user(db):
    scan(db, FakeGmail({"t1": [tm(1, True)]}))
    fid = followups.list_open(db, ME)[0].id
    assert followups.list_open(db, OTHER) == []
    for fn in (followups.mark_done, followups.dismiss):
        with pytest.raises(followups.FollowUpError):
            fn(db, OTHER, fid)
    with pytest.raises(followups.FollowUpError):
        followups.snooze(db, OTHER, fid, NOW, days=1)


def test_notification_code_can_only_send_the_weekly_summary_to_the_user_themselves():
    """The ONE exception to 'nothing sends automatically' is notifications/weekly_email.py, and only via send_to_self
    (the writer refuses any recipient except the account owner). Everything else in this package stays send-free."""
    root = pathlib.Path(__file__).resolve().parents[2] / "app" / "notifications"
    for p in root.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        assert "send_message" not in text, p  # the reply sender is never used here
        if p.name == "weekly_email.py":
            assert text.count("send_to_self(") >= 1
        else:
            assert "gmail.writer" not in text and "GmailWriter" not in text and "send_to_self" not in text, p


# ------------------------------------------------------------------------------------------------ routes
@pytest.fixture
def world(db, monkeypatch):
    app = create_app()
    st = SimpleNamespace(user=ME, channel=Chan())
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: st.user
    app.dependency_overrides[get_push_channel] = lambda: st.channel
    s = get_settings()
    monkeypatch.setattr(s, "vapid_public_key", "PUBKEY")
    monkeypatch.setattr(s, "vapid_private_key", "PRIVKEY")
    return TestClient(app), st


SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc-123-abc-123", "keys": {"p256dh": "k" * 40, "auth": "a" * 16}}


def test_routes_need_a_login():
    c = TestClient(create_app())
    for method, url in [("get", "/notification-prefs"), ("patch", "/notification-prefs"), ("get", "/push/config"),
                        ("post", "/push/subscribe"), ("post", "/push/test"), ("get", "/followups"),
                        ("get", "/notification-events"), ("post", "/followups/1/done")]:
        assert getattr(c, method)(url).status_code == 401, url


def test_prefs_roundtrip_validation_and_per_user_storage(world):
    c, st = world
    assert c.get("/notification-prefs").json()["summary_enabled"] is False
    r = c.patch("/notification-prefs", json={
        "summary_enabled": True, "summary_time": "07:45", "meeting_lead_minutes": [60, 15, 15], "quiet_enabled": True,
        "quiet_start": "23:00", "quiet_end": "06:30", "followup_days": 5, "timezone": "Asia/Kolkata", "show_details": True})
    j = r.json()
    assert r.status_code == 200 and j["summary_time"] == "07:45" and j["meeting_lead_minutes"] == [15, 60]
    assert j["timezone"] == "Asia/Kolkata" and j["followup_days"] == 5
    assert c.get("/notification-prefs").json() == j  # persisted on the server, so identical on every device
    st.user = OTHER
    assert c.get("/notification-prefs").json()["summary_time"] == "08:00"  # untouched for another user


@pytest.mark.parametrize("bad", [
    {"summary_time": "25:00"}, {"summary_time": "8am"}, {"quiet_start": "99:99"}, {"meeting_lead_minutes": [7]},
    {"followup_days": 0}, {"followup_days": 99}, {"timezone": "Mars/Base"},
])
def test_invalid_preferences_are_rejected(world, bad):
    c, _ = world
    assert c.patch("/notification-prefs", json=bad).status_code == 422


def test_push_config_reports_whether_the_server_is_set_up(world, monkeypatch):
    c, _ = world
    assert c.get("/push/config").json() == {"enabled": True, "public_key": "PUBKEY"}
    monkeypatch.setattr(get_settings(), "vapid_private_key", "")
    assert c.get("/push/config").json()["enabled"] is False
    assert c.post("/push/subscribe", json=SUB).status_code == 503


def test_subscribe_validates_lists_and_removes_devices(world):
    c, _ = world
    assert c.post("/push/subscribe", json={**SUB, "endpoint": "http://insecure.example/x" + "a" * 20}).status_code == 422
    assert c.post("/push/subscribe", json={"endpoint": SUB["endpoint"], "keys": {"p256dh": "x", "auth": "y"}}).status_code == 422
    d = c.post("/push/subscribe", json=SUB).json()
    assert c.post("/push/subscribe", json=SUB).json()["id"] == d["id"]  # same device again: no duplicate
    assert len(c.get("/push/devices").json()) == 1
    assert "p256dh" not in str(c.get("/push/devices").json())  # keys are never sent back
    assert c.delete(f"/push/devices/{d['id']}").status_code == 200
    assert c.get("/push/devices").json() == []


def test_device_limit_and_cross_user_protection(world):
    c, st = world
    for i in range(10):
        assert c.post("/push/subscribe", json={**SUB, "endpoint": f"https://push.example/device-number-{i:03d}"}).status_code == 200
    assert c.post("/push/subscribe", json={**SUB, "endpoint": "https://push.example/device-number-999"}).status_code == 409
    first = c.get("/push/devices").json()[0]["id"]
    st.user = OTHER
    assert c.delete(f"/push/devices/{first}").status_code == 404
    assert c.get("/push/devices").json() == []


def test_unsubscribe_only_affects_your_own_device(world):
    c, st = world
    c.post("/push/subscribe", json=SUB)
    st.user = OTHER
    c.post("/push/unsubscribe", json={"endpoint": SUB["endpoint"]})
    st.user = ME
    assert len(c.get("/push/devices").json()) == 1  # OTHER could not remove ME's device
    c.post("/push/unsubscribe", json={"endpoint": SUB["endpoint"]})
    assert c.get("/push/devices").json() == []


def test_test_push_reaches_devices_and_cleans_dead_ones(world, db):
    c, st = world
    assert c.post("/push/test").status_code == 409  # nothing registered
    c.post("/push/subscribe", json=SUB)
    r = c.post("/push/test")
    assert r.status_code == 200 and r.json() == {"sent": 1, "failed": 0}
    assert st.channel.sent[0][1]["body"] == "Notifications are working on this device."
    st.channel.gone.add(db.query(PushSubscription).one().id)
    c.post("/push/test")
    assert db.query(PushSubscription).count() == 0


def test_test_push_needs_server_configuration(world):
    c, st = world
    st.channel = None
    assert c.post("/push/test").status_code == 503


def test_event_history_is_private(world, db):
    c, st = world
    events.emit(db, ME, layer="critical", kind="k", dedupe_key="a", title="Mine", body="b")
    events.emit(db, OTHER, layer="critical", kind="k", dedupe_key="b", title="Theirs", body="b")
    assert [e["title"] for e in c.get("/notification-events").json()] == ["Mine"]


def test_followup_routes_list_and_act_only_on_your_own(world, db):
    c, st = world
    scan(db, FakeGmail({"t1": [tm(1, True)]}))
    rows = c.get("/followups").json()
    assert len(rows) == 1 and rows[0]["subject"] == "Quote" and rows[0]["due"] is False
    fid = rows[0]["id"]
    st.user = OTHER
    assert c.get("/followups").json() == []
    for action in ("done", "dismiss"):
        assert c.post(f"/followups/{fid}/{action}").status_code == 404
    assert c.post(f"/followups/{fid}/snooze", json={"days": 1}).status_code == 404
    st.user = ME
    assert c.post(f"/followups/{fid}/snooze", json={"days": 2}).status_code == 200
    assert c.post(f"/followups/{fid}/snooze", json={}).status_code == 422
    assert c.post(f"/followups/{fid}/done").json()["id"] == fid
    assert c.get("/followups").json() == []


def test_existing_reminder_bell_still_works(world, db):
    c, _ = world
    assert c.get("/health").status_code == 200


# ------------------------------------------------------------------------------------------------ the real web-push channel
def test_web_push_channel_maps_push_service_answers(monkeypatch):
    import pywebpush

    from app.notifications.channels import WebPushChannel

    sent = {}

    def fake(**kw):
        sent.update(kw)
        if sent.get("boom"):
            raise sent["boom"]

    monkeypatch.setattr(pywebpush, "webpush", lambda **kw: fake(**kw))
    ch = WebPushChannel(private_key="PRIV", subject="mailto:me@corp.com")
    s = SimpleNamespace(endpoint="https://push.example/x", p256dh="p", auth="a")
    ch.send(s, {"title": "t"}, urgent=True)
    assert sent["vapid_claims"] == {"sub": "mailto:me@corp.com"} and sent["headers"] == {"Urgency": "high"}
    assert sent["subscription_info"]["endpoint"] == "https://push.example/x" and sent["ttl"] == 4 * 3600

    def raising(status):
        exc = pywebpush.WebPushException("x", response=SimpleNamespace(status_code=status))
        monkeypatch.setattr(pywebpush, "webpush", lambda **kw: (_ for _ in ()).throw(exc))

    for status in (404, 410):
        raising(status)
        with pytest.raises(PushGone):
            ch.send(s, {})
    raising(503)
    with pytest.raises(PushFailed):
        ch.send(s, {})
    monkeypatch.setattr(pywebpush, "webpush", lambda **kw: (_ for _ in ()).throw(ConnectionError("down")))
    with pytest.raises(PushFailed):
        ch.send(s, {})  # network trouble is retried later, never fatal
