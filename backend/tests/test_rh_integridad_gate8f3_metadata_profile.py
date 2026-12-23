"""Gate 8F3 SQL metadata contract: pure AST, never opens SQL connections."""
import ast
from pathlib import Path

SOURCE=(Path(__file__).resolve().parents[2]/"backend/modules/worker_ingress/semantic_capabilities.py").read_text(encoding="utf-8")
TABLES=("RH_Integridad_Casos","RH_Integridad_CasoAsignaciones","RH_Integridad_CasoConflictos","RH_Integridad_CasoRevocaciones","RH_Integridad_CasoAccesoAuditoria")


def queries():
    tree=ast.parse(SOURCE)
    for node in ast.walk(tree):
        if not (isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=="SqlReadonlyProfile"):
            continue
        kw={item.arg:item.value for item in node.keywords}
        code=kw.get("profile_code")
        if not (isinstance(code,ast.Constant) and isinstance(code.value,str)):
            continue
        if code.value!="RH_INTEGRIDAD_DENUNCIAS_SCHEMA_METADATA":
            continue
        assert ast.literal_eval(kw["bounded_contexts"])==("RH",)
        return {item["name"]:item["sql"] for item in (ast.literal_eval(x) for x in kw["queries"].elts)}
    raise AssertionError("Missing RH profile")


def test_target_coverage_and_index_checks():
    q=queries()
    for key in ("rh_integridad_tables","rh_integridad_columns","rh_integridad_relationships",
                "rh_integridad_key_constraints","rh_integridad_indexes"):
        for name in TABLES:
            assert "'"+name+"'" in q[key]
    assert "DB_NAME()" in q["rh_integridad_identity"]
    assert "SUSER_SNAME()" in q["rh_integridad_identity"]


def test_read_only_queries_no_business_rows():
    q=queries()
    for key,sql in q.items():
        code=sql.upper()
        assert code.startswith("SELECT ")
        assert not any(word in code for word in ("INSERT INTO ","UPDATE ","DELETE FROM ","CREATE TABLE ","ALTER TABLE ","DROP TABLE ","EXEC "))
        assert "SYS." in code or key=="rh_integridad_identity"
        assert "TESTIMONIO" not in code and "NARRATIVA" not in code
