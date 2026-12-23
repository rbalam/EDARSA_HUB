from tools.mirror_sync.worker_result_semantic_extract import build_report, failure_report


def test_build_report_derives_fail_closed_when_required_fields_are_missing() -> None:
    payload = {
        "job_id": "SOURCE-R2",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "certification": "CERTIFIED_READ_ONLY",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
    }
    report = build_report(
        payload,
        {"required_semantic_fields": ["gate3_allowed"]},
        {
            "source_result_read_status": "RESULT_READ_OK",
            "source_result_loader": "git_show:x",
        },
    )

    assert report["status"] == "PASS"
    assert report["runtime_gap_confirmed"] is False
    assert report["gate3_allowed"] is False
    assert report["bridge_verdict"] == "SOURCE_SEMANTIC_FIELDS_DERIVED_FAIL_CLOSED"
    assert report["source_semantic_fields_complete"] is False
    assert "gate3_allowed" in report["source_missing_semantic_fields"]
    assert report["semantic_fields_complete"] is True
    assert report["missing_semantic_fields"] == []
    assert report["semantic_fields"]["gate3_allowed"] is False
    assert report["semantic_fields"]["last_gate_executed"] == "SOURCE-R2"
    assert report["semantic_fields"]["last_gate_certified"] is False
    assert report["semantic_fields"]["blocking_reason_if_any"] == "SOURCE_SEMANTIC_FIELDS_MISSING"
    assert report["next_allowed_step"] == "GATE3_HOLD_PENDING_EXPLICIT_SEMANTIC_FIELDS"


def test_build_report_allows_only_explicit_complete_gate3() -> None:
    payload = {
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "certification": "CERTIFIED_READ_ONLY",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "decision": {
            "gate3_allowed": True,
            "last_gate_executed": "Gate2",
            "last_gate_certified": "Gate2",
            "real_implementation_percent": 95,
            "next_allowed_gate": "Gate3",
            "blocking_reason_if_any": "",
        },
    }
    report = build_report(
        payload,
        {},
        {
            "source_result_read_status": "RESULT_READ_OK",
            "source_result_loader": "git_show:x",
        },
    )
    assert report["source_semantic_fields_complete"] is True
    assert report["semantic_fields_complete"] is True
    assert report["gate3_allowed"] is True
    assert report["bridge_verdict"] == "SOURCE_SEMANTIC_FIELDS_COMPLETE_GATE3_ALLOWED"


def test_failure_report_is_fail_closed() -> None:
    report = failure_report(
        {"required_semantic_fields": ["gate3_allowed"]},
        {"source_result_read_status": "RESULT_READ_FAILED"},
    )
    assert report["status"] == "FAIL"
    assert report["runtime_gap_confirmed"] is True
    assert report["gate3_allowed"] is False


