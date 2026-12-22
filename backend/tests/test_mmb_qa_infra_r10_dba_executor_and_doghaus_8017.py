"""Regression and contract tests for MMB-QA-INFRA-R10.

Covers:
- Sanitized QA config contract audit (no secrets/IPs exposed)
- DBA Infra Executor & Runtime Environment Routing decoupling (Preview vs Development)
- Pre-dispatch fail-closed rejection in Worker Ingress & Cross-Domain Handoff
- Stale semantic_capabilities auto-reload in worker_runtime_fingerprint
- Knowledge Loop / Repair Auto Loop preventive external-infrastructure taxonomy
- Exclusive DOGHAUS 8017 read-only SQL profile (strictly excluding 8018)
- API Connection Editor RBAC-safe empty-unit diagnostics and frontend state hygiene
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from modules.agent_harness import dba_infra_executor as dba_exec
from modules.agent_harness.sql_lab_metadata_policy import validate_readonly_sql
from modules.api_connections import assignment_repository as assign_repo
from modules.api_connections import routes as api_routes
from modules.worker_ingress import semantic_capabilities as sem_caps
from modules.worker_ingress import service as ingress_service
from core.rbac_sql.service import RBACSQLService
from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
from tools.mirror_sync import worker_repair_auto_loop as repair_loop
from tools.mirror_sync import worker_runtime_fingerprint as runtime_fp


def test_audit_qa_config_contract_sanitized_no_secrets_or_ips():
    env = {
        "EDARSA_ENV": "PREVIEW",
        "EDARSAHUB_SQL_HOST": "203.0.113.55",
        "EDARSAHUB_SQL_DATABASE": "EDARSAHUB",
        "EDARSAHUB_SQL_USER": "HRLectura",
        "EDARSAHUB_SQL_PASSWORD": "super-secret-password-never-leak",
    }
    audit = dba_exec.audit_qa_config_contract(env)
    serialized = json.dumps(audit, ensure_ascii=False)
    assert "203.0.113.55" not in serialized
    assert "super-secret-password-never-leak" not in serialized
    assert audit["runtime_environment"] == "preview"
    assert audit["contracts"]["EDARSA_ENV"] == "CONFIGURED"
    assert audit["contracts"]["EDARSAHUB_ENV"] == "MISSING"
    assert audit["contracts"]["EDARSAHUB_SQL_HOST"] == "INVALID"
    assert audit["contracts"]["EDARSAHUB_DEV_REGISTRY_HOST"] == "MISSING"
    assert audit["contracts"]["EDARSAHUB_PRODUCTION_SQL_HOST"] == "MISSING"
    assert audit["shared_production_risk"] is True
    assert audit["production_touched"] is False


def test_audit_qa_config_contract_detects_env_and_prod_conflicts():
    env = {
        "EDARSAHUB_ENV": "development",
        "EDARSA_ENV": "preview",
        "EDARSAHUB_SQL_HOST": "10.0.0.4",
        "EDARSAHUB_DEV_REGISTRY_HOST": "10.0.0.4",
        "EDARSAHUB_PRODUCTION_SQL_HOST": "10.0.0.4",
        "EDARSAHUB_DBA_REGISTRY_HOST": "10.0.0.4",
        "EDARSAHUB_DBA_REGISTRY_HOST_FILE": "/run/secrets/edarsahub_dba_registry_host",
    }
    audit = dba_exec.audit_qa_config_contract(env)
    assert audit["runtime_environment"] == "CONFLICT"
    assert audit["contracts"]["EDARSAHUB_ENV"] == "CONFLICT"
    assert audit["contracts"]["EDARSA_ENV"] == "CONFLICT"
    assert audit["contracts"]["EDARSAHUB_PRODUCTION_SQL_HOST"] == "CONFLICT"
    assert audit["contracts"]["EDARSAHUB_DBA_REGISTRY_HOST"] == "CONFLICT"
    assert audit["contracts"]["EDARSAHUB_DBA_REGISTRY_HOST_FILE"] == "CONFLICT"


def test_dba_private_route_profile_rejected_in_preview_and_allowed_in_isolated_dev():
    preview_env = {
        "EDARSA_ENV": "PREVIEW",
        "EDARSAHUB_SQL_HOST": "203.0.113.10",
        "EDARSAHUB_SQL_DATABASE": "EDARSAHUB",
        "EDARSAHUB_SQL_USER": "HRLectura",
    }
    res_preview = dba_exec.evaluate_sql_profile_executor_compatibility(
        "DBA_INFRA_QA_PRIVATE_ROUTE_V1",
        bounded_context="DBA_INFRA",
        env=preview_env,
    )
    assert res_preview["compatible"] is False
    assert res_preview["blocker_code"] == "ENVIRONMENT_MISMATCH"
    assert res_preview["raw_error_code"] == "QA_REGISTRY_PREVIEW_NOT_DEVELOPMENT"
    assert res_preview["diagnostic"]["code_repair_forbidden"] is True
    assert res_preview["diagnostic"]["automatic_action_possible"] is False

    dev_env = {
        "EDARSAHUB_ENV": "development",
        "EDARSAHUB_SQL_HOST": "10.0.0.4",
        "EDARSAHUB_DBA_REGISTRY_HOST": "10.0.0.4",
        "EDARSAHUB_DEV_REGISTRY_HOST": "10.0.0.4",
        "EDARSAHUB_PRODUCTION_SQL_HOST": "10.0.0.9",
        "EDARSAHUB_SQL_DATABASE": "EDARSAHUB",
        "EDARSAHUB_SQL_USER": "HRLectura",
    }
    res_dev = dba_exec.evaluate_sql_profile_executor_compatibility(
        "DBA_INFRA_QA_PRIVATE_ROUTE_V1",
        bounded_context="DBA_INFRA",
        env=dev_env,
    )
    assert res_dev["compatible"] is True
    assert res_dev["blocker_code"] is None


def test_server_registry_qa_profile_requires_private_route_and_distinct_prod_ref():
    preview_public = {
        "EDARSA_ENV": "PREVIEW",
        "EDARSAHUB_SQL_HOST": "203.0.113.10",
        "EDARSAHUB_SQL_DATABASE": "EDARSAHUB",
        "EDARSAHUB_SQL_USER": "HRLectura",
    }
    blocked = dba_exec.evaluate_sql_profile_executor_compatibility(
        "SERVER_REGISTRY_EDARSAHUB_QA_V1",
        bounded_context="SERVER_REGISTRY",
        env=preview_public,
    )
    assert blocked["compatible"] is False
    assert blocked["blocker_code"] == "PRIVATE_ROUTE_NOT_PROVISIONED"

    isolated_preview = {
        "EDARSA_ENV": "preview",
        "EDARSAHUB_SQL_HOST": "10.0.0.4",
        "EDARSAHUB_DEV_REGISTRY_HOST": "10.0.0.4",
        "EDARSAHUB_PRODUCTION_SQL_HOST": "10.0.0.8",
        "EDARSAHUB_SQL_DATABASE": "EDARSAHUB",
        "EDARSAHUB_SQL_USER": "HRLectura",
    }
    allowed = dba_exec.evaluate_sql_profile_executor_compatibility(
        "SERVER_REGISTRY_EDARSAHUB_QA_V1",
        bounded_context="SERVER_REGISTRY",
        env=isolated_preview,
    )
    assert allowed["compatible"] is True


def test_lab_qa_schema_profile_blocked_without_attestation(tmp_path):
    res = dba_exec.evaluate_sql_profile_executor_compatibility(
        "LAB_EDARSAHUB_QA_SCHEMA_METADATA_V1",
        bounded_context="DBA_INFRA",
        env={"EDARSAHUB_ENV": "development", "EDARSAHUB_SQL_USER": "HRLectura"},
        state_root=tmp_path,
    )
    assert res["compatible"] is False
    assert res["blocker_code"] == "QA_DATABASE_UNVERIFIED"
    assert res["raw_error_code"] == "LAB_ATTESTATION_MISSING"


def test_worker_ingress_preflight_blocks_incompatible_qa_profile_before_publish(monkeypatch):
    monkeypatch.setattr(
        ingress_service,
        "_requester_from_authenticated_user",
        lambda user, project="EDARSAHUB": {
            "email": "ricardo@edarsa.com.mx",
            "project": project,
            "chat": "test",
            "source": "test",
        },
    )
    monkeypatch.setattr(
        dba_exec,
        "evaluate_sql_profile_executor_compatibility",
        lambda *args, **kwargs: {
            "compatible": False,
            "gated": True,
            "blocker_code": "ENVIRONMENT_MISMATCH",
            "diagnostic": dba_exec.build_infrastructure_blocker_diagnostic("QA_REGISTRY_PREVIEW_NOT_DEVELOPMENT"),
        },
    )
    pf = ingress_service.preflight_semantic_objective(
        {
            "objective": "Validar ruta QA privada DBA Infra",
            "bounded_context": "DBA_INFRA",
            "mode": "READ_ONLY_SQL",
            "capability": "SQL_READONLY_PROFILE_AUDIT",
            "constraints": {"profile_code": "DBA_INFRA_QA_PRIVATE_ROUTE_V1"},
        },
        current_user={"email": "ricardo@edarsa.com.mx"},
    )
    assert pf["ok"] is False
    assert pf["status"] == "PREFLIGHT_REJECTED"
    assert pf["error_code"] == "ENVIRONMENT_MISMATCH"
    assert pf["classification"] == "INFRASTRUCTURE_DEPENDENCY_BLOCKED"
    assert pf["infrastructure_diagnostic"]["code_repair_forbidden"] is True


def test_handoff_resolution_surfaces_executor_incompatibility(monkeypatch):
    monkeypatch.setattr(
        dba_exec,
        "evaluate_sql_profile_executor_compatibility",
        lambda profile_code, **kwargs: {
            "compatible": False,
            "gated": True,
            "blocker_code": "PRIVATE_ROUTE_NOT_PROVISIONED",
            "diagnostic": dba_exec.build_infrastructure_blocker_diagnostic(
                "QA_REGISTRY_SOURCE_ADDRESS_NOT_PRIVATE",
                profile_code=profile_code,
            ),
        },
    )
    res = handoff_mod.resolve_compatible_capabilities(
        target_domain="DBA_INFRA",
        handoff_mode="READ_ONLY",
        requested_capability="SQL_READONLY_PROFILE_AUDIT",
        requested_constraints={"profile_code": "SERVER_REGISTRY_EDARSAHUB_QA_V1"},
    )
    assert res["compatible"] is True
    assert res["executable"] is False
    assert res["exception_code"] == "PRIVATE_ROUTE_NOT_PROVISIONED"
    assert res["resolution_source"] == "DBA_INFRA_EXECUTOR_ROUTING"
    assert res["infrastructure_diagnostic"]["code_repair_forbidden"] is True


@pytest.mark.parametrize("raw_code,expected_class", [
    ("QA_REGISTRY_PREVIEW_NOT_DEVELOPMENT", "ENVIRONMENT_MISMATCH"),
    ("DBA_INFRA_DEV_EXECUTOR_UNAVAILABLE", "EXECUTOR_UNAVAILABLE"),
    ("QA_REGISTRY_SOURCE_ADDRESS_NOT_PRIVATE", "PRIVATE_ROUTE_NOT_PROVISIONED"),
    ("QA_REGISTRY_NO_UNIQUE_TECHNICAL_RECORD", "QA_DATABASE_UNVERIFIED"),
    ("SQL_READONLY_REQUIRES_HRLECTURA_LOGIN", "SQL_PERMISSION_MISSING"),
    ("ISOLATED_DEV_SQL_INSTANCE_PROVISIONING_REQUIRED", "INFRASTRUCTURE_OWNER_REQUIRED"),
    ("HANDOFF_CAPABILITY_INCOMPATIBLE", "CAPABILITY_NOT_AVAILABLE"),
])
def test_knowledge_loop_taxonomy_classifies_preventive_infra_blockers(raw_code, expected_class):
    verdict = repair_loop.classify_failure_taxonomy(
        status="BLOCKED",
        error_code=raw_code,
        blockers=[raw_code],
        causal_evidence={"source": "unit-test"},
    )
    assert verdict["failure_class"] == expected_class
    assert verdict["recoverable_automatically"] is False
    assert verdict["human_approval_required"] is True
    assert verdict["auto_repair_allowed"] is False
    assert verdict["max_attempts"] == 0
    assert verdict["code_repair_forbidden"] is True
    assert verdict["infrastructure_diagnostic"]["code"] == expected_class
    assert verdict["infrastructure_diagnostic"]["unblock_criteria"]


def test_doghaus_8017_exclusive_readonly_profile_excludes_8018_and_secrets():
    profiles = sem_caps.sql_readonly_profiles()
    assert "DOGHAUS_8017_CATALOG_READONLY_V1" in profiles
    profile = profiles["DOGHAUS_8017_CATALOG_READONLY_V1"]
    assert "DOGHAUS" in profile.bounded_contexts
    assert len(profile.queries) == 2
    for q in profile.queries:
        sql = validate_readonly_sql(q["sql"])
        low = sql.lower()
        assert "db_name() = 'edarsahub'" in low
        assert "suser_sname() = 'hrlectura'" in low
        assert "user_name() = 'hrlectura'" in low
        assert "password" not in low
        assert "select *" not in low
    conn_sql = profile.queries[0]["sql"].lower()
    assert "8017" in conn_sql
    assert "not like '%:8018%'" in conn_sql
    assert "<> 8018" in conn_sql
    assert "not like '%backoffice%'" in conn_sql


def test_api_business_units_meta_is_rbac_safe(monkeypatch):
    server_id = "11111111-2222-3333-4444-555555555555"
    unit_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    monkeypatch.setattr(api_routes, "_resolve_verified_usuario_id", lambda _: 12)
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", lambda uid: False)
    monkeypatch.setattr(RBACSQLService, "get_unidades", lambda uid: [])

    # Case 1: no active linked units in catalog at all
    monkeypatch.setattr(assign_repo, "fetch_all_dict_readonly", lambda sql, params: [])
    units, meta = api_routes._authorized_api_units_with_meta({}, server_id)
    assert units == []
    assert meta == {
        "has_linked_active_units": False,
        "authorized_count": 0,
        "empty_reason": "NO_LINKED_ACTIVE_UNITS_IN_CATALOG",
    }

    # Case 2: active unit exists in catalog, but user lacks RBAC scope (no unit IDs/names leaked in meta!)
    monkeypatch.setattr(
        assign_repo,
        "fetch_all_dict_readonly",
        lambda sql, params: [{"id": unit_id, "codigo": "SECRET_UNIT", "nombre": "Secret Unit"}],
    )
    units2, meta2 = api_routes._authorized_api_units_with_meta({}, server_id)
    assert units2 == []
    assert meta2 == {
        "has_linked_active_units": True,
        "authorized_count": 0,
        "empty_reason": "NO_AUTHORIZED_UNITS_FOR_SESSION",
    }
    assert "SECRET_UNIT" not in json.dumps(meta2)


def test_servidores_frontend_api_editor_hygiene_and_no_doghaus_hardcode():
    root = Path(__file__).resolve().parents[2]
    ui = (root / "frontend/src/pages/Servidores.js").read_text(encoding="utf-8")
    assert "Promise.allSettled([" in ui
    assert "NO_LINKED_ACTIVE_UNITS_IN_CATALOG" in ui
    assert "NO_AUTHORIZED_UNITS_FOR_SESSION" in ui
    assert "savingApiAssignment" in ui
    assert "existing?.rol_conexion || 'VENTAS_DIA_API_LOCAL'" in ui
    assert "DOGHAUS" not in ui.upper()


def test_load_semantic_capability_catalog_module_tracks_file_signature():
    mod = runtime_fp.load_semantic_capability_catalog_module()
    assert hasattr(mod, "_edarsahub_catalog_file_sig")
    assert "DOGHAUS_8017_CATALOG_READONLY_V1" in mod.sql_readonly_profiles()
