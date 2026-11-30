import logging

from sqlalchemy import String, create_engine, event, inspect as sa_inspect
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings

log = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None


def normalize_url(url: str) -> str:
    """Accept the URL forms hosts hand out (postgres://, postgresql://) and pin the psycopg 3 driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def is_postgres(url: str) -> bool:
    return normalize_url(url).startswith("postgresql")


def psycopg_conninfo(url: str) -> str:
    """The same database as a plain libpq URL (what psycopg and the LangGraph checkpointer expect)."""
    return normalize_url(url).replace("postgresql+psycopg://", "postgresql://", 1)


def make_engine(url: str):
    url = normalize_url(url)
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _pragmas(conn, _):  # web requests and the monitor thread share this file
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()

        return engine
    # PostgreSQL. Everything the app stores is UTC, so pin the session time zone: a server default of
    # another zone would otherwise shift timestamps. pre_ping/recycle survive hosts that close idle
    # connections (Neon, Render); the pool is small because the free tiers allow few connections.
    return create_engine(
        url, pool_pre_ping=True, pool_recycle=300, pool_size=5, max_overflow=5,
        connect_args={"options": "-c timezone=UTC"},
    )


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        _engine = make_engine(get_settings().database_url)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


_LIMITS: dict = {}


def _text_limits(mapper) -> dict[str, int]:
    """attribute name -> max length, for length-limited text columns (primary keys and unlimited Text excluded)."""
    if mapper not in _LIMITS:
        _LIMITS[mapper] = {
            a.key: a.columns[0].type.length
            for a in mapper.column_attrs
            if isinstance(a.columns[0].type, String) and a.columns[0].type.length and not a.columns[0].primary_key
        }
    return _LIMITS[mapper]


@event.listens_for(Session, "before_flush")
def _fit_text_to_columns(session, flush_context, instances):
    """SQLite ignores VARCHAR(n) but PostgreSQL rejects over-long text and fails the whole request. Headers,
    user agents and error messages come from outside and can be long, so shorten them instead of crashing."""
    for obj in list(session.new) + list(session.dirty):
        for attr, limit in _text_limits(sa_inspect(obj).mapper).items():
            value = getattr(obj, attr, None)
            if isinstance(value, str) and len(value) > limit:
                log.warning("Shortened %s.%s from %d to %d characters", type(obj).__name__, attr, len(value), limit)
                setattr(obj, attr, value[:limit])


def get_session_factory():
    get_engine()
    return _SessionLocal


def _default_sql(col) -> str | None:
    """The DEFAULT of a column as portable SQL. A true/false column must get TRUE/FALSE: PostgreSQL refuses `DEFAULT 0`
    for a BOOLEAN (SQLite accepts either), so the model's "0"/"1" is translated."""
    from sqlalchemy import Boolean

    if col.server_default is None:
        return None
    arg = str(col.server_default.arg).strip()
    if isinstance(col.type, Boolean):
        return "TRUE" if arg.lower() in ("1", "true", "t") else "FALSE"
    return arg if arg.lstrip("-").isdigit() else "'" + arg.replace("'", "''") + "'"


def add_column_ddl(dialect, table_name: str, col) -> str:
    """The ALTER TABLE statement that adds one model column to an existing table."""
    default = _default_sql(col)
    if not col.nullable and default is None:
        raise RuntimeError(f"Cannot auto-add NOT NULL column {table_name}.{col.name} without a default")
    exists = " IF NOT EXISTS" if getattr(dialect, "name", "") == "postgresql" else ""  # SQLite has no such clause
    ddl = f'ALTER TABLE "{table_name}" ADD COLUMN{exists} "{col.name}" {col.type.compile(dialect=dialect)}'
    if default is not None:
        ddl += f" DEFAULT {default}"
    if not col.nullable:
        ddl += " NOT NULL"
    return ddl


DDL_ATTEMPTS = 6
LOCK_WAIT = "15s"


def _execute_ddl(engine, ddl: str, attempts: int = DDL_ATTEMPTS) -> None:
    """Run ONE schema change in its own short transaction, and try again if the database is busy.

    A schema change needs an exclusive lock on its table. Doing many of them in one long transaction holds several of
    those locks at once, and another connection (the previous deploy still serving requests, the scheduler) can end up
    waiting on us while we wait on it: PostgreSQL then aborts one side ("deadlock detected") and the app cannot start.
    One change per transaction holds a single lock for a moment; a lock timeout or deadlock is simply retried."""
    import time

    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    for attempt in range(attempts):
        try:
            with engine.begin() as conn:
                if engine.dialect.name == "postgresql":
                    conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_WAIT}'"))  # never wait for a lock forever
                conn.execute(text(ddl))
            return
        except OperationalError:  # deadlock detected / lock not available / database is locked
            if attempt == attempts - 1:
                raise
            time.sleep(min(2 ** attempt, 10))


def add_missing_columns(engine) -> list[str]:
    """Forward-only migration: add columns a model gained after its table was created.

    create_all() only creates missing TABLES, so without this an existing database would break as soon as a
    column is added to a model. Only simple additive changes are supported (no renames, drops or type changes).
    Safe to repeat and safe to run while another instance is running: every column is its own short transaction, so a
    failure part way leaves the columns already added in place and the next start simply continues.
    """
    from sqlalchemy import inspect

    added = []
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            _execute_ddl(engine, add_column_ddl(engine.dialect, table.name, col))
            added.append(f"{table.name}.{col.name}")
    return added


def init_db() -> None:
    from app.db import models  # noqa: F401  (register tables)

    Base.metadata.create_all(get_engine())
    add_missing_columns(get_engine())
    from app.services.members import sync_members

    with get_session_factory()() as db:
        sync_members(db)
    try:  # group and de-duplicate tasks saved by older versions (idempotent; never blocks startup)
        from app.services import repo

        with get_session_factory()() as db:
            repo.purge_own_digests(db)  # tasks born from Mailpilot's own summary email
            repo.consolidate_tasks(db)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("mailpilot").exception("task consolidation skipped")


def get_db():
    get_engine()
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()
