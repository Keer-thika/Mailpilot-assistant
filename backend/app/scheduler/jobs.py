"""APScheduler wiring for background monitoring."""
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from app.core.config import Settings
from app.monitor.runner import poll_all_users, renew_watches

PUSH_FALLBACK_POLL_MINUTES = 15  # with push on, polling is only a safety net


def poll_interval_minutes(s: Settings) -> int:
    return max(s.monitor_poll_minutes, PUSH_FALLBACK_POLL_MINUTES) if s.push_enabled else max(s.monitor_poll_minutes, 1)


def build_scheduler(s: Settings, with_monitor: bool = True) -> BackgroundScheduler:
    sched = BackgroundScheduler(
        timezone="UTC",
        # One run at a time per job; skip missed ticks instead of stacking them up.
        job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": 60},
    )
    first = datetime.now(timezone.utc) + timedelta(seconds=10)
    if with_monitor:
        sched.add_job(poll_all_users, "interval", minutes=poll_interval_minutes(s), id="poll",
                      next_run_time=first)
        if s.push_enabled:
            sched.add_job(renew_watches, "interval", hours=12, id="renew_watch", next_run_time=first)
    if s.notifications_enabled:
        # Server-side, independent of any open browser: create due notification events and deliver them.
        from app.notifications.engine import tick

        sched.add_job(tick, "interval", seconds=60, id="notify", next_run_time=first)
    return sched
