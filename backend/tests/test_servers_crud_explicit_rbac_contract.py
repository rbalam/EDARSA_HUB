from pathlib import Path
import ast


SERVER = (
    Path(__file__).resolve().parents[1]
    / "server.py"
)

PERMISSIONS = {
    "create_server": "SERVIDORES_CREAR",
    "get_servers": "SERVIDORES_VER",
    "get_server": "SERVIDORES_VER",
    "update_server": "SERVIDORES_EDITAR",
    "delete_server": "SERVIDORES_ELIMINAR",
}


def _source():
    return SERVER.read_text(encoding="utf-8")


def _tree():
    return ast.parse(_source())


def _function(name):
    for node in ast.walk(_tree()):
        if (
            isinstance(
                node,
                (ast.FunctionDef, ast.AsyncFunctionDef),
            )
            and node.name == name
        ):
            return node

    raise AssertionError(name)


def _segment(name):
    text = _source()
    node = _function(name)

    segment = ast.get_source_segment(
        text,
        node,
    )

    assert segment is not None
    return segment


def test_servers_crud_usa_rbac_explicito():
    for name, permission in PERMISSIONS.items():
        assert (
            f'require_explicit_permission("{permission}")'
            in _segment(name)
        )


def test_no_role_hardcode_en_mutaciones():
    forbidden = (
        "current_user['role'] not in "
        "['SuperAdministrador', 'Administrador']"
    )

    for name in (
        "create_server",
        "update_server",
        "delete_server",
    ):
        assert forbidden not in _segment(name)


def test_get_server_conserva_scope_individual():
    source = _segment("get_server")

    assert (
        "await validate_server_access_unified("
        "current_user, server_id)"
        in source
    )


def test_listado_conserva_sql_first():
    source = _segment("get_servers")

    assert "prefer_sql=True" in source
    assert "allow_mongo_fallback=False" in source


def test_mutaciones_conservan_no_mongo():
    for name in (
        "create_server",
        "update_server",
        "delete_server",
    ):
        assert "sync_mongo=False" in _segment(name)


def test_update_delete_conservan_core_guard():
    update = _segment("update_server")
    delete = _segment("delete_server")

    assert 'existing.get("tipo_conexion") == "CORE"' in update
    assert "es_editable_ui" in update

    assert 'existing.get("tipo_conexion") == "CORE"' in delete
    assert "es_eliminable_ui" in delete


def test_bypass_test_local_eliminado_y_alta_desacoplada():
    source = _segment("create_server")

    assert "skip_connection_test" not in source
    assert "'127.0.0.1'" not in source
    assert "'localhost'" not in source
    assert "'0.0.0.0'" not in source
    assert "startswith('TEST_')" not in source
    assert "test_before_save" in source

def test_server_access_accepts_exact_branch_scope_without_global_bypass():
    source = _source()
    marker = "async def validate_server_access_unified"
    start = source.index(marker)
    fragment = source[start:start + 5000]

    assert "context.sucursales_por_server.get(server_key, [])" in fragment
    assert "if branch_scope:" in fragment
    assert "context.tiene_acceso_global = True" not in fragment


def test_api_connection_test_error_redaction_keeps_rbac_before_secret_lookup():
    src = (Path(__file__).resolve().parents[1] / "modules" / "api_connections" / "universal_test_routes.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    expected = {"execute_api_connection_test", "test_api_connection_secure", "test_api_connectivity_simple"}
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in expected:
            seen.add(node.name)
            code = ast.get_source_segment(src, node)
            assert '"error_message": str(e)' not in code
            assert '"sql_error": str(e)' not in code
            assert "response.text[:200]" not in code
            if "get_api_connection_with_secret(" in code:
                assert code.index("get_api_connection_access_result(") < code.index("get_api_connection_with_secret(")
    assert seen == expected
    assert 'Error obteniendo conexión con secreto: {e}' not in src
    assert 'Error obteniendo conexión RAW: {e}' not in src
