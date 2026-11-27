"""Weekly summary email: schedule, content, the self-only guard, reliability and isolation."""
import email
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError

from app.api.deps import current_user, gmail_writer
from app.db.models import FollowUp, Member, NotificationEvent, ProcessedMessage, ReplyDraft
from app.db.session import get_db
from app.gmail import auth
from app.gmail.writer import GmailWriter
from app.main import create_app
from app.monitor.service import MonitorConfig, claim
from app.notifications import dispatcher, engine, events, producers, weekly_email
from app.notifications import prefs as P
from app.notifications.constants import DIGEST_SUBJECT_PREFIX
from tests.api.test_notifications import ME, OTHER, UTC, Chan, analysis, prefs, sub, task

MONDAY = datetime(2026, 11, 30, 8, 5, tzinfo=UTC)  # Monday 08:05 UTC
FRIDAY = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


def weekly(db, **kw):
    return prefs(db, weekly_email_enabled=True, weekly_day=0, weekly_time="08:00", **kw)


def http_error(status):
    return HttpError(SimpleNamespace(status=status, reason="x"), b"err")


class FakeSvc:
    """Stands in for the Gmail service so the REAL GmailWriter.send_to_self guard is exercised."""

    def __init__(self):
        self.bodies, self.fail = [], None

    def users(self):
        return self

    def messages(self):
        return self

    def send(self, userId, body):
        if self.fail:
            raise self.fail
        self.bodies.append(body)
        return SimpleNamespace(execute=lambda: {"id": f"sent-{len(self.bodies)}"})


def raw_of(svc, i=0):
    import base64

    return email.message_from_bytes(base64.urlsafe_b64decode(svc.bodies[i]["raw"]))


@pytest.fixture
def writer():
    svc = FakeSvc()
    return GmailWriter(svc), svc


@pytest.fixture(autouse=True)
def has_scope(monkeypatch):
    monkeypatch.setattr(auth, "has_write_scope", lambda db, u: True)


# ------------------------------------------------------------------------------------------------ schedule
def test_off_by_default_and_nothing_is_queued_when_off(db):
    p = P.get_prefs(db, ME)
    assert (p.weekly_email_enabled, p.weekly_day, p.weekly_time) == (False, 0, "08:00")
    assert producers.run_all(db, ME, p, MONDAY) == 0


def test_queued_once_on_the_chosen_weekday_inside_the_time_window(db):
    p = weekly(db)
    assert producers.weekly_digest(db, ME, p, MONDAY - timedelta(minutes=10)) == 0  # 07:55: too early
    assert producers.weekly_digest(db, ME, p, FRIDAY) == 0  # wrong weekday
    assert producers.weekly_digest(db, ME, p, MONDAY + timedelta(hours=7)) == 0  # 15:05: window over
    assert producers.weekly_digest(db, ME, p, MONDAY) == 1
    assert producers.weekly_digest(db, ME, p, MONDAY + timedelta(minutes=30)) == 0  # once per week
    ev = db.query(NotificationEvent).filter_by(kind="weekly_digest").one()
    assert ev.status == "queued_email" and ev.dedupe_key == "weekly_digest:2026-W49"


def test_changing_the_day_mid_week_cannot_cause_a_second_email(db):
    p = weekly(db)
    producers.weekly_digest(db, ME, p, MONDAY)
    p.weekly_day = 2  # Wednesday
    db.commit()
    assert producers.weekly_digest(db, ME, p, MONDAY + timedelta(days=2)) == 0  # same ISO week: already queued
    assert producers.weekly_digest(db, ME, p, MONDAY + timedelta(days=9)) == 1  # next week's Wednesday is fine


def test_schedule_follows_the_users_timezone(db):
    p = weekly(db, timezone="Asia/Kolkata")  # 08:00 there = 02:30 UTC
    assert producers.weekly_digest(db, ME, p, datetime(2026, 11, 30, 2, 40, tzinfo=UTC)) == 1
    assert producers.weekly_digest(db, OTHER, weekly_for(db, OTHER), datetime(2026, 11, 30, 2, 40, tzinfo=UTC)) == 0  # UTC user


def weekly_for(db, user):
    p = P.get_prefs(db, user)
    p.weekly_email_enabled, p.weekly_day, p.weekly_time = True, 0, "08:00"
    db.commit()
    return p


