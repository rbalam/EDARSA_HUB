import ast
from pathlib import Path


SERVER_PATH = Path(__file__).resolve().parents[1] / "server.py"


def _parse_server_functions():
    tree = ast.parse(SERVER_PATH.read_text(encoding="utf-8"))
    funcs = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.name] = node
    return tree, funcs


def test_http_inventory_analysis_endpoint_keeps_rbac_and_delegates_to_internal():
    _, funcs = _parse_server_functions()
    assert "generate_inventory_analysis" in funcs
    assert "_execute_canonical_inventory_analysis_internal" in funcs

    endpoint_fn = funcs["generate_inventory_analysis"]
    src = ast.get_source_segment(SERVER_PATH.read_text(encoding="utf-8"), endpoint_fn) or ""
    assert "Depends(get_current_user)" in src
    assert "resolve_authorized_unidad_scope" in src
    assert "validate_server_access_unified" in src
    assert "_execute_canonical_inventory_analysis_internal" in src


def test_internal_canonical_bridge_has_no_http_route_and_enforces_mpro_unit_scope():
    text = SERVER_PATH.read_text(encoding="utf-8")
    _, funcs = _parse_server_functions()
    internal_fn = funcs["_execute_canonical_inventory_analysis_internal"]

    assert not internal_fn.decorator_list

    src = ast.get_source_segment(text, internal_fn) or ""
    assert "MPRO_CANONICAL_UNIT_REQUIRED" in src
    assert "if access_context is not None:" in src
    assert "_inventory_analysis_internal_ref = _execute_canonical_inventory_analysis_internal" in text
