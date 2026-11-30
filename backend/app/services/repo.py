"""Database access for analyses, tasks and drafts. Stores results only, never email bodies."""
from datetime import datetime, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.timeutil import aware
from app.db.models import AnalysisRecord, Draft, Notification, ProcessedMessage, Task
from app.schemas.analysis import Classification, ReplyRequirement, Summary, TaskExtraction
from app.services import task_dedupe as dd
from app.services.own_digest import is_own_digest
from app.services.task_dedupe import Item


def _now() -> datetime:
    return datetime.now(timezone.utc)


STAGES = ("summary", "tasks", "reply")
SKIPPED_CATEGORIES = {"spam", "promotional"}  # these deliberately get no summary / tasks / reply check


def missing_stages(rec: AnalysisRecord) -> list[str]:
    """Stages that should have produced a result but did not.

    Also detects analyses saved before failures were recorded: a non-skipped email with no summary
    (or no reply check) is incomplete no matter why.
    """
    if rec.category in SKIPPED_CATEGORIES:
        return []
    missing = set((rec.errors or {}).keys()) & set(STAGES)
    if rec.summary is None:
        missing.add("summary")
    if rec.reply_reason is None:
        missing.add("reply")
    return [s for s in STAGES if s in missing]


def _items(tasks: TaskExtraction) -> list[Item]:
    items = [Item("action", a.description, a.due_date, a.priority, bool(a.is_reply)) for a in tasks.action_items]
    items += [Item("deadline", d.description, d.date, "high") for d in tasks.deadlines]
    items += [
        Item("meeting", m.title + (f" @ {m.location}" if m.location else ""), m.start, "medium") for m in tasks.meetings
    ]
    return items


def _same_task(t: Task, it: Item) -> bool:
    """Does this stored task mean the same as the incoming item? (the one matching rule: services/task_dedupe.py)"""
    if not dd.kinds_match(t.kind, it.kind):
        return False
    if it.is_reply and (t.is_reply or (t.kind == "action" and dd.looks_like_reply(t.description))):
        return True  # one reply task per email, whatever its wording (older rows have no flag, so read the words)
    return dd.due_compatible(t.due, it.due) and ((t.key and t.key == it.key) or dd.similar(t.description, it.description))


def _received(db: Session, user_email: str, message_id: str):
    rec = db.get(AnalysisRecord, (user_email, message_id))
    return aware(rec.received_at) if rec is not None else None


def _absorb(db: Session, user_email: str, t: Task, it: Item, thread_id: str | None, message_id: str, same_email: bool) -> None:
    """Fold an incoming item into the stored task it matches. The row (and its id) is kept, so anything attached to it
    (a reminder, the user's place in the list) stays stable and no copy is ever created."""
    if same_email:  # the same email analysed again: take the fresh wording and date, keep any priority escalation
        old, t.description, t.due = t.description, it.description, it.due
        t.alt_descriptions = dd.add_alts(t.alt_descriptions, [*it.alts, old], keep_out=t.description)
    else:  # another email of the same conversation asks for the same thing: it is the same task
        t.alt_descriptions = dd.add_alts(t.alt_descriptions, [it.description, *it.alts], keep_out=t.description)
        t.due = dd.earliest(t.due, it.due)
        if it.is_reply and t.is_reply:  # the reply task now answers the NEWEST email, so it completes only on a reply after it
            mine, theirs = _received(db, user_email, message_id), _received(db, user_email, t.message_id)
            if mine is not None and (theirs is None or mine >= theirs):
                t.message_id = message_id
    t.priority = dd.higher(t.priority, it.priority)
    t.is_reply = bool(t.is_reply or it.is_reply)
    if it.kind == "action":  # an action and a deadline that said the same thing are one ACTION (with the deadline's date)
        t.kind = "action"
    t.key = dd.task_key(t.kind, t.is_reply, t.description)
    if not t.thread_id:
        t.thread_id = thread_id


