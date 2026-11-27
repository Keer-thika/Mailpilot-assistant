from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().database_url
        args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        _engine = create_engine(url, connect_args=args)
        if url.startswith("sqlite"):
            @event.listens_for(_engine, "connect")
            def _pragmas(conn, _):  # web requests and the monitor thread share this file
                cur = conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA busy_timeout=5000")
                cur.close()

        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_session_factory():
    get_engine()
    return _SessionLocal


def add_missing_columns(engine) -> list[str]:
    """Forward-only migration: add columns a model gained after its table was created.

    create_all() only creates missing TABLES, so without this an existing database would break as soon as a
    column is added to a model. Only simple additive changes are supported (no renames, drops or type changes).
    """
    from sqlalchemy import inspect, text

    added = []
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                default = None
                if col.server_default is not None:
                    arg = str(col.server_default.arg)
                    default = arg if arg.lstrip("-").isdigit() else "'" + arg.replace("'", "''") + "'"
                if not col.nullable and default is None:
                    raise RuntimeError(f"Cannot auto-add NOT NULL column {table.name}.{col.name} without a default")
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col.type.compile(engine.dialect)}'
                if default is not None:
                    ddl += f" DEFAULT {default}"
                if not col.nullable:
                    ddl += " NOT NULL"
                conn.execute(text(ddl))
                added.append(f"{table.name}.{col.name}")
    return added


def init_db() -> None:
    from app.db import models  # noqa: F401  (register tables)

    Base.metadata.create_all(get_engine())
    add_missing_columns(get_engine())
    from app.services.members import sync_members

    with get_session_factory()() as db:
        sync_members(db)


def get_db():
    get_engine()
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()
