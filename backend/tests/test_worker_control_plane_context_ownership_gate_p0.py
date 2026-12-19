from __future__ import annotations

import pytest

from modules.worker_ingress import semantic_capabilities as caps


def test_cfdi_context_owns_exact_legacy_portal_paths():
    for path in (
        "backend/routes/portal_proveedores.py",
        "backend/routes/portal_proveedores_repository_sql.py",
    ):
        assert caps._dev_validate_path(path, context="COMUNICACIONES_CFDI") == path


def test_other_context_cannot_mutate_cfdi_portal_paths():
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "backend/routes/portal_proveedores.py",
            context="FINANZAS",
        )


def test_arbitrary_backend_routes_remain_forbidden_even_for_cfdi():
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "backend/routes/otro_modulo.py",
            context="COMUNICACIONES_CFDI",
        )


def test_context_ownership_does_not_expand_verification_test_roots():
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "backend/routes/portal_proveedores.py",
            allowed_roots=caps._DEV_TEST_ROOTS,
            context="COMUNICACIONES_CFDI",
        )


def test_capability_catalog_exposes_reviewed_context_ownership():
    catalog = {item["code"]: item for item in caps.capability_catalog()}
    ownership = catalog["DEVELOPMENT_MUTATION_BOUNDED"]["bounded_context_path_ownership"]
    assert ownership["COMUNICACIONES_CFDI"] == [
        "backend/routes/portal_proveedores.py",
        "backend/routes/portal_proveedores_repository_sql.py",
    ]


def test_worker_mcp_context_owns_exact_gate2b_test_path():
    path = "tools/tests/test_worker_mcp_gate2b.py"
    assert caps._dev_validate_path(path, context="WORKER_MCP") == path


def test_other_context_cannot_mutate_worker_mcp_gate2b_test_path():
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "tools/tests/test_worker_mcp_gate2b.py",
            context="COMUNICACIONES_CFDI",
        )
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "tools/tests/test_worker_mcp_gate2b.py",
            context="FINANZAS",
        )


def test_arbitrary_tools_tests_paths_remain_forbidden_even_for_worker_mcp():
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "tools/tests/test_worker_mcp_oauth_server_r1.py",
            context="WORKER_MCP",
        )
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "tools/tests/other_test.py",
            context="WORKER_MCP",
        )


def test_capability_catalog_exposes_worker_mcp_exact_ownership():
    catalog = {item["code"]: item for item in caps.capability_catalog()}
    ownership = catalog["DEVELOPMENT_MUTATION_BOUNDED"]["bounded_context_path_ownership"]
    assert ownership["WORKER_MCP"] == ["tools/tests/test_worker_mcp_gate2b.py"]


def test_comercial_pos_owns_only_two_exact_cajas_sql_migrations():
    expected = (
        "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia.sql",
        "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia_rollback.sql",
    )
    for path in expected:
        assert caps._dev_validate_path(path, context="COMERCIAL_POS") == path
    for forbidden in (
        "backend/database/migrations/20261128_002_comercial_pos_other.sql",
        "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia.sql.bak",
    ):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(forbidden, context="COMERCIAL_POS")
    for path in expected:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context="FINANZAS")
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, allowed_roots=caps._DEV_TEST_ROOTS, context="COMERCIAL_POS")
    catalog = {item["code"]: item for item in caps.capability_catalog()}
    ownership = catalog["DEVELOPMENT_MUTATION_BOUNDED"]["bounded_context_path_ownership"]
    assert ownership["COMERCIAL_POS"] == sorted(expected)
    assert "backend/database/migrations/" not in catalog["DEVELOPMENT_MUTATION_BOUNDED"]["allowed_path_roots"]


