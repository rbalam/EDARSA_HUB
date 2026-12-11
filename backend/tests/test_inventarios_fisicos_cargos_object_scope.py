"""Object-level cargo scope contract. No runtime imports, SQL or network."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[1] / "modules/fase2_operativo"
_ACCESS = _ROOT / "access.py"
_ROUTES = _ROOT / "routes/cargos_routes.py"


class Denied(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code


def _function(path, name):
    return next(n for n in ast.parse(path.read_text(encoding="utf-8")).body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def _run(units, workflow, record, *, denied=False, topology=None, email="test@example.invalid"):
    method = _function(_ACCESS, "require_cargo_workflow_scope")
    imports = [n for n in method.body if isinstance(n, ast.ImportFrom)]
    assert len(imports) == 1 and imports[0].names[0].name == "resolve_authorized_unidad_scope"
    method.body.remove(imports[0])
    calls = []

    async def resolve(user, permission, pk):
        calls.append((user, permission, pk))
        unit = next(u for u in units if u["unidad_negocio_pk"] == pk)
        return SimpleNamespace(access_denied=denied, unidad_pk=pk, server_id=unit["server_id"],
                               unidad_codigo=unit["codigo"], unidad_nombre=unit["nombre"],
                               active_units_on_server=len(units) if topology is None else topology)

    ns = {"HTTPException": Denied,
          "UnidadesService": SimpleNamespace(get_all=lambda force_refresh: units),
          "resolve_sql_usuario_id": lambda user: 17 if user.get("email") else None,
          "resolve_authorized_unidad_scope": resolve}
    for name in ("_normalize", "_normalize_key"):
        fn = _function(_ACCESS, name)
        ns["Any"] = object
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(_ACCESS), "exec"), ns)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(_ACCESS), "exec"), ns)
    scope = asyncio.run(ns[method.name]({"email": email, "id": "untrusted-legacy"},
                                        "CARGOS_APLICAR", workflow, record))
    return scope, calls


UNITS = [{"unidad_negocio_pk": "A", "server_id": "S", "codigo": "A", "nombre": "Sucursal A"},
         {"unidad_negocio_pk": "B", "server_id": "S", "codigo": "B", "nombre": "Sucursal B"}]
WORKFLOW = {"server_id": "S", "sucursal_id": "A"}


def test_exact_branch_and_functional_permission():
    scope, calls = _run(UNITS, WORKFLOW, {"sucursal_id": "Sucursal A"})
    assert scope.unidad_pk == "A"
    assert calls == [({"_sql_usuario_id": 17}, "CARGOS_APLICAR", "A")]


@pytest.mark.parametrize("record", [{"sucursal_id": "B"}, {"sucursal_id": ""}, {"sucursal_id": "A", "server_id": "OTHER"}, None])
def test_cross_branch_or_incomplete_record_denied(record):
    with pytest.raises(Denied) as error:
        _run(UNITS, WORKFLOW, record)
    assert error.value.status_code == 403


def test_shared_server_ambiguity_denied():
    ambiguous = [UNITS[0], dict(UNITS[1], codigo="A")]
    with pytest.raises(Denied):
        _run(ambiguous, WORKFLOW, {"sucursal_id": "A"})


@pytest.mark.parametrize("kwargs", [{"denied": True}, {"topology": 3}, {"email": ""}])
def test_denied_permission_stale_topology_or_identity(kwargs):
    with pytest.raises(Denied):
        _run(UNITS, WORKFLOW, {"sucursal_id": "A"}, **kwargs)


@pytest.mark.parametrize("name,permission", [
    ("crear_propuesta_cargo", "CARGOS_CREAR"),
    ("evaluar_elegibilidad", "CARGOS_VER"),
    ("obtener_cargo", "CARGOS_VER"),
    ("obtener_log_cargo", "CARGOS_VER"),
    ("autorizar_cargo", "CARGOS_AUTORIZAR"),
    ("aplicar_cargo", "CARGOS_APLICAR"),
    ("rechazar_cargo", "CARGOS_RECHAZAR"),
    ("revertir_cargo", "CARGOS_REVERTIR"),
    ("cancelar_cargo", "CARGOS_CANCELAR"),
])
def test_object_routes_require_scope_before_service(name, permission):
    method = _function(_ROUTES, name)
    first = method.body[1]
    assert isinstance(first, ast.Expr) and isinstance(first.value, ast.Await)
    call = first.value.value
    assert call.func.id == "_require_cargo_object_scope"
    assert call.args[2].value == permission
    assert "require_explicit_permission" in ast.unparse(method.args)
