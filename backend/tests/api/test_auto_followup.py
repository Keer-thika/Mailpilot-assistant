"""Automatic follow-up emails: opt-in, one send per conversation, cancelled by replies / Done / Dismiss, safe under
retries and duplicate or concurrent runs. NOTHING here talks to Gmail: every reader and writer is a fake."""
import base64
import pathlib
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from sqlalchemy.exc import IntegrityError

from app.api.deps import current_user
from app.db.models import FollowUp, Member
from app.db.session import get_db
from app.gmail import auth
from app.gmail.writer import GmailWriter
from app.main import create_app
from app.notifications import engine, followups
from app.notifications import prefs as P
from app.schemas.email import ThreadMessage
from app.services import auto_followup as af

ME, OTHER = "me@corp.com", "other@corp.com"
UTC = timezone.utc
NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
APP = pathlib.Path(__file__).resolve().parents[2] / "app"


def ms(dt):
    return int(dt.timestamp() * 1000)


def http(status):
    return HttpError(SimpleNamespace(status=status, reason="x"), b"err")


@pytest.fixture(autouse=True)
def write_permission(monkeypatch):
    monkeypatch.setattr(auth, "has_write_scope", lambda db, u: True)


# ------------------------------------------------------------------------------------------------ fakes
def msg(i, mine, ts, to="Ann Lee <ann@x.com>", subject="Quote", body="Could you send me the quote, please?"):
    return ThreadMessage(
        message_id=f"m{i}", thread_id="t1", sender=ME if mine else "Ann Lee <ann@x.com>", to=to, subject=subject, body=body,
        from_me=mine, timestamp=ts, rfc_message_id=f"<orig{i}@corp.com>" if mine else f"<ann{i}@x.com>",
    )


class FakeGmail:
    """Reads only (the real GmailClient has no write methods)."""

    def __init__(self, threads=None):
        self.threads = threads or {"t1": [msg(1, True, NOW - timedelta(days=4))]}
        self.on_get_thread = None

    def list_sent_thread_ids(self, n, query=None):
        return list(self.threads)[:n]

    def get_thread(self, tid):
        if self.on_get_thread:
            self.on_get_thread()
        return self.threads[tid]

    def thread_has_incoming_since(self, tid, since_ms):
        return any(not m.from_me and ms(m.timestamp) > since_ms for m in self.threads[tid])

    def thread_has_reply_since(self, tid, since_ms):
        return any(m.from_me and ms(m.timestamp) > since_ms for m in self.threads[tid])


class FakeWriter:
    """Stands in for GmailWriter.send_followup but still runs the REAL recipient / thread / marker guard."""

    def __init__(self):
        self.sent, self.calls, self.fail, self.during = [], 0, None, None

    def send_followup(self, mime, thread_id, expected_to):
        self.calls += 1
        GmailWriter.check_followup(mime, thread_id, expected_to)
        if self.during:
            self.during()
        if self.fail is not None:
            raise self.fail
        self.sent.append((message_from_bytes(mime, policy=policy.default), thread_id))
        return f"sent-{len(self.sent)}"


class Clients:
    def __init__(self, gmail, writer):
        self.gmail, self.writer, self.built = gmail, writer, 0

    def __call__(self, db, user):
        self.built += 1
        return self.gmail, self.writer


def world_for(db, *, automation=True, reminders=True, template=None, enabled_at=NOW - timedelta(days=10),
              created=NOW - timedelta(days=4), due=NOW - timedelta(hours=1), threads=None):
    p = P.get_prefs(db, ME)
    p.followups_enabled = reminders
    if automation:
        p.auto_followup_enabled, p.auto_followup_enabled_at = True, enabled_at
    p.auto_followup_template = template
    f = FollowUp(user_email=ME, thread_id="t1", message_id="m1", to_addr="Ann Lee <ann@x.com>", subject="Quote",
                 sent_at=NOW - timedelta(days=4), due_at=due, created_at=created)
    db.add(f)
    db.commit()
    gmail, writer = FakeGmail(threads), FakeWriter()
    return f, gmail, writer, Clients(gmail, writer)


def run(db, clients, now=NOW):
    return af.process(db, ME, now, clients)


