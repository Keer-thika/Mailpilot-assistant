from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/auth/callback"
    # Which AI provider analyses email: "gemini" (default) or "claude".
    llm_provider: str = "gemini"
    anthropic_api_key: str = ""
    claude_model: str = "claude-haiku-5-5"
    claude_timeout_seconds: int = 60
    gemini_api_key: str = ""
    # Free-tier model; change here if Google retires or renames it.
    gemini_model: str = "gemini-3.5-flash-lite"
    # Per-request ceiling so a stalled connection can never hang the app (or the monitor) forever.
    gemini_timeout_seconds: int = 60
    # One Gemini request per email instead of up to four (the free tier is limited per request).
    combined_analysis: bool = True
    token_encryption_key: str = ""
    session_secret: str = ""
    # PostgreSQL is the primary database (local Postgres, or a hosted one such as Neon: any postgres:// URL works).
    # A sqlite:/// URL still works for a quick local run; it then also uses checkpoint_db_path for paused replies.
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/mailpilot"
    checkpoint_db_path: str = "./data/checkpoints.db"  # SQLite mode only; with PostgreSQL checkpoints live in the same database
    # Background monitoring
    monitor_enabled: bool = True
    monitor_poll_minutes: int = 5
    monitor_max_per_cycle: int = 5  # free-tier guard: new emails analysed per cycle
    # Optional Gmail push (Pub/Sub). All three must be set to enable it.
    gmail_push_topic: str = ""  # projects/<project>/topics/<topic>
    pubsub_audience: str = ""  # audience configured on the push subscription
    pubsub_service_account: str = ""  # service account email used by the push subscription
    frontend_origin: str = "http://localhost:5173"
    # Access control. There is no self-registration: an admin must invite an account before it can sign in.
    # First admin: this account is created as an admin (and may sign in) the first time the app starts.
    bootstrap_admin_email: str = ""
    # Optional comma-separated allow-list of email domains for invitations and sign-in (e.g. "acme.com").
    # Empty = any Google account may be invited (company or personal Gmail).
    allowed_email_domains: str = ""
    # Allow http:// redirect URIs (localhost development only).
    allow_insecure_transport: bool = True

    # readonly: read mail (incl. Sent, for style learning). compose: create drafts and send, ONLY on an explicit
    # user click (see api/routes/reply_drafts.py). No scope for modifying or deleting mail is requested.
    gmail_scopes: tuple[str, ...] = (
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
    )
    # Web Push (VAPID). Generate once with: python -m scripts.gen_vapid. Empty = device push is off (events stay in-app).
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@example.com"  # contact address pushed services may use; set your own
    notifications_enabled: bool = True  # the 1-minute notification tick (producers + dispatcher)
    # Reasonable application limits for personalisation.
    max_prompts_per_user: int = 20
    style_sample_size: int = 25  # sent emails analysed per learning run


    @property
    def allowed_domains(self) -> list[str]:
        return [d.strip().lower().lstrip("@") for d in self.allowed_email_domains.split(",") if d.strip()]

    @property
    def webpush_enabled(self) -> bool:
        return bool(self.vapid_public_key and self.vapid_private_key)

    @property
    def push_enabled(self) -> bool:
        return bool(self.gmail_push_topic and self.pubsub_audience and self.pubsub_service_account)


@lru_cache
def get_settings() -> Settings:
    return Settings()