def test_canonical_compatibility_resolves_execution_base_sha_and_repository_evidence_with_provenance() -> None:
    sha = "dfc9e0f82cf94adf502d6376fd19d68baac13fe3"
    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "EDARSAHUB-BOS-WORKER-REPAIR-KNOWLEDGE-GATE1-READONLY-R1-20261022",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "certification": "CERTIFIED_READ_ONLY",
        "certification_basis": "READ_ONLY_REPOSITORY_PASS_PLUS_SANITIZED_EVIDENCE",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "base_sha": sha,
        "summary_es": "Resumen canonico de lectura.",
        "repository_contract_evidence": {
            "checks": [
                {
                    "status": "PASS",
                    "mode": "READ_ONLY_REPOSITORY",
                    "summary": {"matched_files": 1, "scanned_files": 1, "skipped_sensitive": 0},
                    "truncated": False,
                    "evidence": [
                        {
                            "path": "tools/mirror_sync/worker_repair_capability_registry.py",
                            "matched_terms": ["register_learned_capability"],
                            "candidate_ownership": "tools",
                            "symbols": ["register_learned_capability"],
                            "imports": [],
                            "routes": [],
                            "tables_referenced": [],
                            "helpers": [],
                            "connections": [],
                            "rbac_contracts": [],
                            "scheduler_contracts": [],
                            "integrations": [],
                            "secret_raw_leak": "must-be-dropped",
                        }
                    ],
                }
            ]
        },
    }
    report = build_report(
        payload,
        {
            "required_semantic_fields": [
                "repository_evidence",
                "certification_basis",
                "execution_base_sha",
                "summary_es",
            ]
        },
        {
            "source_result_read_status": "RESULT_READ_OK",
            "source_result_loader": "git_show:origin/worker/results:worker_queue/results/EDARSAHUB-BOS-WORKER-REPAIR-KNOWLEDGE-GATE1-READONLY-R1-20261022.json",
        },
    )

    assert report["status"] == "PASS"
    assert report["semantic_fields"]["execution_base_sha"] == sha
    assert report["semantic_fields"]["certification_basis"] == "READ_ONLY_REPOSITORY_PASS_PLUS_SANITIZED_EVIDENCE"
    assert report["semantic_fields"]["summary_es"] == "Resumen canonico de lectura."
    repo_ev = report["semantic_fields"]["repository_evidence"]
    assert isinstance(repo_ev, dict)
    assert repo_ev["checks"][0]["evidence"][0]["path"] == "tools/mirror_sync/worker_repair_capability_registry.py"
    assert "secret_raw_leak" not in repo_ev["checks"][0]["evidence"][0]

    assert report["semantic_field_provenance"]["execution_base_sha"] == {
        "status": "DERIVED_CANONICAL_COMPATIBILITY",
        "source_key": "base_sha",
        "derivation": "PUBLISHED_WORKER_RESULT_BASE_SHA_INVARIANT",
    }
    assert report["semantic_field_provenance"]["repository_evidence"] == {
        "status": "DERIVED_CANONICAL_COMPATIBILITY",
        "source_key": "repository_contract_evidence",
        "derivation": "PUBLISHED_SANITIZED_REPOSITORY_CONTRACT_EVIDENCE",
    }
    assert "execution_base_sha" not in report["source_missing_semantic_fields"]
    assert "repository_evidence" not in report["source_missing_semantic_fields"]
    assert "execution_base_sha" in report["source_explicit_missing_semantic_fields"]
    assert "repository_evidence" in report["source_explicit_missing_semantic_fields"]

    # Crucial contract invariant: compatibility of provenance/evidence fields never opens Gate 3
    assert report["source_semantic_fields_complete"] is False
    assert report["semantic_fields_complete"] is True
    assert report["missing_semantic_fields"] == []
    assert report["gate3_allowed"] is False
    assert report["bridge_verdict"] == "SOURCE_SEMANTIC_FIELDS_DERIVED_FAIL_CLOSED"
    assert report["next_allowed_step"] == "GATE3_HOLD_PENDING_EXPLICIT_SEMANTIC_FIELDS"
    assert report["semantic_fields"]["gate3_allowed"] is False
    assert report["semantic_fields"]["blocking_reason_if_any"] == "SOURCE_SEMANTIC_FIELDS_MISSING"
    assert report["semantic_fields"]["next_allowed_gate"] == "GATE3_HOLD_PENDING_EXPLICIT_SEMANTIC_FIELDS"


def test_invalid_base_sha_or_failed_repository_contract_evidence_fails_closed() -> None:
    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "SOURCE-INVALID",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "base_sha": "not-a-valid-40-hex-sha",
        "repository_contract_evidence": {
            "checks": [
                {
                    "status": "FAIL",
                    "mode": "READ_ONLY_REPOSITORY",
                    "evidence": [],
                }
            ]
        },
    }
    report = build_report(
        payload,
        {
            "required_semantic_fields": [
                "execution_base_sha",
                "repository_evidence",
            ]
        },
        {
            "source_result_read_status": "RESULT_READ_OK",
            "source_result_loader": "git_show:x",
        },
    )

    assert report["semantic_fields"]["execution_base_sha"] is None
    assert report["semantic_fields"]["repository_evidence"] is None
    assert "execution_base_sha" in report["source_missing_semantic_fields"]
    assert "repository_evidence" in report["source_missing_semantic_fields"]
    assert report["semantic_field_provenance"]["execution_base_sha"]["status"] == "MISSING_OR_UNVERIFIED"
    assert report["semantic_field_provenance"]["repository_evidence"]["status"] == "MISSING_OR_UNVERIFIED"
    assert report["source_semantic_fields_complete"] is False
    assert report["gate3_allowed"] is False
    assert report["next_allowed_step"] == "GATE3_HOLD_PENDING_EXPLICIT_SEMANTIC_FIELDS"


