"""Regression tests for Nestor V1.0 SQL menu exact ownership (4 reversible scripts) and sealed HRLectura audit profile."""
import pytest
from modules.worker_ingress import semantic_capabilities as sc
from tools.mirror_sync import readonly_audit_profiles as rap


def test_nestor_menu_readonly_profile_is_sealed_and_isolated():
    code = "catalogo_ampliado_nestor_menu_v1"
    assert rap.is_allowed_readonly_audit_profile(code) is True
    checks = rap.build_readonly_audit_checks(code)
    assert len(checks) == 1
    combined = "\n".join(q["sql"] for q in checks[0]["queries"]).upper()
    assert "DBO.SISTEMA_MODULOS" in combined and "DBO.SISTEMA_MODULOSMENUS" in combined and "GOBIERNO.CATALOGO_AMPLIADO" in combined
    for forbidden in ("INSERT ", "UPDATE ", "DELETE ", "DROP ", "ALTER ", "EXEC ", "MERGE "):
        assert forbidden not in combined
    for ctx in ("CATALOGO_AMPLIADO_NOTIFICATIONS", "WORKER_CONTROL_PLANE"):
        built = sc.resolve_capability("SQL_READONLY_PROFILE_AUDIT").builder({
            "bounded_context": ctx, "mode": "READ_ONLY_SQL",
            "capability": "SQL_READONLY_PROFILE_AUDIT",
            "constraints": {"profile_code": "CATALOGO_AMPLIADO_NESTOR_MENU_V1"},
        })
        assert built["checks"][0]["profile_code"] == "CATALOGO_AMPLIADO_NESTOR_MENU_V1"
    with pytest.raises(sc.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        sc.resolve_capability("SQL_READONLY_PROFILE_AUDIT").builder({
            "bounded_context": "COMERCIAL_POS", "mode": "READ_ONLY_SQL",
            "capability": "SQL_READONLY_PROFILE_AUDIT",
            "constraints": {"profile_code": "CATALOGO_AMPLIADO_NESTOR_MENU_V1"},
        })


def test_catalogo_ampliado_exact_menu_sql_ownership_isolated():
    expected = frozenset({
        "backend/database/migrations/20261210_002_catalogo_ampliado_nestor_enterprise_menu.sql",
        "backend/database/migrations/20261210_002_catalogo_ampliado_nestor_enterprise_menu_rollback.sql",
        "backend/database/validation/20261210_002_catalogo_ampliado_nestor_enterprise_menu_validation.sql",
        "backend/database/rollback/20261210_002_catalogo_ampliado_nestor_enterprise_menu_rollback.sql",
    })
    assert sc._dev_context_owned_paths("CATALOGO_AMPLIADO_NOTIFICATIONS") == expected
    for p in expected:
        assert sc._dev_validate_path(p, context="CATALOGO_AMPLIADO_NOTIFICATIONS") == p
    with pytest.raises(sc.SemanticCapabilityError):
        sc._dev_validate_path("backend/database/migrations/unrelated_other.sql", context="CATALOGO_AMPLIADO_NOTIFICATIONS")
