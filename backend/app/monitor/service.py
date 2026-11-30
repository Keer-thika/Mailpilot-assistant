"""Background monitoring cycle: detect new mail, analyse it once, refresh priorities, raise reminders.

Never sends, drafts or deletes anything: it only reads Gmail and writes to the local database.
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from googleapiclient.errors import HttpError
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timeutil import aware, utcnow
from app.db.models import MonitorState, ProcessedMessage, Task
from app.llm.base import is_quota_error, quota_retry_seconds
from app.monitor.notify import generate_notifications
from app.orchestrator.graph import Deps
from app.orchestrator.runner import run_analysis, run_complete
from app.services import dashboard, repo

log = logging.getLogger("mailpilot.monitor")

DEFAULT_PAUSE_SECONDS = 3600  # when Google gives no reset time
MAX_PAUSE_SECONDS = 26 * 3600


@dataclass
class MonitorConfig:
    max_per_cycle: int = 5  # new emails analysed per cycle (free-tier guard)
    lookback_days: int = 3  # only look at recent inbox mail; bounds the first-run backlog
    list_size: int = 25
    max_attempts: int = 3
    backoff_minutes: int = 10  # doubles per failed attempt
    stale_claim_minutes: int = 15  # a crashed 'processing' claim is reclaimed after this
    reply_check_limit: int = 20
    reply_window_days: int = 14
    max_consecutive_failures: int = 2


class CycleReport(BaseModel):
    found_new: int = 0
    analyzed: int = 0
    completed: int = 0  # incomplete analyses whose missing stages were filled in
    failed: int = 0
    gave_up: int = 0
    already_known: int = 0
    deferred: int = 0  # new but not processed this cycle (cap reached, backoff, or claimed elsewhere)
    replies_resolved: int = 0
    reply_tasks_completed: int = 0  # reply tasks closed because you replied (from Gmail or Mailpilot)
    tasks_escalated: int = 0
    notifications_created: int = 0
    notes: list[str] = []
    errors: list[str] = []


# ---------------------------------------------------------------- daily-quota pause
def ai_paused_until(db: Session, user_email: str, now: datetime, model: str) -> datetime | None:
    """When AI work is paused until, or None. A pause belongs to one model: switching model lifts it."""
    st = db.get(MonitorState, user_email)
    if st and st.ai_paused_until and st.ai_paused_model == model and aware(st.ai_paused_until) > now:
        return aware(st.ai_paused_until)
    return None


def pause_ai(db: Session, user_email: str, now: datetime, model: str, seconds: int | None) -> datetime:
    seconds = min(max(seconds or DEFAULT_PAUSE_SECONDS, 60), MAX_PAUSE_SECONDS)
    st = db.get(MonitorState, user_email) or MonitorState(user_email=user_email)
    db.add(st)
    st.ai_paused_until = now + timedelta(seconds=seconds)
    st.ai_paused_model = model
    db.commit()
    return aware(st.ai_paused_until)


def quota_pause_seconds(errors: list[str]) -> int | None:
    """None if none of the errors is a daily-quota error, else how long to pause (longest advertised reset)."""
    hits = [e for e in errors if is_quota_error(e)]
    return max((quota_retry_seconds(e) or DEFAULT_PAUSE_SECONDS) for e in hits) if hits else None


# ---------------------------------------------------------------- duplicate protection
def claim(db: Session, user_email: str, message_id: str, now: datetime, cfg: MonitorConfig) -> bool:
    """Atomically take ownership of a message. False means someone else has it / it is done / backing off."""
    row = db.get(ProcessedMessage, (user_email, message_id))
    if row is None:
        db.add(ProcessedMessage(user_email=user_email, message_id=message_id, status="processing",
                                attempts=0, updated_at=now))
        try:
            db.commit()
            return True
        except IntegrityError:  # another worker inserted first
            db.rollback()
            return False
    if row.status in ("done", "gave_up"):
        return False
    if row.status == "processing" and aware(row.updated_at) > now - timedelta(minutes=cfg.stale_claim_minutes):
        return False
    if row.status == "failed" and row.next_retry_at and aware(row.next_retry_at) > now:
        return False
    # Retry or reclaim a stale claim: compare-and-set so only one worker wins.
    res = db.execute(
        update(ProcessedMessage)
        .where(ProcessedMessage.user_email == user_email, ProcessedMessage.message_id == message_id,
               ProcessedMessage.status == row.status, ProcessedMessage.updated_at == row.updated_at)
        .values(status="processing", updated_at=now)
    )
    db.commit()
    return res.rowcount == 1


def finish(db: Session, user_email: str, message_id: str, ok: bool, error: str | None,
           now: datetime, cfg: MonitorConfig) -> str:
    row = db.get(ProcessedMessage, (user_email, message_id))
    row.updated_at = now
    row.error = (error or None) and error[:500]
    if ok:
        row.status = "done"
        row.next_retry_at = None
    else:
        row.attempts += 1
        if row.attempts >= cfg.max_attempts:
            row.status = "gave_up"
            row.next_retry_at = None
        else:
            row.status = "failed"
            row.next_retry_at = now + timedelta(minutes=cfg.backoff_minutes * 2 ** (row.attempts - 1))
    db.commit()
    return row.status


# ---------------------------------------------------------------- steps
def _analyze_new(user_email, sf, gmail, llm, ids, now, cfg, report: CycleReport, paused_note: str | None = None) -> None:
    with sf() as db:
        known = dashboard.analyzed_ids(db, user_email, ids)
    report.already_known = len(known)
    new_ids = [i for i in ids if i not in known]  # Gmail returns newest first
    report.found_new = len(new_ids)
    if not new_ids:
        return
    if llm is None:
        report.deferred = len(new_ids)
        report.notes.append(paused_note or "New email found but Gemini is not configured (set GEMINI_API_KEY); will analyse later.")
        return

    streak = 0
    for mid in new_ids:
        if report.analyzed + report.failed >= cfg.max_per_cycle:
            report.deferred += 1
            continue
        if streak >= cfg.max_consecutive_failures:
            report.deferred += 1
            continue
        with sf() as db:
            if not claim(db, user_email, mid, now, cfg):
                report.deferred += 1
                continue
        try:
            result = run_analysis(Deps(session_factory=sf, llm=llm, gmail=gmail), MemorySaver(), user_email, mid)
            ok = result.status != "failed"
            error = "; ".join(f"{k}: {v}" for k, v in result.errors.items()) or None
        except Exception as exc:  # background boundary: record and carry on, never crash the scheduler
            log.exception("analysis of %s crashed", mid)
            ok, error = False, f"{type(exc).__name__}: {exc}"
        with sf() as db:
            status = finish(db, user_email, mid, ok, error, now, cfg)
        if ok:
            if result.skipped:  # Mailpilot's own summary email: marked processed, never analysed
                report.already_known += 1
            else:
                report.analyzed += 1
            streak = 0
        else:
            report.failed += 1
            streak += 1
            if status == "gave_up":
                report.gave_up += 1
            report.errors.append(f"{mid}: {error}")
            if is_quota_error(error):  # a daily quota will not recover within this cycle: stop at once
                streak = cfg.max_consecutive_failures
            if streak >= cfg.max_consecutive_failures:
                report.notes.append("Stopped early after repeated failures (likely a rate limit); retrying next cycle.")


def _complete_incomplete(user_email, sf, gmail, llm, cfg, report: CycleReport) -> None:
    """Retry stages that failed earlier (e.g. a summary lost to a rate limit), re-running ONLY those stages.

    Uses whatever is left of this cycle's budget after new mail, gives up on an email after
    `max_attempts` failed retries, and stops early after repeated failures (usually a quota).
    """
    budget = cfg.max_per_cycle - (report.analyzed + report.failed)
    if llm is None or budget <= 0:
        return
    with sf() as db:
        candidates = [
            r.message_id for r in dashboard.list_analyses(db, user_email, limit=100)
            if repo.missing_stages(r) and (r.completion_attempts or 0) < cfg.max_attempts
        ][:budget]
    streak = 0
    for mid in candidates:
        if streak >= cfg.max_consecutive_failures:
            report.notes.append("Stopped retrying incomplete analyses after repeated failures.")
            return
        try:
            result = run_complete(Deps(session_factory=sf, llm=llm, gmail=gmail), MemorySaver(), user_email, mid)
        except Exception as exc:  # background boundary, as in _analyze_new
            log.exception("completing %s crashed", mid)
            report.errors.append(f"{mid}: {type(exc).__name__}: {exc}")
            streak += 1
            continue
        if result is None:
            continue
        if result.still_missing:
            streak += 1
            report.errors.append(f"{mid}: " + "; ".join(f"{k}: {v}" for k, v in result.errors.items()))
            if any(is_quota_error(v) for v in result.errors.values()):
                streak = cfg.max_consecutive_failures
        else:
            streak = 0
            if result.completed:
                report.completed += 1


def _resolve_replies(user_email, sf, gmail, now, cfg, report: CycleReport) -> None:
    """If you replied in a thread, the 'reply needed' flag is cleared automatically."""
    with sf() as db:
        pending = [
            (r.message_id, r.thread_id, aware(r.received_at))
            for r in repo.reply_watch_list(db, user_email)
            if aware(r.received_at) > now - timedelta(days=cfg.reply_window_days)
        ][: cfg.reply_check_limit]
    for mid, thread_id, received in pending:
        try:
            replied = gmail.thread_has_reply_since(thread_id, int(received.timestamp() * 1000))
        except HttpError as exc:
            report.errors.append(f"thread {thread_id}: Gmail error ({getattr(exc.resp, 'status', '?')})")
            continue
        if replied:
            with sf() as db:
                completed = repo.handle_reply(db, user_email, mid)  # clears the flag and completes its reply tasks
            report.replies_resolved += 1
            report.reply_tasks_completed += completed or 0


def _scan_followups(user_email, sf, gmail, now, report: CycleReport) -> None:
    """Find sent emails still waiting for an answer (reminders only; nothing is ever sent). Never breaks a cycle."""
    try:
        from app.notifications import followups
        from app.notifications.prefs import get_prefs

        with sf() as db:
            prefs = get_prefs(db, user_email)
            if prefs.followups_enabled:
                followups.scan(db, gmail, user_email, prefs, now)
    except Exception as exc:  # background boundary: follow-ups are a bonus, the monitor must carry on
        log.warning("follow-up scan skipped: %s: %s", type(exc).__name__, exc)


def escalate_priorities(db: Session, user_email: str, today: date | None = None) -> int:
    """Open tasks due today/tomorrow (or already overdue) become high priority."""
    today = today or date.today()
    n = 0
    for t in db.scalars(select(Task).where(Task.user_email == user_email, Task.status == "open")):
        try:
            due = date.fromisoformat(t.due[:10]) if t.due else None
        except ValueError:
            due = None
        if due and due <= today + timedelta(days=1) and t.priority != "high":
            t.priority = "high"
            n += 1
    db.commit()
    return n


def _record_state(db: Session, user_email: str, now: datetime, report: CycleReport) -> None:
    st = db.get(MonitorState, user_email) or MonitorState(user_email=user_email)
    db.add(st)
    st.last_run_at = now
    st.last_error = report.errors[0] if report.errors else None
    if not report.errors:
        st.last_ok_at = now
    st.last_counts = report.model_dump()
    db.commit()


# ---------------------------------------------------------------- the cycle
def run_cycle(
    user_email: str, session_factory, gmail, llm, now: datetime | None = None,
    cfg: MonitorConfig | None = None, today: date | None = None, gmail_error: str | None = None,
    model_name: str | None = None,
) -> CycleReport:
    """One monitoring pass. `gmail` or `llm` may be None: local maintenance still runs."""
    now = now or utcnow()
    cfg = cfg or MonitorConfig()
    report = CycleReport()
    model = model_name or get_settings().gemini_model

    # Gemini's daily quota ran out earlier: skip AI work until it resets (local maintenance still runs).
    paused_note = None
    with session_factory() as db:
        paused_until = ai_paused_until(db, user_email, now, model)
    if paused_until is not None and llm is not None:
        paused_note = f"AI analysis is paused until {paused_until:%H:%M} UTC because Gemini's daily quota is used up."
        report.notes.append(paused_note)
        llm = None

    if gmail is None:
        report.errors.append(gmail_error or "Gmail is not connected or authorization expired; sign in again.")
    else:
        try:
            ids = gmail.list_message_ids(cfg.list_size, label_ids=["INBOX"], query=f"newer_than:{cfg.lookback_days}d")
        except HttpError as exc:
            ids = None
            report.errors.append(f"Gmail list failed ({getattr(exc.resp, 'status', '?')})")
        if ids is not None:
            _analyze_new(user_email, session_factory, gmail, llm, ids, now, cfg, report, paused_note)
            _complete_incomplete(user_email, session_factory, gmail, llm, cfg, report)
            _resolve_replies(user_email, session_factory, gmail, now, cfg, report)
            _scan_followups(user_email, session_factory, gmail, now, report)

    secs = quota_pause_seconds(report.errors)
    if secs is not None:
        with session_factory() as db:
            until = pause_ai(db, user_email, now, model, secs)
        report.notes.append(f"Gemini daily quota is used up: AI analysis paused until {until:%H:%M} UTC.")

    with session_factory() as db:
        report.tasks_escalated = escalate_priorities(db, user_email, today)
        report.notifications_created = generate_notifications(db, user_email, today)
        _record_state(db, user_email, now, report)
    log.info("monitor cycle for %s: %s", user_email, report.model_dump(exclude={"notes", "errors"}))
    return report