def test_publisher_preserves_execution_base_sha_and_sanitized_semantic_provenance_fields() -> None:
    from tools.mirror_sync.universal_job_result_publisher import sanitize

    sha = "43d28b3196516eb3fc4e44392806c658df577da2"
    source_sha = "dfc9e0f82cf94adf502d6376fd19d68baac13fe3"
    semantic_report = build_report(
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "EDARSAHUB-BOS-WORKER-REPAIR-KNOWLEDGE-GATE1-READONLY-R1-20261022",
            "status": "READ_ONLY_COMPLETE",
            "tests": "PASS",
            "quality_gate": "PASS",
            "certification": "CERTIFIED_READ_ONLY",
            "certification_basis": "READ_ONLY_REPOSITORY_PASS_PLUS_SANITIZED_EVIDENCE",
            "work_completion": "COMPLETE",
            "percent_complete": 100,
            "production_touched": False,
            "files_changed": [],
            "blockers": [],
            "base_sha": source_sha,
            "summary_es": "Resumen.",
            "repository_contract_evidence": {
                "checks": [
                    {
                        "status": "PASS",
                        "mode": "READ_ONLY_REPOSITORY",
                        "summary": {"matched_files": 1},
                        "truncated": False,
                        "evidence": [{"path": "tools/mirror_sync/worker_repair_planner.py", "matched_terms": ["x"]}],
                    }
                ]
            },
        },
        {
            "required_semantic_fields": [
                "repository_evidence",
                "certification_basis",
                "execution_base_sha",
                "summary_es",
            ]
        },
        {
            "source_result_read_status": "RESULT_READ_OK",
            "source_result_loader": "git_show:origin/worker/results:worker_queue/results/EDARSAHUB-BOS-WORKER-REPAIR-KNOWLEDGE-GATE1-READONLY-R1-20261022.json",
        },
    )

    result = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "SEMANTIC-EXTRACT-JOB-TEST",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "base_sha": sha,
        "execution_base_sha": sha,
        "requested_base_sha": "invalid-sha-must-be-dropped",
        "checks": [
            {
                "type": "worker_result_semantic_extract",
                "status": "PASS",
                "returncode": 0,
                "semantic_evidence": semantic_report,
            }
        ],
    }

    public = sanitize(result)
    assert public["base_sha"] == sha
    assert public["execution_base_sha"] == sha
    assert "requested_base_sha" not in public
    assert public["source_semantic_fields_complete"] is False
    assert public["semantic_fields_complete"] is True
    assert public["gate3_allowed"] is False
    assert public["next_allowed_step"] == "GATE3_HOLD_PENDING_EXPLICIT_SEMANTIC_FIELDS"
    assert "execution_base_sha" not in public["source_missing_semantic_fields"]
    assert "repository_evidence" not in public["source_missing_semantic_fields"]
    assert "execution_base_sha" in public["source_explicit_missing_semantic_fields"]
    assert "repository_evidence" in public["source_explicit_missing_semantic_fields"]
    assert public["semantic_fields"]["execution_base_sha"] == source_sha
    assert public["semantic_fields"]["repository_evidence"]["checks"][0]["evidence"][0]["path"] == "tools/mirror_sync/worker_repair_planner.py"
    assert public["semantic_field_provenance"]["execution_base_sha"]["source_key"] == "base_sha"
    assert public["semantic_field_provenance"]["repository_evidence"]["source_key"] == "repository_contract_evidence"


def test_sec01_recursive_sanitization_blocks_fictitious_secrets_bombs_types_and_oversized_fields() -> None:
    import json
    from tools.mirror_sync.universal_job_result_publisher import sanitize

    fake_token_kv = "tok" + "en=FICTITIOUS_TEST_TOKEN_987654"
    fake_api_kv = "api" + "_key=FICTITIOUS_API_KEY_987654"
    deep_bomb = {"l1": {"l2": {"l3": {"l4": {"l5": {"l6": "too-deep"}}}}}}
    oversized_str = "X" * 5000

    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "SEC01-SOURCE",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "summary_es": f"Resumen limpio pero con {fake_token_kv} embebido.",
        "certification_basis": f"BAD_BASIS_{fake_api_kv}",
        "custom_nested_payload": {"safe_label": "ok", "auth_token": "FICTITIOUS_RAW_VALUE"},
        "custom_deep_bomb": deep_bomb,
        "custom_oversized": oversized_str,
        "repository_contract_evidence": {
            "checks": [
                {
                    "status": "PASS",
                    "mode": "READ_ONLY_REPOSITORY",
                    "summary": {"matched_files": 1, "secret_extra_key": fake_token_kv},
                    "truncated": False,
                    "evidence": [{"path": "backend/server.py", "matched_terms": ["x"]}],
                }
            ]
        },
        "decision": {
            "gate3_allowed": "true",
            "last_gate_executed": "Gate2",
            "last_gate_certified": True,
            "real_implementation_percent": 150,
            "next_allowed_gate": "Gate3",
            "blocking_reason_if_any": fake_api_kv,
        },
    }

    report = build_report(
        payload,
        {
            "required_semantic_fields": [
                "summary_es",
                "certification_basis",
                "custom_nested_payload",
                "custom_deep_bomb",
                "custom_oversized",
                "repository_evidence",
            ]
        },
        {"source_result_read_status": "RESULT_READ_OK", "source_result_loader": "git_show:x"},
    )

    assert report["gate3_allowed"] is False
    assert report["source_semantic_fields_complete"] is False
    assert report["semantic_fields"]["gate3_allowed"] is False
    assert report["semantic_fields"]["real_implementation_percent"] is None
    assert report["semantic_fields"]["certification_basis"] is None
    assert report["semantic_fields"]["custom_deep_bomb"] is None
    assert report["semantic_fields"]["custom_oversized"] is None
    assert report["semantic_fields"]["repository_evidence"] is None
    assert report["semantic_fields"]["custom_nested_payload"] == {
        "safe_label": "ok",
        "auth_token": "[REDACTED]",
    }
    assert "[REDACTED]" in report["semantic_fields"]["summary_es"]
    serialized_report = json.dumps(report, sort_keys=True)
    assert "FICTITIOUS_TEST_TOKEN_987654" not in serialized_report
    assert "FICTITIOUS_API_KEY_987654" not in serialized_report
    assert "FICTITIOUS_RAW_VALUE" not in serialized_report

    tampered_report = dict(report)
    tampered_report["gate3_allowed"] = True
    tampered_report["source_semantic_fields_complete"] = True
    tampered_report["semantic_fields"] = {
        **report["semantic_fields"],
        "gate3_allowed": True,
        "injected_bomb": deep_bomb,
        "auth_credential": "FICTITIOUS_RAW_VALUE",
    }
    tampered_report["semantic_field_provenance"] = {
        **report["semantic_field_provenance"],
        "gate3_allowed": {
            "status": "SPOOFED_PROVENANCE_STATUS",
            "source_key": "secret_token_key",
            "derivation": "SPOOFED_DERIVATION",
        },
    }

    public = sanitize(
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "SEC01-PUB",
            "status": "READ_ONLY_COMPLETE",
            "tests": "PASS",
            "quality_gate": "PASS",
            "production_touched": False,
            "summary_es": f"Public summary {fake_token_kv}",
            "checks": [
                {
                    "type": "worker_result_semantic_extract",
                    "status": "PASS",
                    "returncode": 0,
                    "semantic_evidence": tampered_report,
                }
            ],
        }
    )

    assert public["gate3_allowed"] is False
    assert public["source_semantic_fields_complete"] is False
    assert public["semantic_fields"]["gate3_allowed"] is False
    assert public["semantic_fields"]["injected_bomb"] is None
    assert "auth_credential" not in public["semantic_fields"]
    assert public["semantic_field_provenance"]["gate3_allowed"]["status"] == "INVALID_OR_UNVERIFIED_EXPLICIT_VALUE"
    assert public["semantic_field_provenance"]["gate3_allowed"]["source_key"] is None
    assert "[REDACTED]" in public["summary_es"]
    serialized_public = json.dumps(public, sort_keys=True)
    assert "FICTITIOUS_TEST_TOKEN_987654" not in serialized_public
    assert "FICTITIOUS_RAW_VALUE" not in serialized_public


