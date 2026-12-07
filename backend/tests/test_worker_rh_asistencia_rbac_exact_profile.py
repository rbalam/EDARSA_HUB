"""Perfil SQL sellado: solo RBAC exacto de validacion de asistencia, sin PII."""
from modules.worker_ingress.semantic_capabilities import (
    sql_readonly_profiles, _validate_readonly_sql_query,
)

def test_rh_asistencia_permission_profile_sealed_and_domain_limited():
    item = sql_readonly_profiles()["RH_ASISTENCIA_GERENCIA_RBAC_EXACT"]
    assert item.bounded_contexts == ("SEC_RBAC",)
    assert item.source == "EDARSAHUB"
    assert item.login_policy == "HRLectura"
    assert item.read_only is True
    assert len(item.queries) == 2
    for query in item.queries:
        assert _validate_readonly_sql_query(query) == query
        sql = query["sql"].upper()
        assert sql.startswith("SELECT ")
        assert "RECURSOS_HUMANOS" in sql
        assert "VALIDAR" in sql
        assert "EMAIL" not in sql
        assert "SELECT *" not in sql

def test_rh_asistencia_profile_proves_denials_and_role_aggregates():
    item = sql_readonly_profiles()["RH_ASISTENCIA_GERENCIA_RBAC_EXACT"]
    role_query = item.queries[1]["sql"]
    assert "DenegacionExplicita" in role_query
    assert "PermisoDirectoConcedido" in role_query
    assert "UsuariosAsignadosActivos" in role_query
    assert "Usuario_RolesAsignacion" in role_query
    assert "GROUP BY r.CodigoRol" in role_query
