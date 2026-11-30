"""The scheduled tick: for every active member, run the producers then the dispatcher.

It needs no Gmail access and no browser: it only reads what the monitor already stored, so it keeps working while
the dashboard is closed. Overlapping ticks are prevented by the scheduler (max_instances=1) and by the unique event keys.
"""
import logging
from datetime import datetime

from sqlalchemy import select

from app.core.timeutil import utcnow
from app.db.models import Member
from app.db.session import get_session_factory
from app.notifications import events, producers, weekly_email
from app.notifications import prefs as P
from app.notifications.channels import Channel, get_channel
from app.notifications.dispatcher import DispatchReport, dispatch_user
from app.services import auto_followup

log = logging.getLogger("mailpilot.notifications")


def tick_user(db, user: str, channel: Channel | None, now: datetime, writer_factory=None,
              followup_clients=None) -> tuple[int, DispatchReport]:
    prefs = P.get_prefs(db, user)
    created = producers.run_all(db, user, prefs, now)
    report = dispatch_user(db, user, channel, now)
    weekly_email.process(db, user, now, writer_factory)  # the opt-in weekly summary email (to the user only)
    try:  # the opt-in automatic follow-up: a no-op (no Gmail call) unless one is due; never breaks the tick
        auto_followup.process(db, user, now, followup_clients)
    except Exception:
        db.rollback()
        log.exception("automatic follow-ups failed for %s", user)
    return created, report


def tick(session_factory=None, channel: Channel | None = None, now: datetime | None = None, use_default_channel=True,
         writer_factory=None, followup_clients=None) -> int:
    """One pass over all active members. Returns the number of events created."""
    sf = session_factory or get_session_factory()
    now = now or utcnow()
    if channel is None and use_default_channel:
        channel = get_channel()
    with sf() as db:
        users = list(db.scalars(select(Member.email).where(Member.status == "active")))
    total = 0
    for user in users:
        try:
            with sf() as db:
                created, rep = tick_user(db, user, channel, now, writer_factory, followup_clients)
            total += created
            if created or rep.sent or rep.failed:
                log.info("notifications for %s: created=%s %s", user, created, rep)
        except Exception:  # one member's failure must not stop the others
            log.exception("notification tick failed for %s", user)
    try:
        with sf() as db:
            events.prune(db, now)
    except Exception:
        log.exception("could not prune old notification events")
    return total