# ------------------------------------------------------------------------------------------------ off by default
def test_automation_is_off_by_default_for_new_and_existing_users(db):
    p = P.get_prefs(db, ME)
    assert p.auto_followup_enabled is False and p.auto_followup_enabled_at is None and p.auto_followup_template is None
    f, gmail, writer, clients = world_for(db, automation=False)  # a due follow-up exists, the user never opted in
    rep = run(db, clients)
    assert writer.sent == [] and clients.built == 0 and rep.sent == 0
    assert f.auto_state == "none"


def test_it_also_needs_follow_up_tracking_because_tracking_is_what_notices_a_reply(db):
    f, gmail, writer, clients = world_for(db, reminders=False)
    run(db, clients)
    assert writer.sent == [] and clients.built == 0


def test_nothing_due_means_no_gmail_call_at_all(db):
    f, gmail, writer, clients = world_for(db, due=NOW + timedelta(days=1))
    run(db, clients)
    assert writer.calls == 0 and clients.built == 0


def test_without_gmail_send_permission_nothing_is_sent_and_the_card_says_why(db, monkeypatch):
    monkeypatch.setattr(auth, "has_write_scope", lambda d, u: False)
    f, gmail, writer, clients = world_for(db)
    run(db, clients)
    assert writer.calls == 0 and clients.built == 0 and f.auto_state == "none"
    assert "permission" in f.auto_error and "sign in again" in f.auto_error


# ------------------------------------------------------------------------------------------------ what is sent
def test_sends_one_threaded_follow_up_to_the_original_recipient_only(db):
    f, gmail, writer, clients = world_for(db)
    rep = run(db, clients)
    assert rep.sent == 1 and len(writer.sent) == 1
    mail, thread = writer.sent[0]
    assert thread == "t1"
    assert mail["To"] == "ann@x.com" and mail["Cc"] is None and mail["Bcc"] is None
    assert mail["Subject"] == "Re: Quote"
    assert mail["In-Reply-To"] == "<orig1@corp.com>"  # stays in the same conversation
    assert mail["X-Mailpilot-Followup"] == "auto"
    body = mail.get_content()
    assert body.startswith("Hi Ann,") and '"Quote"' in body and "4 days ago" in body
    db.refresh(f)
    assert f.auto_state == "sent" and f.auto_message_id == "sent-1" and f.auto_sent_at is not None
    assert f.status == "open"  # it stays visible, waiting for the reply
    assert followups.list_open(db, ME) == [f]


def test_the_users_own_template_is_what_gets_sent(db):
    tpl = "Hello {name}, any news on {subject}? I wrote on {date}, {days} days back. - Me"
    f, gmail, writer, clients = world_for(db, template=tpl)
    run(db, clients)
    assert writer.sent[0][0].get_content().strip() == "Hello Ann, any news on Quote? I wrote on 23 Nov 2026, 4 days back. - Me"


def test_a_blank_template_falls_back_to_the_default_and_a_bad_one_cannot_be_saved(db):
    f, gmail, writer, clients = world_for(db, template="   ")
    run(db, clients)
    assert writer.sent[0][0].get_content().startswith("Hi Ann,")
    assert af.validate_template("  \n ") is None and af.validate_template(None) is None
    assert af.validate_template(" Hi {name} ") == "Hi {name}"
    with pytest.raises(af.TemplateError, match=r"Unknown placeholder \{password\}"):
        af.validate_template("Hi {name}, {password}")
    with pytest.raises(af.TemplateError, match="too long"):
        af.validate_template("x" * (af.MAX_TEMPLATE_CHARS + 1))


def test_text_from_the_email_cannot_inject_headers_or_reach_other_placeholders(db):
    f, gmail, writer, clients = world_for(db, template="Re {subject}")
    f.subject = "Quote\r\nBcc: boss@evil.com"
    db.commit()
    run(db, clients)
    mail = writer.sent[0][0]
    assert mail["Bcc"] is None and "\n" not in mail["Subject"]
    assert af.render_template("{name} {nope} {0}", name="A", subject="s", days=1, date="d") == "A {nope} {0}"


# ------------------------------------------------------------------------------------------------ one send, ever
def test_never_more_than_one_automatic_follow_up_per_conversation(db):
    f, gmail, writer, clients = world_for(db)
    for days in (0, 1, 3, 10, 40):  # the recipient never answers
        run(db, clients, NOW + timedelta(days=days))
    assert len(writer.sent) == 1
    followups.snooze(db, ME, f.id, NOW + timedelta(days=2), days=1)  # snoozing a sent one does not re-arm it
    run(db, clients, NOW + timedelta(days=5))
    assert len(writer.sent) == 1 and f.auto_state == "sent"
    db.add(FollowUp(user_email=ME, thread_id="t1", message_id="m9", to_addr="a@x.com", subject="s", sent_at=NOW, due_at=NOW))
    with pytest.raises(IntegrityError):  # the database itself allows one row per conversation
        db.commit()
    db.rollback()