def test_the_push_dispatcher_never_touches_the_email_event(db):
    sub(db)
    weekly(db)
    ch = Chan()
    producers.weekly_digest(db, ME, P.get_prefs(db, ME), MONDAY)
    rep = dispatcher.dispatch_user(db, ME, ch, MONDAY)
    assert ch.sent == [] and rep.sent == 0
    assert db.query(NotificationEvent).filter_by(kind="weekly_digest").one().status == "queued_email"


# ------------------------------------------------------------------------------------------------ content
def test_digest_lists_the_week_and_only_this_users_data(db):
    p = weekly(db)
    task(db, "Pay invoice", due="2026-11-20")  # overdue
    task(db, "Send report", due="2026-12-02")  # due this week
    task(db, "Later task", due="2026-12-20")  # not this week
    task(db, "Standup", due="2026-12-01T09:30:00", kind="meeting")
    task(db, "Someone else's task", due="2026-11-20", user=OTHER)
    analysis(db, "m1", "urgent", needs_reply=True, reply_by="2026-12-01", sender="Boss <boss@corp.com>", subject="Budget sign-off")
    analysis(db, "m2", "important", hours_ago=30)
    analysis(db, "x", "urgent", user=OTHER, subject="Other user secret")
    db.add(FollowUp(user_email=ME, thread_id="t", message_id="m", to_addr="Ann Lee <ann@x.com>", subject="Quote Q4",
                    sent_at=MONDAY - timedelta(days=4), due_at=MONDAY))
    db.add(ReplyDraft(user_email=ME, message_id="m9", thread_id="t", to_addr="a@x.com", subject="s", body="b",
                      status="sent", sent_at=MONDAY - timedelta(days=2)))
    db.commit()
    d = weekly_email.build_digest(db, ME, p, MONDAY)
    t = d.text
    for needle in ["OVERDUE", "Pay invoice (was due 20 Nov)", "MEETINGS THIS WEEK", "Standup (Tue 01 Dec, 09:30)", "DUE THIS WEEK",
                   "Send report (due Wed 02 Dec)", "WAITING FOR YOUR REPLY", "Boss: Budget sign-off (reply by 2026-12-01)",
                   "WAITING FOR OTHERS TO ANSWER YOU", "Ann Lee: Quote Q4 (sent 4 days ago)", "1 reply sent from Mailpilot"]:
        assert needle in t, needle
    assert "Later task" not in t and "Someone else's task" not in t and "Other user secret" not in t
    assert d.counts["overdue"] == 1 and d.counts["waiting_on_you"] == 1 and d.counts["replies_sent_last_week"] == 1
    assert d.subject == f"{DIGEST_SUBJECT_PREFIX} · week of 30 Nov"


def test_empty_week_says_all_clear(db):
    d = weekly_email.build_digest(db, ME, weekly(db), MONDAY)
    assert "All clear" in d.text and "OVERDUE" not in d.text


def test_long_sections_are_capped_with_a_more_line(db):
    for i in range(12):
        task(db, f"Task {i}", due="2026-11-10")
    d = weekly_email.build_digest(db, ME, weekly(db), MONDAY)
    assert "(+4 more in Mailpilot)" in d.text and d.text.count("- Task ") == weekly_email.MAX_ITEMS


def test_html_escapes_everything_taken_from_email_and_tasks(db):
    analysis(db, "m1", "urgent", needs_reply=True, sender='<img src=x onerror=alert(1)> Eve <e@x.com>', subject='<script>alert("x")</script>')
    task(db, "<b>bold</b> & more", due="2026-11-10")
    d = weekly_email.build_digest(db, ME, weekly(db), MONDAY)
    assert "<script>" not in d.html and "<img src=x" not in d.html and "<b>bold</b>" not in d.html
    assert "&lt;script&gt;" in d.html and "&amp; more" in d.html


def test_the_message_is_addressed_to_the_owner_only_with_text_and_html(db):
    d = weekly_email.build_digest(db, ME, weekly(db), MONDAY)
    msg = email.message_from_bytes(weekly_email.build_mime(ME, d))
    assert msg["To"] == ME and msg["Cc"] is None and msg["Bcc"] is None
    assert msg["Subject"].startswith(DIGEST_SUBJECT_PREFIX) and msg["X-Mailpilot-Digest"] == "weekly"
    assert [part.get_content_type() for part in msg.walk() if not part.is_multipart()] == ["text/plain", "text/html"]


