"""Text from outside (email headers, user agents, error messages) must never crash a save.

SQLite ignores VARCHAR(n); PostgreSQL rejects over-long text. Runs on whichever database the suite uses
(set TEST_DATABASE_URL to run it on PostgreSQL)."""
from app.db.models import Draft, DeliveryRecord, NotificationEvent, PushSubscription
from app.services import repo

USER = "me@example.com"


def test_a_reply_draft_for_an_email_with_huge_headers_is_saved_and_still_starts_with_re(db):
    meta = {"message_id": "m1", "thread_id": "t1", "sender": "A" * 900 + " <a@example.com>", "subject": "S" * 1200}
    d = repo.create_draft(db, USER, meta, "run1", "body")
    saved = db.get(Draft, d.id)
    assert saved.subject.startswith("Re: S") and len(saved.subject) == 400
    assert len(saved.to_addr) == 400


def test_long_user_agent_and_delivery_error_text_are_shortened_not_fatal(db):
    sub = PushSubscription(user_email=USER, endpoint="https://push.example/x", p256dh="k", auth="a", user_agent="U" * 700)
    db.add(sub)
    db.commit()
    db.add(DeliveryRecord(event_id=1, subscription_id=sub.id, status="failed", error="E" * 5000))
    db.commit()
    assert len(db.get(PushSubscription, sub.id).user_agent) == 200
    assert len(db.query(DeliveryRecord).one().error) == 200


def test_updating_an_existing_row_with_too_long_text_is_also_shortened(db):
    ev = NotificationEvent(user_email=USER, layer="critical", kind="urgent_email", dedupe_key="k", title="t", body="b")
    db.add(ev)
    db.commit()
    ev.detail = "D" * 1000
    db.commit()
    assert len(db.get(NotificationEvent, ev.id).detail) == 300


def test_short_text_and_unlimited_text_columns_are_left_alone(db):
    meta = {"message_id": "m2", "thread_id": "t2", "sender": "Bob <b@example.com>", "subject": "Hi"}
    d = repo.create_draft(db, USER, meta, "run2", "x" * 50_000)  # body is Text: no limit
    saved = db.get(Draft, d.id)
    assert saved.subject == "Re: Hi" and saved.to_addr == "Bob <b@example.com>" and len(saved.body) == 50_000