def test_an_open_sent_follow_up_never_sends_again_even_if_a_job_starts_over(db):
    f, gmail, writer, clients = world_for(db)
    run(db, clients)
    assert af.is_scheduled(f, P.get_prefs(db, ME), NOW) is False
    rep = run(db, clients, NOW + timedelta(minutes=1))
    assert rep.sent == 0 and len(writer.sent) == 1


# ------------------------------------------------------------------------------------------------ replies
def test_a_reply_before_the_send_cancels_it_and_closes_the_follow_up_as_replied(db):
    f, gmail, writer, clients = world_for(db)
    gmail.threads["t1"].append(msg(2, False, NOW - timedelta(hours=3), body="Here is the quote"))
    rep = run(db, clients)
    assert writer.calls == 0 and rep.cancelled == 1
    db.refresh(f)
    assert (f.status, f.resolution, f.auto_state) == ("done", "replied", "cancelled")
    assert followups.list_open(db, ME) == []


def test_a_reply_after_the_send_closes_it_and_no_second_email_goes_out(db):
    f, gmail, writer, clients = world_for(db)
    run(db, clients)
    assert f.auto_state == "sent"
    gmail.threads["t1"].append(msg(2, False, NOW + timedelta(hours=5), body="Sorry, here it is"))
    out = followups.scan(db, gmail, ME, P.get_prefs(db, ME), NOW + timedelta(hours=6))
    assert out["resolved"] == 1
    db.refresh(f)
    assert (f.status, f.resolution, f.auto_state) == ("done", "replied", "sent")  # the sent record is kept
    run(db, clients, NOW + timedelta(days=3))
    assert len(writer.sent) == 1 and followups.list_open(db, ME) == []


def test_the_monitor_scan_cancels_a_pending_send_when_the_reply_arrives_first(db):
    f, gmail, writer, clients = world_for(db)
    gmail.threads["t1"].append(msg(2, False, NOW - timedelta(minutes=30)))
    followups.scan(db, gmail, ME, P.get_prefs(db, ME), NOW)
    db.refresh(f)
    assert f.auto_state == "cancelled" and f.resolution == "replied"
    run(db, clients)
    assert writer.calls == 0


def test_if_you_already_followed_up_yourself_nothing_more_is_sent(db):
    f, gmail, writer, clients = world_for(db)
    gmail.threads["t1"].append(msg(3, True, NOW - timedelta(hours=2), body="Just checking in"))
    rep = run(db, clients)
    assert writer.calls == 0 and rep.cancelled == 1 and f.auto_state == "cancelled"
    assert "newer message from you" in f.auto_error


# ------------------------------------------------------------------------------------------------ Done / Dismiss / Snooze
@pytest.mark.parametrize("action", ["mark_done", "dismiss"])
def test_done_and_dismiss_before_the_send_prevent_it_for_good(db, action):
    f, gmail, writer, clients = world_for(db)
    getattr(followups, action)(db, ME, f.id)
    assert f.auto_state == "cancelled" and "closed it before" in f.auto_error
    run(db, clients)
    assert writer.calls == 0 and clients.built == 0
    followups.snooze(db, ME, f.id, NOW, days=1)  # even re-opening it cannot revive the cancelled send
    run(db, clients, NOW + timedelta(days=3))
    assert writer.calls == 0


def test_done_after_the_send_just_closes_the_card(db):
    f, gmail, writer, clients = world_for(db)
    run(db, clients)
    followups.mark_done(db, ME, f.id)
    assert (f.status, f.auto_state) == ("done", "sent") and followups.list_open(db, ME) == []


def test_snooze_moves_the_automatic_send_to_the_new_time(db):
    f, gmail, writer, clients = world_for(db)
    followups.snooze(db, ME, f.id, NOW, days=2)
    run(db, clients, NOW + timedelta(days=1))
    assert writer.calls == 0
    run(db, clients, NOW + timedelta(days=2, hours=1))
    assert len(writer.sent) == 1


