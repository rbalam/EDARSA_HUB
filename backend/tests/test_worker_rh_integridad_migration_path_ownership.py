"""Gate8F1: RH migration ownership restricted to two exact Development paths.

Static contract tests: no SQL is created or executed by this gate.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "backend/modules/worker_ingress/semantic_capabilities.py"
FORWARD = "backend/database/migrations/20261128_002_rh_integridad_case_access.sql"
ROLLBACK = "backend/database/migrations/20261128_002_rh_integridad_case_access_rollback.sql"


def _ownership():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "_DEV_CONTEXT_PATH_OWNERSHIP":
                result = {}
                for k, v in zip(node.value.keys, node.value.values):
                    assert isinstance(k, ast.Constant) and isinstance(k.value, str)
                    assert isinstance(v, ast.Call) and isinstance(v.func, ast.Name)
                    assert v.func.id == "frozenset" and len(v.args) == 1
                    result[k.value] = frozenset(ast.literal_eval(v.args[0]))
                return result
    raise AssertionError("Canonical ownership registry missing")


def test_rh_exact_two_paths_only():
    owners = _ownership()
    assert owners["RH"] == frozenset({FORWARD, ROLLBACK})
    assert not any(path.startswith("backend/database/migrations/") for path in owners.get("WORKER_INGRESS", ()))


def test_no_global_migration_root_permission_or_sql_execution_added():
    src = SOURCE.read_text(encoding="utf-8")
    assert '"backend/database/migrations/"' not in src.split("_DEV_CONTEXT_PATH_OWNERSHIP", 1)[1].split("_DEV_SHA256_RE", 1)[0]
    assert "RH" not in src.split("_DEV_CONTEXT_PATH_OWNERSHIP", 1)[0].split("_G3_ROOTS", 1)[-1]
    assert not (ROOT / FORWARD).is_file() or (ROOT / FORWARD).suffix == ".sql"


def test_other_domains_do_not_inherit_rh_paths():
    owners = _ownership()
    for context, paths in owners.items():
        if context != "RH":
            assert FORWARD not in paths
            assert ROLLBACK not in paths