def test_finanzas_cxp_owns_only_exact_migrations_and_sync_job():
    expected = (
        "backend/database/migrations/20261027_001_finanzas_cxp_payment_idempotency_guard.sql",
        "backend/database/migrations/20261027_001_finanzas_cxp_payment_idempotency_guard_rollback.sql",
        "backend/core/scheduler/jobs/cxp_sync_job.py",
    )
    for path in expected:
        assert caps._dev_validate_path(path, context="FINANZAS_CXP") == path
        for other_context in ("FINANZAS", "COMERCIAL_POS", "RH", "WORKER_CONTROL_PLANE"):
            with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
                caps._dev_validate_path(path, context=other_context)
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, allowed_roots=caps._DEV_TEST_ROOTS, context="FINANZAS_CXP")
    for forbidden in (
        "backend/core/scheduler/jobs/inteligencia_comercial_sync_job.py",
        "backend/core/scheduler/scheduler_manager.py",
        "backend/core/scheduler/jobs/cxp_sync_job.py.bak",
        "backend/database/migrations/20261027_002_finanzas_cxp_other.sql",
        expected[0] + ".bak",
        "backend/database/migrations/20261128_002_rh_integridad_case_access.sql",
        "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia.sql",
    ):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(forbidden, context="FINANZAS_CXP")
    catalog = {item["code"]: item for item in caps.capability_catalog()}
    mutation = catalog["DEVELOPMENT_MUTATION_BOUNDED"]
    assert mutation["bounded_context_path_ownership"]["FINANZAS_CXP"] == sorted(expected)
    assert "backend/database/migrations/" not in mutation["allowed_path_roots"]
    assert "backend/core/" not in mutation["allowed_path_roots"]
    assert "backend/core/scheduler/" not in mutation["allowed_path_roots"]

def test_hospitality_owns_only_exact_existing_architecture_documents():
    expected = (
        "docs/hospitality/BLUEPRINT_EDARSAHUB_HOSPITALITY_V1.md",
        "docs/hospitality/architecture/EHAB_00_INDICE_MAESTRO.md",
    )
    for path in expected:
        assert caps._dev_validate_path(path, context="HOSPITALITY") == path
    catalog = {item["code"]: item for item in caps.capability_catalog()}
    ownership = catalog["DEVELOPMENT_MUTATION_BOUNDED"]["bounded_context_path_ownership"]
    assert ownership["HOSPITALITY"] == sorted(expected)


def test_other_contexts_cannot_mutate_hospitality_architecture_documents():
    for context in ("WORKER_INGRESS", "PRIMARY", "FINANZAS", "CRM", "COMERCIAL"):
        for path in (
            "docs/hospitality/architecture/EHAB_00_INDICE_MAESTRO.md",
            "docs/hospitality/BLUEPRINT_EDARSAHUB_HOSPITALITY_V1.md",
        ):
            with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
                caps._dev_validate_path(path, context=context)


def test_hospitality_ownership_does_not_allow_other_docs_or_test_roots():
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path("docs/hospitality/other.md", context="HOSPITALITY")
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "docs/hospitality/architecture/EHAB_00_INDICE_MAESTRO.md",
            allowed_roots=caps._DEV_TEST_ROOTS,
            context="HOSPITALITY",
        )

def test_inventarios_fisicos_owns_only_exact_legacy_scheduler_paths():
    expected = (
        "backend/core/inventory_analysis_core.py",
        "backend/core/scheduler/jobs/inventarios_detector_job.py",
    )
    for path in expected:
        assert caps._dev_validate_path(path, context="INVENTARIOS_FISICOS") == path
    catalog = {item["code"]: item for item in caps.capability_catalog()}
    ownership = catalog["DEVELOPMENT_MUTATION_BOUNDED"]["bounded_context_path_ownership"]
    assert ownership["INVENTARIOS_FISICOS"] == sorted(expected)


def test_other_contexts_cannot_mutate_inventarios_fisicos_scheduler_paths():
    for context in ("WORKER_CONTROL_PLANE", "INVENTARIOS", "COMPRAS", "FINANZAS"):
        for path in (
            "backend/core/inventory_analysis_core.py",
            "backend/core/scheduler/jobs/inventarios_detector_job.py",
        ):
            with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
                caps._dev_validate_path(path, context=context)


def test_inventarios_fisicos_ownership_does_not_expand_test_roots():
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
        caps._dev_validate_path(
            "backend/core/inventory_analysis_core.py",
            allowed_roots=caps._DEV_TEST_ROOTS,
            context="INVENTARIOS_FISICOS",
        )
