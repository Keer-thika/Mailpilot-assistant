"""PostgreSQL-specific behaviour, checked against a REAL PostgreSQL server.

Skipped unless TEST_DATABASE_URL points at a throwaway PostgreSQL database, e.g.
    TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/mailpilot_test
(The rest of the suite also runs on PostgreSQL with that variable set; these tests cover the places that
used SQLite files directly: the database upgrade, the claim race and the LangGraph checkpoints.)"""
import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DataError
from sqlalchemy.orm import sessionmaker

from app.db.models import AnalysisRecord, MonitorState, ProcessedMessage
from app.db.session import Base, add_missing_columns, is_postgres, make_engine, normalize_url, psycopg_conninfo
from app.monitor.service import MonitorConfig, claim
from app.orchestrator.graph import Deps
from app.orchestrator.runner import postgres_checkpointer, resume_with_decision
from app.schemas.orchestration import ApprovalDecision
from tests.agents.test_orchestrator import run_id_of, run_with_draft
from tests.conftest import TEST_PG_URL

USER = "me@example.com"
NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)


def test_url_forms_from_hosting_providers_are_understood():
    """Needs no server, so it always runs."""
    assert normalize_url("postgres://u:p@h/db?sslmode=require") == "postgresql+psycopg://u:p@h/db?sslmode=require"
    assert normalize_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert psycopg_conninfo("postgres://u:p@h/db") == "postgresql://u:p@h/db"
    assert is_postgres("postgres://u@h/db") and not is_postgres("sqlite:///x.db")


needs_pg = pytest.mark.skipif(not TEST_PG_URL, reason="set TEST_DATABASE_URL to a throwaway PostgreSQL database")


@pytest.fixture
def engine():
    eng = make_engine(TEST_PG_URL)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


# ------------------------------------------------------------------ time
@needs_pg
def test_session_time_zone_is_utc_and_aware_times_round_trip_exactly(engine):
    with engine.connect() as conn:
        assert conn.execute(text("show timezone")).scalar() == "UTC"
    ist = timezone(timedelta(hours=5, minutes=30))
    when = datetime(2026, 3, 1, 9, 0, tzinfo=ist)
    with sessionmaker(bind=engine, expire_on_commit=False)() as db:
        db.add(MonitorState(user_email=USER, last_run_at=when))
        db.commit()
        got = db.get(MonitorState, USER).last_run_at
    assert got == when and got.utcoffset() == timedelta(0)  # same instant, returned in UTC


# ------------------------------------------------------------------ PostgreSQL really enforces lengths (why the guard exists)
@needs_pg
def test_postgres_rejects_over_long_text_so_the_guard_is_needed(engine):
    with engine.begin() as conn:
        conn.execute(text("create temp table probe (x varchar(5))"))
        with pytest.raises(DataError):
            conn.execute(text("insert into probe values ('far too long')"))


# ------------------------------------------------------------------ database upgrade for existing installs
OLD_ANALYSES = (
    "CREATE TABLE analyses (user_email VARCHAR(320) NOT NULL, message_id VARCHAR(64) NOT NULL, "
    "thread_id VARCHAR(64) NOT NULL, sender VARCHAR(400) NOT NULL, subject VARCHAR(400) NOT NULL, "
    "received_at TIMESTAMPTZ NOT NULL, category VARCHAR(20) NOT NULL, intent VARCHAR(20) NOT NULL, "
    "confidence FLOAT NOT NULL, summary TEXT, key_points JSON NOT NULL, needs_reply BOOLEAN NOT NULL, "
    "reply_reason TEXT, reply_by VARCHAR(10), reply_handled BOOLEAN NOT NULL, analyzed_at TIMESTAMPTZ NOT NULL, "
    "PRIMARY KEY (user_email, message_id))"
)


@pytest.fixture
def scratch_schema():
    """An isolated schema so the upgrade tests never touch the tables the other tests use."""
    admin = make_engine(TEST_PG_URL)
    with admin.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS upgrade_probe CASCADE"))
        conn.execute(text("CREATE SCHEMA upgrade_probe"))
    eng = create_engine(
        normalize_url(TEST_PG_URL), connect_args={"options": "-c timezone=UTC -c search_path=upgrade_probe"}
    )
    yield eng
    eng.dispose()
    with admin.begin() as conn:
        conn.execute(text("DROP SCHEMA upgrade_probe CASCADE"))
    admin.dispose()


