"""Hermetic contract, security-closure & backward-compatibility tests for Gate 1/2 R3 Sealed Lab Metadata Profile."""
from __future__ import annotations

import ast
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from modules.agent_harness import sql_lab_metadata_policy as lab_policy
from modules.worker_ingress import semantic_capabilities as sem_caps
from tools.mirror_sync import universal_job_bridge as bridge
from tools.mirror_sync import worker_lifecycle_recovery as lifecycle

ROOT = Path(__file__).resolve().parents[2]
AUDIT_HELPER = ROOT / "tools" / "mirror_sync" / "sql_readonly_audit.py"
SEM_CAPS_FILE = ROOT / "backend" / "modules" / "worker_ingress" / "semantic_capabilities.py"
MCP_SERVER_FILE = ROOT / "backend" / "modules" / "worker_mcp" / "server.py"


def _load_sql_audit_helper():
    spec = importlib.util.spec_from_file_location("sql_readonly_audit_lab_r3_test", AUDIT_HELPER)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _make_attestation_and_canonical_auth(
    tmp_path: Path,
    *,
    gate_id: str = "DBA-LAB-SR-ACCRED-R3",
    server_id: str = "d8425038-5e57-42d9-8f3a-62e287888874",
    system_family: str = "SOFTRESTAURANT",
    expected_server_name: str = "LABHOST\\SOFTRESTAURANT",
    expected_database: str = "softrestaurant12_lab",
    expected_login: str = "HRLectura",
    attested_by: str = "ricardo@edarsa.com.mx",
    issued_offset_min: int = -10,
    expires_offset_min: int = 120,
    tamper_digest: bool = False,
    write_auth_file: bool = True,
    auth_domains: list[str] | None = None,
    auth_consent_verified: bool = True,
    auth_source: str = "SQL_CANONICAL_RBAC",
    auth_bind_sha_override: str | None = None,
    auth_revoked: bool = False,
) -> tuple[lab_policy.LabIsolationAttestation, Path]:
    now = datetime.now(timezone.utc)
    issued = (now + timedelta(minutes=issued_offset_min)).strftime("%Y-%m-%dT%H:%M:%SZ")
    expires = (now + timedelta(minutes=expires_offset_min)).strftime("%Y-%m-%dT%H:%M:%SZ")
    auth_ref = f"GO-{gate_id}"
    binding = lab_policy.compute_lab_attestation_binding_sha256(
        attestation_id="DBA-LAB-ISO-SR-20261209-R3",
        authorization_ref=auth_ref,
        server_id=server_id,
        system_family=system_family,
        expected_server_name=expected_server_name,
        expected_database=expected_database,
        expected_login=expected_login,
        attested_by=attested_by,
        issued_at_utc=issued,
        expires_at_utc=expires,
    )
    if tamper_digest:
        binding = "0" * 64
    att = lab_policy.LabIsolationAttestation(
        attestation_id="DBA-LAB-ISO-SR-20261209-R3",
        authorization_ref=auth_ref,
        server_id=server_id,
        system_family=system_family,
        expected_server_name=expected_server_name,
        expected_database=expected_database,
        expected_login=expected_login,
        attested_by=attested_by,
        issued_at_utc=issued,
        expires_at_utc=expires,
        binding_sha256=binding,
    )
    state_root = tmp_path / "queue_state"
    auth_dir = state_root / "maintenance" / "authorizations"
    auth_dir.mkdir(parents=True, exist_ok=True)
    if write_auth_file:
        doc = {
            "schema": lifecycle.SCHEMA_GATE_AUTHORIZATION,
            "gate_id": gate_id,
            "authorization_id": auth_ref,
            "authorization_ref": auth_ref,
            "granted_by": attested_by,
            "sql_usuario_id": 8,
            "authenticated_identity": {
                "auth_source": auth_source,
                "email": attested_by,
                "id": "1e18a085-4092-40d8-aefa-bbafd1cdb939",
            },
            "consent_evidence": {
                "verified": auth_consent_verified,
                "approval_verified": auth_consent_verified,
                "channel": "OAUTH_VERIFIED_CONSENT_TOKEN",
                "verified_email": attested_by,
                "verified_usuario_id": 8,
            },
            "production_allowed": False,
            "production_touched": False,
            "revoked": auth_revoked,
            "revoked_at_utc": issued if auth_revoked else None,
            "expires_at_utc": expires,
            "lab_attestation_binding_sha256": auth_bind_sha_override if auth_bind_sha_override is not None else binding,
            "scope": {
                "domains": auth_domains if auth_domains is not None else ["SQL_CONNECTIONS_8OF10", "INTEGRACIONES"],
                "lab_attestation_binding_sha256": auth_bind_sha_override if auth_bind_sha_override is not None else binding,
            },
        }
        (auth_dir / f"{gate_id}.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return att, state_root


def test_edarsahub_readonly_profiles_restriction_unweakened():
    """Existing SQL_READONLY_PROFILE_AUDIT continues enforcing SQL_PROFILE_SOURCE_MUST_BE_EDARSAHUB."""
    for prof in sem_caps.sql_readonly_profiles().values():
        assert prof.source == "EDARSAHUB"
        assert prof.login_policy == "HRLectura"
        assert prof.read_only is True

    with pytest.raises(sem_caps.SemanticCapabilityError, match="SQL_PROFILE_SOURCE_MUST_BE_EDARSAHUB"):
        sem_caps.register_sql_readonly_profile(
            sem_caps.SqlReadonlyProfile(
                profile_code="ATTEMPT_EXTERNAL_ON_EDARSAHUB_R3",
                description="Must fail closed.",
                bounded_contexts=("INTEGRACIONES",),
                source="SERVER",
                queries=({"name": "q1", "sql": "SELECT DB_NAME() AS db_name"},),
            )
        )


def test_single_source_of_truth_no_duplicated_hardcoded_target_lists():
    """Policy lives once in sql_lab_metadata_policy; no hardcoded production UUID lists anywhere."""
    sem_text = SEM_CAPS_FILE.read_text(encoding="utf-8")
    aud_text = AUDIT_HELPER.read_text(encoding="utf-8")
    pol_text = (ROOT / "backend" / "modules" / "agent_harness" / "sql_lab_metadata_policy.py").read_text(encoding="utf-8")

    for forbidden in ("_PROD_SERVER_IDS", "_SQL_LAB_FORBIDDEN_PROD_SERVER_IDS", "1b230a06-ffaf-4c70-bd27-b1be3579dea6", "f8a9049a-96e8-4210-84ae-595ffa2822fa"):
        assert forbidden not in sem_text
        assert forbidden not in aud_text
        assert forbidden not in pol_text

    for code in ("LAB_SOFTRESTAURANT_SCHEMA_METADATA_V1", "LAB_MANAGEMENTPRO_SCHEMA_METADATA_V1"):
        prof = sem_caps.sql_lab_metadata_profiles()[code]
        assert prof.attestation is None


def test_builtin_lab_profiles_stay_fail_closed_until_dba_accreditation():
    """Both built-in lab profiles expose PENDING_DBA_ACCREDITATION and fail closed at builder time."""
    catalog = {entry["code"]: entry for entry in sem_caps.capability_catalog()}
    entry = catalog["SQL_LAB_METADATA_PROFILE_AUDIT"]
    assert entry["modes"] == ["READ_ONLY_SQL"]
    assert entry["limits"]["runtime_identity_binding_required"] is True
    assert entry["limits"]["authenticated_revocable_dba_authority_required"] is True

    profiles = entry["ownership"]["sql_lab_metadata_profiles"]
    for code in ("LAB_SOFTRESTAURANT_SCHEMA_METADATA_V1", "LAB_MANAGEMENTPRO_SCHEMA_METADATA_V1"):
        assert profiles[code]["accreditation_ready"] is False
        assert profiles[code]["accreditation_status"] == "PENDING_DBA_ACCREDITATION"

    cap = sem_caps.resolve_capability("SQL_LAB_METADATA_PROFILE_AUDIT")
    for code in ("LAB_SOFTRESTAURANT_SCHEMA_METADATA_V1", "LAB_MANAGEMENTPRO_SCHEMA_METADATA_V1"):
        with pytest.raises(sem_caps.SemanticCapabilityError, match="SQL_LAB_DBA_ACCREDITATION_PENDING"):
            cap.builder({
                "bounded_context": "INTEGRACIONES",
                "mode": "READ_ONLY_SQL",
                "capability": "SQL_LAB_METADATA_PROFILE_AUDIT",
                "constraints": {"profile_code": code},
            })


def test_dba_authority_authentication_and_canonical_revocation(tmp_path: Path):
    """SHA-256 alone never suffices: canonical authenticated, non-revoked DBA authorization is mandatory."""
    valid_att, state_root = _make_attestation_and_canonical_auth(tmp_path)
    assert lab_policy.verify_lab_isolation_attestation(valid_att, state_root=state_root) == valid_att

    # Canonical revocation via worker_lifecycle_recovery.revoke_gate_authorization immediately blocks attestation!
    actor = {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role_code": "SUPERADMIN",
        "permissions": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "scopes": ["worker:status", "worker:submit"],
    }
    with patch.object(lifecycle, "_validate_authorized_actor_identity", return_value=actor):
        rev = lifecycle.revoke_gate_authorization(
            valid_att.authorization_ref,
            domain="SQL_CONNECTIONS_8OF10",
            revocation_reason="DBA revoked lab accreditation for maintenance",
            current_user=actor,
            state_root=state_root,
        )
        assert rev["revoked"] is True

    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_AUTHORITY_AUTHORIZATION_REVOKED"):
        lab_policy.verify_lab_isolation_attestation(valid_att, state_root=state_root)

    # Forged SHA-256 without canonical authorization file fails closed
    forged_att, sr_missing = _make_attestation_and_canonical_auth(tmp_path / "missing", write_auth_file=False)
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_AUTHORITY_AUTHORIZATION_NOT_FOUND"):
        lab_policy.verify_lab_isolation_attestation(forged_att, state_root=sr_missing)

    # Unverified consent fails closed
    unauth_att, sr_unauth = _make_attestation_and_canonical_auth(tmp_path / "unauth", auth_consent_verified=False)
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_AUTHORITY_IDENTITY_UNAUTHENTICATED"):
        lab_policy.verify_lab_isolation_attestation(unauth_att, state_root=sr_unauth)

    # Missing DBA domain SQL_CONNECTIONS_8OF10 fails closed
    nodba_att, sr_nodba = _make_attestation_and_canonical_auth(tmp_path / "nodba", auth_domains=["INTEGRACIONES"])
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_AUTHORITY_DBA_DOMAIN_MISSING"):
        lab_policy.verify_lab_isolation_attestation(nodba_att, state_root=sr_nodba)

    # Mismatched lab_attestation_binding_sha256 in authorization artifact fails closed
    badbind_att, sr_badbind = _make_attestation_and_canonical_auth(tmp_path / "badbind", auth_bind_sha_override="a" * 64)
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_AUTHORITY_BINDING_MISMATCH"):
        lab_policy.verify_lab_isolation_attestation(badbind_att, state_root=sr_badbind)


def test_attestation_expiry_tampering_and_production_rejection(tmp_path: Path):
    """Expired, future, tampered, non-HRLectura, and production attestations fail closed."""
    att_exp, sr_exp = _make_attestation_and_canonical_auth(tmp_path / "exp", issued_offset_min=-60, expires_offset_min=-5)
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_ATTESTATION_EXPIRED"):
        lab_policy.verify_lab_isolation_attestation(att_exp, state_root=sr_exp)

    att_fut, sr_fut = _make_attestation_and_canonical_auth(tmp_path / "fut", issued_offset_min=30, expires_offset_min=90)
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_ATTESTATION_NOT_YET_VALID"):
        lab_policy.verify_lab_isolation_attestation(att_fut, state_root=sr_fut)

    att_tamp, sr_tamp = _make_attestation_and_canonical_auth(tmp_path / "tamp", tamper_digest=True)
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_ATTESTATION_BINDING_MISMATCH"):
        lab_policy.verify_lab_isolation_attestation(att_tamp, state_root=sr_tamp)

    att_sa, sr_sa = _make_attestation_and_canonical_auth(tmp_path / "sa", expected_login="sa")
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_ATTESTATION_LOGIN_MUST_BE_HRLECTURA"):
        lab_policy.verify_lab_isolation_attestation(att_sa, state_root=sr_sa)

    att_ed, sr_ed = _make_attestation_and_canonical_auth(tmp_path / "ed", expected_database="EDARSAHUB")
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_CANONICAL_EDARSAHUB_TARGET_FORBIDDEN"):
        lab_policy.verify_lab_isolation_attestation(att_ed, state_root=sr_ed)

    att_prod, sr_prod = _make_attestation_and_canonical_auth(tmp_path / "prod", expected_database="softrestaurant_prod")
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_PRODUCTION_TARGET_FORBIDDEN"):
        lab_policy.verify_lab_isolation_attestation(att_prod, state_root=sr_prod)


def test_uniform_validation_across_builder_bridge_and_direct_python_execution(tmp_path: Path, monkeypatch, capsys):
    """Builder, universal_job_bridge, and direct Python execute_queries all enforce identical sealed contract."""
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "127.0.0.1")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")

    att, state_root = _make_attestation_and_canonical_auth(tmp_path)
    monkeypatch.setattr(lab_policy, "_default_worker_state_root", lambda: state_root)

    code = "LAB_SR_ACCREDITED_UNIFORM_R3_TMP"
    sem_caps.register_sql_lab_metadata_profile(
        sem_caps.SqlLabMetadataProfile(
            profile_code=code,
            description="Hermetic accredited uniform test.",
            bounded_contexts=("INTEGRACIONES", "WORKER_CONTROL_PLANE"),
            system_family="SOFTRESTAURANT",
            attestation=att,
            queries=lab_policy.SEALED_LAB_CATALOG_QUERIES,
        ),
        state_root=state_root,
    )
    try:
        cap = sem_caps.resolve_capability("SQL_LAB_METADATA_PROFILE_AUDIT")
        expanded = cap.builder({
            "bounded_context": "INTEGRACIONES",
            "mode": "READ_ONLY_SQL",
            "capability": "SQL_LAB_METADATA_PROFILE_AUDIT",
            "constraints": {"profile_code": code},
        })
        chk = expanded["checks"][0]
        assert bridge.validate_check(chk, 0) == []

        # Bridge rejects tampering
        bad_q = dict(chk, queries=[{**chk["queries"][0], "sql": "SELECT idcompra FROM dbo.compras"}])
        assert any("LAB_METADATA_BUSINESS_TABLE_FORBIDDEN" in e for e in bridge.validate_check(bad_q, 0))
        subset = dict(chk, queries=chk["queries"][:2])
        assert any("LAB_QUERIES_NOT_SEALED" in e for e in bridge.validate_check(subset, 0))
        stripped = {k: v for k, v in chk.items() if k != "lab_attestation"}
        assert any("SQL_LAB_DBA_ACCREDITATION_PENDING" in e for e in bridge.validate_check(stripped, 0))

        # Direct Python route MUST ALSO reject subset/unsealed queries even when valid explicit lab_attestation is supplied!
        helper = _load_sql_audit_helper()
        with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_QUERIES_NOT_SEALED"):
            helper.execute_queries(
                [{"name": "tables_catalog", "sql": "SELECT t.name AS table_name FROM sys.tables t ORDER BY t.name"}],
                source="SERVER",
                server_id=att.server_id,
                include_inactive=True,
                lab_profile_code=code,
                lab_attestation=att,
                state_root_override=state_root,
            )

        # Direct Python route without registered profile_code fails closed
        with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_PROFILE_CODE_REQUIRED"):
            helper.execute_queries(
                [{"name": "tables_catalog", "sql": "SELECT t.name AS table_name FROM sys.tables t ORDER BY t.name"}],
                source="SERVER",
                server_id=att.server_id,
                include_inactive=True,
                lab_attestation=att,
                state_root_override=state_root,
            )

        # CLI route (main()) enforces the exact same sealed contract fail-closed (rejects subset/tampered queries before DB connect)
        monkeypatch.setattr(
            "sys.argv",
            [
                "sql_readonly_audit.py",
                "--source", "SERVER",
                "--server-id", att.server_id,
                "--include-inactive",
                "--queries-json", json.dumps(chk["queries"][:2]),
            ],
        )
        assert helper.main() == 2
        assert "LAB_QUERIES_NOT_SEALED" in capsys.readouterr().out

        monkeypatch.setattr(
            "sys.argv",
            [
                "sql_readonly_audit.py",
                "--source", "SERVER",
                "--server-id", att.server_id,
                "--include-inactive",
                "--queries-json", json.dumps([{**chk["queries"][0], "sql": "SELECT idcompra FROM dbo.compras"}]),
            ],
        )
        assert helper.main() == 2
        assert "LAB_METADATA_BUSINESS_TABLE_FORBIDDEN" in capsys.readouterr().out
    finally:
        sem_caps._SQL_LAB_METADATA_PROFILES.pop(code, None)