def _replace_open_tasks(
    db: Session, user_email: str, message_id: str, thread_id: str | None, tasks: TaskExtraction, replied: bool = False
) -> None:
    """Store the tasks extracted from one email, without ever duplicating.

    * duplicates inside the extraction are merged first (all reply actions become one task);
    * each task is matched against what is already stored for this conversation (same thread, else same email):
        - same email, still open      -> updated in place (stable id, no copy);
        - same email, done/dismissed  -> left exactly as it is and NOT recreated (finished work is never resurrected);
        - another email of the thread, still open -> merged into it (one task per thing asked);
        - no match                    -> created;
    * this email's open tasks that were not extracted again are removed, as before (re-analysis replaces them).

    `replied`: the user already replied to this email, so its new reply tasks are born completed."""
    incoming = dd.merge_items(_items(tasks))
    q = select(Task).where(Task.user_email == user_email)
    q = q.where(or_(Task.thread_id == thread_id, Task.message_id == message_id)) if thread_id else q.where(Task.message_id == message_id)
    existing = list(db.scalars(q.order_by(Task.id)))
    keep: set[int] = set()
    for it in incoming:
        own = [t for t in existing if t.message_id == message_id and _same_task(t, it)]
        match = next((t for t in own if t.status == "open"), None)
        if match is not None:
            _absorb(db, user_email, match, it, thread_id, message_id, same_email=True)
            keep.add(match.id)
            continue
        if own:  # it exists but is finished: leave it finished
            continue
        other = next((t for t in existing if t.message_id != message_id and t.status == "open" and _same_task(t, it)), None)
        if other is not None:
            _absorb(db, user_email, other, it, thread_id, message_id, same_email=False)
            keep.add(other.id)  # it may now belong to this email (a reply task follows the newest one): not stale
            continue
        answered = replied and it.is_reply
        row = Task(
            user_email=user_email, message_id=message_id, thread_id=thread_id, kind=it.kind, description=it.description,
            due=it.due, priority=it.priority, is_reply=it.is_reply, key=it.key, alt_descriptions=list(it.alts) or None,
            status="done" if answered else "open", resolution="replied" if answered else None,
        )
        db.add(row)
        existing.append(row)
    for t in existing:  # (rows created just now have no id yet and are never in this list's "stale" set)
        if t.id is not None and t.message_id == message_id and t.status == "open" and t.id not in keep:
            db.delete(t)


def _merge_open_duplicates(db: Session, tasks: list[Task]) -> int:
    """Merge duplicate OPEN tasks of one conversation into the oldest of each set. Returns how many rows were removed."""
    kept: list[Task] = []
    removed = 0
    for t in sorted(tasks, key=lambda x: x.id):
        for k in kept:
            if not dd.kinds_match(k.kind, t.kind):
                continue
            both_reply = (k.is_reply and t.is_reply) or (
                k.kind == "action" and dd.looks_like_reply(k.description) and dd.looks_like_reply(t.description)
            )
            same = dd.due_compatible(k.due, t.due) and (
                (k.key and k.key == t.key) or dd.similar(k.description, t.description)
            )
            if both_reply or same:
                k.alt_descriptions = dd.add_alts(k.alt_descriptions, [t.description, *(t.alt_descriptions or [])], keep_out=k.description)
                k.due, k.priority = dd.earliest(k.due, t.due), dd.higher(k.priority, t.priority)
                k.is_reply = bool(k.is_reply or t.is_reply)
                if t.kind == "action":
                    k.kind = "action"
                k.key = dd.task_key(k.kind, bool(k.is_reply), k.description)
                db.delete(t)
                removed += 1
                break
        else:
            kept.append(t)
    return removed


def consolidate_tasks(db: Session, user_email: str | None = None) -> dict:
    """Tidy records saved before tasks were grouped. Safe to run any number of times.

    * link old tasks to their conversation (thread id taken from the analysed email);
    * give every task its matching key;
    * merge duplicate OPEN tasks of the same conversation into the oldest one, keeping the other wordings as history.
    Done and dismissed tasks are never touched (completion state is preserved), and tasks that are genuinely different
    are never merged."""
    q = select(Task).where(Task.thread_id.is_(None))
    if user_email:
        q = q.where(Task.user_email == user_email)
    linked = 0
    for t in db.scalars(q):
        rec = db.get(AnalysisRecord, (t.user_email, t.message_id))
        if rec is not None and rec.thread_id:
            t.thread_id = rec.thread_id
            linked += 1
    db.flush()
    q = select(Task).where(Task.status == "open")
    if user_email:
        q = q.where(Task.user_email == user_email)
    groups: dict[tuple[str, str], list[Task]] = {}
    for t in db.scalars(q):
        groups.setdefault((t.user_email, t.thread_id or t.message_id), []).append(t)
    removed = sum(_merge_open_duplicates(db, g) for g in groups.values())
    q = select(Task).where(Task.key.is_(None))
    if user_email:
        q = q.where(Task.user_email == user_email)
    for t in db.scalars(q):
        t.key = dd.task_key(t.kind, bool(t.is_reply), t.description)
    db.commit()
    return {"linked": linked, "merged": removed}