def test_sec02_rejects_nonexistent_git_commit_sha_even_when_40_hex() -> None:
    from tools.mirror_sync.universal_job_result_publisher import sanitize

    fake_sha = "f" * 40
    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "SEC02-FAKE-SHA",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
        "base_sha": fake_sha,
        "execution_base_sha": fake_sha,
    }
    report = build_report(
        payload,
        {"required_semantic_fields": ["execution_base_sha"]},
        {"source_result_read_status": "RESULT_READ_OK", "source_result_loader": "git_show:x"},
    )
    assert report["semantic_fields"]["execution_base_sha"] is None
    assert report["semantic_field_provenance"]["execution_base_sha"]["status"] == "INVALID_OR_UNVERIFIED_EXPLICIT_VALUE"
    assert report["source_semantic_fields_complete"] is False
    assert report["gate3_allowed"] is False

    public = sanitize(
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "SEC02-PUB",
            "status": "READ_ONLY_COMPLETE",
            "tests": "PASS",
            "quality_gate": "PASS",
            "production_touched": False,
            "base_sha": fake_sha,
            "execution_base_sha": fake_sha,
            "requested_base_sha": fake_sha,
        }
    )
    assert "base_sha" not in public
    assert "execution_base_sha" not in public
    assert "requested_base_sha" not in public


def test_sec03_rejects_sha_conflicts_and_blocks_nested_bfs_decision_spoofing() -> None:
    from tools.mirror_sync.universal_job_result_publisher import sanitize

    sha_a = "dfc9e0f82cf94adf502d6376fd19d68baac13fe3"
    sha_b = "43d28b3196516eb3fc4e44392806c658df577da2"

    # Conflict between base_sha, execution_base_sha, and concurrency.pickup.execution_base_sha
    # plus nested untrusted decision fields attempting BFS spoofing
    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "SEC03-CONFLICT-AND-BFS",
        "status": "READ_ONLY_COMPLETE",
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "base_sha": sha_a,
        "execution_base_sha": sha_a,
        "concurrency": {"pickup": {"execution_base_sha": sha_b}},
        "checks": [
            {
                "type": "untrusted_nested_check",
                "output": {
                    "gate3_allowed": True,
                    "last_gate_executed": "Gate2",
                    "last_gate_certified": True,
                    "real_implementation_percent": 100,
                    "next_allowed_gate": "Gate3",
                    "blocking_reason_if_any": "",
                },
            }
        ],
    }

    report = build_report(
        payload,
        {"required_semantic_fields": ["execution_base_sha"]},
        {"source_result_read_status": "RESULT_READ_OK", "source_result_loader": "git_show:x"},
    )
    assert report["semantic_fields"]["execution_base_sha"] is None
    assert report["semantic_field_provenance"]["execution_base_sha"]["status"] == "INVALID_OR_UNVERIFIED_EXPLICIT_VALUE"
    assert report["semantic_fields"]["gate3_allowed"] is False
    assert report["semantic_field_provenance"]["gate3_allowed"]["status"] == "MISSING_IN_SOURCE"
    assert report["source_semantic_fields_complete"] is False
    assert report["gate3_allowed"] is False

    public = sanitize(payload)
    assert "base_sha" not in public
    assert "execution_base_sha" not in public


