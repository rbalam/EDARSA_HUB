import pytest
from modules.worker_ingress import semantic_capabilities as caps

FORWARD = "backend/database/migrations/20260909_002_communications_queue_rbac.sql"
ROLLBACK = "backend/database/migrations/20260909_002_communications_queue_rbac_rollback.sql"
EXPECTED = frozenset((FORWARD, ROLLBACK))


def test_gate5d_migration_ownership_is_exact_and_domain_bounded():
    assert caps._dev_context_owned_paths("CONEXIONES_COMUNICACIONES") == EXPECTED
    for path in EXPECTED:
        assert caps._dev_validate_path(path, context="CONEXIONES_COMUNICACIONES") == path


def test_other_domains_cannot_mutate_gate5d_migration_paths():
    for context in ("CATALOGO_AMPLIADO_NOTIFICATIONS", "WORKER_CONTROL_PLANE", "SEC_RBAC", "RH", "LOGISTICS"):
        for path in EXPECTED:
            with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
                caps._dev_validate_path(path, context=context)


def test_no_wildcard_or_neighboring_migration_path_is_owned():
    assert caps._dev_context_owned_paths("CONEXIONES_COMUNICACIONES") == EXPECTED
    for path in (
        "backend/database/migrations/20260909_002_other.sql",
        "backend/database/migrations/20260909_002_communications_queue_rbac_extra.sql",
        "backend/database/migrations/20260930_001_logistica_multimodal_foundation.sql",
    ):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context="CONEXIONES_COMUNICACIONES")
