"""Hermetic checks of the canonical migration runner. No SQL connection."""
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import edarsahub_sql_runner as runner


@pytest.fixture
def session(monkeypatch):
    db = MagicMock()
    cursor = db.cursor.return_value
    cursor.description = None
    cursor.fetchone.return_value = dict(db_name="EDARSAHUB_QA", original_login="qa_writer", current_login="qa_writer")
    monkeypatch.setattr(runner, "get_connection", lambda mode: db)
    monkeypatch.setenv("EDARSAHUB_MIGRATION_CREDENTIAL_SOURCE", "dedicated")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB_QA")
    monkeypatch.setenv("EDARSAHUB_MIGRATION_EXPECTED_USER", "qa_writer")
    return db, cursor


@pytest.mark.parametrize("field,value", [
    ("db_name", "other"), ("original_login", "HRLectura"), ("current_login", None)
])
def test_wrong_session_fails_before_batch(session, field, value):
    db, cursor = session
    cursor.fetchone.return_value[field] = value
    with pytest.raises(RuntimeError, match="MIGRATION_SESSION_IDENTITY_MISMATCH"):
        runner.execute_sql("SELECT 17", "migrate")
    assert cursor.execute.call_count == 1
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_no_evidence_fails_closed(session):
    db, cursor = session
    cursor.fetchone.side_effect = ValueError("unavailable")
    with pytest.raises(RuntimeError, match="MIGRATION_SESSION_IDENTITY_UNAVAILABLE"):
        runner.execute_sql("SELECT 17", "migrate")
    db.commit.assert_not_called()


def test_precheck_and_batch_use_same_cursor(session):
    db, cursor = session
    runner.execute_sql("SELECT 17", "migrate")
    assert "DB_NAME()" in cursor.execute.call_args_list[0].args[0]
    assert cursor.execute.call_args_list[1].args[0] == "SELECT 17"
    db.commit.assert_called_once()
