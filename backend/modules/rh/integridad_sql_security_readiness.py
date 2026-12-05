"""Offline, fail-closed RH confidential SQL readiness assessment.

This module never opens connections, reads rows, changes connection factories,
grants privileges or enables confidential data release. Attestations passed here
are advisory and MUST NOT substitute for future server-side SQL certification.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SqlSecurityEvidence:
    database_name: str
    sql_login: str
    server_identity_verified: bool
    tls_encrypted: bool
    certificate_chain_verified: bool
    hostname_verified: bool
    trusted_server_certificate_bypass: bool
    writer_permission_scoped: bool
    writer_authority_certified: bool
    all_required_rh_tables_present: bool
    transaction_isolation_verified: bool
    transaction_commit_verified: bool
    transaction_rollback_verified: bool
    concurrent_revocation_guard_verified: bool
    permissions_rechecked_in_transaction: bool
    immutable_revocations_checked_in_transaction: bool
    audit_written_in_same_transaction: bool
    protected_read_in_same_transaction: bool
    audit_commit_verified_before_release: bool


@dataclass(frozen=True)
class SqlSecurityReadiness:
    eligible_for_future_certification: bool
    release_enabled: bool
    blockers: tuple[str, ...]


def assess_sql_security_readiness(
    evidence: SqlSecurityEvidence | None, *, expected_database: str = "EDARSAHUB"
) -> SqlSecurityReadiness:
    """Evaluate externally obtained evidence without making any SQL operation.

    This does NOT certify evidence provenance or establish actual permissions.
    Only a later independent, separately authorized Gate may activate a writer.
    """
    blockers: list[str] = []
    if type(expected_database) is not str or expected_database != "EDARSAHUB":
        return SqlSecurityReadiness(False, False, ("INVALID_CANONICAL_DATABASE",))
    if not isinstance(evidence, SqlSecurityEvidence):
        return SqlSecurityReadiness(False, False, ("SECURITY_EVIDENCE_MISSING",))
    if evidence.database_name != expected_database:
        blockers.append("DATABASE_IDENTITY_MISMATCH")
    if type(evidence.sql_login) is not str or not evidence.sql_login.strip():
        blockers.append("SQL_LOGIN_UNVERIFIED")
    elif evidence.sql_login.strip().casefold() == "hrlectura":
        blockers.append("READONLY_IDENTITY_CANNOT_AUDIT_WRITE")
    checks = (
        ("server_identity_verified", "SERVER_IDENTITY_UNVERIFIED"),
        ("tls_encrypted", "TLS_REQUIRED"),
        ("certificate_chain_verified", "CERTIFICATE_CHAIN_UNVERIFIED"),
        ("hostname_verified", "TLS_HOSTNAME_UNVERIFIED"),
        ("writer_permission_scoped", "WRITER_PRIVILEGES_UNVERIFIED"),
        ("writer_authority_certified", "WRITER_AUTHORITY_NOT_CERTIFIED"),
        ("all_required_rh_tables_present", "RH_SCHEMA_NOT_DEPLOYED"),
        ("transaction_isolation_verified", "TRANSACTION_ISOLATION_UNVERIFIED"),
        ("transaction_commit_verified", "TRANSACTION_COMMIT_UNVERIFIED"),
        ("transaction_rollback_verified", "TRANSACTION_ROLLBACK_UNVERIFIED"),
        ("concurrent_revocation_guard_verified", "REVOCATION_CONCURRENCY_UNVERIFIED"),
        ("permissions_rechecked_in_transaction", "RBAC_TRANSACTION_CHECK_MISSING"),
        ("immutable_revocations_checked_in_transaction", "REVOCATION_TRANSACTION_CHECK_MISSING"),
        ("audit_written_in_same_transaction", "ATOMIC_AUDIT_MISSING"),
        ("protected_read_in_same_transaction", "ATOMIC_READ_MISSING"),
        ("audit_commit_verified_before_release", "AUDIT_COMMIT_UNVERIFIED"),
    )
    for name, reason in checks:
        if getattr(evidence, name) is not True:
            blockers.append(reason)
    if evidence.trusted_server_certificate_bypass is not False:
        blockers.append("CERTIFICATE_BYPASS_FORBIDDEN")
    return SqlSecurityReadiness(not blockers, False, tuple(blockers))


def review_odbc_transport_flags(connection_options: str) -> SqlSecurityReadiness:
    """Parse transport policy text only; never connect or reveal credentials.

    Duplicate or malformed flags are fail-closed, and missing Encrypt and
    TrustServerCertificate are not assumed secure (ODBC driver defaults vary).
    """
    if type(connection_options) is not str or not connection_options:
        return SqlSecurityReadiness(False, False, ("ODBC_OPTIONS_MISSING",))
    options: dict[str, str] = {}
    blockers: list[str] = []
    for option in connection_options.split(";"):
        if not option.strip():
            continue
        if "=" not in option:
            blockers.append("ODBC_OPTIONS_MALFORMED")
            continue
        key, value = option.split("=", 1)
        key = key.strip().lower().replace(" ", "")
        if not key or key in options:
            blockers.append("ODBC_OPTIONS_DUPLICATED_OR_INVALID")
        else:
            options[key] = value.strip().lower()
    if options.get("encrypt") not in ("yes", "true", "mandatory", "strict"):
        blockers.append("ODBC_TLS_REQUIRED")
    if options.get("trustservercertificate") not in ("no", "false"):
        blockers.append("ODBC_CERTIFICATE_VALIDATION_REQUIRED")
    # These flags cannot prove a real successful, correctly verified TLS session.
    return SqlSecurityReadiness(not blockers, False, tuple(blockers))
