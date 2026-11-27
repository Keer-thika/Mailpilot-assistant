"""Master orchestrator: wires the specialised agents into a LangGraph state machine.

analyze mode (default, COMBINED_ANALYSIS=true): read -> ONE model request -> persist
analyze mode (4-call chain, COMBINED_ANALYSIS=false):
  read -> classify -> (spam/promo: persist) | summarize -> extract_tasks -> pending_reply -> persist
       -> [if requested and a reply is needed] smart_reply -> human_approval (interrupt) -> finalize_draft
draft mode (cheap, 1 LLM call): read -> smart_reply -> human_approval (interrupt) -> finalize_draft
complete mode (retry only failed stages of a stored analysis): read -> complete -> persist_partial
remind mode:
  remind
"""
from dataclasses import dataclass, field
from functools import wraps
from typing import Callable

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from app.agents.classification import classify
from app.agents.combined import analyze_combined
from app.agents.email_reader import ReaderError, read_email
from app.agents.pending_reply import check_reply_needed, deterministic_reply
from app.agents.reminder import build_reminders
from app.agents.smart_reply import draft_reply
from app.agents.summary import summarize
from app.agents.task_extraction import extract_tasks
from app.core.config import get_settings
from app.gmail.client import GmailClient
from app.llm.base import LLMClient, LLMError
from app.orchestrator.state import AgentState
from app.schemas.analysis import Category, Classification, ReplyRequirement, Summary, TaskExtraction
from app.schemas.email import EmailMessage
from app.schemas.orchestration import ApprovalDecision
from app.services import repo

# Free-tier quota is small: don't spend calls on mail nobody will act on.
SKIP_FOR = {Category.spam.value, Category.promotional.value}


@dataclass
class Deps:
    """External dependencies injected into the graph (so tests can fake them)."""

    session_factory: Callable
    llm: LLMClient | None = None
    gmail: GmailClient | None = None
    # (user_email, message_id) -> EmailMessage; in-memory only, cleared by the runner.
    email_cache: dict = field(default_factory=dict)
    # True: classify + summarise + extract tasks + check reply in ONE model request.
    combined: bool = field(default_factory=lambda: get_settings().combined_analysis)

    def require_llm(self) -> LLMClient:
        if self.llm is None:
            raise LLMError("LLM is not configured")
        return self.llm


def _meta(e: EmailMessage) -> dict:
    return {
        "message_id": e.message_id, "thread_id": e.thread_id, "sender": e.sender,
        "subject": e.subject, "timestamp": e.timestamp.isoformat(), "labels": e.labels,
    }


def stage(name: str, fatal: bool = False):
    """Error boundary for a node: record expected failures in shared state instead of crashing.

    Fatal failures end the run as 'failed'; non-fatal ones let later agents keep going.
    Unexpected exceptions (bugs) are deliberately NOT caught.
    """

    def deco(fn):
        @wraps(fn)
        def inner(state: AgentState):
            try:
                return fn(state)
            except (LLMError, ReaderError) as exc:
                update: dict = {"errors": {**state.get("errors", {}), name: str(exc)}}
                if fatal:
                    update["status"] = "failed"
                return update

        return inner

    return deco


