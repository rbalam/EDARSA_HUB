"""ML-04 / ML-05 / ML-07 verification suite.

Covers:
1. Both P1 anchor drift fixes in worker_repair_planner.py (converged watchdog & canonical ingress)
   while preserving fail-closed drift detection when required features/imports are missing.
2. Dynamic fail-closed causal evidence persistence in record_certified_repair_lesson() with zero
   permission escalation (grants_permissions=False, auto_enables_capability=False,
   requires_human_review_for_policy_change=True).
3. Isolated incident recovery with verifiable non-destructive SHA-bound git rollback
   (execute_isolated_repair_with_verifiable_rollback) restoring exact pre-repair tree SHA
   and producing verified_knowledge_lessons(state_root) >= 1.
4. Honest bugfixes in autonomous_engineering.py:
   - recognizing isolated_load_executor status="PASS" + recovery_probe.recovery_verified
   - counting both SEED_DIR and runtime learned capabilities deduplicated by capability code
   - exposing legacy_unverified_lessons_count without artificially inflating APRENDIZAJE_CONTINUO,
     provider_runtime_evidence, A2-A5, or M4 certification formulas.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for path in (REPO_ROOT, BACKEND_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from modules.agent_harness import autonomous_engineering as ae
from tools.mirror_sync import worker_maintenance_history_readonly as history_ro
from tools.mirror_sync import worker_repair_auto_loop as auto_loop
from tools.mirror_sync import worker_repair_capability_registry as cap_registry
from tools.mirror_sync import worker_repair_planner as planner


def test_preview_watchdog_recipe_handles_live_converged_state_and_detects_real_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capability = planner._resolve_capability(
        planner._PREVIEW_WATCHDOG_INCIDENT,
        planner._PREVIEW_WATCHDOG_CAPABILITY,
    )
    recipe = capability.builder(
        SimpleNamespace(incident_id=planner._PREVIEW_WATCHDOG_INCIDENT),
        {"base_sha": "a" * 40},
    )

    watchdog_live = (REPO_ROOT / planner._PREVIEW_WATCHDOG_SCRIPT).read_text(encoding="utf-8")
    test_live = (REPO_ROOT / planner._PREVIEW_WATCHDOG_TEST).read_text(encoding="utf-8")

    watchdog_actions = [a for a in recipe["actions"] if a["path"] == planner._PREVIEW_WATCHDOG_SCRIPT]
    test_actions = [a for a in recipe["actions"] if a["path"] == planner._PREVIEW_WATCHDOG_TEST]
    assert len(watchdog_actions) == 3
    assert len(test_actions) == 1

    assert watchdog_actions[0]["expected_count"] == 1
    assert watchdog_actions[0]["expected_sha256"] == hashlib.sha256(watchdog_live.encode("utf-8")).hexdigest()
    assert watchdog_live.count(watchdog_actions[0]["old"]) == 1
    assert "MIRROR_TEMP_STOP" in watchdog_actions[0]["new"]
    assert "MIRROR_RECOVERY_MAX_ATTEMPTS" in watchdog_actions[0]["new"]

    assert watchdog_actions[1]["expected_count"] == 1
    assert watchdog_live.count(watchdog_actions[1]["old"]) == 1
    assert '"not_started": not_started' in watchdog_actions[1]["new"]

    assert watchdog_actions[2]["expected_count"] == 1
    assert watchdog_live.count(watchdog_actions[2]["old"]) == 1

    assert test_actions[0]["expected_count"] == 1
    assert test_actions[0]["expected_sha256"] == hashlib.sha256(test_live.encode("utf-8")).hexdigest()
    assert test_live.count(test_actions[0]["old"]) == 1

    # Real drift: neither legacy nor converged constants exist -> must still fail closed
    fake_wd = tmp_path / planner._PREVIEW_WATCHDOG_SCRIPT
    fake_test = tmp_path / planner._PREVIEW_WATCHDOG_TEST
    fake_wd.parent.mkdir(parents=True, exist_ok=True)
    fake_test.parent.mkdir(parents=True, exist_ok=True)
    fake_wd.write_text("# drifted watchdog without required constants\n", encoding="utf-8")
    fake_test.write_text(test_live, encoding="utf-8")
    monkeypatch.setattr(planner, "ROOT", tmp_path)

    with pytest.raises(ValueError, match="PREVIEW_WATCHDOG_CONST_ANCHOR_DRIFT"):
        capability.builder(
            SimpleNamespace(incident_id=planner._PREVIEW_WATCHDOG_INCIDENT),
            {"base_sha": "a" * 40},
        )


def test_canonical_ingress_recipe_handles_evolved_imports_and_detects_missing_os_or_tempfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capability = planner._CAPABILITIES["CANONICAL_JOB_INGRESS"]
    incident = SimpleNamespace(target_paths=capability.required_paths)

    recipe = capability.builder(incident, {"base_sha": "a" * 40})
    pub_live = (REPO_ROOT / planner._CANONICAL_INGRESS_PUBLISHER).read_text(encoding="utf-8")
    first_action = recipe["actions"][0]
    assert first_action["path"] == planner._CANONICAL_INGRESS_PUBLISHER
    assert first_action["expected_count"] == 1
    assert first_action["expected_sha256"] == hashlib.sha256(pub_live.encode("utf-8")).hexdigest()
    assert pub_live.count(first_action["old"]) == 1
    assert "import contextlib" in first_action["new"]
    assert "import fcntl" in first_action["new"]
    assert "import time" in first_action["new"]
    assert "import os" in first_action["new"]
    assert "import tempfile" in first_action["new"]

    # Real drift: evolved imports missing required `os` or `tempfile` must still raise
    fake_pub = tmp_path / planner._CANONICAL_INGRESS_PUBLISHER
    fake_test = tmp_path / planner._CANONICAL_INGRESS_TEST
    fake_pub.parent.mkdir(parents=True, exist_ok=True)
    fake_test.parent.mkdir(parents=True, exist_ok=True)
    fake_test.write_text(
        (REPO_ROOT / planner._CANONICAL_INGRESS_TEST).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setattr(planner, "ROOT", tmp_path)

    for missing_import in ("import os\n", "import tempfile\n"):
        drifted = pub_live.replace(missing_import, "", 1)
        fake_pub.write_text(drifted, encoding="utf-8")
        with pytest.raises(ValueError, match="CANONICAL_INGRESS_IMPORT_ANCHOR_DRIFT"):
            capability.builder(incident, {"base_sha": "a" * 40})


def test_isolated_repair_verifiable_rollback_and_dynamic_knowledge_lesson_provenance(
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "isolated_ws"
    state_root = tmp_path / "isolated_state"

    outcome = auto_loop.execute_isolated_repair_with_verifiable_rollback(
        incident_id="INC-ML04-ISOLATED-RECOVERY-001",
        source_job_id="SRC-JOB-ML04-FAIL-001",
        repair_job_id="REP-JOB-ML04-FIX-001",
        problem_signature="ANCHOR_DRIFT_GUARD_FAIL",
        capability_code="ML04_ISOLATED_GUARD_REPAIR_V1",
        target_rel_path="tools/mirror_sync/isolated_target_sample.py",
        initial_content="def guard_status() -> str:\n    return 'STALE'\n",
        old_text="    return 'STALE'\n",
        new_text="    return 'CONVERGED'\n",
        root_cause="Target helper returned STALE before converged anchor check.",
        guardrail="tools/mirror_sync/worker_repair_planner.py",
        prevention_rule="Require exact anchor and SHA-256 verification with isolated rollback proof.",
        isolated_workspace_root=ws_root,
        isolated_state_root=state_root,
    )

    assert outcome["status"] == "CERTIFIED_WITH_VERIFIED_ROLLBACK"
    assert outcome["rollback_verified"] is True
    assert outcome["production_touched"] is False
    assert outcome["grants_permissions"] is False
    assert outcome["auto_enables_capability"] is False
    assert outcome["requires_human_review_for_policy_change"] is True

    # Verify exact SHA-bound rollback restored the pre-repair tree SHA and file digest
    assert outcome["repaired_tree_sha"] != outcome["pre_repair_tree_sha"]
    assert outcome["post_rollback_tree_sha"] == outcome["pre_repair_tree_sha"]
    assert outcome["post_rollback_file_sha256"] == outcome["pre_repair_file_sha256"]

    # Verify canonical read-only provenance verifier accepts the persisted dynamic lesson
    verified = history_ro.verified_knowledge_lessons(state_root)
    assert len(verified) == 1
    assert history_ro.count_verified_knowledge_lessons(state_root) == 1

    lesson = verified[0]
    assert lesson["schema"] == "edarsahub.worker-knowledge-lesson.v1"
    assert lesson["source_job_id"] == "SRC-JOB-ML04-FAIL-001"
    assert lesson["certified_repair_job_id"] == "REP-JOB-ML04-FIX-001"
    assert lesson["certified_commit_sha"] == outcome["repaired_commit_sha"]
    assert lesson["certified_source_sha"] == outcome["repaired_commit_sha"]
    assert lesson["attestation_sha256"] == outcome["attestation_sha256"]
    assert lesson["published_result_sha256"] == outcome["published_result_sha256"]
    assert lesson["grants_permissions"] is False
    assert lesson["auto_enables_capability"] is False
    assert lesson["requires_human_review_for_policy_change"] is True
    assert lesson["production_touched"] is False

    # Learned capability persisted in isolated state root passes canonical schema normalization
    cap_path = Path(outcome["learned_capability"]["path"])
    assert cap_path.is_file()
    cap = cap_registry.normalize_learned_capability(json.loads(cap_path.read_text(encoding="utf-8")))
    assert cap.code == "ML04_ISOLATED_GUARD_REPAIR_V1"

    # Idempotency check on repeated registration with identical verified causal evidence
    duplicate = auto_loop.record_certified_repair_lesson(
        "INC-ML04-ISOLATED-RECOVERY-001",
        causal_evidence={
            "incident_id": "INC-ML04-ISOLATED-RECOVERY-001",
            "source_job_id": "SRC-JOB-ML04-FAIL-001",
            "certified_repair_job_id": "REP-JOB-ML04-FIX-001",
            "problem_signature": "ANCHOR_DRIFT_GUARD_FAIL",
            "failure_class": lesson["failure_class"],
            "certified_commit_sha": outcome["repaired_commit_sha"],
            "certified_source_sha": outcome["repaired_commit_sha"],
            "attestation_sha256": outcome["attestation_sha256"],
            "published_result_sha256": outcome["published_result_sha256"],
            "root_cause": "Target helper returned STALE before converged anchor check.",
            "guardrail": "tools/mirror_sync/worker_repair_planner.py",
            "prevention_rule": "Require exact anchor and SHA-256 verification with isolated rollback proof.",
            "production_touched": False,
        },
        state_root=state_root,
    )
    assert duplicate["status"] == "ALREADY_RECORDED"
    assert duplicate["grants_permissions"] is False
    assert duplicate["auto_enables_capability"] is False
    assert duplicate["requires_human_review_for_policy_change"] is True


def test_dynamic_knowledge_lesson_and_isolated_recovery_fail_closed(tmp_path: Path) -> None:
    state_root = tmp_path / "fail_closed_state"
    inc_dir = state_root / "maintenance" / "incidents"
    inc_dir.mkdir(parents=True, exist_ok=True)
    inc_id = "INC-FAIL-CLOSED-001"
    (inc_dir / f"{inc_id}.json").write_text(
        json.dumps(
            {
                "incident_id": inc_id,
                "state": "CERTIFIED",
                "production_touched": False,
                "source_job_id": "SRC-FC-001",
                "repair_job_id": "REP-FC-001",
                "problem_signature": "FAIL_CLOSED_SIG",
                "repair_commit_sha": "a" * 40,
                "repair_result_sha256": "b" * 64,
            }
        ),
        encoding="utf-8",
    )

    base_evidence = {
        "incident_id": inc_id,
        "source_job_id": "SRC-FC-001",
        "certified_repair_job_id": "REP-FC-001",
        "problem_signature": "FAIL_CLOSED_SIG",
        "certified_commit_sha": "a" * 40,
        "certified_source_sha": "a" * 40,
        "attestation_sha256": "c" * 64,
        "published_result_sha256": "d" * 64,
        "root_cause": "Missing verification file.",
        "guardrail": "worker_repair_auto_loop.record_certified_repair_lesson",
        "prevention_rule": "Require verified terminal files on disk.",
        "production_touched": False,
    }

    # 1. Missing terminal result files on disk -> fail closed
    missing_files = auto_loop.record_certified_repair_lesson(
        inc_id,
        causal_evidence=base_evidence,
        state_root=state_root,
    )
    assert missing_files["status"] == "CAUSAL_EVIDENCE_REQUIRED"
    assert history_ro.verified_knowledge_lessons(state_root) == []

    # 2. Incomplete provenance (missing attestation_sha256) -> fail closed
    incomplete = dict(base_evidence)
    incomplete.pop("attestation_sha256")
    res_incomplete = auto_loop.record_certified_repair_lesson(
        inc_id,
        causal_evidence=incomplete,
        state_root=state_root,
    )
    assert res_incomplete["status"] == "CAUSAL_EVIDENCE_REQUIRED"

    # 3. production_touched=True -> strictly forbidden
    prod_res = auto_loop.record_certified_repair_lesson(
        inc_id,
        causal_evidence={**base_evidence, "production_touched": True},
        state_root=state_root,
    )
    assert prod_res["status"] == "PRODUCTION_FORBIDDEN"

    # 4. Attempted permission or capability auto-escalation -> strictly forbidden
    for bad_policy in (
        {"grants_permissions": True},
        {"auto_enables_capability": True},
        {"requires_human_review_for_policy_change": False},
    ):
        esc_res = auto_loop.record_certified_repair_lesson(
            inc_id,
            causal_evidence={**base_evidence, **bad_policy},
            state_root=state_root,
        )
        assert esc_res["status"] == "POLICY_ESCALATION_FORBIDDEN"

    # 5. Isolated recovery rejects production_allowed=True and live repo paths
    with pytest.raises(ValueError, match="ISOLATED_REPAIR_PRODUCTION_FORBIDDEN"):
        auto_loop.execute_isolated_repair_with_verifiable_rollback(
            incident_id="INC-BAD-PROD",
            source_job_id="SRC-BAD-1",
            repair_job_id="REP-BAD-1",
            problem_signature="SIG_BAD",
            capability_code="CAP_BAD_TEST",
            target_rel_path="tools/mirror_sync/sample.py",
            initial_content="x = 1\n",
            old_text="x = 1\n",
            new_text="x = 2\n",
            root_cause="test",
            guardrail="test",
            prevention_rule="test",
            isolated_workspace_root=tmp_path / "ws_bad",
            isolated_state_root=tmp_path / "st_bad",
            production_allowed=True,
        )

    with pytest.raises(ValueError, match="ISOLATED_WORKSPACE_MUST_BE_OUTSIDE_LIVE_REPO"):
        auto_loop.execute_isolated_repair_with_verifiable_rollback(
            incident_id="INC-BAD-ROOT",
            source_job_id="SRC-BAD-2",
            repair_job_id="REP-BAD-2",
            problem_signature="SIG_BAD_2",
            capability_code="CAP_BAD_TEST_2",
            target_rel_path="tools/mirror_sync/sample.py",
            initial_content="x = 1\n",
            old_text="x = 1\n",
            new_text="x = 2\n",
            root_cause="test",
            guardrail="test",
            prevention_rule="test",
            isolated_workspace_root=auto_loop.ROOT,
            isolated_state_root=tmp_path / "st_bad_2",
        )


def test_autonomous_engineering_recognizes_qa_stress_pass_recovery_probe_and_all_learned_capabilities(
    tmp_path: Path,
) -> None:
    qroot = tmp_path / "queue"
    res_dir = qroot / "results"
    pub_dir = qroot / "published"
    learned_dir = qroot / "maintenance" / "learned_capabilities"
    lessons_dir = qroot / "maintenance" / "knowledge_lessons"
    for directory in (res_dir, pub_dir, learned_dir, lessons_dir):
        directory.mkdir(parents=True, exist_ok=True)

    # 1. QA Stress 1M result emitted by isolated_load_executor with status="PASS"
    stress_1m_id = "BOS-QA-STRESS-1M-PASS-001"
    (res_dir / f"{stress_1m_id}.json").write_text(
        json.dumps(
            {
                "job_id": stress_1m_id,
                "production_touched": False,
                "checks": [
                    {
                        "type": "qa_stress_isolated_load",
                        "status": "PASS",
                        "qa_stress_evidence": {
                            "status": "PASS",
                            "summary_metrics": {"highest_tier_completed": 1_000_000},
                            "recovery_probe": {"recovery_verified": True},
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (pub_dir / f"{stress_1m_id}.json").write_text(
        "certification=CERTIFIED_READ_ONLY\npublished=2026-12-15T00:00:00Z\n",
        encoding="utf-8",
    )

    # 2. QA Stress emergency stop result using canonical "recovery_probe" key
    stress_stop_id = "BOS-QA-STRESS-STOP-001"
    (res_dir / f"{stress_stop_id}.json").write_text(
        json.dumps(
            {
                "job_id": stress_stop_id,
                "production_touched": False,
                "checks": [
                    {
                        "type": "qa_stress_isolated_load",
                        "status": "PASS",
                        "qa_stress_evidence": {
                            "status": "EMERGENCY_STOP_CERTIFIED",
                            "recovery_probe": {"recovery_verified": True},
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (pub_dir / f"{stress_stop_id}.json").write_text(
        "certification=CERTIFIED_READ_ONLY\npublished=2026-12-15T00:00:00Z\n",
        encoding="utf-8",
    )

    # 3. Runtime learned capability (distinct from SEED_DIR capabilities)
    runtime_cap = {
        "schema": cap_registry.SCHEMA,
        "code": "ML04_RUNTIME_CAP_COUNT_TEST",
        "problem_signature": "ML04_RUNTIME_SIG",
        "incident_ids": ["INC-ML04-CAP-COUNT"],
        "incident_patterns": [],
        "required_paths": ["tools/mirror_sync/worker_repair_planner.py"],
        "objective": "Count runtime + seeded learned capabilities accurately.",
        "actions": [
            {
                "type": "replace_text",
                "path": "tools/mirror_sync/worker_repair_planner.py",
                "old": "a",
                "new": "b",
                "expected_count": 1,
            }
        ],
        "checks": [{"type": "git_diff_check"}],
        "evidence": {
            "source_job_id": "SRC-CAP-1",
            "blocker_signature": "ML04_RUNTIME_SIG",
            "certified": True,
            "certification": "CERTIFIED",
        },
        "learned_from_incident": "INC-ML04-CAP-COUNT",
        "reusable": False,
        "production_allowed": False,
    }
    (learned_dir / "ML04_RUNTIME_CAP_COUNT_TEST.json").write_text(
        json.dumps(runtime_cap),
        encoding="utf-8",
    )

    # 4. Two legacy unverified lesson files (no terminal repair provenance on disk)
    for idx in (1, 2):
        (lessons_dir / f"LESSON-LEGACY-UNVERIFIED-{idx}.json").write_text(
            json.dumps({"lesson_id": f"LESSON-LEGACY-UNVERIFIED-{idx}", "certification": "CERTIFIED"}),
            encoding="utf-8",
        )

    sustained = ae.evaluate_sustained_autonomy_window(
        state_root=qroot,
        handoff_triage={"unassigned_no_executor_count": 0},
        handoff_graph={"cycle_count": 0},
        lessons_count=2,
        ux_certified=False,
    )
    assert sustained["criteria"]["qa_stress_1m_and_emergency_stop_certified"] is True
    assert sustained["verified_knowledge_lessons_count"] == 0
    assert sustained["criteria"]["knowledge_loop_lessons_min_5"] is False

    # Count seeded capabilities independently to verify union & deduplication
    seeded_codes = set()
    if cap_registry.SEED_DIR.is_dir():
        for seed_file in sorted(cap_registry.SEED_DIR.glob("*.json")):
            seeded_codes.add(
                cap_registry.normalize_learned_capability(
                    json.loads(seed_file.read_text(encoding="utf-8"))
                ).code
            )

    report = ae.evaluate_autonomous_engineering_readiness(
        repo_root=REPO_ROOT,
        state_root=qroot,
    )
    expected_total_caps = len(seeded_codes | {"ML04_RUNTIME_CAP_COUNT_TEST"})
    assert report["queue_telemetry"]["learned_capabilities_count"] == expected_total_caps
    assert report["autonomous_pillars"]["APRENDIZAJE_CONTINUO"]["learned_capabilities_count"] == expected_total_caps
    assert report["autonomous_pillars"]["APRENDIZAJE_CONTINUO"]["knowledge_lessons_count"] == 0
    assert report["autonomous_pillars"]["APRENDIZAJE_CONTINUO"]["legacy_unverified_lessons_count"] == 2

    # Honest certification formulas MUST remain uninflated
    assert report["autonomous_pillars"]["APRENDIZAJE_CONTINUO"]["status"] == "PARTIAL"
    assert report["provider_interchangeability"]["runtime_execution_evidence"]["verified"] is False
    assert report["m4_non_compensatory_scorecard"]["m4_effective"] is False
    assert report["autonomy_level"]["current_level"] == "A2"