def test_a_done_click_that_lands_between_the_checks_and_the_send_wins(db):
    f, gmail, writer, clients = world_for(db)
    gmail.on_get_thread = lambda: followups.mark_done(db, ME, f.id)  # the user clicks Done right now
    rep = run(db, clients)
    assert writer.calls == 0 and rep.skipped == 1 and rep.sent == 0
    assert f.status == "done"


# ------------------------------------------------------------------------------------------------ who may qualify
def test_follow_ups_tracked_before_automation_was_switched_on_are_never_sent(db):
    f, gmail, writer, clients = world_for(db, enabled_at=NOW - timedelta(hours=1), created=NOW - timedelta(days=4))
    run(db, clients)
    assert writer.calls == 0 and clients.built == 0 and f.auto_state == "none"
    assert af.is_scheduled(f, P.get_prefs(db, ME), NOW) is False


def test_one_that_is_far_overdue_is_dropped_not_sent_late(db):
    f, gmail, writer, clients = world_for(db, due=NOW - timedelta(days=3))
    rep = run(db, clients)
    assert writer.calls == 0 and rep.cancelled == 1 and f.auto_state == "cancelled"
    assert "Too late" in f.auto_error


def test_no_automatic_email_to_no_reply_addresses_or_yourself(db):
    for to in ("Shop <noreply@shop.com>", ME):
        f, gmail, writer, clients = world_for(db)
        f.to_addr = to
        db.commit()
        run(db, clients)
        assert writer.calls == 0 and f.auto_state == "cancelled"
        db.delete(f)
        db.commit()


def test_at_most_five_are_sent_per_run(db):
    f, gmail, writer, clients = world_for(db)
    for i in range(2, 9):
        db.add(FollowUp(user_email=ME, thread_id=f"x{i}", message_id=f"m{i}", to_addr=f"p{i}@x.com", subject="s",
                        sent_at=NOW - timedelta(days=4), due_at=NOW - timedelta(hours=1), created_at=NOW - timedelta(days=4)))
        gmail.threads[f"x{i}"] = [msg(i, True, NOW - timedelta(days=4), to=f"p{i}@x.com")]
    db.commit()
    assert run(db, clients).sent == af.MAX_PER_RUN


# ------------------------------------------------------------------------------------------------ errors and retries
def test_gmail_busy_retries_later_then_sends_exactly_once(db):
    f, gmail, writer, clients = world_for(db)
    writer.fail = http(503)
    rep = run(db, clients)
    assert rep.retrying == 1 and writer.sent == []
    assert (f.auto_state, f.auto_attempts) == ("none", 1) and f.auto_next_attempt_at is not None and "try again" in f.auto_error
    run(db, clients, NOW + timedelta(seconds=30))  # still backing off: no new Gmail call
    assert writer.calls == 1
    writer.fail = None
    assert run(db, clients, NOW + timedelta(minutes=2)).sent == 1
    run(db, clients, NOW + timedelta(minutes=10))
    assert len(writer.sent) == 1 and writer.calls == 2 and f.auto_state == "sent" and f.auto_error is None


def test_it_gives_up_after_the_retries_are_used_and_never_tries_again(db):
    f, gmail, writer, clients = world_for(db)
    writer.fail = http(429)
    t = NOW
    for _ in range(6):
        run(db, clients, t)
        t += timedelta(minutes=30)
    assert writer.calls == af.MAX_ATTEMPTS and f.auto_state == "failed" and "Gave up" in f.auto_error
    assert writer.sent == []


def test_a_permission_error_fails_at_once_with_a_clear_message(db):
    f, gmail, writer, clients = world_for(db)
    writer.fail = http(403)
    rep = run(db, clients)
    assert rep.failed == 1 and f.auto_state == "failed" and "sign in again" in f.auto_error
    run(db, clients, NOW + timedelta(minutes=10))
    assert writer.calls == 1


def test_an_unknown_outcome_is_never_retried_so_nothing_can_go_out_twice(db):
    f, gmail, writer, clients = world_for(db)
    writer.fail = TimeoutError()  # the request may have reached Gmail
    run(db, clients)
    assert f.auto_state == "failed" and "Sent folder" in f.auto_error
    writer.fail = None
    run(db, clients, NOW + timedelta(hours=1))
    assert writer.calls == 1 and writer.sent == []