def test_canonical_catalog_and_operational_scope_guard(tmp_path: Path):
    """Pre-connect catalog guard reuses operational_scope and rejects operational/active/visible/prod servers."""
    att, _ = _make_attestation_and_canonical_auth(tmp_path)
    good_server = {
        "id": att.server_id,
        "name": "PRUEBAS SOFTRESTAURANT",
        "database": att.expected_database,
        "host": "10.10.0.5\\SOFTRESTAURANT",
        "username": "HRLectura",
        "active": False,
        "visible_en_operaciones": False,
    }
    lab_policy.assert_canonical_server_record_is_isolated_lab(good_server, att, operational_ids=set())

    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_ACTIVE_OPERATIONAL_SERVER_FORBIDDEN"):
        lab_policy.assert_canonical_server_record_is_isolated_lab({**good_server, "active": True}, att, operational_ids=set())
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_VISIBLE_IN_OPERATIONS_FORBIDDEN"):
        lab_policy.assert_canonical_server_record_is_isolated_lab({**good_server, "visible_en_operaciones": True}, att, operational_ids=set())
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_OPERATIONAL_UNIT_MAPPED_SERVER_FORBIDDEN"):
        lab_policy.assert_canonical_server_record_is_isolated_lab(good_server, att, operational_ids={att.server_id})
    with pytest.raises(lab_policy.LabMetadataPolicyError, match="LAB_CATALOG_LOGIN_MUST_BE_HRLECTURA"):
        lab_policy.assert_canonical_server_record_is_isolated_lab({**good_server, "username": "SCedarsa"}, att, operational_ids=set())


