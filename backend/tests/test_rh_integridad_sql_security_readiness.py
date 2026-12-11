"""No-network hermetic RH SQL security readiness contract tests."""
from dataclasses import replace

import pytest

from modules.rh.integridad_sql_security_readiness import (
    SqlSecurityEvidence, assess_sql_security_readiness,
    review_odbc_transport_flags,
)


def good_evidence() -> SqlSecurityEvidence:
    return SqlSecurityEvidence(
        database_name="EDARSAHUB", sql_login="scoped_rh_writer",
        server_identity_verified=True, tls_encrypted=True,
        certificate_chain_verified=True, hostname_verified=True,
        trusted_server_certificate_bypass=False,
        writer_permission_scoped=True, writer_authority_certified=True,
        all_required_rh_tables_present=True,
        transaction_isolation_verified=True, transaction_commit_verified=True,
        transaction_rollback_verified=True,
        concurrent_revocation_guard_verified=True,
        permissions_rechecked_in_transaction=True,
        immutable_revocations_checked_in_transaction=True,
        audit_written_in_same_transaction=True,
        protected_read_in_same_transaction=True,
        audit_commit_verified_before_release=True,
    )


def test_missing_evidence_fails_closed():
    result = assess_sql_security_readiness(None)
    assert result.blockers == ("SECURITY_EVIDENCE_MISSING",)
    assert result.release_enabled is False


def test_complete_mock_evidence_never_enables_release():
    result = assess_sql_security_readiness(good_evidence())
    assert result.eligible_for_future_certification is True
    assert result.release_enabled is False


@pytest.mark.parametrize("field", [
    "server_identity_verified", "tls_encrypted",
    "certificate_chain_verified", "hostname_verified",
    "writer_permission_scoped", "writer_authority_certified",
    "all_required_rh_tables_present", "transaction_isolation_verified",
    "transaction_commit_verified", "transaction_rollback_verified",
    "concurrent_revocation_guard_verified",
    "permissions_rechecked_in_transaction",
    "immutable_revocations_checked_in_transaction",
    "audit_written_in_same_transaction",
    "protected_read_in_same_transaction",
    "audit_commit_verified_before_release",
])
@pytest.mark.parametrize("invalid",[False, None, 1])
def test_each_unverified_attestation_blocks(field, invalid):
    result = assess_sql_security_readiness(replace(good_evidence(), **{field: invalid}))
    assert result.eligible_for_future_certification is False
    assert result.release_enabled is False
    assert result.blockers


def test_readonly_writer_identity_blocked():
    result = assess_sql_security_readiness(replace(good_evidence(), sql_login="HRLectura"))
    assert "READONLY_IDENTITY_CANNOT_AUDIT_WRITE" in result.blockers


def test_database_and_certificate_bypass_blocked():
    result = assess_sql_security_readiness(replace(
        good_evidence(), database_name="CENTRAL2020", trusted_server_certificate_bypass=True
    ))
    assert "DATABASE_IDENTITY_MISMATCH" in result.blockers
    assert "CERTIFICATE_BYPASS_FORBIDDEN" in result.blockers


@pytest.mark.parametrize("options", [
    "Encrypt=no;TrustServerCertificate=yes;",
    "Encrypt=no;TrustServerCertificate=no;",
    "Encrypt=yes;TrustServerCertificate=yes;",
    "Encrypt=yes;",
    "TrustServerCertificate=no;",
    "Encrypt=yes;Encrypt=no;TrustServerCertificate=no;",
    "Encrypt=maybe;TrustServerCertificate=no;",
    "",
])
def test_insecure_and_ambiguous_odbc_transport_options_denied(options):
    result = review_odbc_transport_flags(options)
    assert result.eligible_for_future_certification is False
    assert result.release_enabled is False


def test_secure_odbc_options_are_not_proof_of_live_connection():
    result = review_odbc_transport_flags("Encrypt=yes;TrustServerCertificate=no;")
    assert result.eligible_for_future_certification is True
    assert result.release_enabled is False


def test_policy_has_no_sql_runtime_or_routes():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "modules/rh/integridad_sql_security_readiness.py").read_text()
    for forbidden in ("import pymssql", "import pyodbc", "sql_connection(", "execute_sql(", "conn.commit(", "conn.cursor("):
        assert forbidden not in src