def test_a_gmail_read_error_retries_and_is_bounded(db):
    f, gmail, writer, clients = world_for(db)

    def boom():
        raise http(500)

    gmail.on_get_thread = boom
    t = NOW
    for _ in range(6):
        run(db, clients, t)
        t += timedelta(minutes=30)
    assert writer.calls == 0 and f.auto_state == "failed"


def test_sent_is_recorded_only_after_gmail_confirms(db):
    f, gmail, writer, clients = world_for(db)
    seen = {}
    writer.during = lambda: seen.update(state=db.get(FollowUp, f.id).auto_state, sent=db.get(FollowUp, f.id).auto_sent_at)
    run(db, clients)
    assert seen == {"state": "sending", "sent": None}  # claimed first, not "sent" yet
    assert f.auto_state == "sent" and f.auto_sent_at is not None


# ------------------------------------------------------------------------------------------------ duplicate and concurrent runs
def test_two_runs_back_to_back_send_once(db):
    f, gmail, writer, clients = world_for(db)
    a, b = run(db, clients), run(db, clients)
    assert (a.sent, b.sent) == (1, 0) and len(writer.sent) == 1


def test_a_second_job_that_starts_while_the_first_is_sending_does_not_send(db):
    f, gmail, writer, clients = world_for(db)
    inner = []
    writer.during = lambda: inner.append(run(db, clients))  # an overlapping tick, mid-send
    run(db, clients)
    assert inner[0].sent == 0 and len(writer.sent) == 1


def test_losing_the_claim_means_no_send(db):
    f, gmail, writer, clients = world_for(db)

    def other_job_claims():
        db.execute(FollowUp.__table__.update().where(FollowUp.id == f.id).values(auto_state="sending"))
        db.commit()

    gmail.on_get_thread = other_job_claims
    rep = run(db, clients)
    assert writer.calls == 0 and rep.skipped == 1


def test_a_claim_that_never_finished_is_marked_unconfirmed_and_never_resent(db):
    f, gmail, writer, clients = world_for(db)
    f.auto_state, f.auto_updated_at = "sending", NOW - timedelta(hours=1)  # the process died after the claim
    db.commit()
    run(db, clients)
    assert f.auto_state == "failed" and "Sent folder" in f.auto_error and writer.calls == 0
    g, *_ = world_for_second(db)
    g.auto_state, g.auto_updated_at = "sending", NOW - timedelta(minutes=1)  # still in flight: left alone
    db.commit()
    run(db, clients)
    assert g.auto_state == "sending"


def world_for_second(db):
    g = FollowUp(user_email=ME, thread_id="t2", message_id="m2", to_addr="Bo <bo@x.com>", subject="s",
                 sent_at=NOW - timedelta(days=4), due_at=NOW - timedelta(hours=1), created_at=NOW - timedelta(days=4))
    db.add(g)
    db.commit()
    return (g,)


def test_the_notification_tick_sends_and_a_failure_cannot_break_it(db, session_factory, monkeypatch):
    db.add(Member(email=ME, status="active"))
    db.commit()
    f, gmail, writer, clients = world_for(db)
    created = engine.tick(session_factory, now=NOW, use_default_channel=False, followup_clients=clients)
    assert created == 1  # the existing "follow-up due" reminder event, exactly as before
    db.refresh(f)  # the tick used its own session
    assert len(writer.sent) == 1 and f.auto_state == "sent"
    engine.tick(session_factory, now=NOW + timedelta(minutes=1), use_default_channel=False, followup_clients=clients)
    assert len(writer.sent) == 1  # a duplicate tick sends nothing more

    def explode(*a, **k):
        raise RuntimeError("gmail exploded")

    monkeypatch.setattr(af, "process", explode)
    engine.tick(session_factory, now=NOW, use_default_channel=False)  # the tick carries on


# ------------------------------------------------------------------------------------------------ the writer's own guard
def mime(**h):
    h = {"To": "ann@x.com", "Subject": "Re: Quote", "X-Mailpilot-Followup": "auto", **h}
    return ("\r\n".join(f"{k}: {v}" for k, v in h.items() if v is not None) + "\r\n\r\nhello").encode()