# ------------------------------------------------------------------------------------------------ the self-only guard
def test_the_writer_refuses_any_recipient_except_the_owner(writer):
    w, svc = writer

    def mime(**h):
        m = email.message.EmailMessage()
        for k, v in h.items():
            m[k.replace("_", "-")] = v
        m.set_content("x")
        return m.as_bytes()

    for bad in [dict(To="someone@else.com"), dict(To=f"{ME}, someone@else.com"), dict(To=ME, Cc="x@y.com"),
                dict(To=ME, Bcc="x@y.com"), dict(Subject="no recipient")]:
        with pytest.raises(ValueError):
            w.send_to_self(ME, mime(**bad))
    assert svc.bodies == []  # nothing left the building
    assert w.send_to_self(ME, mime(To=f"Me <{ME.upper()}>")) == "sent-1"  # address case and display name are fine


# ------------------------------------------------------------------------------------------------ sending
def queue(db, now=MONDAY, **kw):
    p = weekly(db, **kw)
    producers.weekly_digest(db, ME, p, now)
    return p


def test_sends_once_to_the_owner_and_records_the_message_for_the_monitor(db, writer):
    w, svc = writer
    queue(db)
    assert weekly_email.process(db, ME, MONDAY, lambda d, u: w) == 1
    msg = raw_of(svc)
    assert msg["To"] == ME and msg["Subject"].startswith(DIGEST_SUBJECT_PREFIX)
    ev = db.query(NotificationEvent).filter_by(kind="weekly_digest").one()
    assert ev.status == "sent" and ev.sent_at is not None
    assert weekly_email.process(db, ME, MONDAY + timedelta(minutes=1), lambda d, u: w) == 0 and len(svc.bodies) == 1
    assert db.get(ProcessedMessage, (ME, "sent-1")).status == "done"


def test_the_monitor_will_never_analyse_its_own_summary(db, writer):
    w, _ = writer
    queue(db)
    weekly_email.process(db, ME, MONDAY, lambda d, u: w)
    assert claim(db, ME, "sent-1", MONDAY, MonitorConfig()) is False  # already 'done': skipped, no AI call, no alert


def test_does_not_send_when_the_user_has_since_switched_it_off(db, writer):
    w, svc = writer
    p = queue(db)
    p.weekly_email_enabled = False
    db.commit()
    assert weekly_email.process(db, ME, MONDAY, lambda d, u: w) == 0 and svc.bodies == []
    assert db.query(NotificationEvent).filter_by(kind="weekly_digest").one().status == "suppressed"


def test_missing_gmail_permission_or_connection_is_reported_not_retried(db, writer, monkeypatch):
    w, svc = writer
    queue(db)
    monkeypatch.setattr(auth, "has_write_scope", lambda d, u: False)
    assert weekly_email.process(db, ME, MONDAY, lambda d, u: w) == 0
    ev = db.query(NotificationEvent).filter_by(kind="weekly_digest").one()
    assert ev.status == "suppressed" and "permission" in ev.status_reason and svc.bodies == []

    db.query(NotificationEvent).delete()
    db.commit()
    monkeypatch.setattr(auth, "has_write_scope", lambda d, u: True)
    queue(db)

    def gone(d, u):
        raise auth.NotAuthenticated(u)

    weekly_email.process(db, ME, MONDAY, gone)
    assert db.query(NotificationEvent).filter_by(kind="weekly_digest").one().status_reason == "Gmail is not connected"


def test_temporary_gmail_errors_are_retried_with_backoff_then_succeed(db, writer):
    w, svc = writer
    queue(db)
    svc.fail = http_error(503)
    assert weekly_email.process(db, ME, MONDAY, lambda d, u: w) == 0
    ev = db.query(NotificationEvent).filter_by(kind="weekly_digest").one()
    assert ev.status == "queued_email" and ev.attempts == 1 and ev.status_reason == "retrying"
    assert weekly_email.process(db, ME, MONDAY + timedelta(seconds=20), lambda d, u: w) == 0 and ev.attempts == 1  # backing off
    svc.fail = None
    assert weekly_email.process(db, ME, MONDAY + timedelta(minutes=2), lambda d, u: w) == 1 and len(svc.bodies) == 1


