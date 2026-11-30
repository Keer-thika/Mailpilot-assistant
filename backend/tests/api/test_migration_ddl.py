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
            assert ddl.startswith(f'ALTER TABLE "{table}" ADD COLUMN "{name}" ')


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
        'ALTER TABLE "notification_prefs" ADD COLUMN "auto_followup_enabled" BOOLEAN DEFAULT FALSE NOT NULL'
    on = next(c for t, c in ALL if t == "notification_prefs" and c.name == "critical_enabled")
    assert _default_sql(on) == "TRUE"


def test_other_defaults_are_unchanged():
    follow = {c.name: c for t, c in ALL if t == "follow_ups"}
    assert _default_sql(follow["auto_attempts"]) == "0"  # numbers stay numbers
    assert _default_sql(follow["auto_state"]) == "'none'"  # text stays quoted
    assert _default_sql(follow["auto_error"]) is None
    tz = next(c for t, c in ALL if t == "notification_prefs" and c.name == "timezone")
    assert _default_sql(tz) == "'UTC'"
