import pytest
from modules.worker_ingress import semantic_capabilities as caps

FORWARD = "backend/database/migrations/20260909_002_communications_queue_rbac.sql"
ROLLBACK = "backend/database/migrations/20260909_002_communications_queue_rbac_rollback.sql"
SERVER_REGISTRY = "backend/core/server_registry.py"
SERVER_ENTRY = "backend/server.py"
MIGRATION_EXPECTED = frozenset((FORWARD, ROLLBACK))
SERVER_EXPECTED = frozenset((SERVER_REGISTRY, SERVER_ENTRY))
EXPECTED = MIGRATION_EXPECTED | SERVER_EXPECTED


def test_gate5d_migration_ownership_is_exact_and_domain_bounded():
    assert caps._dev_context_owned_paths("CONEXIONES_COMUNICACIONES") == EXPECTED
    assert caps._G3_AUDIT_CONTEXT_PATHS["CONEXIONES_COMUNICACIONES"] == SERVER_EXPECTED
    for path in EXPECTED:
        assert caps._dev_validate_path(path, context="CONEXIONES_COMUNICACIONES") == path
    assert caps._dev_context_owned_paths("BOS.V1.QUALITY") == frozenset((
        "backend/server.py",
        "backend/tests_guardrails/test_no_hardcode_unidades.py",
    ))
    assert caps._G3_AUDIT_CONTEXT_PATHS["BOS.V1.QUALITY"] == frozenset((
        "backend/server.py",
        "backend/tests_guardrails/test_no_hardcode_unidades.py",
    ))


def test_other_domains_cannot_mutate_gate5d_migration_paths():
    for context in ("CATALOGO_AMPLIADO_NOTIFICATIONS", "WORKER_CONTROL_PLANE", "SEC_RBAC", "RH", "LOGISTICS"):
        for path in EXPECTED:
            with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
                caps._dev_validate_path(path, context=context)


def test_no_wildcard_or_neighboring_migration_path_is_owned():
    assert caps._dev_context_owned_paths("CONEXIONES_COMUNICACIONES") == EXPECTED
    catalog = {entry["code"]: entry for entry in caps.capability_catalog()}
    dev_cap = catalog["DEVELOPMENT_MUTATION_BOUNDED"]
    assert "backend/core/" not in dev_cap["allowed_path_roots"]
    assert "backend/database/migrations/" not in dev_cap["allowed_path_roots"]
    assert set(dev_cap["bounded_context_path_ownership"]["CONEXIONES_COMUNICACIONES"]) == EXPECTED
    for path in (
        "backend/database/migrations/20260909_002_other.sql",
        "backend/database/migrations/20260909_002_communications_queue_rbac_extra.sql",
        "backend/database/migrations/20260930_001_logistica_multimodal_foundation.sql",
        "backend/core/pool.py",
        "backend/core/server_registry.py.bak",
        "backend/server.py/extra.py",
    ):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context="CONEXIONES_COMUNICACIONES")
    for path in EXPECTED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, allowed_roots=caps._DEV_TEST_ROOTS, context="CONEXIONES_COMUNICACIONES")


def test_conexiones_comunicaciones_audit_exact_readonly_scope():
    builder = caps.resolve_capability("REPOSITORY_CONTRACT_AUDIT_BOUNDED").builder
    job = builder({
        "bounded_context": "CONEXIONES_COMUNICACIONES",
        "constraints": {
            "paths": [SERVER_REGISTRY, SERVER_ENTRY],
            "search_terms": ["visible_en_operaciones"],
            "max_results": 10,
        },
    })
    assert job["actions"] == []
    assert job["checks"][0]["type"] == "repository_contract_audit"
    assert job["checks"][0]["request"]["paths"] == [SERVER_REGISTRY, SERVER_ENTRY]
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_PATH_FORBIDDEN"):
        builder({
            "bounded_context": "CRM",
            "constraints": {
                "paths": [SERVER_ENTRY],
                "search_terms": ["visible_en_operaciones"],
                "max_results": 10,
            },
        })
