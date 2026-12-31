import json
import subprocess

import pytest

from tools.mirror_sync import impact_analysis as IA
from tools.mirror_sync import regression_gate as RG
from tools.mirror_sync import static_lint_check as SL
from tools.mirror_sync import universal_job_bridge as B
from tools.mirror_sync import repository_contract_audit as RCA
from modules.worker_console import convergence as CV

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
       "PATH": "/usr/bin:/bin", "HOME": "/tmp"}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=ENV).stdout.strip()


@pytest.fixture()
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "backend/modules/alpha").mkdir(parents=True)
    (tmp_path / "backend/modules/beta").mkdir(parents=True)
    (tmp_path / "frontend/src/pages").mkdir(parents=True)
    (tmp_path / "backend/tests").mkdir(parents=True)
    (tmp_path / "backend/modules/alpha/repo.py").write_text("import os\nSQL = 'SELECT * FROM dbo.Sistema_EmpresasServidores'\nprint(undefined_old)\n")
    (tmp_path / "backend/modules/alpha/routes.py").write_text("from fastapi import APIRouter\nrouter = APIRouter(prefix='/alpha')\n@router.get('/units/{x}')\ndef u(x):\n    return x\n")
    (tmp_path / "backend/modules/beta/kpis.py").write_text("Q = 'SELECT 1 FROM Sistema_EmpresasServidores'\n")
    (tmp_path / "frontend/src/pages/Tablero.js").write_text("api.get(`/alpha/units/${id}`)\n")
    (tmp_path / "backend/tests/test_repo_alpha.py").write_text("from modules.alpha.repo import SQL\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def test_static_lint_separates_new_from_preexisting(repo):
    if not SL._tool("EDARSAHUB_RUFF_BIN", "ruff", "/opt/plugins-venv/bin/ruff"):
        pytest.skip("ruff no disponible")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "backend/modules/alpha/repo.py").write_text("import os\nSQL = 'x'\nprint(undefined_old)\nprint(undefined_new)\n")
    _git(repo, "commit", "-qam", "change")
    res = SL.run(repo, base, None)
    assert res["status"] == "FAIL" and res["tool_status"]["ruff"] == "EXECUTED"
    assert [e["message"] for e in res["new_errors"]] == ["Undefined name `undefined_new`"]
    assert {e["code"] for e in res["preexisting_errors"]} == {"F401", "F821"}


def test_static_lint_passes_when_only_preexisting(repo):
    if not SL._tool("EDARSAHUB_RUFF_BIN", "ruff", "/opt/plugins-venv/bin/ruff"):
        pytest.skip("ruff no disponible")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "backend/modules/alpha/repo.py").write_text("import os\nSQL = 'y'\nprint(undefined_old)\n")
    _git(repo, "commit", "-qam", "change")
    res = SL.run(repo, base, None)
    assert res["status"] == "PASS" and res["summary"]["new"] == 0 and res["summary"]["preexisting"] == 2


def test_static_lint_unavailable_tool_is_not_a_pass(repo, monkeypatch):
    monkeypatch.setattr(SL, "_tool", lambda *a: None)
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "backend/modules/alpha/repo.py").write_text("x = 1\n")
    _git(repo, "commit", "-qam", "change")
    res = SL.run(repo, base, None)
    assert res["status"] == "FAIL" and res["summary"]["unavailable_tools"] == ["ruff"]


def test_impact_analysis_finds_table_endpoint_and_import_consumers(repo):
    res = IA.analyze(repo, ["backend/modules/alpha/repo.py", "backend/modules/alpha/routes.py"])
    matrix = res["consumer_matrix"]
    assert "TABLA:Sistema_EmpresasServidores" in matrix["BETA"]["reasons"]
    assert "ENDPOINT:/alpha/units" in matrix["FRONTEND:TABLERO"]["reasons"]
    assert res["suggested_regression_tests"] == ["backend/tests/test_repo_alpha.py"]
    assert set(res["functional_validation_required"]) == {"BETA", "FRONTEND:TABLERO"}


def test_regression_gate_never_confuses_build_with_functional_certification():
    checks = [{"type": "py_compile", "status": "PASS"}, {"type": "frontend_build", "status": "PASS"},
              {"type": "impact_analysis", "status": "PASS", "impact_evidence": {"functional_validation_required": ["COMERCIAL_V2"]}}]
    gate = RG.build_regression_gate(checks, ["py_compile", "frontend_build", "impact_analysis"])
    assert gate["functional_certification"] == "FUNCIONALIDAD_NO_VALIDADA"
    assert gate["positive_functional_certification_allowed"] is False
    assert gate["consumer_domains_requiring_validation"] == ["COMERCIAL_V2"]