def _apply_reply(rec: AnalysisRecord, reply: ReplyRequirement) -> None:
    rec.needs_reply = bool(reply.needs_reply)
    rec.reply_reason = reply.reason
    rec.reply_by = reply.reply_by


def save_analysis(
    db: Session,
    user_email: str,
    meta: dict,
    classification: Classification,
    summary: Summary | None,
    tasks: TaskExtraction | None,
    reply: ReplyRequirement | None,
    errors: dict | None = None,
) -> None:
    rec = db.get(AnalysisRecord, (user_email, meta["message_id"]))
    if rec is None:
        rec = AnalysisRecord(user_email=user_email, message_id=meta["message_id"])
        db.add(rec)
    rec.thread_id = meta["thread_id"]
    rec.sender = meta["sender"][:400]
    rec.subject = meta["subject"][:400]
    rec.received_at = datetime.fromisoformat(meta["timestamp"])
    rec.category = classification.category.value
    rec.intent = classification.intent.value
    rec.confidence = classification.confidence
    rec.summary = summary.summary if summary else None
    rec.key_points = summary.key_points if summary else []
    rec.needs_reply = False
    rec.reply_reason = None
    rec.reply_by = None
    if reply:
        _apply_reply(rec, reply)
    rec.errors = {k: str(v)[:300] for k, v in (errors or {}).items() if k in STAGES}
    rec.completion_attempts = 0
    rec.analyzed_at = _now()
    if tasks is not None:
        _replace_open_tasks(db, user_email, meta["message_id"], meta["thread_id"], tasks, bool(rec.reply_handled))
    else:
        for t in db.scalars(
            select(Task).where(Task.user_email == user_email, Task.message_id == meta["message_id"], Task.status == "open")
        ):
            db.delete(t)
    db.commit()


def apply_stages(
    db: Session,
    user_email: str,
    message_id: str,
    summary: Summary | None,
    tasks: TaskExtraction | None,
    reply: ReplyRequirement | None,
    errors: dict,
) -> bool:
    """Fill in ONLY the stages that were re-run. Everything else (other tasks, reply_handled, ...) is untouched."""
    rec = db.get(AnalysisRecord, (user_email, message_id))
    if rec is None:
        return False
    if summary is not None:
        rec.summary = summary.summary
        rec.key_points = summary.key_points
    if reply is not None:
        _apply_reply(rec, reply)  # reply_handled is deliberately left as is
    if tasks is not None:
        _replace_open_tasks(db, user_email, message_id, rec.thread_id, tasks, bool(rec.reply_handled))
    remaining = {k: str(v)[:300] for k, v in errors.items() if k in STAGES}
    rec.errors = remaining
    rec.completion_attempts = (rec.completion_attempts or 0) + 1 if remaining else 0
    db.commit()
    return True


def create_draft(db: Session, user_email: str, meta: dict, run_id: str, body: str) -> Draft:
    subject = meta["subject"]
    d = Draft(
        user_email=user_email,
        message_id=meta["message_id"],
        thread_id=meta["thread_id"],
        run_id=run_id,
        to_addr=meta["sender"],
        subject=subject if subject.lower().startswith("re:") else f"Re: {subject}",
        body=body,
    )
    db.add(d)
    db.commit()
    return d


def decide_draft(db: Session, draft_id: int, status: str, body: str | None = None) -> Draft | None:
    """Only a draft still pending approval can be decided (guards double submits)."""
    d = db.get(Draft, draft_id)
    if d is None or d.status != "pending_approval":
        return None
    d.status = status
    if body is not None:
        d.body = body
    d.decided_at = _now()
    db.commit()
    return d


def get_draft(db: Session, user_email: str, draft_id: int) -> Draft | None:
    d = db.get(Draft, draft_id)
    return d if d and d.user_email == user_email else None


def list_drafts(db: Session, user_email: str, status: str | None = None) -> list[Draft]:
    q = select(Draft).where(Draft.user_email == user_email).order_by(Draft.created_at.desc())
    if status:
        q = q.where(Draft.status == status)
    return list(db.scalars(q))


def list_tasks(db: Session, user_email: str, status: str | None = "open") -> list[Task]:
    q = select(Task).where(Task.user_email == user_email).order_by(Task.due.is_(None), Task.due)
    if status:
        q = q.where(Task.status == status)
    return list(db.scalars(q))


def set_task_status(db: Session, user_email: str, task_id: int, status: str) -> Task | None:
    t = db.get(Task, task_id)
    if t is None or t.user_email != user_email:
        return None
    if status != t.status:
        t.resolution = None  # the user took over: it is no longer "completed by Mailpilot on a reply"
    t.status = status
    db.commit()
    return t


