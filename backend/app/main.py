from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.api.routes import (
    auth, dashboard, drafts, emails, members, monitor, notification_settings, prompts, reply_drafts, style, tasks,
)
from app.core.config import get_settings
from app.db.session import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    scheduler = None
    s = get_settings()
    if s.monitor_enabled or s.notifications_enabled:
        from app.scheduler.jobs import build_scheduler

        scheduler = build_scheduler(s, with_monitor=s.monitor_enabled)
        scheduler.start()
    try:
        yield
    finally:
        if scheduler:
            scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="Mailpilot", lifespan=lifespan)
    app.add_middleware(
        SessionMiddleware,
        secret_key=s.session_secret or "dev-insecure-change-me",
        same_site="lax",
        https_only=not s.allow_insecure_transport,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[s.frontend_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["*"],
    )
    app.include_router(auth.router)
    app.include_router(emails.router)
    app.include_router(drafts.router)
    app.include_router(tasks.router)
    app.include_router(dashboard.router)
    app.include_router(monitor.router)
    app.include_router(members.router)
    app.include_router(reply_drafts.router)
    app.include_router(prompts.router)
    app.include_router(style.router)
    app.include_router(notification_settings.router)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app


app = create_app()
