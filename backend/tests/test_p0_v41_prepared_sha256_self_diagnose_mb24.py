"""Regression & rollback tests for P0 V4.1 resolution:
- PREPARED_SOURCE_SHA256_MISMATCH root-cause fixes (chained multi-edits, CRLF bytes, INSPECT_SOURCE_HASHES)
- Compatible READ_ONLY executor resolution for PREPARED_CHANGE_LIFECYCLE handoffs
- AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE semantic honesty (fail-closed when objective exceeds generic diagnosis)
- Parallel disjoint MB24-A/B/C/D prepared packages + rollback/release + fail-closed domain verifier
- Knowledge Loop persistence & 6-MCP-tool / zero-Production invariants
"""
from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for candidate in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    s = str(candidate)
    if s not in sys.path:
        sys.path.insert(0, s)

from modules.agent_harness import autonomous_engineering as ae  # noqa: E402
from modules.worker_ingress import semantic_capabilities as sem_caps  # noqa: E402
from modules.worker_ingress import service as ingress_service  # noqa: E402
from tools.mirror_sync import universal_job_bridge as ujb  # noqa: E402
from tools.mirror_sync import universal_job_dispatcher as ujd  # noqa: E402
from tools.mirror_sync import universal_job_result_publisher as publisher  # noqa: E402
from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod  # noqa: E402
from tools.mirror_sync import worker_lifecycle_recovery as wlr  # noqa: E402
from tools.mirror_sync import worker_repair_auto_loop as auto_loop  # noqa: E402


TEST_USER: dict[str, Any] = {
    "email": "ricardo@edarsa.com.mx",
    "usuario_id": 8,
    "role": "SUPERADMINISTRADOR",
    "role_code": "SUPERADMIN",
    "active": True,
    "can_mutate": True,
    "permissions": ["rbac_admin", "worker:submit", "worker:status"],
    "scopes": ["worker:submit", "worker:status"],
}