def test_shared_server_audit_backward_compatibility_preserved(monkeypatch):
    """Existing non-lab source='SERVER' audits remain 100% compatible."""
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "127.0.0.1")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")
    helper = _load_sql_audit_helper()

    shared_server = {
        "id": "a5ff0e25-f029-43db-b634-d4ac814c904f",
        "name": "SHARED_EXISTING_SERVER",
        "system_type": "SOFTRESTAURANT_PRO",
        "host": "10.20.0.1",
        "port": 1433,
        "database": "softrestaurant12",
        "username": "SCedarsa",
        "password": "in-memory-test-only",
        "active": True,
    }
    shared_check = {
        "type": "sql_readonly_audit",
        "source": "SERVER",
        "server_id": shared_server["id"],
        "queries": [{"name": "existing_readonly_check", "sql": "SELECT COUNT(1) AS n FROM dbo.almacen"}],
    }
    assert bridge.validate_check(shared_check, 0) == []

    class _SharedCursor:
        def __init__(self):
            self.description = [("n",)]

        def execute(self, sql):
            assert "almacen" in sql

        def fetchmany(self, n):
            return [(5,)]

    conn = MagicMock()
    conn.cursor.return_value = _SharedCursor()
    with patch("core.server_registry.get_server_connection_info_with_secrets", return_value=shared_server),          patch("core.secret_manager.is_encrypted_secret", return_value=False),          patch("core.sql_first.connection_factory.get_external_sql_connection", return_value=conn):
        res = helper.execute_queries(
            shared_check["queries"],
            source="SERVER",
            server_id=shared_server["id"],
            include_inactive=False,
        )
        assert res["status"] == "PASS"
        assert "lab_runtime_attestation" not in res
        assert res["evidence"][0]["rows"] == [[5]]
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()