def test_regression_gate_flags_new_lint_and_not_executed():
    lint = {"type": "static_lint", "status": "PASS", "lint_evidence": {"summary": {"new": 1, "preexisting": 3}}}
    assert RG.build_regression_gate([lint], ["static_lint"])["functional_certification"] == "REGRESION_NUEVA_SIN_RESOLVER"
    gate = RG.build_regression_gate([{"type": "py_compile", "status": "PASS"}], ["py_compile", "pytest"])
    assert gate["functional_certification"] == "PRUEBAS_NO_EJECUTADAS" and gate["checks_not_executed"] == ["pytest"]


def test_bridge_accepts_new_checks_and_rejects_unsafe_fields():
    assert B.validate_check({"type": "static_lint"}, 0) == []
    assert B.validate_check({"type": "impact_analysis", "paths": ["backend/modules/x.py"]}, 0) == []
    assert B.validate_check({"type": "static_lint", "paths": ["../etc/passwd"]}, 0) == ["CHECK_0_INVALID_PATHS"]
    assert B.validate_check({"type": "impact_analysis", "command": "rm -rf /"}, 0) == ["CHECK_0_UNSUPPORTED_FIELDS"]
    assert "static_lint" in B.READ_ONLY_CHECKS and "impact_analysis" in B.READ_ONLY_CHECKS


def test_repository_inspection_git_history_is_bounded_and_metadata_only(repo):
    cfg = RCA.validate_request({"paths": ["backend"], "git_history": {"max_commits": 5}})
    assert cfg["git_history"] == {"max_commits": 5} and cfg["search_terms"] == []
    with pytest.raises(ValueError):
        RCA.validate_request({"paths": ["backend"], "git_history": {"max_commits": 500}})
    with pytest.raises(ValueError):
        RCA.validate_request({"paths": ["backend"], "git_history": {"max_commits": 5, "format": "%B"}})
    history = RCA.git_history_readonly(repo, ["backend"], 5)
    assert history[0]["subject"] == "base" and set(history[0]) == {"sha", "author_email", "date", "subject", "files"}


def test_convergence_classifies_platform_vs_unreviewed_and_never_publishes():
    assert CV.classify_paths([".emergent/system_deps.txt"]) == "SOLO_PLATAFORMA"
    assert CV.classify_paths([".emergent/system_deps.txt", "backend/server.py"]) == "NO_REVISADO"
    local = [{"classification": "SOLO_PLATAFORMA"}]
    assert CV.verdict(local, 0, "NINGUNO", {"state": "LIBRE"}) == "DESVIACION_PLATAFORMA"
    assert CV.verdict([], 0, "NO_REVISADO", {"state": "LIBRE"}) == "DESVIACION_NO_REVISADA"
    assert CV.verdict([], 0, "NINGUNO", {"state": "ABANDONADO_CANDIDATO"}) == "BLOQUEO_ABANDONADO"
    assert CV.verdict([], 0, "NINGUNO", {"state": "LIBRE"}) == "ALINEADO"


def test_convergence_lock_state(tmp_path):
    lock = tmp_path / "index.lock"
    assert CV.lock_state(lock)["state"] == "LIBRE"
    lock.write_text("")
    assert CV.lock_state(lock)["state"] == "ACTIVO"
    import os
    import time
    os.utime(lock, (time.time() - 900, time.time() - 900))
    st = CV.lock_state(lock)
    assert st["state"] == "ABANDONADO_CANDIDATO" and "nunca borrar" in st["action"]
    assert json.dumps(st)


def test_impact_analysis_ignores_documentation_mentions(repo):
    (repo / "memory").mkdir()
    (repo / "memory/NOTA.md").write_text("Se cambió dbo.Sistema_EmpresasServidores y /alpha/units")
    res = IA.analyze(repo, ["memory/NOTA.md"])
    assert res["consumer_matrix"] == {} and res["shared_contracts"] == []


from tools.mirror_sync import consumer_regression_tests as CRT


def test_mandatory_checks_are_added_only_to_code_changes_without_duplicates():
    out = RG.augment_mandatory_checks([{"type": "py_compile", "paths": ["a.py"]}, {"type": "frontend_build"}, {"type": "git_diff_check"}], ["backend/a.py"])
    assert [c["type"] for c in out] == ["py_compile", "static_lint", "impact_analysis", "consumer_regression_tests", "frontend_build", "git_diff_check"]
    assert all(c.get("auto_added") for c in out[1:4])
    assert RG.augment_mandatory_checks([{"type": "git_diff_check"}], ["memory/NOTA.md"]) == [{"type": "git_diff_check"}]
    kept = RG.augment_mandatory_checks([{"type": "static_lint", "paths": ["x.py"]}, {"type": "impact_analysis"}, {"type": "consumer_regression_tests", "paths": []}], ["x.py"])
    assert len(kept) == 3 and not any(c.get("auto_added") for c in kept)