def test_gives_up_after_the_maximum_attempts(db, writer):
    w, svc = writer
    queue(db)
    svc.fail = http_error(500)
    t = MONDAY
    for _ in range(weekly_email.MAX_ATTEMPTS + 1):
        weekly_email.process(db, ME, t, lambda d, u: w)
        t += timedelta(minutes=20)
    ev = db.query(NotificationEvent).filter_by(kind="weekly_digest").one()
    assert ev.status == "failed" and ev.attempts == weekly_email.MAX_ATTEMPTS and svc.bodies == []


def test_refusals_are_not_retried_and_unknown_outcomes_never_risk_a_second_copy(db, writer):
    w, svc = writer
    queue(db)
    svc.fail = http_error(403)
    weekly_email.process(db, ME, MONDAY, lambda d, u: w)
    assert db.query(NotificationEvent).filter_by(kind="weekly_digest").one().status == "suppressed"

    db.query(NotificationEvent).delete()
    db.commit()
    queue(db)
    svc.fail = TimeoutError("read timed out")
    weekly_email.process(db, ME, MONDAY, lambda d, u: w)
    ev = db.query(NotificationEvent).filter_by(kind="weekly_digest").one()
    assert ev.status == "failed" and "unknown" in ev.status_reason
    svc.fail = None
    weekly_email.process(db, ME, MONDAY + timedelta(hours=1), lambda d, u: w)
    assert svc.bodies == []  # not retried: it might already have been delivered


def test_a_digest_that_could_not_be_sent_for_a_day_is_dropped(db, writer):
    w, svc = writer
    queue(db)
    weekly_email.process(db, ME, MONDAY + timedelta(hours=25), lambda d, u: w)
    assert db.query(NotificationEvent).filter_by(kind="weekly_digest").one().status == "expired" and svc.bodies == []


def test_tick_sends_the_summary_end_to_end_once_per_week(db, session_factory, writer):
    w, svc = writer
    db.add(Member(email=ME, status="active"))
    db.commit()
    weekly(db)
    analysis(db, "m1", "important", needs_reply=True)
    engine.tick(session_factory, channel=None, use_default_channel=False, now=MONDAY, writer_factory=lambda d, u: w)
    engine.tick(session_factory, channel=None, use_default_channel=False, now=MONDAY + timedelta(minutes=1), writer_factory=lambda d, u: w)
    assert len(svc.bodies) == 1 and raw_of(svc)["To"] == ME
    engine.tick(session_factory, channel=None, use_default_channel=False, now=MONDAY + timedelta(days=7), writer_factory=lambda d, u: w)
    assert len(svc.bodies) == 2  # next Monday


def test_the_style_learner_ignores_mailpilots_own_summary(db):
    from app.schemas.email import ThreadMessage
    from app.schemas.reply import StyleProfile
    from app.services import style

    def sent(i, subject, body):
        return ThreadMessage(message_id=f"s{i}", thread_id=f"t{i}", sender=ME, to="ann@x.com", subject=subject, body=body,
                             from_me=True, timestamp=MONDAY)

    mails = [sent(i, f"Hello {i}", "Hi Ann, thanks for the update on this. Best regards, Me") for i in range(3)]
    mails.append(sent(9, f"{DIGEST_SUBJECT_PREFIX} · week of 30 Nov", "DIGEST-TEXT overdue tasks waiting for your reply"))
    prompts = []

    class Llm:
        def generate_json(self, system, prompt, schema):
            prompts.append(prompt)
            return StyleProfile(formality="neutral", tone="plain", length="short", directness="direct", politeness="polite",
                                vocabulary="plain", bullets="never", formatting="short")

    style.set_enabled(db, ME, True)
    row = style.analyze(db, Llm(), SimpleNamespace(list_sent=lambda n: mails), ME)
    assert row.sample_count == 3 and "DIGEST-TEXT" not in prompts[0]


# ------------------------------------------------------------------------------------------------ routes
@pytest.fixture
def world(db):
    app = create_app()
    svc = FakeSvc()
    st = SimpleNamespace(user=ME, svc=svc)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: st.user
    app.dependency_overrides[gmail_writer] = lambda: GmailWriter(st.svc)
    return TestClient(app), st


