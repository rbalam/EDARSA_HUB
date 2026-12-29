"""Gate B tests: MCP/Semantic declarative Development mutation ingress."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import pytest

from modules.worker_ingress import service
from modules.worker_ingress import semantic_capabilities as sem_caps


def _admin():
    return {
        "id": "1",
        "email": "ricardo@edarsa.com.mx",
        "role": "SuperAdministrador",
    }


def _operator():
    return {
        "id": "2",
        "email": "operador@edarsa.com.mx",
        "role": "Operador",
    }


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_development_mutation_bounded_registered_and_catalogued():
    assert "DEVELOPMENT_MUTATION_BOUNDED" in sem_caps.registered_capabilities()
    catalog = {item["code"]: item for item in sem_caps.capability_catalog()}
    entry = catalog["DEVELOPMENT_MUTATION_BOUNDED"]
    assert entry["modes"] == ["MUTATION"]
    assert "change_spec" in entry["allowed_constraints"]
    assert entry["raw_worker_fields_forbidden"] is True


def test_development_mutation_builds_valid_v2_job_and_publishes_once(tmp_path, monkeypatch):
    # Setup synthetic isolated repo & queue state
    repo = tmp_path / "repo"
    target = repo / "backend" / "modules" / "demo" / "sample.py"
    target.parent.mkdir(parents=True)
    original = "def hello():\n    return 'v1'\n"
    target.write_text(original, encoding="utf-8")

    # Use a real, isolated Git and runtime fingerprint fixture. The test
    # exercises the convergence gate independently of the executor's worktree.
    import subprocess
    from tools.mirror_sync import worker_runtime_fingerprint as fingerprint

    worker_script = repo / "tools" / "mirror_sync" / "universal_job_worker.sh"
    worker_script.parent.mkdir(parents=True)
    generation = "gate-b-fixture-v1"
    worker_script.write_text(f'RUNTIME_GENERATION="{generation}"\n', encoding="utf-8")
    seeded_identity_files = []
    for identity_path in fingerprint.MCP_BACKEND_IDENTITY_PATHS:
        if identity_path == "tools/mirror_sync":
            continue
        identity_rel = identity_path if identity_path.endswith(".py") else f"{identity_path}/__init__.py"
        identity_file = repo / identity_rel
        identity_file.parent.mkdir(parents=True, exist_ok=True)
        identity_file.write_text("# isolated convergence fixture\n", encoding="utf-8")
        seeded_identity_files.append(identity_rel)
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", fingerprint.DEV_BRANCH], check=True)
    subprocess.run([
        "git", "-C", str(repo), "add",
        "backend/modules/demo/sample.py",
        *seeded_identity_files,
        "tools/mirror_sync/universal_job_worker.sh",
    ], check=True)
    subprocess.run([
        "git", "-C", str(repo), "-c", "user.name=Worker Test",
        "-c", "user.email=worker-test@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "-qm", "Isolated prepublish fixture",
    ], check=True)
    head = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True,
    ).strip()
    tree = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", fingerprint.WORKER_TREE_SPEC], text=True,
    ).strip()
    subprocess.run([
        "git", "-C", str(repo), "update-ref",
        f"refs/remotes/origin/{fingerprint.DEV_BRANCH}", head,
    ], check=True)
    monkeypatch.setattr(service, "REPO_ROOT", repo)

    state_root = tmp_path / ".git" / "universal-worker-queue"
    (state_root / "results").mkdir(parents=True)
    runtime_root = state_root / "runtime"
    runtime_root.mkdir()
    active_tree = runtime_root / "active_worker_code_tree_sha"
    active_mcp_tree = runtime_root / "active_mcp_backend_tree_sha"
    active_mcp_runtime = runtime_root / "active_mcp_backend_runtime.json"
    generation_file = runtime_root / "generation"
    proc_root = tmp_path / "proc"
    proc_root.mkdir()

    def _seed_proc(pid: int, starttime_ticks: int, cmdline_bytes: bytes) -> dict:
        pdir = proc_root / str(pid)
        pdir.mkdir(parents=True)
        # /proc/<pid>/stat format: fields after ')' have starttime at index 19
        fields = ["S"] + ["0"] * 18 + [str(starttime_ticks), "0", "0"]
        (pdir / "stat").write_text(f"{pid} (uvicorn) " + " ".join(fields) + "\n", encoding="utf-8")
        (pdir / "cmdline").write_bytes(cmdline_bytes)
        (pdir / "cwd").symlink_to(repo)
        return {
            "pid": pid,
            "proc_starttime_ticks": starttime_ticks,
            "cmdline_sha256": hashlib.sha256(cmdline_bytes).hexdigest(),
        }

    backend_proc = {**_seed_proc(41001, 700001, b"/root/.venv/bin/python\x00uvicorn\x00server:app\x00"), "health_ok": True}
    mcp_proc = {**_seed_proc(41002, 700002, b"/app/.runtime/worker_mcp/venv/bin/python\x00worker_mcp.app:app\x00"), "running": True}

    active_tree.write_text(tree + "\n", encoding="utf-8")
    generation_file.write_text("fixture-stale\n", encoding="utf-8")
    monkeypatch.setattr(fingerprint, "ROOT", repo)
    monkeypatch.setattr(fingerprint, "RUNTIME", runtime_root)
    monkeypatch.setattr(fingerprint, "PROC_ROOT", proc_root)
    monkeypatch.setattr(fingerprint, "WORKER_SCRIPT", worker_script)
    monkeypatch.setattr(fingerprint, "ACTIVE_WORKER_TREE", active_tree)
    monkeypatch.setattr(fingerprint, "ACTIVE_MCP_BACKEND_TREE", active_mcp_tree)
    monkeypatch.setattr(fingerprint, "ACTIVE_MCP_BACKEND_RUNTIME", active_mcp_runtime)
    monkeypatch.setattr(fingerprint, "GENERATION_FILE", generation_file)
    monkeypatch.setattr(sem_caps, "_DEV_REPO_ROOT", repo)
    monkeypatch.setattr(service, "STATE_ROOT", state_root)

    expected_mcp_tree = fingerprint._compute_mcp_backend_tree_identity()
    assert expected_mcp_tree is not None
    active_mcp_tree.write_text(expected_mcp_tree + "\n", encoding="utf-8")
    active_mcp_runtime.write_text(
        json.dumps({
            "schema": "edarsahub.mcp-backend-runtime-identity.v1",
            "expected_mcp_backend_tree_sha": expected_mcp_tree,
            "workspace_clean_for_identity_paths": True,
            "backend": backend_proc,
            "mcp": mcp_proc,
        }),
        encoding="utf-8",
    )

    # The real gate must fail closed on stale generation AND on stale/unattested backend+MCP runtime.
    with pytest.raises(service.WorkerIngressError, match="RUNTIME_NOT_CONVERGED"):
        service._require_mutation_runtime_convergence()
    generation_file.write_text(generation + "\n", encoding="utf-8")
    active_mcp_tree.write_text("0" * 64 + "\n", encoding="utf-8")
    with pytest.raises(service.WorkerIngressError, match="RUNTIME_NOT_CONVERGED"):
        service._require_mutation_runtime_convergence()
    active_mcp_tree.write_text(expected_mcp_tree + "\n", encoding="utf-8")
    conv_report = service._require_mutation_runtime_convergence()
    assert conv_report["overall_converged"] is True
    assert conv_report["mcp_backend_runtime_verified"] is True

    captured = {}

    def fake_submit(job, *, remote="origin", queue_branch="worker/requests", require_convergence=False):
        captured["job"] = job
        captured["remote"] = remote
        captured["queue_branch"] = queue_branch
        captured["require_convergence"] = require_convergence
        return {
            "status": "SUBMITTED",
            "job_id": job["job_id"],
            "production_touched": False,
        }

    monkeypatch.setattr(service.gate_chain_publisher, "submit", fake_submit)

    req = {
        "objective": "Actualizar retorno de saludo en modulo demo.",
        "bounded_context": "CRM",
        "mode": "MUTATION",
        "capability": "DEVELOPMENT_MUTATION_BOUNDED",
        "constraints": {
            "authorization_ref": "GO-CRM-DEMO-20261119",
            "job_id_override": "EDARSAHUB-DEMO-GATE-B-001",
            "change_spec": [
                {
                    "operation": "replace_text",
                    "path": "backend/modules/demo/sample.py",
                    "source_sha256": _sha256(original),
                    "old_text": "return 'v1'",
                    "replacement": "return 'v2'",
                    "expected_occurrences": 1,
                }
            ],
            "verification_tests": ["backend/tests/test_worker_mcp_dev_ingress_gate_b.py"],
        },
    }
    res = service.submit_objective(req, current_user=_admin())
    assert res["status"] == "SUBMITTED"
    assert res["job_id"] == "EDARSAHUB-DEMO-GATE-B-001"
    assert res["production_touched"] is False
    assert captured["remote"] == "origin"
    assert captured["queue_branch"] == "worker/requests"
    assert captured["require_convergence"] is False
    assert captured["job"]["schema"] == "edarsahub.worker-job.v2"
    assert captured["job"]["production_allowed"] is False
    assert captured["job"]["target_branch"] == "Edarsahub_Desarrollo"
    assert captured["job"]["actions"][0]["type"] == "replace_text"
    check_types = [c["type"] for c in captured["job"]["checks"]]
    assert check_types == ["py_compile", "pytest", "git_diff_check"]

    # Duplicate check: once materialized in local queue, second submit returns EXISTS without publishing
    (state_root / "pending").mkdir(parents=True, exist_ok=True)
    (state_root / "pending" / "EDARSAHUB-DEMO-GATE-B-001.json").write_text("{}", encoding="utf-8")
    dup = service.submit_objective(req, current_user=_admin())
    assert dup["status"] == "EXISTS"
    assert dup["duplicate_prevented"] is True
    assert dup["production_touched"] is False


def test_development_mutation_rejects_stale_sha_forbidden_paths_ops_and_rbac(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    target = repo / "backend" / "modules" / "demo" / "sample.py"
    target.parent.mkdir(parents=True)
    original = "x = 1\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sem_caps, "_DEV_REPO_ROOT", repo)

    # 1. Stale SHA256 -> fail closed
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SOURCE_SHA256_MISMATCH"):
        service.build_semantic_job(
            {
                "objective": "Bad sha",
                "bounded_context": "CRM",
                "mode": "MUTATION",
                "capability": "DEVELOPMENT_MUTATION_BOUNDED",
                "constraints": {
                    "change_spec": [
                        {
                            "operation": "replace_text",
                            "path": "backend/modules/demo/sample.py",
                            "source_sha256": "0" * 64,
                            "old_text": "x = 1",
                            "replacement": "x = 2",
                        }
                    ]
                },
            },
            current_user=_admin(),
        )

    # 2. Forbidden path (.env / production / outside root)
    for bad_path in (".env", "backend/modules/secret_config.py", "/etc/passwd", "deploy/production.sh"):
        with pytest.raises(service.WorkerIngressError, match="SEMANTIC_DEV_PATH_"):
            service.build_semantic_job(
                {
                    "objective": "Bad path",
                    "bounded_context": "CRM",
                    "mode": "MUTATION",
                    "capability": "DEVELOPMENT_MUTATION_BOUNDED",
                    "constraints": {
                        "change_spec": [
                            {"operation": "write_file", "path": bad_path, "content": "nope"}
                        ]
                    },
                },
                current_user=_admin(),
            )

    # 3. Forbidden operation (delete_file / shell)
    for bad_op in ("delete_file", "run_shell", "execute_sql"):
        with pytest.raises(service.WorkerIngressError, match="SEMANTIC_DEV_OPERATION_FORBIDDEN"):
            service.build_semantic_job(
                {
                    "objective": "Bad op",
                    "bounded_context": "CRM",
                    "mode": "MUTATION",
                    "capability": "DEVELOPMENT_MUTATION_BOUNDED",
                    "constraints": {
                        "change_spec": [
                            {
                                "operation": bad_op,
                                "path": "backend/modules/demo/sample.py",
                                "source_sha256": _sha256(original),
                            }
                        ]
                    },
                },
                current_user=_admin(),
            )

    # 4. Non-admin RBAC rejected
    with pytest.raises(service.WorkerIngressError, match="RBAC_MUTATION_FORBIDDEN"):
        service.build_semantic_job(
            {
                "objective": "Unauthorized mutation",
                "bounded_context": "CRM",
                "mode": "MUTATION",
                "capability": "DEVELOPMENT_MUTATION_BOUNDED",
                "constraints": {
                    "change_spec": [
                        {
                            "operation": "replace_text",
                            "path": "backend/modules/demo/sample.py",
                            "source_sha256": _sha256(original),
                            "old_text": "x = 1",
                            "replacement": "x = 2",
                        }
                    ]
                },
            },
            current_user=_operator(),
        )

    # 5. Raw Worker fields still rejected
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        service.build_semantic_job(
            {
                "objective": "Raw fields",
                "bounded_context": "CRM",
                "mode": "MUTATION",
                "capability": "DEVELOPMENT_MUTATION_BOUNDED",
                "constraints": {"actions": [], "production_allowed": True},
            },
            current_user=_admin(),
        )


def test_write_file_overwrite_emits_expected_sha256_for_dispatcher_and_guards_large_shrink(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools" / "mirror_sync"))
    import universal_job_dispatcher as dispatcher

    repo = tmp_path / "repo"
    target = repo / "backend" / "modules" / "demo" / "existing.py"
    target.parent.mkdir(parents=True)
    original = "VALUE = 1\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(sem_caps, "_DEV_REPO_ROOT", repo)

    job = service.build_semantic_job(
        {
            "objective": "Sobrescribir archivo existente con SHA-256 verificado.",
            "bounded_context": "SQL_RBAC_019",
            "mode": "MUTATION",
            "capability": "DEVELOPMENT_MUTATION_BOUNDED",
            "constraints": {
                "change_spec": [
                    {
                        "operation": "write_file",
                        "path": "backend/modules/demo/existing.py",
                        "overwrite": True,
                        "source_sha256": _sha256(original),
                        "content": "VALUE = 2\n",
                    }
                ]
            },
        },
        current_user=_admin(),
    )
    action = job["actions"][0]
    assert action["type"] == "write_file"
    assert action["source_sha256"] == _sha256(original)
    assert action["expected_sha256"] == _sha256(original)

    # Verify universal_job_dispatcher.apply_action accepts the built action without WRITE_EXISTING_REQUIRES_EXPECTED_SHA256
    dispatcher.apply_action(repo, action)
    assert target.read_text(encoding="utf-8") == "VALUE = 2\n"

    # Large shrink on >=4096-byte existing file is caught cleanly at preflight with structured diagnostic
    big_file = repo / "backend" / "modules" / "demo" / "large.py"
    big_content = ("# line\n" * 800)
    big_file.write_text(big_content, encoding="utf-8")
    pf = service.preflight_semantic_objective(
        {
            "objective": "Intento de encoger archivo grande",
            "bounded_context": "SQL_RBAC_019",
            "mode": "MUTATION",
            "capability": "DEVELOPMENT_MUTATION_BOUNDED",
            "constraints": {
                "change_spec": [
                    {
                        "operation": "write_file",
                        "path": "backend/modules/demo/large.py",
                        "overwrite": True,
                        "source_sha256": _sha256(big_content),
                        "content": "# tiny\n",
                    }
                ]
            },
        },
        current_user=_admin(),
    )
    assert pf["ok"] is False
    assert pf["error_code"] == "SEMANTIC_DEV_WRITE_LARGE_SHRINK_BLOCKED"
    assert pf["rejected_field"] == "constraints.change_spec[].content"


def test_bos_v1_quality_repository_audit_exact_readonly_scope():
    builder = sem_caps.resolve_capability("REPOSITORY_CONTRACT_AUDIT_BOUNDED").builder
    paths = ["backend/server.py", "backend/tests_guardrails/test_no_hardcode_unidades.py"]
    def build(context, requested_paths):
        return builder({"bounded_context": context, "constraints": {
            "paths": requested_paths, "search_terms": ["fallback"], "max_results": 10,
        }})
    job = build("BOS.V1.QUALITY", paths)
    assert job["actions"] == []
    assert job["checks"][0]["type"] == "repository_contract_audit"
    assert job["checks"][0]["request"]["paths"] == paths
    for path in paths:
        with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_PATH_FORBIDDEN"):
            build("CRM", [path])
    for path in ["backend/tests_guardrails/", "backend/auditorias_p4/", "backend/server.py/extra.py"]:
        with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_PATH_FORBIDDEN"):
            build("BOS.V1.QUALITY", [path])
    entry = next(c for c in sem_caps.capability_catalog() if c["code"] == "REPOSITORY_CONTRACT_AUDIT_BOUNDED")
    assert sorted(entry["bounded_context_path_ownership"]["BOS.V1.QUALITY"]) == sorted(paths)
    for path in paths:
        assert sem_caps._dev_validate_path(path, context="BOS.V1.QUALITY") == path
        with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            sem_caps._dev_validate_path(path, context="CRM")
    for path in ["backend/tests_guardrails/other.py", "backend/auditorias_p4/backup.py", "backend/server.py/extra.py"]:
        with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            sem_caps._dev_validate_path(path, context="BOS.V1.QUALITY")


def test_cfdi_repository_audit_exact_readonly_scope():
    builder = sem_caps.resolve_capability("REPOSITORY_CONTRACT_AUDIT_BOUNDED").builder
    paths = ["backend/routes/portal_proveedores.py", "backend/routes/portal_proveedores_repository_sql.py"]

    def build(context, requested_paths):
        return builder({"bounded_context": context, "constraints": {
            "paths": requested_paths, "search_terms": ["PPD"], "max_results": 10,
        }})

    job = build("COMUNICACIONES_CFDI", paths)
    assert job["actions"] == []
    assert job["checks"][0]["type"] == "repository_contract_audit"
    assert job["checks"][0]["request"]["paths"] == paths
    for path in paths:
        with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_PATH_FORBIDDEN"):
            build("FINANZAS_CXP", [path])
    for path in ["backend/routes/", "backend/routes/other.py", "backend/routes/../routes/portal_proveedores.py", "backend/routes/portal_proveedores.py/extra.py"]:
        with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_PATH_FORBIDDEN"):
            build("COMUNICACIONES_CFDI", [path])
    entry = next(c for c in sem_caps.capability_catalog() if c["code"] == "REPOSITORY_CONTRACT_AUDIT_BOUNDED")
    assert sorted(entry["bounded_context_path_ownership"]["COMUNICACIONES_CFDI"]) == sorted(paths)
    assert "backend/routes/" not in entry["allowed_path_roots"]


def test_bos_v1_quality_fixed_readonly_suite():
    paths = (
        "backend/tests/test_bos_v1_commercial_fallback_integrity.py",
        "backend/tests/test_bos_v1_unit_guardrail.py",
        "backend/tests/test_bos_v1_unit_guardrail_full.py",
    )
    suite = sem_caps.pytest_certification_suites()["BOS.V1.QUALITY"]
    assert suite.paths == paths
    assert suite.isolation == "HERMETIC_READONLY"
    assert not suite.requires_sql and not suite.requires_network and not suite.allows_server_import
    job = sem_caps._worker_pytest_certification_readonly_builder({
        "bounded_context": "BOS.V1.QUALITY", "constraints": {},
    })
    assert job["actions"] == []
    assert job["checks"] == [{"type": "pytest", "paths": list(paths), "isolation": "HERMETIC_READONLY"}]
    with pytest.raises(sem_caps.SemanticCapabilityError):
        sem_caps._worker_pytest_certification_readonly_builder({
            "bounded_context": "BOS.V1.QUALITY",
            "constraints": {"paths": ["backend/tests/other.py"]},
        })
