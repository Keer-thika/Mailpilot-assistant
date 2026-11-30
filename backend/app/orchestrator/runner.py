"""Entry points for running the master graph and resuming it after human approval."""
import sqlite3
import uuid
from functools import lru_cache
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from pydantic import BaseModel

from app.core.config import get_settings
from app.agents.email_reader import read_email
from app.core.timeutil import utcnow
from app.db.models import AnalysisRecord, ProcessedMessage
from app.services import repo
from app.services.own_digest import is_own_digest
from app.orchestrator.graph import Deps, build_graph
from app.schemas.analysis import EmailAnalysis
from app.schemas.orchestration import ApprovalDecision, DraftOut, Reminder, RunResult


class NoPendingApproval(RuntimeError):
    pass


@lru_cache
def default_checkpointer():
    """Durable checkpoints so a pending approval survives a server restart (same database as the app)."""
    from app.db.session import is_postgres

    url = get_settings().database_url
    if is_postgres(url):
        return postgres_checkpointer(url)
    path = Path(get_settings().checkpoint_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(str(path), check_same_thread=False))


def postgres_checkpointer(url: str):
    """LangGraph checkpoints in PostgreSQL. A small pool, because the saver is shared by web requests and threads."""
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    from app.db.session import psycopg_conninfo

    pool = ConnectionPool(
        psycopg_conninfo(url), min_size=1, max_size=4, open=True,
        # autocommit + dict rows are required by the saver; prepare_threshold=0 keeps it working behind
        # a transaction pooler (Neon's "-pooler" host), which cannot hold prepared statements.
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, "options": "-c timezone=UTC"},
    )
    saver = PostgresSaver(pool)
    saver.setup()  # creates the checkpoint tables the first time (idempotent)
    return saver


def _result(graph, config, state: dict) -> RunResult:
    snapshot = graph.get_state(config)
    values = snapshot.values or state
    errors = values.get("errors", {})

    analysis = None
    if values.get("classification"):
        analysis = EmailAnalysis(
            message_id=values["email_meta"]["message_id"],
            thread_id=values["email_meta"]["thread_id"],
            classification=values["classification"],
            summary=values.get("summary"),
            tasks=values.get("tasks"),
            reply=values.get("reply"),
            skipped=values.get("skipped", []),
            errors=errors,
        )

    draft = None
    if values.get("draft"):
        d = values["draft"]
        meta = values["email_meta"]
        decision = values.get("approval")
        status = "pending_approval"
        body = d["body"]
        if decision:
            status = "approved" if decision["decision"] in ("approve", "edit") else "rejected"
            if decision["decision"] == "edit":
                body = decision["body"]
        draft = DraftOut(id=d["id"], message_id=meta["message_id"], thread_id=meta["thread_id"],
                         to_addr=d["to"], subject=d["subject"], body=body, status=status)

    if snapshot.next:  # paused at the approval interrupt
        status = "awaiting_approval"
    else:
        status = values.get("status", "done")
        if status == "running":
            status = "done"
    return RunResult(
        status=status, analysis=analysis, draft=draft, errors=errors,
        reminders=[Reminder(**r) for r in values.get("reminders", [])],
    )


def _is_own_summary(deps: Deps, user_email: str, message_id: str) -> bool:
    """Is this Mailpilot's own weekly summary (from you, to you)? If so it is marked as processed and never analysed.
    The email is read once and cached, so a normal analysis does not read it a second time."""
    key = (user_email, message_id)
    try:
        if key not in deps.email_cache:
            deps.email_cache[key] = read_email(deps.gmail, message_id)
        mail = deps.email_cache[key]
    except Exception:  # noqa: BLE001  (a read problem is reported by the normal analysis below)
        return False
    if not is_own_digest(mail.subject, mail.sender, user_email):
        return False
    deps.email_cache.pop(key, None)
    if deps.session_factory is not None:
        with deps.session_factory() as db:  # so no path (monitor or manual) looks at it again
            db.merge(ProcessedMessage(user_email=user_email, message_id=message_id, status="done", attempts=0, updated_at=utcnow()))
            db.commit()
    return True