def test_the_writer_refuses_anything_but_a_one_person_follow_up_in_a_thread():
    ok = mime()
    GmailWriter.check_followup(ok, "t1", "Ann <ANN@x.com>")  # case and display name are fine
    for bad, thread, to in [
        (mime(Cc="boss@x.com"), "t1", "ann@x.com"),
        (mime(Bcc="boss@x.com"), "t1", "ann@x.com"),
        (mime(To="ann@x.com, bob@x.com"), "t1", "ann@x.com"),
        (mime(To="bob@x.com"), "t1", "ann@x.com"),
        (mime(**{"X-Mailpilot-Followup": None}), "t1", "ann@x.com"),
        (ok, "", "ann@x.com"),
    ]:
        with pytest.raises(ValueError):
            GmailWriter.check_followup(bad, thread, to)


def test_the_real_writer_posts_the_follow_up_into_the_thread():
    posted = {}

    class Exec:
        def execute(self):
            return {"id": "g7"}

    class Messages:
        def send(self, userId, body):
            posted.update(body)
            return Exec()

    class Svc:
        def users(self):
            return self

        def messages(self):
            return Messages()

    assert GmailWriter(Svc()).send_followup(mime(), "t1", "ann@x.com") == "g7"
    assert posted["threadId"] == "t1" and base64.urlsafe_b64decode(posted["raw"]).endswith(b"hello")
    with pytest.raises(ValueError):
        GmailWriter(Svc()).send_followup(mime(Cc="x@y.com"), "t1", "ann@x.com")


def test_only_the_auto_followup_service_calls_send_followup():
    callers = [str(p.relative_to(APP)).replace("\\", "/") for p in APP.rglob("*.py") if ".send_followup(" in p.read_text(encoding="utf-8")]
    assert callers == ["services/auto_followup.py"]
    for folder in ("agents", "monitor", "orchestrator", "scheduler", "llm", "notifications"):
        for p in (APP / folder).rglob("*.py"):
            assert "send_followup" not in p.read_text(encoding="utf-8"), p  # reminders and the monitor still cannot send


# ------------------------------------------------------------------------------------------------ settings and card API
@pytest.fixture
def api(db):
    app = create_app()
    st = SimpleNamespace(user=ME)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: st.user
    return TestClient(app), st


def test_settings_start_off_and_show_the_default_template(api):
    c, _ = api
    j = c.get("/notification-prefs").json()
    assert j["auto_followup_enabled"] is False
    assert j["auto_followup_template"] == j["auto_followup_default_template"] == af.DEFAULT_TEMPLATE


def test_enabling_and_disabling_automation(api, db):
    c, _ = api
    r = c.patch("/notification-prefs", json={"auto_followup_enabled": True})
    assert r.status_code == 200 and r.json()["auto_followup_enabled"] is True
    p = P.get_prefs(db, ME)
    assert p.auto_followup_enabled_at is not None
    r = c.patch("/notification-prefs", json={"auto_followup_enabled": False}).json()
    assert r["auto_followup_enabled"] is False and P.get_prefs(db, ME).auto_followup_enabled_at is None


def test_enabling_needs_the_gmail_send_permission_and_follow_up_reminders(api, db, monkeypatch):
    c, _ = api
    monkeypatch.setattr(auth, "has_write_scope", lambda d, u: False)
    r = c.patch("/notification-prefs", json={"auto_followup_enabled": True})
    assert r.status_code == 403 and "sign in again" in r.json()["detail"].lower()
    assert P.get_prefs(db, ME).auto_followup_enabled is False
    monkeypatch.setattr(auth, "has_write_scope", lambda d, u: True)
    c.patch("/notification-prefs", json={"followups_enabled": False})
    r = c.patch("/notification-prefs", json={"auto_followup_enabled": True})
    assert r.status_code == 422 and "follow-up reminders" in r.json()["detail"]
    r = c.patch("/notification-prefs", json={"followups_enabled": False, "auto_followup_enabled": True})
    assert r.status_code == 422  # asking for both at once cannot sneak past either


def test_switching_off_follow_up_reminders_also_switches_automation_off(api, db):
    c, _ = api
    c.patch("/notification-prefs", json={"auto_followup_enabled": True})
    r = c.patch("/notification-prefs", json={"followups_enabled": False}).json()
    assert r["followups_enabled"] is False and r["auto_followup_enabled"] is False
    assert P.get_prefs(db, ME).auto_followup_enabled_at is None