@needs_pg
def test_existing_postgres_database_gains_the_new_columns_without_losing_data(scratch_schema):
    engine = scratch_schema
    with engine.begin() as conn:  # the table exactly as the previous version created it
        conn.execute(text(OLD_ANALYSES))
        conn.execute(text(
            "INSERT INTO analyses VALUES ('me@example.com','old1','t','Bob','Old subject','2026-01-01 00:00:00+00',"
            "'important','notification',0.95,NULL,'[]',false,'r',NULL,false,'2026-01-01 00:00:00+00')"))

    assert add_missing_columns(engine) == ["analyses.errors", "analyses.completion_attempts"]
    assert add_missing_columns(engine) == []  # idempotent

    with sessionmaker(bind=engine)() as db:  # closed again, or its open transaction would block the cleanup
        rec = db.get(AnalysisRecord, ("me@example.com", "old1"))
        assert rec.subject == "Old subject" and rec.category == "important"  # data preserved
        assert rec.errors is None and rec.completion_attempts == 0  # server default applied to the old row


@needs_pg
def test_non_nullable_column_without_default_is_refused_on_postgres_too(scratch_schema):
    from sqlalchemy import Column, Integer, String, Table

    with scratch_schema.begin() as conn:
        conn.execute(text("CREATE TABLE probe (id INTEGER PRIMARY KEY)"))
    probe = Table("probe", Base.metadata, Column("id", Integer, primary_key=True), Column("must", String, nullable=False))
    try:
        with pytest.raises(RuntimeError, match="NOT NULL"):
            add_missing_columns(scratch_schema)
    finally:
        Base.metadata.remove(probe)


# ------------------------------------------------------------------ no double processing
def _race(sf, mids, cfg):
    for mid in mids:
        out, start = [], threading.Event()

        def attempt():
            start.wait()
            with sf() as db:
                out.append(claim(db, USER, mid, NOW, cfg))

        threads = [threading.Thread(target=attempt) for _ in range(4)]
        for t in threads:
            t.start()
        start.set()
        for t in threads:
            t.join()
        assert out.count(True) == 1, f"message {mid} claimed {out.count(True)} times"


@needs_pg
def test_concurrent_workers_never_double_claim_on_postgres(engine):
    """Real threads racing on a real PostgreSQL server: exactly one winner per message, every time."""
    _race(sessionmaker(bind=engine, expire_on_commit=False), [f"race{i}" for i in range(25)], MonitorConfig())


@needs_pg
def test_concurrent_retry_of_a_failed_message_has_exactly_one_winner_on_postgres(engine):
    """The compare-and-set path (retry/reclaim), not just the first insert."""
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    mids = [f"retry{i}" for i in range(15)]
    with sf() as db:
        for mid in mids:
            db.add(ProcessedMessage(user_email=USER, message_id=mid, status="failed", attempts=1,
                                    next_retry_at=NOW - timedelta(minutes=1), updated_at=NOW - timedelta(minutes=30)))
        db.commit()
    _race(sf, mids, MonitorConfig())


# ------------------------------------------------------------------ paused replies survive a restart
CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")


def _checkpoint_bytes(engine) -> bytes:
    out = b""
    with engine.connect() as conn:
        for t in CHECKPOINT_TABLES:
            for row in conn.execute(text(f"select * from {t}")).fetchall():
                for v in row:
                    out += bytes(v) if isinstance(v, (bytes, bytearray, memoryview)) else str(v).encode()
    return out


@pytest.fixture
def clean_checkpoints(engine):
    cp = postgres_checkpointer(TEST_PG_URL)  # creates the tables if needed
    cp.conn.close()
    with engine.begin() as conn:
        conn.execute(text("truncate checkpoints, checkpoint_blobs, checkpoint_writes"))
    return engine


@needs_pg
def test_pending_approval_survives_restart_and_body_not_checkpointed_on_postgres(session_factory, clean_checkpoints):
    cp1 = postgres_checkpointer(TEST_PG_URL)
    r = run_with_draft(session_factory, cp1)
    assert r.status == "awaiting_approval"
    cp1.conn.close()

    # "restart": a brand-new connection pool and graph; only the run id comes from the database
    cp2 = postgres_checkpointer(TEST_PG_URL)
    out = resume_with_decision(Deps(session_factory=session_factory), cp2, run_id_of(session_factory),
                               ApprovalDecision(decision="approve"))
    assert out.status == "approved"
    cp2.conn.close()

    raw = _checkpoint_bytes(clean_checkpoints)
    assert b"Test subject" in raw  # the scan can see state text...
    assert b"Hello world" not in raw  # ...and the original email body is never written to the checkpoint database


@needs_pg
def test_checkpointer_setup_is_safe_to_run_on_every_start(clean_checkpoints):
    for _ in range(2):
        cp = postgres_checkpointer(TEST_PG_URL)
        cp.conn.close()