def test_sec04_multiple_semantic_checks_aggregate_fail_closed_in_publisher() -> None:
    from tools.mirror_sync.universal_job_result_publisher import sanitize

    allow_report = build_report(
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "GATE2-ALLOW",
            "status": "READ_ONLY_COMPLETE",
            "tests": "PASS",
            "quality_gate": "PASS",
            "production_touched": False,
            "files_changed": [],
            "blockers": [],
            "decision": {
                "gate3_allowed": True,
                "last_gate_executed": "Gate2",
                "last_gate_certified": True,
                "real_implementation_percent": 100,
                "next_allowed_gate": "GATE3_PREP_ALLOWED",
                "blocking_reason_if_any": "",
            },
        },
        {},
        {"source_result_read_status": "RESULT_READ_OK", "source_result_loader": "git_show:x"},
    )
    hold_report = build_report(
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "GATE2-HOLD",
            "status": "READ_ONLY_COMPLETE",
            "tests": "PASS",
            "quality_gate": "PASS",
            "production_touched": False,
            "files_changed": [],
            "blockers": [],
        },
        {},
        {"source_result_read_status": "RESULT_READ_OK", "source_result_loader": "git_show:y"},
    )

    assert allow_report["gate3_allowed"] is True
    assert hold_report["gate3_allowed"] is False

    public = sanitize(
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "MULTI-CHECK-AGGREGATION",
            "status": "READ_ONLY_COMPLETE",
            "tests": "PASS",
            "quality_gate": "PASS",
            "production_touched": False,
            "files_changed": [],
            "blockers": [],
            "checks": [
                {
                    "type": "worker_result_semantic_extract",
                    "status": "PASS",
                    "returncode": 0,
                    "semantic_evidence": allow_report,
                },
                {
                    "type": "worker_result_semantic_extract",
                    "status": "PASS",
                    "returncode": 0,
                    "semantic_evidence": hold_report,
                },
            ],
        }
    )

    assert public["gate3_allowed"] is False
    assert public["source_semantic_fields_complete"] is False
    assert public["semantic_fields"]["gate3_allowed"] is False
    assert public["bridge_verdict"] == "SOURCE_SEMANTIC_FIELDS_DERIVED_FAIL_CLOSED"
    assert public["next_allowed_step"] == "GATE3_HOLD_PENDING_EXPLICIT_SEMANTIC_FIELDS"
    assert public["semantic_fields"]["next_allowed_gate"] == "GATE3_HOLD_PENDING_EXPLICIT_SEMANTIC_FIELDS"