def test_weekly_routes_need_a_login():
    c = TestClient(create_app())
    assert c.get("/weekly-summary/preview").status_code == 401
    assert c.post("/weekly-summary/send-now").status_code == 401


def test_prefs_expose_and_validate_the_weekly_settings(world):
    c, _ = world
    j = c.get("/notification-prefs").json()
    assert (j["weekly_email_enabled"], j["weekly_day"], j["weekly_time"], j["can_send"]) == (False, 0, "08:00", True)
    r = c.patch("/notification-prefs", json={"weekly_email_enabled": True, "weekly_day": 4, "weekly_time": "17:30"}).json()
    assert (r["weekly_email_enabled"], r["weekly_day"], r["weekly_time"]) == (True, 4, "17:30")
    for bad in ({"weekly_day": 7}, {"weekly_day": -1}, {"weekly_time": "25:00"}):
        assert c.patch("/notification-prefs", json=bad).status_code == 422


def test_preview_shows_the_text_and_sends_nothing(world, db):
    c, st = world
    task(db, "Pay invoice", due="2026-11-10")
    j = c.get("/weekly-summary/preview").json()
    assert "Pay invoice" in j["text"] and j["counts"]["overdue"] == 1 and st.svc.bodies == []


def test_send_now_goes_to_the_users_own_address_and_is_rate_limited(world):
    c, st = world
    r = c.post("/weekly-summary/send-now")
    assert r.status_code == 200 and r.json()["sent_to"] == ME and raw_of(st.svc)["To"] == ME
    again = c.post("/weekly-summary/send-now")
    assert again.status_code == 429 and len(st.svc.bodies) == 1


def test_send_now_needs_the_gmail_permission(world, monkeypatch):
    c, st = world
    monkeypatch.setattr(auth, "has_write_scope", lambda d, u: False)
    assert c.post("/weekly-summary/send-now").status_code == 403 and st.svc.bodies == []


def test_a_failed_send_now_can_be_retried_straight_away(world):
    c, st = world
    st.svc.fail = http_error(503)
    assert c.post("/weekly-summary/send-now").status_code == 502
    st.svc.fail = None
    assert c.post("/weekly-summary/send-now").status_code == 200  # the rate-limit marker was removed


def test_each_user_only_ever_gets_their_own_summary(world, db):
    c, st = world
    task(db, "Mine", due="2026-11-10", user=ME)
    task(db, "Theirs", due="2026-11-10", user=OTHER)
    st.user = OTHER
    j = c.get("/weekly-summary/preview").json()
    assert "Theirs" in j["text"] and "Mine" not in j["text"]
    c.post("/weekly-summary/send-now")
    assert raw_of(st.svc)["To"] == OTHER


def test_every_member_gets_only_their_own_summary_at_their_own_address(db, session_factory):
    """Two members, both opted in: each receives one email to their own address with only their own data."""
    import base64

    db.add_all([Member(email=ME, status="active"), Member(email=OTHER, status="active"),
                Member(email="third@corp.com", status="active")])  # the third never opted in
    db.commit()
    for user in (ME, OTHER):
        weekly_for(db, user)
    task(db, "Alice-only task", due="2026-11-10", user=ME)
    task(db, "Bob-only task", due="2026-11-10", user=OTHER)
    task(db, "Carol-only task", due="2026-11-10", user="third@corp.com")
    svcs = {}

    def factory(d, user):
        svcs.setdefault(user, FakeSvc())
        return GmailWriter(svcs[user])

    engine.tick(session_factory, channel=None, use_default_channel=False, now=MONDAY, writer_factory=factory)
    assert set(svcs) == {ME, OTHER}  # the member who did not opt in got nothing, and no Gmail session was even opened
    for user, own, others in [(ME, "Alice-only task", ["Bob-only", "Carol-only"]), (OTHER, "Bob-only task", ["Alice-only", "Carol-only"])]:
        assert len(svcs[user].bodies) == 1
        msg = email.message_from_bytes(base64.urlsafe_b64decode(svcs[user].bodies[0]["raw"]))
        assert msg["To"] == user
        body = next(p for p in msg.walk() if p.get_content_type() == "text/plain").get_payload(decode=True).decode()
        assert own in body and not any(x in body for x in others)
