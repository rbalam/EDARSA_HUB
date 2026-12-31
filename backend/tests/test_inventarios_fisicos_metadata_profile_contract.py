"""Static contract verification: no runtime imports or SQL connections."""
import ast
import re
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[1] / "modules/worker_ingress/semantic_capabilities.py"


def _registered_call(registrar, key, value):
    tree = ast.parse(_SOURCE.read_text(encoding="utf-8"))
    matches = []
    for node in tree.body:
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            continue
        call = node.value
        if not isinstance(call.func, ast.Name) or call.func.id != registrar or len(call.args) != 1:
            continue
        inner = call.args[0]
        if not isinstance(inner, ast.Call):
            continue
        args = {kw.arg: kw.value for kw in inner.keywords}
        if isinstance(args.get(key), ast.Constant) and args[key].value == value:
            matches.append(args)
    assert len(matches) == 1
    return {k: ast.literal_eval(v) for k, v in matches[0].items()}


def test_cargos_metadata_profile_is_sealed_and_exact():
    profile = _registered_call("register_sql_readonly_profile", "profile_code", "INVENTARIOS_FISICOS_CARGOS_SCHEMA_METADATA")
    assert profile["bounded_contexts"] == ("INVENTARIOS_FISICOS",)
    assert profile["source"] == "EDARSAHUB"
    assert profile["login_policy"] == "HRLectura"
    assert profile["read_only"] is True
    expected = ["Workflow_Inventarios","Operativo_CargosResponsabilidad","Operativo_HistorialCargos","Operativo_ResponsabilidadEconomica","Tareas_Inventario"]
    queries = profile["queries"]
    assert len(queries) == 9
    assert len({q["name"] for q in queries}) == len(queries)
    for query in queries:
        sql = query["sql"]
        assert len(sql) <= 4000
        assert sql.startswith(("SELECT ", "WITH "))
        assert not re.search(r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXEC|EXECUTE|GRANT|REVOKE|DENY|INTO)\b", sql, re.I)
        assert not any(token in sql for token in (";", "--", "/*", "*/"))
        if sql.startswith("WITH "):
            targets = re.search(r"FROM \(VALUES (.*?)\) AS v\(table_name\)", sql).group(1)
            assert re.findall(r"'([^']+)'", targets) == expected
            assert "COUNT(*) OVER() AS total_rows" in sql
            assert all(ref.startswith("sys.") or ref == "target_tables" for ref in re.findall(r"\b(?:FROM|JOIN)\s+([a-zA-Z_][\w.]*)", sql, re.I))
        else:
            assert query["name"] == "inventarios_cargos_identity"
            assert not re.search(r"\b(?:FROM|JOIN)\b", sql, re.I)


def test_inventory_suite_uses_only_isolated_contracts():
    suite = _registered_call("register_pytest_certification_suite", "bounded_context", "INVENTARIOS_FISICOS")
    assert suite["isolation"] == "HERMETIC_READONLY"
    assert set(suite["paths"]) == set(["backend/tests/test_responsabilidad_calculo_actor_contract.py","backend/tests/test_inventarios_fisicos_sql_filter_failclosed.py","backend/tests/test_inventarios_fisicos_workflow_atomic_cycle.py","backend/tests/test_inventarios_fisicos_metadata_profile_contract.py"])
