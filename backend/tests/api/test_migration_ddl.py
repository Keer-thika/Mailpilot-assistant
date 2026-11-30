"""Adding a column to an EXISTING database must work on PostgreSQL (Render) as well as SQLite (local)."""
import re

import pytest
from sqlalchemy import Boolean
from sqlalchemy.dialects import postgresql, sqlite

from app.db import models  # noqa: F401  (register tables)
from app.db.session import Base, _default_sql, add_column_ddl

ALL = [(t.name, c) for t in Base.metadata.sorted_tables for c in t.columns]


# Columns added to the models AFTER their tables first existed: an upgraded database must be able to add every one of them.
NEW = {
    "tasks": ["thread_id", "is_reply", "resolution", "key", "alt_descriptions"],
    "notification_prefs": ["auto_followup_enabled", "auto_followup_template", "auto_followup_enabled_at"],
    "follow_ups": ["auto_state", "auto_attempts", "auto_next_attempt_at", "auto_updated_at", "auto_sent_at", "auto_message_id", "auto_error"],
}


@pytest.mark.parametrize("dialect", [postgresql.dialect(), sqlite.dialect()], ids=["postgresql", "sqlite"])
def test_the_columns_added_by_recent_features_can_be_added_to_an_existing_table(dialect):
    """If one of these could not be added, the app would not start on an upgraded database (as happened on Render)."""
    by_name = {(t, c.name): c for t, c in ALL}
    for table, cols in NEW.items():
        for name in cols:
            ddl = add_column_ddl(dialect, table, by_name[(table, name)])
            assert re.match(rf'ALTER TABLE "{table}" ADD COLUMN (IF NOT EXISTS )?"{name}" ', ddl), ddl


@pytest.mark.parametrize("dialect", [postgresql.dialect(), sqlite.dialect()], ids=["postgresql", "sqlite"])
def test_every_column_that_can_be_added_automatically_produces_valid_ddl(dialect):
    addable = [(t, c) for t, c in ALL if c.nullable or c.server_default is not None]
    assert len(addable) > 50  # a sanity check that the model really was scanned
    for table, col in addable:
        add_column_ddl(dialect, table, col)  # never raises


def test_a_true_false_column_gets_a_boolean_default_not_a_number():
    """The Render crash: `ADD COLUMN "auto_followup_enabled" BOOLEAN DEFAULT 0 NOT NULL` is refused by PostgreSQL."""
    booleans = [(t, c) for t, c in ALL if isinstance(c.type, Boolean) and c.server_default is not None]
    assert len(booleans) >= 14
    for table, col in booleans:
        ddl = add_column_ddl(postgresql.dialect(), table, col)
        assert re.search(r"DEFAULT (TRUE|FALSE)\b", ddl), ddl
        assert not re.search(r"DEFAULT [01]\b", ddl), ddl
    prefs = next(c for t, c in ALL if t == "notification_prefs" and c.name == "auto_followup_enabled")
    assert add_column_ddl(postgresql.dialect(), "notification_prefs", prefs) == \
        'ALTER TABLE "notification_prefs" ADD COLUMN IF NOT EXISTS "auto_followup_enabled" BOOLEAN DEFAULT FALSE NOT NULL'
    on = next(c for t, c in ALL if t == "notification_prefs" and c.name == "critical_enabled")
    assert _default_sql(on) == "TRUE"


def test_other_defaults_are_unchanged():
    follow = {c.name: c for t, c in ALL if t == "follow_ups"}
    assert _default_sql(follow["auto_attempts"]) == "0"  # numbers stay numbers
    assert _default_sql(follow["auto_state"]) == "'none'"  # text stays quoted
    assert _default_sql(follow["auto_error"]) is None
    tz = next(c for t, c in ALL if t == "notification_prefs" and c.name == "timezone")
    assert _default_sql(tz) == "'UTC'"


# ------------------------------------------------------------------------------------------------ locks and retries
class FakeConn:
    def __init__(self, log):
        self.log = log

    def execute(self, stmt):
        self.log.append(str(stmt))