def test_the_template_can_be_edited_validated_and_reset(api, db):
    c, _ = api
    r = c.patch("/notification-prefs", json={"auto_followup_template": "Hi {name}, any update on {subject}?"}).json()
    assert r["auto_followup_template"] == "Hi {name}, any update on {subject}?"
    bad = c.patch("/notification-prefs", json={"auto_followup_template": "Hi {name} {secret}"})
    assert bad.status_code == 422 and "Unknown placeholder" in bad.json()["detail"]
    assert c.patch("/notification-prefs", json={"auto_followup_template": "x" * 6000}).status_code == 422
    assert c.get("/notification-prefs").json()["auto_followup_template"] == "Hi {name}, any update on {subject}?"  # kept
    r = c.patch("/notification-prefs", json={"auto_followup_template": ""}).json()
    assert r["auto_followup_template"] == af.DEFAULT_TEMPLATE and P.get_prefs(db, ME).auto_followup_template is None


def test_a_refused_change_changes_nothing(api, db):
    c, _ = api
    r = c.patch("/notification-prefs", json={"auto_followup_template": "bad {nope}", "followup_days": 9})
    assert r.status_code == 422 and P.get_prefs(db, ME).followup_days == 3


def test_the_follow_up_list_carries_the_gmail_link_ids_and_the_automatic_state(api, db):
    c, _ = api
    f, *_ = world_for(db, due=datetime.now(UTC) + timedelta(days=1), created=datetime.now(UTC), enabled_at=datetime.now(UTC) - timedelta(days=1))
    row = c.get("/followups").json()[0]
    assert row["message_id"] == "m1" and row["thread_id"] == "t1"
    assert row["auto_state"] == "none" and row["auto_scheduled"] is True and row["auto_sent_at"] is None
    f.auto_state, f.auto_sent_at = "sent", datetime.now(UTC)
    db.commit()
    row = c.get("/followups").json()[0]
    assert row["auto_state"] == "sent" and row["auto_scheduled"] is False and row["auto_sent_at"] is not None


def test_done_and_dismiss_routes_cancel_the_unsent_follow_up(api, db):
    c, _ = api
    for action in ("done", "dismiss"):
        f, gmail, writer, clients = world_for(db)
        r = c.post(f"/followups/{f.id}/{action}").json()
        assert r["auto_state"] == "cancelled" and r["auto_scheduled"] is False
        run(db, clients)
        assert writer.calls == 0
        db.delete(f)
        db.commit()


def test_another_users_follow_up_is_untouchable(api, db):
    c, st = api
    f, *_ = world_for(db)
    st.user = OTHER
    assert c.get("/followups").json() == [] and c.post(f"/followups/{f.id}/done").status_code == 404
    assert f.auto_state == "none"


# ------------------------------------------------------------------------------------------------ existing databases
def test_an_existing_database_gets_the_new_columns_with_automation_off():
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.pool import StaticPool

    from app.db.session import Base, add_missing_columns

    engine_ = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine_)
    with engine_.begin() as c:  # make it look like a database created before this feature
        for col in ("auto_followup_enabled", "auto_followup_template", "auto_followup_enabled_at"):
            c.execute(text(f"ALTER TABLE notification_prefs DROP COLUMN {col}"))
        for col in ("auto_state", "auto_attempts", "auto_next_attempt_at", "auto_updated_at", "auto_sent_at", "auto_message_id", "auto_error"):
            c.execute(text(f"ALTER TABLE follow_ups DROP COLUMN {col}"))
        c.execute(text("INSERT INTO notification_prefs (user_email, meeting_lead_minutes, updated_at) VALUES ('old@corp.com', '[15]', '2026-11-01')"))
        c.execute(text(
            "INSERT INTO follow_ups (user_email, thread_id, message_id, to_addr, subject, sent_at, due_at, status, snooze_count, created_at) "
            "VALUES ('old@corp.com','t','m','a@x.com','s','2026-11-01','2026-11-04','open',0,'2026-11-01')"))
    added = add_missing_columns(engine_)
    assert "notification_prefs.auto_followup_enabled" in added and "follow_ups.auto_state" in added
    cols = {c["name"] for c in inspect(engine_).get_columns("follow_ups")}
    assert {"auto_state", "auto_attempts", "auto_sent_at", "auto_error"} <= cols
    with engine_.connect() as c:
        assert c.execute(text("SELECT auto_followup_enabled FROM notification_prefs")).scalar() == 0  # OFF for existing users
        assert c.execute(text("SELECT auto_state, auto_attempts FROM follow_ups")).one() == ("none", 0)
