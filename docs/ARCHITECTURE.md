# Architecture

## Flow
Gmail (read-only) -> Email Reader -> Sanitizer -> LangGraph pipeline -> SQLite -> FastAPI -> React

LangGraph pipeline (Master Orchestrator), per new email:
  read -> classify -> [pending_reply] -> summarize -> extract_tasks -> (smart_reply on demand) -> persist
Reminder Agent runs on APScheduler, not per email.

## Security decisions
- Scope: gmail.readonly only in Phase 1. Sending needs gmail.send later, added with explicit re-consent.
- OAuth tokens encrypted (Fernet) in SQLite; key from env.
- Email bodies are untrusted: sanitized, wrapped in delimiters in prompts, LLM output validated
  against Pydantic schemas, agents have no tools that can send/delete.
- Store metadata + summaries + extracted tasks; not full bodies (fetched on demand).
- Access is invite-only (`members` table). Sign-in checks the invitation *before* credentials are saved; the session cookie carries a
  per-member version so deactivation/removal invalidates sessions immediately. Admins manage members only and have no route to anyone's email data.
- Replies are drafts only; sending requires an explicit approval API call from the UI.

## Phases
1. Foundation: config, DB, FastAPI skeleton, health check
2. Google OAuth + read-only Gmail fetch
3. Gemini wrapper + Classification agent
4. Summary, Pending Reply, Task Extraction agents
5. LangGraph orchestrator wiring
6. Smart Reply drafts + approval flow
7. Reminder agent + APScheduler monitoring
8. Chat, briefing, analytics endpoints
9. React frontend