def pending_replies(db: Session, user_email: str) -> list[AnalysisRecord]:
    return list(
        db.scalars(
            select(AnalysisRecord).where(
                AnalysisRecord.user_email == user_email,
                AnalysisRecord.needs_reply.is_(True),
                AnalysisRecord.reply_handled.is_(False),
            )
        )
    )


def reply_watch_list(db: Session, user_email: str) -> list[AnalysisRecord]:
    """Emails whose thread the monitor should check for the user's reply: those not yet replied to that still need a
    reply, plus those with an open reply task (so the task is completed even if the AI did not also flag the email as
    needing a reply). Once an email is handled it is no longer watched, so a task the user re-opens stays open."""
    with_reply_task = select(Task.message_id).where(
        Task.user_email == user_email, Task.is_reply.is_(True), Task.status == "open", Task.thread_id.is_not(None)
    )
    return list(db.scalars(select(AnalysisRecord).where(
        AnalysisRecord.user_email == user_email,
        AnalysisRecord.reply_handled.is_(False),
        or_(AnalysisRecord.needs_reply.is_(True), AnalysisRecord.message_id.in_(with_reply_task)),
    )))


def complete_reply_tasks(db: Session, user_email: str, thread_id: str | None, cutoff: datetime) -> int:
    """Close the open REPLY tasks of this exact conversation whose email arrived at or before `cutoff`, i.e. the ones the
    user's reply answers. Anything else is left alone: other kinds of task, tasks of other conversations or users,
    tasks with no thread link (older data), and reply tasks of a newer email that arrived after the reply.

    Idempotent and safe to repeat: only status 'open' rows are touched, in one UPDATE, so a task is completed at most
    once however often the monitor runs or whichever side (Mailpilot or Gmail) reports the reply. A task the user
    already closed is never rewritten. The caller commits. Returns how many tasks were completed."""
    if not thread_id:
        return 0
    cutoff = aware(cutoff)
    ids = [
        r.message_id
        for r in db.scalars(select(AnalysisRecord).where(AnalysisRecord.user_email == user_email, AnalysisRecord.thread_id == thread_id))
        if aware(r.received_at) <= cutoff
    ]
    if not ids:
        return 0
    res = db.execute(
        update(Task)
        .where(Task.user_email == user_email, Task.thread_id == thread_id, Task.is_reply.is_(True),
               Task.status == "open", Task.message_id.in_(ids))
        .values(status="done", resolution="replied")
    )
    return max(res.rowcount or 0, 0)


def handle_reply(db: Session, user_email: str, message_id: str, cutoff: datetime | None = None) -> int | None:
    """The user replied to this email (sent from Mailpilot or Gmail, or marked by hand): clear its 'reply needed' flag and
    complete the reply tasks that reply answers. Returns the number of tasks completed, or None if the email is unknown."""
    rec = db.get(AnalysisRecord, (user_email, message_id))
    if rec is None:
        return None
    rec.reply_handled = True
    done = complete_reply_tasks(db, user_email, rec.thread_id, cutoff or rec.received_at)
    db.commit()
    return done


def mark_reply_handled(db: Session, user_email: str, message_id: str) -> bool:
    return handle_reply(db, user_email, message_id) is not None


def purge_own_digests(db: Session, user_email: str | None = None) -> int:
    """Remove what was created from Mailpilot's own weekly summary email (analysis, tasks, reminders) and record the email
    as processed so it is never analysed again. Only mail from the user to themselves with the summary subject qualifies.
    Safe to run any number of times. Returns how many analyses were removed."""
    q = select(AnalysisRecord).where(AnalysisRecord.subject.like("Mailpilot weekly summary%"))
    if user_email:
        q = q.where(AnalysisRecord.user_email == user_email)
    removed = 0
    for rec in list(db.scalars(q)):
        if not is_own_digest(rec.subject, rec.sender, rec.user_email):
            continue
        for t in db.scalars(select(Task).where(Task.user_email == rec.user_email, Task.message_id == rec.message_id)):
            db.delete(t)
        for n in db.scalars(select(Notification).where(Notification.user_email == rec.user_email, Notification.message_id == rec.message_id)):
            db.delete(n)
        db.merge(ProcessedMessage(user_email=rec.user_email, message_id=rec.message_id, status="done", attempts=0, updated_at=_now()))
        db.delete(rec)
        removed += 1
    db.commit()
    return removed