def _identity_resolver(email: str) -> dict[str, Any]:
    assert email.strip().lower() == TEST_USER["email"]
    return dict(TEST_USER)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _init_mb24_hermetic_repo(tmp_path: Path) -> tuple[Path, Path, str, dict[str, str]]:
    repo_root = tmp_path / "repo"
    repo_root.mkdir(parents=True, exist_ok=True)
    state_root = tmp_path / "queue"
    for sub in ("drafts", "pending", "processing", "done", "results", "rejected", "maintenance/handoffs"):
        (state_root / sub).mkdir(parents=True, exist_ok=True)

    files = {
        "frontend/src/components/ui/form.jsx": (
            "const FormMessage = ({ children }) => {\r\n"
            "  const body = children;\r\n"
            "  if (!body) return null;\r\n"
            "  return <p>{body}</p>;\r\n"
            "};\r\n"
        ),
        "frontend/src/components/ui/skeleton.jsx": (
            "export function Skeleton({ className, ...props }) {\n"
            "  return <div className={className} {...props} />;\n"
            "}\n"
        ),
        "frontend/src/utils/comercialStatusUtils.js": (
            "export const normalize = (response) => ({\n"
            "  data: response.data || response,\n"
            "  hasData: !!response.data,\n"
            "});\n"
        ),
        "frontend/src/components/ui/table.jsx": (
            "export const Table = ({ children }) => (\n"
            "  <div className=\"relative w-full overflow-auto\"><table>{children}</table></div>\n"
            ");\n"
        ),
        "tools/mirror_sync/worker_lifecycle_recovery.py": (
            "def inspect_prepared_source_hashes():\n"
            "    return {}\n"
        ),
    }
    shas: dict[str, str] = {}
    for rel, content in files.items():
        p = repo_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = content.encode("utf-8")
        p.write_bytes(raw)
        shas[rel] = _sha256(raw)

    subprocess.run(["git", "-C", str(repo_root), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "config", "user.email", "test@edarsa.com.mx"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "config", "user.name", "EDARSA Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "add", *files.keys()], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "commit", "-m", "init mb24 hermetic repo"], check=True, capture_output=True)
    head_sha = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip().lower()
    return repo_root, state_root, head_sha, shas


def test_prepared_source_hash_reconciliation_crlf_and_chained_multi_edit(tmp_path: Path) -> None:
    repo_root, state_root, head_sha, shas = _init_mb24_hermetic_repo(tmp_path)
    form_path = "frontend/src/components/ui/form.jsx"
    stale_sha = "0" * 64

    # 1. READ_ONLY INSPECT_SOURCE_HASHES reconciles exact live HEAD/disk SHA256 & detects stale mismatch
    reconciled = wlr.inspect_prepared_source_hashes(
        domain="UX",
        paths=[form_path],
        supplied_source_sha256={form_path: stale_sha},
        base_head_sha=head_sha,
        current_user=TEST_USER,
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=_identity_resolver,
    )
    assert reconciled["status"] == "SOURCE_HASHES_RECONCILED"
    assert reconciled["base_head_sha"] == head_sha
    assert reconciled["source_sha256"][form_path] == shas[form_path]
    assert reconciled["files"][form_path]["head_disk_aligned"] is True
    assert reconciled["all_supplied_hashes_match"] is False
    assert reconciled["mismatched_paths"][0]["path"] == form_path
    assert reconciled["disjoint_from_active_reservations"] is True
    assert reconciled["production_allowed"] is False
    assert reconciled["production_touched"] is False

    # 2. Chained multi-edit on the same CRLF file using initial source_sha256 succeeds without false mismatch
    prepared = wlr.register_prepared_change_package(
        {
            "bounded_context": "UX",
            "objective": "MB24-A accessibility and zero preservation on form.jsx",
            "constraints": {
                "action": "PREPARE",
                "request_key": "UX-MB24-A-CHAINED-TEST-R1",
                "base_head_sha": head_sha,
                "change_spec": [
                    {
                        "operation": "replace_text",
                        "path": form_path,
                        "source_sha256": shas[form_path],
                        "old_text": "if (!body) return null;",
                        "replacement": "if (body === null || body === undefined || body === '') return null;",
                        "expected_occurrences": 1,
                    },
                    {
                        "operation": "replace_text",
                        "path": form_path,
                        "source_sha256": shas[form_path],
                        "old_text": "<p>{body}</p>",
                        "replacement": "<p role=\"alert\" aria-live=\"polite\">{body}</p>",
                        "expected_occurrences": 1,
                    },
                    {
                        "operation": "write_file",
                        "path": "backend/tests/test_ux_mb24a_hermetic_dummy.py",
                        "content": "def test_mb24a_ok():\n    assert True\n",
                    },
                ],
                "verification_tests": ["backend/tests/test_ux_mb24a_hermetic_dummy.py"],
                "rollback_plan": "git revert <commit_sha> and re-run pytest on test_ux_mb24a_hermetic_dummy.py",
            },
        },
        current_user=TEST_USER,
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=_identity_resolver,
    )
    assert prepared["status"] == "PREPARED"
    assert prepared["executable"] is False
    assert prepared["prepared_only"] is True
    assert prepared["production_touched"] is False

    # 3. Stale hash STILL fails closed with PREPARED_SOURCE_SHA256_MISMATCH
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_SOURCE_SHA256_MISMATCH"):
        wlr.register_prepared_change_package(
            {
                "bounded_context": "UX",
                "objective": "Reject stale hash fail-closed",
                "constraints": {
                    "action": "PREPARE",
                    "request_key": "UX-MB24-A-STALE-FAIL-R1",
                    "base_head_sha": head_sha,
                    "change_spec": [
                        {
                            "operation": "replace_text",
                            "path": form_path,
                            "source_sha256": stale_sha,
                            "old_text": "if (!body) return null;",
                            "replacement": "if (body == null) return null;",
                            "expected_occurrences": 1,
                        },
                    ],
                    "verification_tests": ["backend/tests/test_ux_mb24a_hermetic_dummy.py"],
                    "rollback_plan": "git revert <commit_sha>",
                },
            },
            current_user=TEST_USER,
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=_identity_resolver,
        )

    # 4. Dedicated diagnostic points callers directly to INSPECT_SOURCE_HASHES
    diag = ingress_service.build_semantic_diagnostic(
        "PREPARED_SOURCE_SHA256_MISMATCH",
        request_payload={"capability": "PREPARED_CHANGE_LIFECYCLE", "request_key": "UX-MB24-B-PARAMETERS-R1"},
    )
    assert diag["http_status"] == 422
    assert diag["rejected_field"] == "constraints.change_spec[].source_sha256"
    assert "INSPECT_SOURCE_HASHES" in diag["allowed_correction"]

    # 5. Capability catalog exposes INSPECT_SOURCE_HASHES in READ_ONLY mode
    cat = sem_caps.capability_catalog()
    prep_entry = next(item for item in cat if item["code"] == "PREPARED_CHANGE_LIFECYCLE")
    assert prep_entry["action_modes"]["INSPECT_SOURCE_HASHES"] == "READ_ONLY"


def test_self_diagnose_fails_closed_when_objective_not_accredited_by_generic_checks(tmp_path: Path) -> None:
    repo_root, state_root, _head_sha, _shas = _init_mb24_hermetic_repo(tmp_path)
    hid = "HO-UX-WORKERCONTROLP-0E846FCB26EF4D7E"
    (state_root / "maintenance" / "handoffs" / f"{hid}.json").write_text(
        json.dumps({
            "handoff_id": hid,
            "source_domain": "UX",
            "target_domain": "WORKER_CONTROL_PLANE",
            "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
            "executor_status": "UNASSIGNED_NO_EXECUTOR",
            "has_executor": False,
            "dependency_satisfied": False,
            "exception_code": "TECHNICAL_RESOLUTION_PLAN_REQUIRED",
        }),
        encoding="utf-8",
    )

    # 1. Generic M4 self-diagnosis objective remains accredited
    generic_align = ae.evaluate_objective_alignment(
        objective="Autodiagnostico integral de ingenieria autonoma M4",
        request_payload={"include_handoff_triage": True},
        repo_root=repo_root,
        state_root=state_root,
    )
    assert generic_align["objective_resolution_verified"] is True
    assert generic_align["diagnostic_scope"] == "GENERIC_PLATFORM_SELF_DIAGNOSIS"

    # 2. Exact SEM-REQUEST-8E84C3232DB3BBBA48414342 resolution objective MUST NOT be accredited as resolved
    specific_objective = (
        "Resolver técnicamente discrepancia hash MB24 y disponibilidad de ejecutor, "
        "sin repetir auditoría ni modificar archivos"
    )
    specific_align = ae.evaluate_objective_alignment(
        objective=specific_objective,
        request_payload={"include_handoff_triage": True, "target_handoff_id": hid},
        repo_root=repo_root,
        state_root=state_root,
    )
    assert specific_align["requires_resolution_beyond_generic_diagnosis"] is True
    assert specific_align["objective_resolution_verified"] is False
    assert specific_align["unaccredited_reason"] == "GENERIC_SELF_DIAGNOSE_CHECKS_DO_NOT_PROVE_OBJECTIVE_RESOLUTION"
    assert specific_align["target_handoff_evidence"]["handoff_id"] == hid
    assert specific_align["target_handoff_evidence"]["dependency_satisfied"] is False

    # 3. Result publisher refuses CERTIFIED_READ_ONLY / 100% COMPLETE when objective_resolution_verified is False
    fake_result = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "SEM-REQUEST-8E84C3232DB3BBBA48414342",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "blockers": [],
        "files_changed": [],
        "percent_complete": 100,
        "production_touched": False,
        "checks": [
            {
                "type": "autonomous_engineering_audit",
                "status": "PASS",
                "autonomous_engineering_evidence": {
                    "schema": ae.SCHEMA_AUTONOMOUS_ENGINEERING_AUDIT,
                    "production_allowed": False,
                    "production_touched": False,
                    "objective_alignment": specific_align,
                },
            }
        ],
    }
    cert = publisher.certification_evidence(fake_result)
    assert cert["certified"] is False
    assert cert["certification"] == "DIAGNOSTIC_ONLY_NOT_CERTIFIED"
    assert cert["work_completion"] == "DIAGNOSTIC_ONLY"
    assert cert["percent_complete"] <= 50

    # 4. Bridge accepts targeted target_handoff_id and target_paths on autonomous_engineering_audit
    built = sem_caps.resolve_capability("AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE").builder({
        "objective": specific_objective,
        "bounded_context": "WORKER_CONTROL_PLANE",
        "mode": "READ_ONLY",
        "capability": "AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE",
        "constraints": {
            "include_handoff_triage": True,
            "target_handoff_id": hid,
            "target_paths": ["frontend/src/components/ui/form.jsx"],
        },
    })
    assert ujb.validate_check(built["checks"][0], 1) == []

    # 5. Dispatcher executes check with job_objective and surfaces objective_alignment fail-closed
    check_res = ujd.run_check(
        REPO_ROOT,
        {"type": "autonomous_engineering_audit", "request": {"include_handoff_triage": True}},
        readonly=True,
        job_objective=specific_objective,
    )
    assert check_res["status"] == "PASS"
    assert check_res["autonomous_engineering_evidence"]["objective_alignment"]["objective_resolution_verified"] is False


def test_handoff_executor_resolution_and_parallel_mb24_packages_with_rollback(tmp_path: Path) -> None:
    repo_root, state_root, head_sha, shas = _init_mb24_hermetic_repo(tmp_path)
    hid = "HO-UX-WORKERCONTROLP-0E846FCB26EF4D7E"
    handoff_doc = {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": hid,
        "source_domain": "UX",
        "target_domain": "WORKER_CONTROL_PLANE",
        "handoff_mode": "READ_ONLY",
        "source_objective": (
            "Resolver bloqueo de integridad MB24 V4.1 y preparar macrolotes independientes "
            "de accesibilidad, estados visuales y preservación de cero; recuperar hashes reales y reservas"
        ),
        "request_key": "UX-MB24-V41-PREP-RECOVERY-R1",
        "acceptance_criteria": [
            "live_source_hash_reconciled",
            "existing_reservations_checked",
            "atomic_disjoint_packages_prepared",
            "targeted_regression_tests_defined",
            "production_touched_false",
        ],
        "compatible_capabilities": [
            {"code": "PREPARED_CHANGE_LIFECYCLE", "modes": ["READ_ONLY"]},
            {"code": "REPOSITORY_CONTRACT_AUDIT_BOUNDED", "modes": ["READ_ONLY"]},
        ],
    }
    (state_root / "maintenance" / "handoffs" / f"{hid}.json").write_text(
        json.dumps(handoff_doc), encoding="utf-8"
    )

    # 1. Compatible READ_ONLY executor resolution for PREPARED_CHANGE_LIFECYCLE
    selected = handoff_mod._select_compatible_readonly_capability(handoff_doc)
    assert selected == "PREPARED_CHANGE_LIFECYCLE"

    compat_ok = handoff_mod.resolve_compatible_capabilities(
        target_domain="WORKER_CONTROL_PLANE",
        handoff_mode="READ_ONLY",
        requested_capability="PREPARED_CHANGE_LIFECYCLE",
        requested_constraints={"action": "INSPECT_SOURCE_HASHES", "paths": ["frontend/src/components/ui/form.jsx"]},
    )
    assert compat_ok["compatible"] is True
    assert compat_ok["executable"] is True

    compat_mut_denied = handoff_mod.resolve_compatible_capabilities(
        target_domain="WORKER_CONTROL_PLANE",
        handoff_mode="READ_ONLY",
        requested_capability="PREPARED_CHANGE_LIFECYCLE",
        requested_constraints={"action": "PREPARE"},
    )
    assert compat_mut_denied["compatible"] is False
    assert compat_mut_denied["exception_code"] == "NO_COMPATIBLE_CAPABILITY_MODE_MISMATCH"

    # 2. Fail-closed before preparing the 4 disjoint MB24 packages
    certified_ev = {
        "job_id": "EDARSAHUB-P0-V41-TEST-JOB",
        "commit_sha": head_sha,
        "status": "INTEGRATED",
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
    }
    before_verdict = handoff_mod.verify_domain_acceptance_criteria_from_evidence(
        handoff_doc, certified_ev, repo_root=repo_root, state_root=state_root
    )
    assert before_verdict is not None
    assert before_verdict["satisfied"] is False
    assert "atomic_disjoint_packages_prepared" in before_verdict["unmet_criteria"]

    # 3. Prepare 4 parallel disjoint packages MB24-A/B/C/D (non-executable, with tests & rollback)
    specs = [
        (
            "UX-MB24-A-FORM-A11Y-R1",
            "frontend/src/components/ui/form.jsx",
            "if (!body) return null;",
            "if (body === null || body === undefined || body === '') return null;",
            "backend/tests/test_ux_mb24a_form_a11y.py",
        ),
        (
            "UX-MB24-B-VISUAL-STATES-R1",
            "frontend/src/components/ui/skeleton.jsx",
            "<div className={className} {...props} />",
            "<div role=\"status\" aria-busy=\"true\" className={className} {...props} />",
            "backend/tests/test_ux_mb24b_visual_states.py",
        ),
        (
            "UX-MB24-C-ZERO-PRESERVATION-R1",
            "frontend/src/utils/comercialStatusUtils.js",
            "hasData: !!response.data,",
            "hasData: response.data !== null && response.data !== undefined,",
            "backend/tests/test_ux_mb24c_zero_preservation.py",
        ),
        (
            "UX-MB24-D-TABLE-USABILITY-R1",
            "frontend/src/components/ui/table.jsx",
            "<div className=\"relative w-full overflow-auto\">",
            "<div className=\"relative w-full overflow-auto\" role=\"region\" tabIndex={0}>",
            "backend/tests/test_ux_mb24d_table_usability.py",
        ),
    ]
    prepared_ids: list[str] = []
    seen_paths: set[str] = set()
    for req_key, target_path, old_txt, new_txt, test_path in specs:
        res = wlr.register_prepared_change_package(
            {
                "bounded_context": "UX",
                "objective": f"Prepare {req_key} atomic disjoint package with tests and rollback",
                "constraints": {
                    "action": "PREPARE",
                    "request_key": req_key,
                    "handoff_id": hid,
                    "base_head_sha": head_sha,
                    "change_spec": [
                        {
                            "operation": "replace_text",
                            "path": target_path,
                            "source_sha256": shas[target_path],
                            "old_text": old_txt,
                            "replacement": new_txt,
                            "expected_occurrences": 1,
                        },
                        {
                            "operation": "write_file",
                            "path": test_path,
                            "content": f"def test_{req_key.lower().replace('-', '_')}():\n    assert True\n",
                        },
                    ],
                    "verification_tests": [test_path],
                    "rollback_plan": f"git revert <commit_sha> for {req_key}; zero production impact",
                },
            },
            current_user=TEST_USER,
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=_identity_resolver,
        )
        assert res["status"] == "PREPARED"
        assert res["executable"] is False
        assert res["prepared_only"] is True
        assert res["production_touched"] is False
        pkg_paths = set(res["target_paths"])
        assert not (seen_paths & pkg_paths), f"Overlap detected for {req_key}"
        seen_paths |= pkg_paths
        prepared_ids.append(res["prepared_id"])

    # 4. Domain verifier now accredits all 5 criteria strictly from real evidence
    after_verdict = handoff_mod.verify_domain_acceptance_criteria_from_evidence(
        handoff_doc, certified_ev, repo_root=repo_root, state_root=state_root
    )
    assert after_verdict is not None
    assert after_verdict["satisfied"] is True, after_verdict
    assert after_verdict["unmet_criteria"] == []

    # 5. Rollback / safe release of a prepared package leaves git working tree 100% clean
    rel = wlr.release_prepared_change_package(
        prepared_ids[0],
        domain="UX",
        reason="Rollback verification test",
        current_user=TEST_USER,
        state_root=state_root,
        identity_resolver=_identity_resolver,
    )
    assert rel["status"] == "RELEASED"
    git_dirty = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain=v1"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    assert git_dirty == ""


def test_knowledge_loop_lesson_and_six_mcp_tools_invariant() -> None:
    lessons = auto_loop.list_knowledge_lessons()
    ids = {item["lesson_id"] for item in lessons}
    assert "LESSON-P0-V41-PREPARED-SHA256-MISMATCH-AND-SELF-DIAGNOSE-SEMANTIC-HONESTY" in ids

    server_src = (REPO_ROOT / "backend" / "modules" / "worker_mcp" / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(server_src)
    tool_names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "TOOL_REQUIRED_SCOPES":
            if isinstance(node.value, ast.Dict):
                tool_names = [k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    assert len(tool_names) == 6