def run_analysis(
    deps: Deps, checkpointer, user_email: str, message_id: str,
    want_draft: bool = False, instructions: str | None = None,
) -> RunResult:
    if _is_own_summary(deps, user_email, message_id):
        return RunResult(status="done", skipped=True)
    graph = build_graph(deps, checkpointer)
    run_id = uuid.uuid4().hex  # fresh thread per run so old state never leaks into new runs
    config = {"configurable": {"thread_id": run_id}}
    try:
        state = graph.invoke(
            {"mode": "analyze", "user_email": user_email, "message_id": message_id, "run_id": run_id,
             "want_draft": want_draft, "reply_instructions": instructions,
             "status": "running", "errors": {}, "skipped": []},
            config,
        )
    finally:
        deps.email_cache.pop((user_email, message_id), None)
    return _result(graph, config, state)


def run_draft(
    deps: Deps, checkpointer, user_email: str, message_id: str, instructions: str | None = None
) -> RunResult:
    """Draft a reply only (no re-analysis), then pause for human approval."""
    graph = build_graph(deps, checkpointer)
    run_id = uuid.uuid4().hex
    config = {"configurable": {"thread_id": run_id}}
    try:
        state = graph.invoke(
            {"mode": "draft", "user_email": user_email, "message_id": message_id, "run_id": run_id,
             "reply_instructions": instructions, "status": "running", "errors": {}, "skipped": []},
            config,
        )
    finally:
        deps.email_cache.pop((user_email, message_id), None)
    return _result(graph, config, state)


class CompleteResult(BaseModel):
    completed: list[str] = []  # stages that now have a result
    still_missing: list[str] = []
    errors: dict[str, str] = {}


def run_complete(deps: Deps, checkpointer, user_email: str, message_id: str) -> CompleteResult | None:
    """Re-run only the missing stages of a stored analysis. None if there is no such analysis."""
    with deps.session_factory() as db:
        rec = db.get(AnalysisRecord, (user_email, message_id))
        missing = repo.missing_stages(rec) if rec else None
    if missing is None:
        return None
    if not missing:
        return CompleteResult()
    graph = build_graph(deps, checkpointer)
    run_id = uuid.uuid4().hex
    config = {"configurable": {"thread_id": run_id}}
    try:
        state = graph.invoke(
            {"mode": "complete", "user_email": user_email, "message_id": message_id, "run_id": run_id,
             "missing": missing, "status": "running", "errors": {}, "skipped": []},
            config,
        )
    finally:
        deps.email_cache.pop((user_email, message_id), None)
    errors = state.get("errors", {})
    if state.get("status") == "failed":  # could not even read the email
        return CompleteResult(still_missing=missing, errors=errors)
    return CompleteResult(
        completed=[s for s in missing if s not in errors],
        still_missing=[s for s in missing if s in errors],
        errors=errors,
    )


def run_reminders(deps: Deps, checkpointer, user_email: str) -> RunResult:
    graph = build_graph(deps, checkpointer)
    config = {"configurable": {"thread_id": uuid.uuid4().hex}}
    state = graph.invoke({"mode": "remind", "user_email": user_email, "status": "running"}, config)
    return _result(graph, config, state)


def resume_with_decision(deps: Deps, checkpointer, run_id: str, decision: ApprovalDecision) -> RunResult:
    graph = build_graph(deps, checkpointer)
    config = {"configurable": {"thread_id": run_id}}
    snapshot = graph.get_state(config)
    if snapshot.next != ("approval",):
        raise NoPendingApproval(run_id)
    state = graph.invoke(Command(resume=decision.model_dump()), config)
    return _result(graph, config, state)