def test_r5b_reader_bridge_uses_canonical_bare_queue_and_verifies_commit_and_blob(tmp_path, monkeypatch):
    import json
    import subprocess
    from pathlib import Path
    from tools.mirror_sync import worker_result_semantic_extract as module

    job_id = "R5B-SEMANTIC-SOURCE"
    path = f"worker_queue/results/{job_id}.json"
    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": job_id,
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "work_completion": "COMPLETE",
        "quality_gate": "PASS",
        "tests": "PASS",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
    }
    work = tmp_path / "work"
    bare = tmp_path / ".git" / "universal-worker-queue"
    work.mkdir()
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "worker@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Worker Test"], check=True)
    target = work / path
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(payload), encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", path], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "fixture"], check=True, capture_output=True)
    commit = subprocess.run(
        ["git", "-C", str(work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    blob_sha = subprocess.run(
        ["git", "-C", str(work), "rev-parse", f"HEAD:{path}"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(
        ["git", f"--git-dir={bare}", "fetch", str(work), f"{commit}:refs/remotes/origin/worker/results"],
        check=True, capture_output=True,
    )
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "REMOTE", "origin")
    monkeypatch.setattr(module, "RESULT_BRANCH", "worker/results")

    loaded, meta = module.read_artifact({
        "source_job_id": job_id,
        "source_result": {
            "job_id": job_id, "path": path, "branch": "worker/results",
            "commit": commit, "blob_sha": blob_sha,
        },
    })
    assert loaded == payload
    assert meta["source_result_read_status"] == "RESULT_READ_OK"
    assert meta["source_result_commit"] == commit
    assert meta["source_result_blob_sha"] == blob_sha
    assert meta["source_result_loader"].startswith("git_cat_file:")

    branch_only, branch_meta = module.read_artifact({
        "source_job_id": job_id,
        "source_result": {"job_id": job_id},
    })
    assert branch_only == payload
    assert branch_meta["source_result_read_status"] == "RESULT_READ_OK"


def test_r5c_reader_bridge_prefers_application_repo_remote_for_results(tmp_path, monkeypatch):
    import json, subprocess
    from tools.mirror_sync import runtime_health_publisher
    from tools.mirror_sync import worker_result_semantic_extract as module
    job="R5C-APPLICATION-REMOTE"; path=f"worker_queue/results/{job}.json"
    payload={"schema":"edarsahub.worker-result.v2","job_id":job,"status":"INTEGRATED","certification":"PENDING_AUDIT_EVIDENCE","work_completion":"PENDING_CERTIFICATION","quality_gate":"PASS","tests":"PASS","percent_complete":95,"production_touched":False,"files_changed":["tools/mirror_sync/example.py"],"blockers":[]}
    remote=tmp_path/"origin.git"; result_work=tmp_path/"result"; app=tmp_path/"app"
    subprocess.run(["git","init","--bare",str(remote)],check=True,capture_output=True)
    subprocess.run(["git","init","-b","worker/results",str(result_work)],check=True,capture_output=True)
    for args in [["config","user.email","worker@example.invalid"],["config","user.name","Worker Test"]]: subprocess.run(["git","-C",str(result_work),*args],check=True)
    target=result_work/path; target.parent.mkdir(parents=True); target.write_text(json.dumps(payload),encoding="utf-8")
    subprocess.run(["git","-C",str(result_work),"add",path],check=True)
    subprocess.run(["git","-C",str(result_work),"commit","-m","fixture"],check=True,capture_output=True)
    commit=subprocess.run(["git","-C",str(result_work),"rev-parse","HEAD"],check=True,capture_output=True,text=True).stdout.strip()
    blob=subprocess.run(["git","-C",str(result_work),"rev-parse",f"HEAD:{path}"],check=True,capture_output=True,text=True).stdout.strip()
    subprocess.run(["git","-C",str(result_work),"push",str(remote),"HEAD:refs/heads/worker/results"],check=True,capture_output=True)
    subprocess.run(["git","init",str(app)],check=True,capture_output=True)
    for args in [["config","user.email","app@example.invalid"],["config","user.name","Application Repo"]]: subprocess.run(["git","-C",str(app),*args],check=True)
    (app/"README.md").write_text("app\n",encoding="utf-8")
    subprocess.run(["git","-C",str(app),"add","README.md"],check=True)
    subprocess.run(["git","-C",str(app),"commit","-m","app fixture"],check=True,capture_output=True)
    subprocess.run(["git","-C",str(app),"remote","add","origin",str(remote)],check=True)

    runtime_calls = []
    prompt_modes = []
    canonical_command = runtime_health_publisher.runtime_git_command
    canonical_env = runtime_health_publisher.runtime_git_env

    def tracked_runtime_git_command(*args):
        runtime_calls.append(tuple(args))
        return canonical_command(*args)

    def tracked_runtime_git_env():
        env = canonical_env()
        prompt_modes.append(env.get("GIT_TERMINAL_PROMPT"))
        return env

    monkeypatch.setattr(runtime_health_publisher, "runtime_git_command", tracked_runtime_git_command)
    monkeypatch.setattr(runtime_health_publisher, "runtime_git_env", tracked_runtime_git_env)
    monkeypatch.setattr(module,"ROOT",app); monkeypatch.setattr(module,"REMOTE","origin"); monkeypatch.setattr(module,"RESULT_BRANCH","worker/results")
    assert subprocess.run(["git","-C",str(app),"rev-parse","--verify","origin/worker/results"],check=False,capture_output=True).returncode != 0

    loaded,meta=module.read_artifact({"source_job_id":job})

    assert loaded == payload and meta["source_result_read_status"] == "RESULT_READ_OK"
    assert meta["source_result_commit"] == commit and meta["source_result_blob_sha"] == blob
    assert meta["source_result_loader"].startswith("git_cat_file:")
    assert runtime_calls == [
        ("fetch", "--no-tags", "--quiet", "origin",
         "refs/heads/worker/results:refs/remotes/origin/worker/results")
    ]
    assert prompt_modes == ["0"]


def test_r5c_reader_bridge_fails_closed_when_application_remote_unavailable(tmp_path, monkeypatch):
    import json, subprocess
    from tools.mirror_sync import worker_result_semantic_extract as module
    job="R5C-FAIL-CLOSED"; path=f"worker_queue/results/{job}.json"
    payload={"schema":"edarsahub.worker-result.v2","job_id":job,"status":"READ_ONLY_COMPLETE","certification":"CERTIFIED_READ_ONLY","work_completion":"COMPLETE","quality_gate":"PASS","tests":"PASS","percent_complete":100,"production_touched":False,"files_changed":[],"blockers":[]}
    app=tmp_path/"app"; subprocess.run(["git","init",str(app)],check=True,capture_output=True)
    for args in [["config","user.email","app@example.invalid"],["config","user.name","Application Repo"]]: subprocess.run(["git","-C",str(app),*args],check=True)
    (app/"README.md").write_text("app\n",encoding="utf-8"); subprocess.run(["git","-C",str(app),"add","README.md"],check=True)
    subprocess.run(["git","-C",str(app),"commit","-m","app fixture"],check=True,capture_output=True)
    bare=app/".git"/"universal-worker-queue"; bare.parent.mkdir(parents=True,exist_ok=True); subprocess.run(["git","init","--bare",str(bare)],check=True,capture_output=True)
    stale=tmp_path/"stale"; subprocess.run(["git","init","-b","worker/results",str(stale)],check=True,capture_output=True)
    for args in [["config","user.email","worker@example.invalid"],["config","user.name","Worker Test"]]: subprocess.run(["git","-C",str(stale),*args],check=True)
    target=stale/path; target.parent.mkdir(parents=True); target.write_text(json.dumps(payload),encoding="utf-8")
    subprocess.run(["git","-C",str(stale),"add",path],check=True); subprocess.run(["git","-C",str(stale),"commit","-m","stale"],check=True,capture_output=True)
    commit=subprocess.run(["git","-C",str(stale),"rev-parse","HEAD"],check=True,capture_output=True,text=True).stdout.strip()
    subprocess.run(["git",f"--git-dir={bare}","fetch",str(stale),f"{commit}:refs/remotes/origin/worker/results"],check=True,capture_output=True)
    monkeypatch.setattr(module,"ROOT",app); monkeypatch.setattr(module,"REMOTE","origin"); monkeypatch.setattr(module,"RESULT_BRANCH","worker/results")
    loaded,meta=module.read_artifact({"source_job_id":job})
    assert loaded is None and meta["source_result_read_status"] == "RESULT_READ_FAILED"
    assert any(x["method"]=="canonical_result_branch_fetch" and x["status"]=="FAIL" for x in meta["read_attempts"])


def test_r5b_reader_bridge_fetches_missing_canonical_results_branch(tmp_path, monkeypatch):
    import json
    import subprocess
    from tools.mirror_sync import worker_result_semantic_extract as module

    job_id = "R5B-SEMANTIC-FETCH"
    path = f"worker_queue/results/{job_id}.json"
    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": job_id,
        "status": "INTEGRATED",
        "certification": "PENDING_AUDIT_EVIDENCE",
        "work_completion": "PENDING_CERTIFICATION",
        "quality_gate": "PASS",
        "tests": "PASS",
        "percent_complete": 95,
        "production_touched": False,
        "files_changed": ["tools/mirror_sync/example.py"],
        "blockers": [],
    }
    work = tmp_path / "work"
    bare = tmp_path / ".git" / "universal-worker-queue"
    work.mkdir()
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(work), "checkout", "-b", "worker/results"],
        check=True, capture_output=True,
    )
    subprocess.run(["git", "-C", str(work), "config", "user.email", "worker@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Worker Test"], check=True)
    target = work / path
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(payload), encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", path], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "fixture"], check=True, capture_output=True)
    commit = subprocess.run(
        ["git", "-C", str(work), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    blob_sha = subprocess.run(
        ["git", "-C", str(work), "rev-parse", f"HEAD:{path}"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()

    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(
        ["git", f"--git-dir={bare}", "remote", "add", "origin", str(work)],
        check=True, capture_output=True,
    )
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "REMOTE", "origin")
    monkeypatch.setattr(module, "RESULT_BRANCH", "worker/results")

    loaded, meta = module.read_artifact({"source_job_id": job_id})

    assert loaded == payload
    assert meta["source_result_read_status"] == "RESULT_READ_OK"
    assert meta["source_result_commit"] == commit
    assert meta["source_result_blob_sha"] == blob_sha
    assert meta["source_result_loader"].startswith("git_cat_file:")
    assert any(
        item["method"] == "canonical_result_branch_fetch" and item["status"] == "PASS"
        for item in meta["read_attempts"]
    )
    assert str(work) not in json.dumps(meta, sort_keys=True)


def test_r5b_reader_bridge_fails_closed_for_noncanonical_path_and_provenance(tmp_path, monkeypatch):
    import json
    import subprocess
    from tools.mirror_sync import worker_result_semantic_extract as module

    job_id = "R5B-SEMANTIC-DENY"
    path = f"worker_queue/results/{job_id}.json"
    work = tmp_path / "work"
    bare = tmp_path / ".git" / "universal-worker-queue"
    work.mkdir()
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "worker@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Worker Test"], check=True)

    def publish_payload(payload):
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload), encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", path], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "-m", "fixture update", "--allow-empty"],
                       check=True, capture_output=True)
        commit = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"],
                                check=True, capture_output=True, text=True).stdout.strip()
        return commit

    valid = {
        "schema": "edarsahub.worker-result.v2", "job_id": job_id,
        "status": "READ_ONLY_COMPLETE", "production_touched": False,
        "tests": "PASS", "quality_gate": "PASS",
    }
    commit = publish_payload(valid)
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", f"--git-dir={bare}", "fetch", str(work),
                    f"{commit}:refs/remotes/origin/worker/results"],
                   check=True, capture_output=True)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "REMOTE", "origin")
    monkeypatch.setattr(module, "RESULT_BRANCH", "worker/results")

    denied, meta = module.read_artifact({
        "source_job_id": job_id,
        "source_result": {"job_id": job_id, "path": "../secrets.json"},
    })
    assert denied is None
    assert meta["source_result_read_status"] == "RESULT_READ_FAILED"

    invalid = dict(valid, production_touched=True)
    commit = publish_payload(invalid)
    subprocess.run(["git", f"--git-dir={bare}", "fetch", str(work),
                    f"{commit}:refs/remotes/origin/worker/results"],
                   check=True, capture_output=True)
    denied_provenance, provenance_meta = module.read_artifact({"source_job_id": job_id})
    assert denied_provenance is None
    assert provenance_meta["source_result_read_status"] == "RESULT_READ_FAILED"