class FakeEngine:
    """Records every transaction, and fails the first `fail` of them like a database that is busy (deadlock / lock timeout)."""

    def __init__(self, dialect="postgresql", fail=0):
        from types import SimpleNamespace

        self.dialect = SimpleNamespace(name=dialect)
        self.fail, self.transactions, self.log = fail, 0, []

    def begin(self):
        from contextlib import contextmanager

        from sqlalchemy.exc import OperationalError

        @contextmanager
        def tx():
            self.transactions += 1
            if self.transactions <= self.fail:
                raise OperationalError("ALTER TABLE ...", {}, Exception("deadlock detected"))
            yield FakeConn(self.log)

        return tx()


def test_a_schema_change_that_hits_a_deadlock_is_retried_until_it_goes_through(monkeypatch):
    import time

    from app.db.session import _execute_ddl

    naps = []
    monkeypatch.setattr(time, "sleep", naps.append)
    engine = FakeEngine(fail=2)
    _execute_ddl(engine, 'ALTER TABLE "tasks" ADD COLUMN IF NOT EXISTS "thread_id" VARCHAR(64)')
    assert engine.transactions == 3 and naps == [1, 2]  # waited a little longer each time
    assert engine.log[0] == "SET LOCAL lock_timeout = '15s'" and "thread_id" in engine.log[1]  # never waits for a lock forever


def test_it_gives_up_with_the_real_error_after_the_last_attempt(monkeypatch):
    import time

    from sqlalchemy.exc import OperationalError

    from app.db.session import DDL_ATTEMPTS, _execute_ddl

    monkeypatch.setattr(time, "sleep", lambda s: None)
    engine = FakeEngine(fail=99)
    with pytest.raises(OperationalError):
        _execute_ddl(engine, "ALTER TABLE x ADD COLUMN y INTEGER")
    assert engine.transactions == DDL_ATTEMPTS


def test_other_errors_are_not_retried(monkeypatch):
    from sqlalchemy.exc import ProgrammingError

    from app.db.session import _execute_ddl

    class Bad(FakeEngine):
        def begin(self):
            self.transactions += 1
            raise ProgrammingError("ALTER", {}, Exception("column type mismatch"))

    engine = Bad()
    with pytest.raises(ProgrammingError):
        _execute_ddl(engine, "ALTER TABLE x ADD COLUMN y INTEGER")
    assert engine.transactions == 1  # a real mistake is reported at once, not retried


def test_sqlite_uses_no_lock_timeout_statement():
    from app.db.session import _execute_ddl

    engine = FakeEngine(dialect="sqlite")
    _execute_ddl(engine, "ALTER TABLE x ADD COLUMN y INTEGER")
    assert engine.log == ["ALTER TABLE x ADD COLUMN y INTEGER"]


def test_every_added_column_gets_its_own_short_transaction(monkeypatch):
    """The Render deadlock: one long transaction held locks on several tables while the old instance kept querying them."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import StaticPool

    from app import db as _db  # noqa: F401
    from app.db import session as S

    engine_ = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    S.Base.metadata.create_all(engine_)
    with engine_.begin() as c:
        c.execute(text("ALTER TABLE tasks DROP COLUMN thread_id"))
        c.execute(text("ALTER TABLE tasks DROP COLUMN is_reply"))
        c.execute(text("ALTER TABLE notification_prefs DROP COLUMN auto_followup_enabled"))
    statements = []
    real = S._execute_ddl
    monkeypatch.setattr(S, "_execute_ddl", lambda eng, ddl, *a, **k: (statements.append(ddl), real(eng, ddl, *a, **k))[1])
    added = S.add_missing_columns(engine_)
    assert sorted(added) == ["notification_prefs.auto_followup_enabled", "tasks.is_reply", "tasks.thread_id"]
    assert len(statements) == 3  # one statement per transaction, never several together
    assert S.add_missing_columns(engine_) == []  # and running it again changes nothing


def test_the_postgres_statement_is_safe_when_two_instances_start_together():
    cols = {(t, c.name): c for t, c in ALL}
    ddl = add_column_ddl(postgresql.dialect(), "tasks", cols[("tasks", "thread_id")])
    assert ddl == 'ALTER TABLE "tasks" ADD COLUMN IF NOT EXISTS "thread_id" VARCHAR(64)'  # the statement from the failed deploy
