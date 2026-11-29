import pytest
from modules.worker_ingress.semantic_capabilities import (
    sql_readonly_profiles, _validate_readonly_sql_query, SemanticCapabilityError,
)


def test_remote_catalog_is_sealed_and_restricted():
    profiles = sql_readonly_profiles()
    profile = profiles["SEC_RBAC_REMOTE_ACCESS_CATALOG"]
    assert profile.bounded_contexts == ("SEC_RBAC",)
    assert profile.read_only is True
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert len(profile.queries) == 3
    assert "SEC_RBAC_PERMISSION_MATRIX" in profiles
    for query in profile.queries:
        assert _validate_readonly_sql_query(query) == query
        sql = query["sql"].upper()
        assert sql.startswith("SELECT ")
        assert "USUARIO_CATALOGO" not in sql
        assert "USUARIO_ROLESASIGNACION" not in sql
        assert "SELECT *" not in sql
    assert "RestriccionSucursal" in profile.queries[2]["sql"]


@pytest.mark.parametrize("sql", ["DELETE FROM dbo.Usuario_Modulos", "SELECT 1; SELECT 2", "SELECT 1 -- x"])
def test_unsafe_sql_is_rejected(sql):
    with pytest.raises(SemanticCapabilityError):
        _validate_readonly_sql_query({"name": "invalid_query", "sql": sql})