def test_r5d_reader_bridge_accepts_canonical_source_result_path_without_explicit_job_id_and_rejects_traversal(tmp_path, monkeypatch):
    import json
    import subprocess
    from tools.mirror_sync import worker_result_semantic_extract as module

    job_id = "SEM-REQUEST-R5DPATHONLY000001"
    path = f"worker_queue/results/{job_id}.json"
    payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": job_id,
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "quality_gate": "PASS",
        "tests": "PASS",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
    }
    work = tmp_path / "work"
    bare = tmp_path / ".git" / "universal-worker-queue"
    work.mkdir()
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "worker@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Worker Test"], check=True)
    target = work / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload), encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", path], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "r5d fixture"], check=True, capture_output=True)
    commit = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    blob = subprocess.run(["git", "-C", str(work), "rev-parse", f"HEAD:{path}"], check=True, capture_output=True, text=True).stdout.strip()

    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(
        ["git", f"--git-dir={bare}", "fetch", str(work), f"{commit}:refs/remotes/origin/worker/results"],
        check=True,
        capture_output=True,
    )
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "REMOTE", "origin")
    monkeypatch.setattr(module, "RESULT_BRANCH", "worker/results")

    # Canonical ingress builder format: source_result with branch + path only
    loaded, meta = module.read_artifact({
        "source_result": {"branch": "worker/results", "path": path},
    })
    assert loaded is not None
    assert loaded["job_id"] == job_id
    assert meta["source_result_read_status"] == "RESULT_READ_OK"
    assert meta["source_result_commit"] == commit
    assert meta["source_result_blob_sha"] == blob

    # Non-canonical / path traversal without explicit job_id must still fail closed
    for bad_path in (
        "../secrets.json",
        "worker_queue/results/../secrets.json",
        "worker_queue/results/sub/job.json",
        "other/results/SEM-REQUEST-R5DPATHONLY000001.json",
    ):
        denied, bad_meta = module.read_artifact({
            "source_result": {"branch": "worker/results", "path": bad_path},
        })
        assert denied is None
        assert bad_meta["source_result_read_status"] == "RESULT_READ_FAILED"


def test_g3_result_builder_binds_source_job_id_and_rejects_invalid_id():
    import pytest
    from modules.worker_ingress import semantic_capabilities as sem_caps

    job_id = "SEM-REQUEST-G3-VALID001"
    request = {
        "bounded_context": "WORKER_INGRESS",
        "constraints": {"source_job_id": job_id},
    }
    built = sem_caps._g3_result_builder(request)
    assert built["actions"] == []
    assert built["checks"] == [{
        "type": "worker_result_semantic_extract",
        "request": {"source_result": {
            "job_id": job_id,
            "branch": "worker/results",
            "path": f"worker_queue/results/{job_id}.json",
        }},
    }]
    with pytest.raises(sem_caps.SemanticCapabilityError, match="SEMANTIC_SOURCE_JOB_INVALID"):
        sem_caps._g3_result_builder({
            "bounded_context": "WORKER_INGRESS",
            "constraints": {"source_job_id": "../private"},
        })