def test_consumer_paths_come_from_impact_and_skip_tests_already_requested():
    results = [{"type": "impact_analysis", "impact_evidence": {"suggested_regression_tests": ["backend/tests/test_a.py", "backend/tests/test_b.py"]}}]
    requested = [{"type": "pytest", "paths": ["backend/tests/test_a.py"]}]
    filled = RG.fill_consumer_test_paths({"type": "consumer_regression_tests"}, results, requested)
    assert filled["paths"] == ["backend/tests/test_b.py"]
    assert RG.fill_consumer_test_paths({"type": "pytest", "paths": ["x"]}, results, requested) == {"type": "pytest", "paths": ["x"]}


def _consumer_repo(tmp_path):
    (tmp_path / "backend/tests").mkdir(parents=True)
    (tmp_path / "backend/calc.py").write_text("def total():\n    return 10\n")
    (tmp_path / "backend/tests/test_consumer.py").write_text(
        "from calc import total\n\ndef test_total():\n    assert total() == 10\n\ndef test_old_bug():\n    assert False\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path, _git(tmp_path, "rev-parse", "HEAD")


def test_consumer_tests_block_new_failures_and_tolerate_preexisting(tmp_path):
    repo, base = _consumer_repo(tmp_path)
    (repo / "backend/calc.py").write_text("def total():\n    return 11\n")
    _git(repo, "commit", "-qam", "rompe consumidor")
    res = CRT.run(repo, base, ["backend/tests/test_consumer.py"], timeout=120)
    assert res["status"] == "FAIL" and res["result"] == "NEW_FAILURES"
    assert res["new_failures"] == ["tests/test_consumer.py::test_total"]
    assert res["preexisting_failures"] == ["tests/test_consumer.py::test_old_bug"]
    gate = RG.build_regression_gate([{"type": "consumer_regression_tests", "status": "FAIL", "consumer_tests_evidence": res}], ["consumer_regression_tests"])
    assert gate["functional_certification"] == "REGRESION_NUEVA_SIN_RESOLVER" and gate["consumer_tests_new_failures"] == res["new_failures"]


def test_consumer_tests_pass_when_only_preexisting_failures(tmp_path):
    repo, base = _consumer_repo(tmp_path)
    (repo / "backend/calc.py").write_text("def total():\n    return 10  # sin cambio funcional\n")
    _git(repo, "commit", "-qam", "comentario")
    res = CRT.run(repo, base, ["backend/tests/test_consumer.py"], timeout=120)
    assert res["status"] == "PASS" and res["result"] == "ONLY_PREEXISTING_FAILURES"
    assert CRT.run(repo, base, [], timeout=60)["result"] == "NOT_REQUIRED"


def test_bridge_and_publisher_register_consumer_check():
    from tools.mirror_sync.gate_chain_publisher import ALLOWED_CHECKS as PUB
    assert B.validate_check({"type": "consumer_regression_tests"}, 0) == []
    assert "consumer_regression_tests" in PUB and "consumer_regression_tests" in B.READ_ONLY_CHECKS


def test_convergence_porcelain_preserves_leading_dot_for_platform_file(monkeypatch, tmp_path):
    monkeypatch.setattr(CV, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(CV, "STATE_ROOT", tmp_path / ".git" / "universal-worker-queue")
    (tmp_path / ".git" / "universal-worker-queue").mkdir(parents=True)

    def fake_git_raw(*args):
        if args[:2] == ("rev-parse", "HEAD") or args[:2] == ("rev-parse", f"origin/{CV.BRANCH}"):
            return "fd9158ea6e40fa42e5ca1742b5aa830324ea9070"
        if args[:1] == ("rev-list",):
            return "0\t0"
        if args[:2] == ("status", "--porcelain=v1"):
            return " M .emergent/system_deps.txt"
        return ""

    monkeypatch.setattr(CV, "_git_raw", fake_git_raw)
    snap = CV.convergence_status()
    assert snap["dirty_paths"] == [".emergent/system_deps.txt"]
    assert snap["dirty_classification"] == "SOLO_PLATAFORMA"
    assert snap["verdict"] == "DESVIACION_PLATAFORMA"