def build_graph(deps: Deps, checkpointer=None):
    def email_for(state: AgentState) -> EmailMessage:
        key = (state["user_email"], state["message_id"])
        if key not in deps.email_cache:
            deps.email_cache[key] = read_email(deps.gmail, state["message_id"])
        return deps.email_cache[key]

    # ---------------- nodes ----------------
    @stage("read", fatal=True)
    def n_read(state: AgentState):
        return {"email_meta": _meta(email_for(state))}

    @stage("classification", fatal=True)
    def n_classify(state: AgentState):
        return {"classification": classify(deps.require_llm(), email_for(state)).model_dump(mode="json")}

    @stage("classification", fatal=True)
    def n_combined(state: AgentState):
        """The whole analysis in one request. Spam/promo keep only the classification, as in the 4-call chain."""
        email = email_for(state)
        result = analyze_combined(deps.require_llm(), email)
        out: dict = {"classification": result.classification.model_dump(mode="json")}
        if result.classification.category.value in SKIP_FOR:
            out["skipped"] = ["summary", "tasks", "reply"]
            return out
        out["summary"] = result.summary.model_dump(mode="json")
        out["tasks"] = result.tasks.model_dump(mode="json")
        # Mail you sent yourself and no-reply senders are decided in code, whatever the model said.
        reply = deterministic_reply(email, state["user_email"]) or result.reply
        out["reply"] = reply.model_dump(mode="json")
        return out

    def n_skip(state: AgentState):
        return {"skipped": ["summary", "tasks", "reply"]}

    @stage("summary")
    def n_summary(state: AgentState):
        return {"summary": summarize(deps.require_llm(), email_for(state)).model_dump(mode="json")}

    @stage("tasks")
    def n_tasks(state: AgentState):
        return {"tasks": extract_tasks(deps.require_llm(), email_for(state)).model_dump(mode="json")}

    @stage("reply")
    def n_reply(state: AgentState):
        r = check_reply_needed(deps.require_llm(), email_for(state), state["user_email"])
        return {"reply": r.model_dump(mode="json")}

    def n_persist(state: AgentState):
        with deps.session_factory() as db:
            repo.save_analysis(
                db, state["user_email"], state["email_meta"],
                Classification(**state["classification"]),
                Summary(**state["summary"]) if state.get("summary") else None,
                TaskExtraction(**state["tasks"]) if state.get("tasks") else None,
                ReplyRequirement(**state["reply"]) if state.get("reply") else None,
                errors=state.get("errors", {}),
            )
        return {"status": "done"}

    def n_complete(state: AgentState):
        """Re-run ONLY the stages that are missing for an already-analysed email."""
        errors: dict = {}
        out: dict = {}
        email = email_for(state)
        for name in state.get("missing", []):
            try:
                llm = deps.require_llm()
                if name == "summary":
                    out["summary"] = summarize(llm, email).model_dump(mode="json")
                elif name == "tasks":
                    out["tasks"] = extract_tasks(llm, email).model_dump(mode="json")
                elif name == "reply":
                    out["reply"] = check_reply_needed(llm, email, state["user_email"]).model_dump(mode="json")
            except LLMError as exc:
                errors[name] = str(exc)[:300]
        out["errors"] = errors
        return out

    def n_persist_partial(state: AgentState):
        with deps.session_factory() as db:
            repo.apply_stages(
                db, state["user_email"], state["message_id"],
                Summary(**state["summary"]) if state.get("summary") else None,
                TaskExtraction(**state["tasks"]) if state.get("tasks") else None,
                ReplyRequirement(**state["reply"]) if state.get("reply") else None,
                state.get("errors", {}),
            )
        return {"status": "done"}

    @stage("draft")
    def n_draft(state: AgentState):
        d = draft_reply(deps.require_llm(), email_for(state), state.get("reply_instructions"))
        with deps.session_factory() as db:
            row = repo.create_draft(db, state["user_email"], state["email_meta"], state["run_id"], d.body)
            return {"draft": {"id": row.id, "body": row.body, "to": row.to_addr, "subject": row.subject}}

    def n_approval(state: AgentState):
        # Nothing may happen before interrupt(): this node re-runs from the top on resume.
        raw = interrupt({
            "type": "approve_reply", "draft_id": state["draft"]["id"], "to": state["draft"]["to"],
            "subject": state["draft"]["subject"], "body": state["draft"]["body"],
        })
        try:
            decision = ApprovalDecision.model_validate(raw)
        except ValidationError:
            decision = ApprovalDecision(decision="reject")  # fail closed: never approve by accident
        return {"approval": decision.model_dump()}

    def n_finalize(state: AgentState):
        a = state["approval"]
        approved = a["decision"] in ("approve", "edit")
        with deps.session_factory() as db:
            repo.decide_draft(
                db, state["draft"]["id"], "approved" if approved else "rejected",
                body=a.get("body") if a["decision"] == "edit" else None,
            )
        return {"status": "approved" if approved else "rejected"}

    def n_remind(state: AgentState):
        with deps.session_factory() as db:
            rs = build_reminders(db, state["user_email"])
        return {"reminders": [r.model_dump(mode="json") for r in rs], "status": "done"}

    # ---------------- routing ----------------
    def after_start(state):
        return "remind" if state.get("mode") == "remind" else "read"

    def after_read(state):
        if state.get("status") == "failed":
            return END
        if state.get("mode") == "complete":
            return "complete"
        if state.get("mode") == "draft":
            return "draft"
        return "combined" if deps.combined else "classify"

    def after_classify(state):
        if state.get("status") == "failed":
            return END
        return "skip" if state["classification"]["category"] in SKIP_FOR else "summary"

    def after_persist(state):
        wants = state.get("want_draft") and (state.get("reply") or {}).get("needs_reply")
        return "draft" if wants else END

    def after_draft(state):
        return "approval" if state.get("draft") else END

    g = StateGraph(AgentState)
    for name, fn in [
        ("read", n_read), ("classify", n_classify), ("skip", n_skip), ("summary", n_summary),
        ("tasks", n_tasks), ("reply", n_reply), ("persist", n_persist), ("draft", n_draft),
        ("approval", n_approval), ("finalize", n_finalize), ("remind", n_remind),
        ("complete", n_complete), ("persist_partial", n_persist_partial), ("combined", n_combined),
    ]:
        g.add_node(name, fn)

    g.add_conditional_edges(START, after_start, ["read", "remind"])
    g.add_conditional_edges("read", after_read, ["classify", "combined", "draft", "complete", END])
    g.add_conditional_edges("combined", lambda s: END if s.get("status") == "failed" else "persist", ["persist", END])
    g.add_edge("complete", "persist_partial")
    g.add_edge("persist_partial", END)
    g.add_conditional_edges("classify", after_classify, ["skip", "summary", END])
    g.add_edge("skip", "persist")
    g.add_edge("summary", "tasks")
    g.add_edge("tasks", "reply")
    g.add_edge("reply", "persist")
    g.add_conditional_edges("persist", after_persist, ["draft", END])
    g.add_conditional_edges("draft", after_draft, ["approval", END])
    g.add_edge("approval", "finalize")
    g.add_edge("finalize", END)
    g.add_edge("remind", END)
    return g.compile(checkpointer=checkpointer)
