"""Canonical Sealed Lab SQL Metadata Policy (Gate 1/2 R3 — Security Closure).

Single source of truth reused uniformly across ALL boundaries:
- backend/modules/worker_ingress/semantic_capabilities.py (registration + builder)
- tools/mirror_sync/universal_job_bridge.py (ingress/bridge validation)
- tools/mirror_sync/sql_readonly_audit.py (CLI & direct Python execution)

Reuses existing canonical security & isolation primitives without creating parallel infrastructure:
- modules.agent_harness.sql_environment_isolation (CANONICAL_READONLY_LOGIN, _classify_sql_target)
- modules.integrations_runtime.read_only_sql (validate_readonly_sql)
- core.connections.operational_scope (operational_server_ids, classify_operational_scope)
- tools.mirror_sync.worker_lifecycle_recovery (inspect_gate_authorization, canonical revocable
  OAuth/SQL-RBAC authenticated authorizations under maintenance/authorizations/)
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Collection, Mapping

from modules.agent_harness.sql_environment_isolation import (
    CANONICAL_READONLY_LOGIN,
    _classify_sql_target,
)


def _load_canonical_validate_readonly_sql():
    """Load canonical read_only_sql.validate_readonly_sql without triggering integrations_runtime.__init__."""
    mod_path = Path(__file__).resolve().parents[1] / "integrations_runtime" / "read_only_sql.py"
    spec = importlib.util.spec_from_file_location("_edarsahub_canonical_read_only_sql", mod_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load canonical read_only_sql from {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.validate_readonly_sql


validate_readonly_sql = _load_canonical_validate_readonly_sql()

SEALED_LAB_METADATA_POLICY_CODE = "SEALED_LAB_METADATA_ONLY"
ALLOWED_LAB_SYSTEM_FAMILIES: frozenset[str] = frozenset({"SOFTRESTAURANT", "MANAGEMENTPRO", "EDARSAHUB_QA"})
DBA_AUTHORITY_DOMAIN = "SQL_CONNECTIONS_8OF10"
_SYNTHETIC_ACTOR_EMAILS: frozenset[str] = frozenset({
    "worker@edarsahub.local",
    "worker-publisher@edarsahub.local",
    "universal-worker-v4@edarsa.local",
    "system@edarsahub.local",
    "noreply@edarsahub.local",
})

UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
ATTESTATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{5,120}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

ALLOWED_LAB_CATALOG_VIEWS: frozenset[str] = frozenset({
    "sys.databases",
    "sys.servers",
    "sys.schemas",
    "sys.tables",
    "sys.views",
    "sys.columns",
    "sys.types",
    "sys.indexes",
    "sys.index_columns",
    "sys.foreign_keys",
    "sys.foreign_key_columns",
    "sys.check_constraints",
    "sys.default_constraints",
    "sys.key_constraints",
    "sys.triggers",
    "sys.procedures",
    "sys.objects",
    "sys.sql_modules",
    "sys.sql_expression_dependencies",
    "sys.database_principals",
    "sys.database_role_members",
})

_FROM_JOIN_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+(?!\()([\[\]A-Za-z0-9_.]+)",
    re.IGNORECASE,
)
_SELECT_STAR_RE = re.compile(
    r"\bSELECT\s+(?:TOP\s+\d+\s+)?(?:DISTINCT\s+)?(?:[A-Za-z0-9_]+\.)?\*",
    re.IGNORECASE,
)

# Strict fail-closed ALLOWLISTS: any unknown or unlisted permission/role blocks execution.
ALLOWED_LAB_READONLY_DB_PERMISSIONS: frozenset[str] = frozenset({
    "CONNECT",
    "SELECT",
    "VIEW DEFINITION",
    "VIEW DATABASE STATE",
})
REQUIRED_LAB_READONLY_DB_PERMISSIONS: frozenset[str] = frozenset({"CONNECT"})
ALLOWED_LAB_READONLY_DB_ROLES: frozenset[str] = frozenset({
    "public",
    "db_datareader",
})

# Raw probes (NO ISNULL(..., 0)) so SQL NULL / unknown checks fail closed as incomplete evidence.
_RUNTIME_PROBE_FIELDS: tuple[str, ...] = (
    "server_name",
    "database_name",
    "login_name",
    "db_user",
    "is_published",
    "is_subscribed",
    "is_cdc_enabled",
    "linked_servers_count",
    "is_sysadmin",
    "is_securityadmin",
    "is_serveradmin",
    "is_dbcreator",
    "is_db_owner",
    "is_db_datawriter",
    "is_db_ddladmin",
    "is_db_securityadmin",
    "is_db_accessadmin",
    "is_db_backupoperator",
)

RUNTIME_IDENTITY_AND_ISOLATION_PROBE_SQL = (
    "SELECT "
    "@@SERVERNAME AS server_name, "
    "DB_NAME() AS database_name, "
    "SUSER_SNAME() AS login_name, "
    "USER_NAME() AS db_user, "
    "CAST(d.is_published AS INT) AS is_published, "
    "CAST(d.is_subscribed AS INT) AS is_subscribed, "
    "CAST(d.is_cdc_enabled AS INT) AS is_cdc_enabled, "
    "(SELECT COUNT(1) FROM sys.servers WHERE is_linked = 1) AS linked_servers_count, "
    "IS_SRVROLEMEMBER('sysadmin') AS is_sysadmin, "
    "IS_SRVROLEMEMBER('securityadmin') AS is_securityadmin, "
    "IS_SRVROLEMEMBER('serveradmin') AS is_serveradmin, "
    "IS_SRVROLEMEMBER('dbcreator') AS is_dbcreator, "
    "IS_MEMBER('db_owner') AS is_db_owner, "
    "IS_MEMBER('db_datawriter') AS is_db_datawriter, "
    "IS_MEMBER('db_ddladmin') AS is_db_ddladmin, "
    "IS_MEMBER('db_securityadmin') AS is_db_securityadmin, "
    "IS_MEMBER('db_accessadmin') AS is_db_accessadmin, "
    "IS_MEMBER('db_backupoperator') AS is_db_backupoperator "
    "FROM sys.databases d WHERE d.name = DB_NAME()"
)
RUNTIME_PERMISSIONS_PROBE_SQL = (
    "SELECT permission_name FROM fn_my_permissions(NULL, 'DATABASE') ORDER BY permission_name"
)
RUNTIME_DB_ROLES_PROBE_SQL = (
    "SELECT r.name AS role_name "
    "FROM sys.database_role_members m "
    "INNER JOIN sys.database_principals r ON r.principal_id = m.role_principal_id "
    "INNER JOIN sys.database_principals u ON u.principal_id = m.member_principal_id "
    "WHERE u.name = USER_NAME() ORDER BY r.name"
)

SEALED_LAB_CATALOG_QUERIES: tuple[dict[str, str], ...] = (
    {
        "name": "lab_identity_and_isolation",
        "sql": (
            "SELECT @@SERVERNAME AS server_name, DB_NAME() AS database_name, "
            "SUSER_SNAME() AS login_name, USER_NAME() AS db_user, "
            "d.state_desc, d.is_read_only, d.is_published, d.is_subscribed, d.is_cdc_enabled, "
            "(SELECT COUNT(1) FROM sys.servers WHERE is_linked = 1) AS linked_servers_count "
            "FROM sys.databases d WHERE d.name = DB_NAME()"
        ),
    },
    {
        "name": "effective_permissions",
        "sql": "SELECT permission_name FROM fn_my_permissions(NULL, 'DATABASE') ORDER BY permission_name",
    },
    {
        "name": "effective_db_roles",
        "sql": (
            "SELECT r.name AS role_name "
            "FROM sys.database_role_members m "
            "INNER JOIN sys.database_principals r ON r.principal_id = m.role_principal_id "
            "INNER JOIN sys.database_principals u ON u.principal_id = m.member_principal_id "
            "WHERE u.name = USER_NAME() ORDER BY r.name"
        ),
    },
    {
        "name": "tables_catalog",
        "sql": (
            "SELECT s.name AS schema_name, t.name AS table_name, t.is_tracked_by_cdc, t.modify_date "
            "FROM sys.tables t INNER JOIN sys.schemas s ON s.schema_id = t.schema_id "
            "ORDER BY s.name, t.name"
        ),
    },
    {
        "name": "columns_and_types",
        "sql": (
            "SELECT s.name AS schema_name, t.name AS table_name, c.column_id, c.name AS column_name, "
            "ty.name AS data_type, c.max_length, c.precision, c.scale, c.is_nullable, c.is_identity, "
            "dc.name AS default_constraint_name "
            "FROM sys.columns c "
            "INNER JOIN sys.tables t ON t.object_id = c.object_id "
            "INNER JOIN sys.schemas s ON s.schema_id = t.schema_id "
            "INNER JOIN sys.types ty ON ty.user_type_id = c.user_type_id "
            "LEFT JOIN sys.default_constraints dc ON dc.object_id = c.default_object_id "
            "ORDER BY s.name, t.name, c.column_id"
        ),
    },
    {
        "name": "keys_and_indexes",
        "sql": (
            "SELECT s.name AS schema_name, t.name AS table_name, i.name AS index_name, "
            "i.type_desc, i.is_primary_key, i.is_unique, ic.key_ordinal, c.name AS column_name "
            "FROM sys.indexes i "
            "INNER JOIN sys.tables t ON t.object_id = i.object_id "
            "INNER JOIN sys.schemas s ON s.schema_id = t.schema_id "
            "INNER JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "INNER JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE i.name IS NOT NULL ORDER BY s.name, t.name, i.name, ic.key_ordinal"
        ),
    },
    {
        "name": "foreign_keys_relations",
        "sql": (
            "SELECT fk.name AS fk_name, fk.is_disabled, "
            "ps.name AS child_schema, pt.name AS child_table, pc.name AS child_column, "
            "rs.name AS ref_schema, rt.name AS ref_table, rc.name AS ref_column "
            "FROM sys.foreign_keys fk "
            "INNER JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id "
            "INNER JOIN sys.tables pt ON pt.object_id = fkc.parent_object_id "
            "INNER JOIN sys.schemas ps ON ps.schema_id = pt.schema_id "
            "INNER JOIN sys.columns pc ON pc.object_id = fkc.parent_object_id AND pc.column_id = fkc.parent_column_id "
            "INNER JOIN sys.tables rt ON rt.object_id = fkc.referenced_object_id "
            "INNER JOIN sys.schemas rs ON rs.schema_id = rt.schema_id "
            "INNER JOIN sys.columns rc ON rc.object_id = fkc.referenced_object_id AND rc.column_id = fkc.referenced_column_id "
            "ORDER BY fk.name, fkc.constraint_column_id"
        ),
    },
    {
        "name": "check_constraints",
        "sql": (
            "SELECT s.name AS schema_name, t.name AS table_name, cc.name AS constraint_name, "
            "cc.is_disabled, cc.definition "
            "FROM sys.check_constraints cc "
            "INNER JOIN sys.tables t ON t.object_id = cc.parent_object_id "
            "INNER JOIN sys.schemas s ON s.schema_id = t.schema_id "
            "ORDER BY s.name, t.name, cc.name"
        ),
    },
    {
        "name": "triggers_catalog",
        "sql": (
            "SELECT s.name AS schema_name, t.name AS table_name, tr.name AS trigger_name, "
            "tr.is_disabled, tr.is_instead_of_trigger, "
            "LEN(ISNULL(sm.definition, N'')) AS definition_len, "
            "CONVERT(VARCHAR(64), HASHBYTES('SHA2_256', CAST(ISNULL(sm.definition, N'') AS VARBINARY(MAX))), 2) AS definition_sha256 "
            "FROM sys.triggers tr "
            "INNER JOIN sys.tables t ON t.object_id = tr.parent_id "
            "INNER JOIN sys.schemas s ON s.schema_id = t.schema_id "
            "LEFT JOIN sys.sql_modules sm ON sm.object_id = tr.object_id "
            "ORDER BY s.name, t.name, tr.name"
        ),
    },
    {
        "name": "stored_procedures_catalog",
        "sql": (
            "SELECT s.name AS schema_name, p.name AS procedure_name, p.modify_date, "
            "LEN(ISNULL(sm.definition, N'')) AS definition_len, "
            "CONVERT(VARCHAR(64), HASHBYTES('SHA2_256', CAST(ISNULL(sm.definition, N'') AS VARBINARY(MAX))), 2) AS definition_sha256 "
            "FROM sys.procedures p "
            "INNER JOIN sys.schemas s ON s.schema_id = p.schema_id "
            "LEFT JOIN sys.sql_modules sm ON sm.object_id = p.object_id "
            "ORDER BY s.name, p.name"
        ),
    },
    {
        "name": "object_dependencies",
        "sql": (
            "SELECT o.type_desc AS referencing_type, o.name AS referencing_name, "
            "ISNULL(d.referenced_schema_name, N'dbo') AS referenced_schema, "
            "d.referenced_entity_name "
            "FROM sys.sql_expression_dependencies d "
            "INNER JOIN sys.objects o ON o.object_id = d.referencing_id "
            "ORDER BY o.name, d.referenced_entity_name"
        ),
    },
)


class LabMetadataPolicyError(ValueError):
    """Fail-closed policy violation for sealed lab metadata audits."""


def _parse_utc_iso(raw: str, *, field_name: str) -> datetime:
    text = str(raw or "").strip()
    if not text:
        raise LabMetadataPolicyError(f"LAB_ATTESTATION_TIMESTAMP_REQUIRED:{field_name}")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LabMetadataPolicyError(f"LAB_ATTESTATION_TIMESTAMP_INVALID:{field_name}") from exc
    if parsed.tzinfo is None:
        raise LabMetadataPolicyError(f"LAB_ATTESTATION_TIMEZONE_REQUIRED:{field_name}")
    return parsed.astimezone(timezone.utc)


def compute_lab_attestation_binding_sha256(
    *,
    attestation_id: str,
    authorization_ref: str,
    server_id: str,
    system_family: str,
    expected_server_name: str,
    expected_database: str,
    expected_login: str,
    attested_by: str,
    issued_at_utc: str,
    expires_at_utc: str,
    require_non_published: bool = True,
    require_non_subscribed: bool = True,
    require_cdc_disabled: bool = True,
    require_zero_linked_servers: bool = True,
    require_least_privilege_readonly: bool = True,
) -> str:
    """Compute canonical SHA-256 binding a DBA accreditation to exact authorization_ref & runtime identity."""
    canonical = {
        "attestation_id": str(attestation_id or "").strip(),
        "authorization_ref": str(authorization_ref or "").strip(),
        "server_id": str(server_id or "").strip().lower(),
        "system_family": str(system_family or "").strip().upper(),
        "expected_server_name": str(expected_server_name or "").strip().casefold(),
        "expected_database": str(expected_database or "").strip().casefold(),
        "expected_login": str(expected_login or "").strip(),
        "attested_by": str(attested_by or "").strip().lower(),
        "issued_at_utc": str(issued_at_utc or "").strip(),
        "expires_at_utc": str(expires_at_utc or "").strip(),
        "require_non_published": bool(require_non_published),
        "require_non_subscribed": bool(require_non_subscribed),
        "require_cdc_disabled": bool(require_cdc_disabled),
        "require_zero_linked_servers": bool(require_zero_linked_servers),
        "require_least_privilege_readonly": bool(require_least_privilege_readonly),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class LabIsolationAttestation:
    """DBA lab isolation attestation bound to canonical revocable authorization_ref & runtime identity."""

    attestation_id: str
    authorization_ref: str
    server_id: str
    system_family: str
    expected_server_name: str
    expected_database: str
    attested_by: str
    issued_at_utc: str
    expires_at_utc: str
    binding_sha256: str
    expected_login: str = CANONICAL_READONLY_LOGIN
    require_non_published: bool = True
    require_non_subscribed: bool = True
    require_cdc_disabled: bool = True
    require_zero_linked_servers: bool = True
    require_least_privilege_readonly: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "attestation_id": self.attestation_id,
            "authorization_ref": self.authorization_ref,
            "server_id": self.server_id,
            "system_family": self.system_family,
            "expected_server_name": self.expected_server_name,
            "expected_database": self.expected_database,
            "expected_login": self.expected_login,
            "attested_by": self.attested_by,
            "issued_at_utc": self.issued_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "require_non_published": self.require_non_published,
            "require_non_subscribed": self.require_non_subscribed,
            "require_cdc_disabled": self.require_cdc_disabled,
            "require_zero_linked_servers": self.require_zero_linked_servers,
            "require_least_privilege_readonly": self.require_least_privilege_readonly,
            "binding_sha256": self.binding_sha256,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "LabIsolationAttestation":
        if not isinstance(raw, Mapping):
            raise LabMetadataPolicyError("LAB_ATTESTATION_INVALID")
        return cls(
            attestation_id=str(raw.get("attestation_id") or "").strip(),
            authorization_ref=str(raw.get("authorization_ref") or "").strip(),
            server_id=str(raw.get("server_id") or "").strip().lower(),
            system_family=str(raw.get("system_family") or "").strip().upper(),
            expected_server_name=str(raw.get("expected_server_name") or "").strip(),
            expected_database=str(raw.get("expected_database") or "").strip(),
            expected_login=str(raw.get("expected_login") or "").strip(),
            attested_by=str(raw.get("attested_by") or "").strip(),
            issued_at_utc=str(raw.get("issued_at_utc") or "").strip(),
            expires_at_utc=str(raw.get("expires_at_utc") or "").strip(),
            require_non_published=bool(raw.get("require_non_published", True)),
            require_non_subscribed=bool(raw.get("require_non_subscribed", True)),
            require_cdc_disabled=bool(raw.get("require_cdc_disabled", True)),
            require_zero_linked_servers=bool(raw.get("require_zero_linked_servers", True)),
            require_least_privilege_readonly=bool(raw.get("require_least_privilege_readonly", True)),
            binding_sha256=str(raw.get("binding_sha256") or "").strip().lower(),
        )


def _assert_not_canonical_or_production_target(
    *,
    host: str | None = None,
    server_name: str | None = None,
    database: str | None = None,
    source_env: Mapping[str, str] | None = None,
) -> None:
    """Reuse sql_environment_isolation classification + runtime env without hardcoded UUID lists."""
    env = source_env if source_env is not None else os.environ
    db_clean = str(database or "").strip()
    host_clean = str(host or server_name or "").strip()

    if _classify_sql_target(host_clean, db_clean, "development") == "PRODUCTION":
        raise LabMetadataPolicyError("LAB_PRODUCTION_TARGET_FORBIDDEN")

    canonical_db = str(env.get("EDARSAHUB_SQL_DATABASE") or "EDARSAHUB").strip().casefold()
    if db_clean and db_clean.casefold() == canonical_db:
        raise LabMetadataPolicyError("LAB_CANONICAL_EDARSAHUB_TARGET_FORBIDDEN")

    prod_host = str(env.get("EDARSAHUB_PRODUCTION_SQL_HOST") or "").strip().casefold()
    prod_db = str(env.get("EDARSAHUB_PRODUCTION_SQL_DATABASE") or "").strip().casefold()
    if prod_db and db_clean and db_clean.casefold() == prod_db:
        if not prod_host or not host_clean or host_clean.casefold() == prod_host:
            raise LabMetadataPolicyError("LAB_PRODUCTION_ENDPOINT_FORBIDDEN")


def _default_worker_state_root() -> Path:
    repo_root = Path(os.environ.get("EDARSAHUB_ROOT") or Path(__file__).resolve().parents[3])
    return repo_root / ".git" / "universal-worker-queue"


def verify_dba_accreditation_authority(
    attestation: LabIsolationAttestation,
    *,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Authenticate and verify DBA accreditation via existing canonical revocable Gate authorizations.

    SHA-256 proves integrity only; authority, authentication, and revocation come exclusively from
    the canonical materialized authorization artifact managed by GATE_AUTHORIZATION_LIFECYCLE
    (tools.mirror_sync.worker_lifecycle_recovery.inspect_gate_authorization).
    """
    from tools.mirror_sync import worker_lifecycle_recovery as lifecycle

    qroot = Path(state_root) if state_root is not None else _default_worker_state_root()
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    info = lifecycle.inspect_gate_authorization(
        attestation.authorization_ref,
        state_root=qroot,
        now_utc=now,
    )
    if not isinstance(info, Mapping) or not info.get("found") or not info.get("authorization_path"):
        raise LabMetadataPolicyError("LAB_AUTHORITY_AUTHORIZATION_NOT_FOUND")

    auth_path = Path(str(info["authorization_path"]))
    try:
        doc = json.loads(auth_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LabMetadataPolicyError("LAB_AUTHORITY_AUTHORIZATION_UNREADABLE") from exc

    if not isinstance(doc, Mapping) or doc.get("schema") != lifecycle.SCHEMA_GATE_AUTHORIZATION:
        raise LabMetadataPolicyError("LAB_AUTHORITY_SCHEMA_INVALID")
    if doc.get("production_allowed") is not False or doc.get("production_touched") is True:
        raise LabMetadataPolicyError("LAB_AUTHORITY_PRODUCTION_FORBIDDEN")
    target_branch = str(doc.get("target_branch") or "Edarsahub_Desarrollo").strip()
    if target_branch != "Edarsahub_Desarrollo":
        raise LabMetadataPolicyError("LAB_AUTHORITY_TARGET_BRANCH_INVALID")
    known_refs = {
        str(doc.get("authorization_id") or "").strip(),
        str(doc.get("authorization_ref") or "").strip(),
        str(doc.get("gate_id") or "").strip(),
    }
    if attestation.authorization_ref not in known_refs:
        raise LabMetadataPolicyError("LAB_AUTHORITY_REF_MISMATCH")
    if doc.get("revoked") is True or doc.get("revoked_at_utc"):
        raise LabMetadataPolicyError("LAB_AUTHORITY_AUTHORIZATION_REVOKED")

    auth_expires = _parse_utc_iso(str(doc.get("expires_at_utc") or ""), field_name="auth.expires_at_utc")
    if now >= auth_expires:
        raise LabMetadataPolicyError("LAB_AUTHORITY_AUTHORIZATION_EXPIRED")

    # Verify canonical authenticated human/DBA identity (never synthetic or unverified)
    granted_by = str(doc.get("granted_by") or "").strip().lower()
    sql_uid = doc.get("sql_usuario_id")
    auth_ident = doc.get("authenticated_identity") if isinstance(doc.get("authenticated_identity"), Mapping) else {}
    consent = doc.get("consent_evidence") if isinstance(doc.get("consent_evidence"), Mapping) else {}

    if (
        not granted_by
        or granted_by in _SYNTHETIC_ACTOR_EMAILS
        or not isinstance(sql_uid, int)
        or isinstance(sql_uid, bool)
        or sql_uid <= 0
        or str(auth_ident.get("auth_source") or "").strip().upper() != "SQL_CANONICAL_RBAC"
        or str(auth_ident.get("email") or "").strip().lower() != granted_by
        or consent.get("verified") is not True
        or consent.get("approval_verified") is not True
        or str(consent.get("verified_email") or "").strip().lower() != granted_by
        or consent.get("verified_usuario_id") != sql_uid
    ):
        raise LabMetadataPolicyError("LAB_AUTHORITY_IDENTITY_UNAUTHENTICATED")

    if granted_by != attestation.attested_by.strip().lower():
        raise LabMetadataPolicyError("LAB_AUTHORITY_IDENTITY_MISMATCH")

    scope = doc.get("scope") if isinstance(doc.get("scope"), Mapping) else {}
    domains = {str(d).strip().upper() for d in (scope.get("domains") or ()) if str(d).strip()}
    if DBA_AUTHORITY_DOMAIN not in domains:
        raise LabMetadataPolicyError("LAB_AUTHORITY_DBA_DOMAIN_MISSING")

    bound_sha = str(
        doc.get("lab_attestation_binding_sha256")
        or scope.get("lab_attestation_binding_sha256")
        or ""
    ).strip().lower()
    if not SHA256_RE.fullmatch(bound_sha) or not hmac.compare_digest(bound_sha, attestation.binding_sha256):
        raise LabMetadataPolicyError("LAB_AUTHORITY_BINDING_MISMATCH")

    return {
        "authorization_id": str(doc.get("authorization_id") or attestation.authorization_ref),
        "gate_id": str(doc.get("gate_id") or ""),
        "granted_by": granted_by,
        "sql_usuario_id": sql_uid,
        "auth_source": "SQL_CANONICAL_RBAC",
        "consent_channel": str(consent.get("channel") or ""),
        "expires_at_utc": str(doc.get("expires_at_utc") or ""),
        "revoked": False,
    }


def verify_lab_isolation_attestation(
    attestation: LabIsolationAttestation | Mapping[str, Any] | None,
    *,
    expected_system_family: str | None = None,
    now_utc: datetime | None = None,
    source_env: Mapping[str, str] | None = None,
    state_root: Path | None = None,
    verify_authority: bool = True,
) -> LabIsolationAttestation:
    """Validate structure, non-production target, temporal window, SHA-256 binding, and canonical DBA authority."""
    if attestation is None:
        raise LabMetadataPolicyError("SQL_LAB_DBA_ACCREDITATION_PENDING")
    att = (
        attestation
        if isinstance(attestation, LabIsolationAttestation)
        else LabIsolationAttestation.from_mapping(attestation)
    )
    if not ATTESTATION_ID_RE.fullmatch(att.attestation_id):
        raise LabMetadataPolicyError("LAB_ATTESTATION_ID_INVALID")
    if not ATTESTATION_ID_RE.fullmatch(att.authorization_ref):
        raise LabMetadataPolicyError("LAB_ATTESTATION_AUTHORIZATION_REF_INVALID")
    if not UUID_RE.fullmatch(att.server_id):
        raise LabMetadataPolicyError("LAB_ATTESTATION_SERVER_ID_INVALID")
    if att.system_family not in ALLOWED_LAB_SYSTEM_FAMILIES:
        raise LabMetadataPolicyError("LAB_ATTESTATION_SYSTEM_FAMILY_INVALID")
    if expected_system_family and att.system_family != str(expected_system_family).strip().upper():
        raise LabMetadataPolicyError("LAB_ATTESTATION_SYSTEM_FAMILY_MISMATCH")
    if not att.expected_server_name:
        raise LabMetadataPolicyError("LAB_ATTESTATION_SERVER_NAME_REQUIRED")
    if att.system_family == "EDARSAHUB_QA" and att.expected_database != "EDARSAHUB_QA":
        raise LabMetadataPolicyError("LAB_QA_DATABASE_REQUIRED")
    if not att.expected_database:
        raise LabMetadataPolicyError("LAB_ATTESTATION_DATABASE_REQUIRED")
    if att.expected_login != CANONICAL_READONLY_LOGIN:
        raise LabMetadataPolicyError("LAB_ATTESTATION_LOGIN_MUST_BE_HRLECTURA")
    if not att.attested_by or len(att.attested_by) < 3 or att.attested_by.strip().lower() in _SYNTHETIC_ACTOR_EMAILS:
        raise LabMetadataPolicyError("LAB_ATTESTATION_AUTHOR_INVALID")
    if not (
        att.require_non_published
        and att.require_non_subscribed
        and att.require_cdc_disabled
        and att.require_zero_linked_servers
        and att.require_least_privilege_readonly
    ):
        raise LabMetadataPolicyError("LAB_ATTESTATION_GUARDS_CANNOT_BE_DISABLED")

    issued = _parse_utc_iso(att.issued_at_utc, field_name="issued_at_utc")
    expires = _parse_utc_iso(att.expires_at_utc, field_name="expires_at_utc")
    if expires <= issued:
        raise LabMetadataPolicyError("LAB_ATTESTATION_WINDOW_INVALID")
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if now < issued:
        raise LabMetadataPolicyError("LAB_ATTESTATION_NOT_YET_VALID")
    if now >= expires:
        raise LabMetadataPolicyError("LAB_ATTESTATION_EXPIRED")

    _assert_not_canonical_or_production_target(
        server_name=att.expected_server_name,
        database=att.expected_database,
        source_env=source_env,
    )

    if not SHA256_RE.fullmatch(att.binding_sha256):
        raise LabMetadataPolicyError("LAB_ATTESTATION_BINDING_SHA256_INVALID")
    expected_digest = compute_lab_attestation_binding_sha256(
        attestation_id=att.attestation_id,
        authorization_ref=att.authorization_ref,
        server_id=att.server_id,
        system_family=att.system_family,
        expected_server_name=att.expected_server_name,
        expected_database=att.expected_database,
        expected_login=att.expected_login,
        attested_by=att.attested_by,
        issued_at_utc=att.issued_at_utc,
        expires_at_utc=att.expires_at_utc,
        require_non_published=att.require_non_published,
        require_non_subscribed=att.require_non_subscribed,
        require_cdc_disabled=att.require_cdc_disabled,
        require_zero_linked_servers=att.require_zero_linked_servers,
        require_least_privilege_readonly=att.require_least_privilege_readonly,
    )
    if not hmac.compare_digest(att.binding_sha256, expected_digest):
        raise LabMetadataPolicyError("LAB_ATTESTATION_BINDING_MISMATCH")

    if verify_authority:
        verify_dba_accreditation_authority(att, state_root=state_root, now_utc=now)
    return att


def validate_lab_metadata_only_sql(sql: str) -> str:
    """Single canonical validator allowing ONLY metadata catalog SELECT/WITH queries."""
    clean = validate_readonly_sql(sql)
    if _SELECT_STAR_RE.search(clean):
        raise LabMetadataPolicyError("LAB_METADATA_SELECT_STAR_FORBIDDEN")
    for raw_target in _FROM_JOIN_RE.findall(clean):
        tok = raw_target.replace("[", "").replace("]", "").strip().lower()
        if (
            tok.startswith("information_schema.")
            or tok in ALLOWED_LAB_CATALOG_VIEWS
            or tok in {"fn_my_permissions", "sys.fn_my_permissions"}
        ):
            continue
        raise LabMetadataPolicyError(f"LAB_METADATA_BUSINESS_TABLE_FORBIDDEN:{tok}")
    return clean


def verify_sealed_lab_execution_contract(
    *,
    queries: list[dict[str, Any]],
    server_id: str,
    include_inactive: bool,
    profile_code: str | None = None,
    lab_attestation: LabIsolationAttestation | Mapping[str, Any] | None = None,
    registered_profiles: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
    source_env: Mapping[str, str] | None = None,
) -> tuple[Any, LabIsolationAttestation]:
    """Uniform fail-closed contract verifier enforced identically across bridge, CLI, and direct Python routes."""
    if not isinstance(queries, list) or not queries:
        raise LabMetadataPolicyError("LAB_QUERIES_REQUIRED")
    if include_inactive is not True:
        raise LabMetadataPolicyError("LAB_METADATA_REQUIRES_INACTIVE_SERVER")

    marked = [
        q for q in queries
        if isinstance(q, Mapping)
        and (q.get("lab_profile_code") is not None or q.get("lab_attestation_binding_sha256") is not None)
    ]
    if marked and len(marked) != len(queries):
        raise LabMetadataPolicyError("LAB_MIXED_QUERY_CONTRACT_FORBIDDEN")

    resolved_code = str(profile_code or "").strip().upper()
    query_binding_sha: str | None = None
    if marked:
        q_codes = {str(item.get("lab_profile_code") or "").strip().upper() for item in queries}
        q_bindings = {str(item.get("lab_attestation_binding_sha256") or "").strip().lower() for item in queries}
        if len(q_codes) != 1 or len(q_bindings) != 1 or "" in q_codes or "" in q_bindings:
            raise LabMetadataPolicyError("LAB_QUERY_CONTRACT_INCONSISTENT")
        q_code = next(iter(q_codes))
        query_binding_sha = next(iter(q_bindings))
        if resolved_code and resolved_code != q_code:
            raise LabMetadataPolicyError("LAB_QUERY_PROFILE_MISMATCH")
        resolved_code = q_code

    if not resolved_code:
        raise LabMetadataPolicyError("LAB_PROFILE_CODE_REQUIRED")

    if registered_profiles is None:
        from modules.worker_ingress.semantic_capabilities import sql_lab_metadata_profiles
        profiles_map = sql_lab_metadata_profiles()
    else:
        profiles_map = registered_profiles

    sealed_profile = profiles_map.get(resolved_code)
    if sealed_profile is None or sealed_profile.attestation is None:
        raise LabMetadataPolicyError("SQL_LAB_DBA_ACCREDITATION_PENDING")

    verified_att = verify_lab_isolation_attestation(
        sealed_profile.attestation,
        expected_system_family=sealed_profile.system_family,
        now_utc=now_utc,
        source_env=source_env,
        state_root=state_root,
        verify_authority=True,
    )

    if lab_attestation is not None:
        supplied_att = verify_lab_isolation_attestation(
            lab_attestation,
            expected_system_family=sealed_profile.system_family,
            now_utc=now_utc,
            source_env=source_env,
            state_root=state_root,
            verify_authority=True,
        )
        if not hmac.compare_digest(supplied_att.binding_sha256, verified_att.binding_sha256):
            raise LabMetadataPolicyError("LAB_ATTESTATION_PROFILE_MISMATCH")

    if query_binding_sha is not None and not hmac.compare_digest(query_binding_sha, verified_att.binding_sha256):
        raise LabMetadataPolicyError("LAB_QUERY_BINDING_MISMATCH")

    if str(server_id or "").strip().lower() != verified_att.server_id:
        raise LabMetadataPolicyError("LAB_SERVER_ID_ATTESTATION_MISMATCH")

    expected_pairs = [(str(q["name"]).strip(), str(q["sql"]).strip()) for q in sealed_profile.queries]
    actual_pairs: list[tuple[str, str]] = []
    for item in queries:
        if not isinstance(item, Mapping):
            raise LabMetadataPolicyError("LAB_QUERY_NOT_OBJECT")
        sql_text = str(item.get("sql") or "").strip()
        validate_lab_metadata_only_sql(sql_text)
        actual_pairs.append((str(item.get("name") or "").strip(), sql_text))
    if actual_pairs != expected_pairs:
        raise LabMetadataPolicyError("LAB_QUERIES_NOT_SEALED")

    return sealed_profile, verified_att


def _load_canonical_operational_server_ids() -> set[str]:
    from core.connections.operational_scope import operational_server_ids

    return {str(sid).strip().lower() for sid in operational_server_ids() if str(sid).strip()}


def _classify_canonical_scope(unit_count: int, visible_en_operaciones: bool) -> str:
    from core.connections.operational_scope import classify_operational_scope

    return classify_operational_scope(unit_count, visible_en_operaciones)


def assert_canonical_server_record_is_isolated_lab(
    server: Mapping[str, Any],
    attestation: LabIsolationAttestation,
    *,
    operational_ids: Collection[str] | None = None,
    source_env: Mapping[str, str] | None = None,
) -> None:
    """Fail-closed pre-connect verification against canonical Servidores_Conexiones & operational_scope."""
    if not isinstance(server, Mapping):
        raise LabMetadataPolicyError("LAB_SERVER_RECORD_INVALID")
    sid = str(server.get("id") or "").strip().lower()
    if attestation.system_family == "EDARSAHUB_QA":
        if attestation.expected_database != "EDARSAHUB_QA" or server.get("database") != "EDARSAHUB_QA":
            raise LabMetadataPolicyError("LAB_QA_DATABASE_REQUIRED")
        if not server.get("host") or str(server.get("port", "")).strip() in {"", "8017", "8018"}:
            raise LabMetadataPolicyError("LAB_QA_SQL_ENDPOINT_REQUIRED")
        if server.get("active") not in (False, 0) or server.get("visible_en_operaciones") not in (False, 0):
            raise LabMetadataPolicyError("LAB_QA_EXPLICIT_TECHNICAL_SCOPE_REQUIRED")
        from modules.agent_harness.qa_dba_binding import resolve
        bound = resolve(server=server)
        if bound is None or bound != attestation:
            raise LabMetadataPolicyError("LAB_QA_ENDPOINT_NOT_BOUND")
    if sid != attestation.server_id:
        raise LabMetadataPolicyError("LAB_CATALOG_SERVER_ID_MISMATCH")

    if bool(server.get("active", False)):
        raise LabMetadataPolicyError("LAB_ACTIVE_OPERATIONAL_SERVER_FORBIDDEN")
    visible_ops = bool(server.get("visible_en_operaciones", False))
    if visible_ops:
        raise LabMetadataPolicyError("LAB_VISIBLE_IN_OPERATIONS_FORBIDDEN")

    op_set = (
        {str(x).strip().lower() for x in operational_ids if str(x).strip()}
        if operational_ids is not None
        else _load_canonical_operational_server_ids()
    )
    unit_count = 1 if sid in op_set else 0
    scope_class = _classify_canonical_scope(unit_count, visible_ops)
    if sid in op_set or scope_class != "TECHNICAL":
        raise LabMetadataPolicyError(f"LAB_OPERATIONAL_UNIT_MAPPED_SERVER_FORBIDDEN:{scope_class}")

    db_name = str(server.get("database") or "").strip()
    if not db_name or db_name.casefold() != attestation.expected_database.casefold():
        raise LabMetadataPolicyError("LAB_CATALOG_DATABASE_MISMATCH")

    username = str(server.get("username") or "").strip()
    if username != CANONICAL_READONLY_LOGIN:
        raise LabMetadataPolicyError("LAB_CATALOG_LOGIN_MUST_BE_HRLECTURA")

    _assert_not_canonical_or_production_target(
        host=str(server.get("host") or ""),
        server_name=str(server.get("name") or ""),
        database=db_name,
        source_env=source_env,
    )


def _require_non_null_int(val: Any, field_name: str) -> int:
    if val is None or isinstance(val, bool):
        raise LabMetadataPolicyError(f"LAB_RUNTIME_EVIDENCE_INCOMPLETE:{field_name}")
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise LabMetadataPolicyError(f"LAB_RUNTIME_EVIDENCE_INCOMPLETE:{field_name}") from exc


def verify_lab_runtime_identity_and_privileges(
    conn: Any,
    attestation: LabIsolationAttestation,
) -> dict[str, Any]:
    """Fail-closed post-connect verification: unknown permissions, NULL flags, or empty evidence block execution."""
    cur = conn.cursor()
    cur.execute(RUNTIME_IDENTITY_AND_ISOLATION_PROBE_SQL)
    row = cur.fetchone()
    if not row or len(row) < len(_RUNTIME_PROBE_FIELDS):
        raise LabMetadataPolicyError("LAB_RUNTIME_EVIDENCE_INCOMPLETE:identity_probe")

    values = dict(zip(_RUNTIME_PROBE_FIELDS, row))
    actual_server = str(values["server_name"] or "").strip()
    actual_db = str(values["database_name"] or "").strip()
    actual_login = str(values["login_name"] or "").strip()
    actual_db_user = str(values["db_user"] or "").strip()
    if not actual_server or not actual_db or not actual_login or not actual_db_user:
        raise LabMetadataPolicyError("LAB_RUNTIME_EVIDENCE_INCOMPLETE:identity_fields")

    if actual_server.casefold() != attestation.expected_server_name.casefold():
        raise LabMetadataPolicyError("LAB_RUNTIME_SERVER_NAME_MISMATCH")
    if actual_db.casefold() != attestation.expected_database.casefold():
        raise LabMetadataPolicyError("LAB_RUNTIME_DATABASE_MISMATCH")
    if actual_login != attestation.expected_login or actual_db_user != attestation.expected_login:
        raise LabMetadataPolicyError("LAB_RUNTIME_LOGIN_MISMATCH")

    is_published = _require_non_null_int(values["is_published"], "is_published")
    is_subscribed = _require_non_null_int(values["is_subscribed"], "is_subscribed")
    is_cdc_enabled = _require_non_null_int(values["is_cdc_enabled"], "is_cdc_enabled")
    linked_servers_count = _require_non_null_int(values["linked_servers_count"], "linked_servers_count")

    if (
        (attestation.require_non_published and is_published != 0)
        or (attestation.require_non_subscribed and is_subscribed != 0)
        or (attestation.require_cdc_disabled and is_cdc_enabled != 0)
        or (attestation.require_zero_linked_servers and linked_servers_count != 0)
    ):
        raise LabMetadataPolicyError("LAB_RUNTIME_ISOLATION_VIOLATION")

    for role_col in (
        "is_sysadmin",
        "is_securityadmin",
        "is_serveradmin",
        "is_dbcreator",
        "is_db_owner",
        "is_db_datawriter",
        "is_db_ddladmin",
        "is_db_securityadmin",
        "is_db_accessadmin",
        "is_db_backupoperator",
    ):
        flag = _require_non_null_int(values[role_col], role_col)
        if flag != 0:
            raise LabMetadataPolicyError(f"LAB_RUNTIME_EXCESSIVE_ROLE_PRIVILEGE:{role_col}")

    # Strict allowlist check on effective database permissions (empty/missing = fail closed)
    perm_cur = conn.cursor()
    perm_cur.execute(RUNTIME_PERMISSIONS_PROBE_SQL)
    if not perm_cur.description:
        raise LabMetadataPolicyError("LAB_RUNTIME_PERMISSION_EVIDENCE_INCOMPLETE:no_description")
    perm_rows = perm_cur.fetchall()
    if not perm_rows:
        raise LabMetadataPolicyError("LAB_RUNTIME_PERMISSION_EVIDENCE_INCOMPLETE:empty_permissions")
    effective_perms = sorted({str(r[0] or "").strip().upper() for r in perm_rows if r and str(r[0] or "").strip()})
    if not REQUIRED_LAB_READONLY_DB_PERMISSIONS.issubset(effective_perms):
        raise LabMetadataPolicyError("LAB_RUNTIME_PERMISSION_EVIDENCE_INCOMPLETE:missing_connect")
    unknown_or_excessive = sorted(set(effective_perms) - ALLOWED_LAB_READONLY_DB_PERMISSIONS)
    if unknown_or_excessive:
        raise LabMetadataPolicyError(
            f"LAB_RUNTIME_UNKNOWN_OR_EXCESSIVE_DB_PERMISSION:{','.join(unknown_or_excessive)}"
        )

    # Strict allowlist check on effective database role memberships
    role_cur = conn.cursor()
    role_cur.execute(RUNTIME_DB_ROLES_PROBE_SQL)
    if not role_cur.description:
        raise LabMetadataPolicyError("LAB_RUNTIME_ROLE_EVIDENCE_INCOMPLETE:no_description")
    role_rows = role_cur.fetchall()
    effective_roles = sorted({str(r[0] or "").strip().lower() for r in (role_rows or ()) if r and str(r[0] or "").strip()})
    unknown_roles = sorted(set(effective_roles) - ALLOWED_LAB_READONLY_DB_ROLES)
    if unknown_roles:
        raise LabMetadataPolicyError(
            f"LAB_RUNTIME_UNKNOWN_OR_EXCESSIVE_DB_ROLE:{','.join(unknown_roles)}"
        )

    return {
        "attestation_id": attestation.attestation_id,
        "authorization_ref": attestation.authorization_ref,
        "binding_sha256": attestation.binding_sha256,
        "server_name": actual_server,
        "database_name": actual_db,
        "login_name": actual_login,
        "db_user": actual_db_user,
        "is_published": False,
        "is_subscribed": False,
        "is_cdc_enabled": False,
        "linked_servers_count": 0,
        "effective_permissions": effective_perms,
        "effective_db_roles": effective_roles,
        "least_privilege_verified": True,
        "isolation_verified": True,
    }