def test_runtime_fail_closed_on_unknown_permissions_null_checks_and_incomplete_evidence(tmp_path: Path, monkeypatch):
    """Sealed runtime probe fails closed on unknown permissions, empty permissions, NULL role/isolation checks, and unknown roles."""
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "127.0.0.1")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")

    att, state_root = _make_attestation_and_canonical_auth(tmp_path)
    monkeypatch.setattr(lab_policy, "_default_worker_state_root", lambda: state_root)

    code = "LAB_SR_RUNTIME_FAIL_CLOSED_R3_TMP"
    sem_caps.register_sql_lab_metadata_profile(
        sem_caps.SqlLabMetadataProfile(
            profile_code=code,
            description="Hermetic runtime fail-closed test.",
            bounded_contexts=("INTEGRACIONES",),
            system_family="SOFTRESTAURANT",
            attestation=att,
            queries=lab_policy.SEALED_LAB_CATALOG_QUERIES,
        ),
        state_root=state_root,
    )
    helper = _load_sql_audit_helper()
    lab_server = {
        "id": att.server_id,
        "name": "PRUEBAS SOFTRESTAURANT",
        "system_type": "SOFTRESTAURANT_PRO",
        "host": "10.10.0.5\\SOFTRESTAURANT",
        "port": 50183,
        "database": att.expected_database,
        "username": "HRLectura",
        "password": "in-memory-test-only",
        "active": False,
        "visible_en_operaciones": False,
    }
    sealed_queries = [
        {
            "name": q["name"],
            "sql": q["sql"],
            "lab_profile_code": code,
            "lab_attestation_binding_sha256": att.binding_sha256,
        }
        for q in lab_policy.SEALED_LAB_CATALOG_QUERIES
    ]

    def _make_conn(id_row, perms, roles, *, perm_has_desc=True, role_has_desc=True):
        class _Cur:
            def __init__(self):
                self.description = None
                self._rows = []

            def execute(self, sql):
                if "IS_SRVROLEMEMBER" in sql:
                    self.description = [("server_name",)]
                    self._rows = [id_row] if id_row is not None else []
                elif "fn_my_permissions" in sql:
                    self.description = [("permission_name",)] if perm_has_desc else None
                    self._rows = [(p,) for p in perms]
                elif "sys.database_role_members" in sql and "USER_NAME()" in sql and len(sql) < 350:
                    self.description = [("role_name",)] if role_has_desc else None
                    self._rows = [(r,) for r in roles]
                else:
                    self.description = [("col",)]
                    self._rows = [("ok",)]

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def fetchall(self):
                return list(self._rows)

            def fetchmany(self, n):
                return self._rows[:n]

        c = MagicMock()
        c.cursor.side_effect = lambda: _Cur()
        return c

    good_row = (att.expected_server_name, att.expected_database, "HRLectura", "HRLectura", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    try:
        # Positive case
        good_conn = _make_conn(good_row, ["CONNECT", "SELECT", "VIEW DEFINITION"], ["db_datareader"])
        with patch("core.server_registry.get_server_connection_info_with_secrets", return_value=lab_server),              patch("core.secret_manager.is_encrypted_secret", return_value=False),              patch("core.sql_first.connection_factory.get_external_sql_connection", return_value=good_conn):
            res = helper.execute_queries(
                sealed_queries,
                source="SERVER",
                server_id=att.server_id,
                include_inactive=True,
                operational_server_ids_override=[],
                state_root_override=state_root,
            )
            assert res["status"] == "PASS"
            assert res["lab_runtime_attestation"]["least_privilege_verified"] is True
            assert res["lab_runtime_attestation"]["isolation_verified"] is True
            good_conn.rollback.assert_called_once()
            good_conn.close.assert_called_once()

        # Negative cases: unknown permissions, empty permissions, missing description, NULL checks, unknown DB role
        null_sysadmin_row = list(good_row)
        null_sysadmin_row[8] = None
        null_published_row = list(good_row)
        null_published_row[4] = None

        negatives = [
            (good_row, ["CONNECT", "SELECT", "UNMASK"], ["db_datareader"], True, True, "LAB_RUNTIME_UNKNOWN_OR_EXCESSIVE_DB_PERMISSION"),
            (good_row, ["CONNECT", "CUSTOM_UNKNOWN_PRIV"], ["db_datareader"], True, True, "LAB_RUNTIME_UNKNOWN_OR_EXCESSIVE_DB_PERMISSION"),
            (good_row, [], ["db_datareader"], True, True, "LAB_RUNTIME_PERMISSION_EVIDENCE_INCOMPLETE"),
            (good_row, ["SELECT"], ["db_datareader"], True, True, "LAB_RUNTIME_PERMISSION_EVIDENCE_INCOMPLETE"),
            (good_row, ["CONNECT", "SELECT"], ["db_datareader"], False, True, "LAB_RUNTIME_PERMISSION_EVIDENCE_INCOMPLETE"),
            (tuple(null_sysadmin_row), ["CONNECT", "SELECT"], ["db_datareader"], True, True, "LAB_RUNTIME_EVIDENCE_INCOMPLETE:is_sysadmin"),
            (tuple(null_published_row), ["CONNECT", "SELECT"], ["db_datareader"], True, True, "LAB_RUNTIME_EVIDENCE_INCOMPLETE:is_published"),
            (good_row, ["CONNECT", "SELECT"], ["custom_writer_role"], True, True, "LAB_RUNTIME_UNKNOWN_OR_EXCESSIVE_DB_ROLE"),
            (good_row, ["CONNECT", "SELECT"], ["db_datareader"], True, False, "LAB_RUNTIME_ROLE_EVIDENCE_INCOMPLETE"),
        ]
        for row_val, perms, roles, p_desc, r_desc, expected_err in negatives:
            bad_conn = _make_conn(row_val, perms, roles, perm_has_desc=p_desc, role_has_desc=r_desc)
            with patch("core.server_registry.get_server_connection_info_with_secrets", return_value=lab_server),                  patch("core.secret_manager.is_encrypted_secret", return_value=False),                  patch("core.sql_first.connection_factory.get_external_sql_connection", return_value=bad_conn):
                with pytest.raises(lab_policy.LabMetadataPolicyError, match=expected_err):
                    helper.execute_queries(
                        sealed_queries,
                        source="SERVER",
                        server_id=att.server_id,
                        include_inactive=True,
                        operational_server_ids_override=[],
                        state_root_override=state_root,
                    )
                bad_conn.close.assert_called_once()
    finally:
        sem_caps._SQL_LAB_METADATA_PROFILES.pop(code, None)


def test_mcp_submit_objective_docstring_parity():
    """MCP submit_objective_tool documents SQL_LAB_METADATA_PROFILE_AUDIT without adding new MCP tools."""
    tree = ast.parse(MCP_SERVER_FILE.read_text(encoding="utf-8"))
    submit_doc = ""
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "submit_objective_tool":
            submit_doc = ast.get_docstring(node) or ""
            break
    assert "SQL_READONLY_PROFILE_AUDIT" in submit_doc
    assert "SQL_LAB_METADATA_PROFILE_AUDIT" in submit_doc
