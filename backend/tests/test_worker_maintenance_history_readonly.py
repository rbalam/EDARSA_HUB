"""G4 Maintenance historical inventory security and integration contract."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.mirror_sync import worker_maintenance_history_readonly as audit
from tools.mirror_sync import worker_maintenance_runtime as maintenance
from tools.mirror_sync import worker_repair_capability_registry as registry
from tools.mirror_sync import worker_repair_planner as planner


def _write(directory, name, payload):
    (directory / name).write_text(json.dumps(payload), encoding="utf-8")


def _mock_synthetic_canonical_result(monkeypatch):
    """Other tests use deliberately minimal result fixtures; delegate to fake reader."""
    def fake_reader(path, *, expected_job_id):
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return SimpleNamespace(
            terminal_result_valid=payload.get("job_id") == expected_job_id,
            payload=payload,
        )
    monkeypatch.setattr(audit, "read_canonical_result", fake_reader)


def test_g4_aggregate_and_sensitive_identifiers_never_leave_helper(tmp_path, monkeypatch):
    incident_dir = tmp_path / "incidents"
    incident_dir.mkdir()
    _write(incident_dir, "one.json", {
        "incident_id": "SECRET_INCIDENT_123", "state": "REPAIR_REQUIRED",
        "problem_signature": "PROCESSING_STALE_DURING_LONG_RUNNING_CHECK_WITHOUT_SLOT_HEARTBEAT",
        "source_job_id": "SECRET_SOURCE_JOB_123", "capability_code": "TEST_CAPABILITY",
        "repair_job_id": "SECRET_REPAIR_JOB", "attempts": 2,
        "metadata": {"password": "PRIVATE_PASSWORD"},
    })
    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ("TEST_CAPABILITY",))
    monkeypatch.setattr(registry, "iter_learned_capabilities", lambda: ())
    result = audit.collect()
    serialized = json.dumps(result)
    assert result["incident_count"] == 1
    assert result["pending_total"] == 1
    assert result["pending_sample"][0]["capability_registered"] is True
    assert result["certification"] == "EVIDENCE_ONLY_NOT_G4_CERTIFIED"
    for secret in ("SECRET_INCIDENT_123", "SECRET_SOURCE_JOB_123", "SECRET_REPAIR_JOB", "PRIVATE_PASSWORD"):
        assert secret not in serialized


def test_g4_recurrence_and_missing_fields(tmp_path, monkeypatch):
    incident_dir = tmp_path / "incidents"
    incident_dir.mkdir()
    for i in range(3):
        _write(incident_dir, f"{i}.json", {
            "incident_id": f"WORKER-{i}", "state": "REJECTED",
            "problem_signature": "RECURRING_FAILURE", "attempts": 2,
        })
    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ())
    monkeypatch.setattr(registry, "iter_learned_capabilities", lambda: ())
    report = audit.collect()
    assert report["recurring_signatures"] == [{"signature": "SIG:" + audit._fingerprint("RECURRING_FAILURE"), "count": 3}]
    assert report["missing_fields"]["capability_code"] == 3
    assert report["missing_fields"]["source_job_id"] == 3
    assert report["states"]["REJECTED"] == 3


def test_g4_rejects_symlinks_and_excessive_files(tmp_path, monkeypatch):
    incident_dir = tmp_path / "incidents"
    incident_dir.mkdir()
    target = tmp_path / "private.json"
    target.write_text('{"secret":"should-not-read"}', encoding="utf-8")
    (incident_dir / "incident.json").symlink_to(target)
    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    with pytest.raises(ValueError, match="G4_UNSAFE_INCIDENT_PATH"):
        audit.collect()
    (incident_dir / "incident.json").unlink()
    monkeypatch.setattr(audit, "MAX_FILES", 0)
    _write(incident_dir, "real.json", {"incident_id": "ONE"})
    with pytest.raises(ValueError, match="G4_INCIDENT_LIMIT_EXCEEDED"):
        audit.collect()


def test_g4_request_contract_accepts_only_optional_source_job_selector():
    from tools.mirror_sync import universal_job_bridge as bridge
    check = {"type": "worker_maintenance_history_readonly"}
    focused = {
        **check,
        "request": {"source_job_id": "WORKER-SOURCE-JOB-123"},
    }
    assert bridge.validate_check(check, 0) == []
    assert bridge.validate_check(focused, 0) == []
    assert bridge.validate_check({**check, "path": "/etc"}, 0)
    assert bridge.validate_check(
        {**check, "request": {"path": "/etc"}},
        0,
    )
    assert bridge.validate_check(
        {**check, "request": {"source_job_id": "../unsafe"}},
        0,
    )
    assert check["type"] in bridge.READ_ONLY_CHECKS
    assert check["type"] in bridge.ALLOWED_CHECKS


def test_g4_registered_in_canonical_dispatcher_and_publisher():
    from tools.mirror_sync import gate_chain_publisher as publisher
    assert "worker_maintenance_history_readonly" in publisher.ALLOWED_CHECKS
    dispatcher = Path(__file__).resolve().parents[2] / "tools/mirror_sync/universal_job_dispatcher.py"
    source = dispatcher.read_text(encoding="utf-8")
    assert 'elif kind == "worker_maintenance_history_readonly":' in source
    assert '"--source-job-id"' in source
    assert 'response["maintenance_history_evidence"]' in source


def test_publisher_certifies_maintenance_history_readonly_and_truncates_large_repo_evidence():
    from tools.mirror_sync import universal_job_result_publisher as pub
    from tools.mirror_sync import worker_result_semantic_extract as ex

    maint_result = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": "SEM-WORKER_REPAIR_KNOWLEDGE_LOOP-MAINT-TEST1",
        "status": "READ_ONLY_COMPLETE",
        "quality_gate": "PASS",
        "tests": "PASS",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "checks": [
            {
                "type": "worker_maintenance_history_readonly",
                "status": "PASS",
                "maintenance_history_evidence": {
                    "schema": "edarsahub.worker-maintenance-history-readonly.v1",
                    "mode": "READ_ONLY",
                    "status": "PASS",
                    "incident_count": 3,
                    "pending_total": 1,
                    "production_allowed": False,
                },
            }
        ],
    }
    cert = pub.certification_evidence(maint_result)
    assert cert["certified"] is True
    assert cert["certification"] == "CERTIFIED_READ_ONLY"
    assert cert["percent_complete"] == 100
    public = pub.sanitize(maint_result)
    assert public["certification"] == "CERTIFIED_READ_ONLY"
    assert "maintenance_history_evidence" in public

    # Large valid repository_contract_audit (> 65536 bytes) truncates cleanly instead of returning None
    large_entries = [
        {
            "path": f"backend/modules/mod_{i}/service.py",
            "candidate_ownership": "backend",
            "matched_terms": ["crm", "rbac"],
            "symbols": [f"symbol_{i}_{j}_long_name_for_size_budget" for j in range(25)],
        }
        for i in range(95)
    ]
    raw_repo = {
        "status": "PASS",
        "mode": "READ_ONLY_REPOSITORY",
        "summary": {"scanned_files": 95, "matched_files": 95, "skipped_sensitive": 0},
        "truncated": False,
        "evidence": large_entries,
    }
    assert len(json.dumps(raw_repo).encode("utf-8")) > ex.MAX_SERIALIZED_BYTES
    sanitized = ex.sanitize_repository_contract_payload(raw_repo)
    assert sanitized is not None
    assert sanitized["checks"][0]["truncated"] is True
    assert len(sanitized["checks"][0]["evidence"]) > 0
    assert len(json.dumps(sanitized, ensure_ascii=False, sort_keys=True).encode("utf-8")) <= ex.MAX_SERIALIZED_BYTES

    # Sensitive markers must still fail closed
    bad_repo = {
        **raw_repo,
        "evidence": [{"path": "backend/modules/x.py", "matched_terms": ["password=LEAKED"]}],
    }
    assert ex.sanitize_repository_contract_payload(bad_repo) is None


@pytest.mark.parametrize("symbols, accepted", [
    (["safe_symbol"] * 100, True),
    (["safe_symbol"] * 101, False),
    (["x" * 256], True),
    (["x" * 257], False),
])
def test_repository_evidence_internal_limits_and_public_certification(symbols, accepted):
    from tools.mirror_sync import worker_result_semantic_extract as ex
    from tools.mirror_sync import universal_job_result_publisher as pub

    evidence = {
        "status": "PASS", "mode": "READ_ONLY_REPOSITORY",
        "summary": {"scanned_files": 1, "matched_files": 1, "skipped_sensitive": 0},
        "truncated": False,
        "evidence": [{"path": "backend/modules/example.py", "symbols": symbols}],
    }
    result = {
        "status": "READ_ONLY_COMPLETE", "certification": "CERTIFIED_READ_ONLY",
        "tests": "PASS", "quality_gate": "PASS", "production_touched": False,
        "percent_complete": 100, "files_changed": [], "blockers": [],
        "checks": [{"type": "repository_contract_audit", "status": "PASS", "repository_evidence": evidence}],
    }
    assert (ex.sanitize_repository_contract_payload(evidence) is not None) is accepted
    certification = pub.certification_evidence(result)
    assert certification["certification"] == ("CERTIFIED_READ_ONLY" if accepted else "NOT_CERTIFIED")
    assert certification["percent_complete"] == (100 if accepted else 95)


@pytest.mark.parametrize("symbols, expected_code", [
    (["safe_symbol"] * 100, None),
    (["safe_symbol"] * 101, "INVALID_FIELD_LIST"),
    (["x" * 257], "INVALID_FIELD_VALUE"),
    (["password=synthetic-placeholder"], "INVALID_FIELD_VALUE"),
])
def test_repository_evidence_optional_rejection_diagnostics(symbols, expected_code):
    from tools.mirror_sync import worker_result_semantic_extract as ex

    evidence = {"status": "PASS", "mode": "READ_ONLY_REPOSITORY", "summary": {"scanned_files": 1, "matched_files": 1, "skipped_sensitive": 0}, "evidence": [{"path": "backend/modules/example.py", "symbols": symbols}]}
    codes = []
    result = ex.sanitize_repository_contract_payload(evidence, diagnostics=codes)
    assert result == ex.sanitize_repository_contract_payload(evidence)
    assert codes == ([expected_code] if expected_code else [])
    assert (result is None) == (expected_code is not None)


def test_public_repository_rejection_codes_preserve_certification_and_hide_values():
    from tools.mirror_sync import universal_job_result_publisher as pub

    evidence = {"status": "PASS", "mode": "READ_ONLY_REPOSITORY", "summary": {"scanned_files": 1, "matched_files": 1, "skipped_sensitive": 0}, "evidence": [{"path": "backend/modules/example.py", "symbols": ["x" * 257]}]}
    result = {"status": "READ_ONLY_COMPLETE", "certification": "CERTIFIED_READ_ONLY", "tests": "PASS", "quality_gate": "PASS", "production_touched": False, "percent_complete": 100, "files_changed": [], "blockers": [], "checks": [{"type": "repository_contract_audit", "status": "PASS", "repository_evidence": evidence}]}
    public = pub.sanitize(result)
    assert public["repository_evidence_rejection_codes"] == ["INVALID_FIELD_VALUE"]
    assert public["certification"] == "NOT_CERTIFIED"
    assert "repository_contract_evidence" not in public
    assert "x" * 257 not in json.dumps(public)
    evidence["evidence"][0]["symbols"] = ["safe_symbol"]
    public = pub.sanitize(result)
    assert "repository_evidence_rejection_codes" not in public
    assert public["certification"] == "CERTIFIED_READ_ONLY"


def test_ingress_preserves_sanitized_maintenance_evidence():
    from modules.worker_ingress.service import _safe_terminal_fields

    evidence = {
        "schema": "edarsahub.worker-maintenance-history-readonly.v1",
        "mode": "READ_ONLY",
        "status": "PASS",
        "production_allowed": False,
        "incident_count": 3,
        "focused_linkage": {"match_count": 1, "raw_identifiers_exposed": False},
    }
    local = {"checks": [{
        "type": "worker_maintenance_history_readonly",
        "maintenance_history_evidence": evidence,
    }]}
    published = {"maintenance_history_evidence": {"checks": [evidence]}}
    for result in (local, published):
        fields = _safe_terminal_fields(result)
        assert fields["maintenance_history_evidence"] == {"checks": [evidence]}
        assert fields["evidence_status"] == "COMPLETE"
    unsafe = {**evidence, "production_allowed": True}
    assert "maintenance_history_evidence" not in _safe_terminal_fields(
        {"maintenance_history_evidence": {"checks": [unsafe]}}
    )


def test_g4_focused_linkage_is_pseudonymized_and_certification_bound(
    tmp_path,
    monkeypatch,
):
    _mock_synthetic_canonical_result(monkeypatch)
    incident_dir = tmp_path / "incidents"
    results_dir = tmp_path / "results"
    incident_dir.mkdir()
    results_dir.mkdir()

    source_job_id = "SOURCE-JOB-EXACT-123"
    incident_id = "INCIDENT-EXACT-456"
    repair_job_id = "REPAIR-JOB-EXACT-789"

    _write(
        incident_dir,
        "one.json",
        {
            "incident_id": incident_id,
            "state": "CERTIFIED",
            "problem_signature": "KNOWN_FAILURE",
            "source_job_id": source_job_id,
            "capability_code": "LEARNED_TEST",
            "repair_job_id": repair_job_id,
            "attempts": 1,
            "production_touched": False,
        },
    )
    _write(
        results_dir,
        repair_job_id + ".json",
        {
            "job_id": repair_job_id,
            "status": "INTEGRATED",
            "certification": "CERTIFIED",
            "quality_gate": "PASS",
            "tests": "PASS",
            "percent_complete": 100,
            "production_touched": False,
        },
    )

    learned = SimpleNamespace(
        code="LEARNED_TEST",
        problem_signature="KNOWN_FAILURE",
        incident_ids=(incident_id,),
        learned_from_incident=incident_id,
        reusable=True,
        evidence={
            "source_job_id": source_job_id,
            "repair_job_id": repair_job_id,
            "certified": True,
            "certification": "CERTIFIED",
        },
    )

    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    monkeypatch.setattr(audit, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ())
    monkeypatch.setattr(
        registry,
        "iter_learned_capabilities",
        lambda: (learned,),
    )

    report = audit.collect(source_job_id)
    focused = report["focused_linkage"]
    assert focused["match_count"] == 1
    assert focused["raw_identifiers_exposed"] is False
    match = focused["matches"][0]
    assert match["repair_result"]["certification"] == "CERTIFIED"
    assert match["linkage_certified"] is True
    assert match["learned_capabilities"][0][
        "learned_from_incident_match"
    ] is True
    assert match["learned_capabilities"][0][
        "evidence_repair_job_match"
    ] is True

    serialized = json.dumps(focused)
    for raw_identifier in (
        source_job_id,
        incident_id,
        repair_job_id,
    ):
        assert raw_identifier not in serialized


def test_g4_focused_linkage_rejects_invalid_source_job_id():
    with pytest.raises(ValueError, match="G4_SOURCE_JOB_INVALID"):
        audit.collect("../unsafe")


def test_g4_superseded_successor_is_projected_without_raw_ids(
    tmp_path,
    monkeypatch,
):
    _mock_synthetic_canonical_result(monkeypatch)
    incident_dir = tmp_path / "incidents"
    results_dir = tmp_path / "results"
    incident_dir.mkdir()
    results_dir.mkdir()

    source_job_id = "FAILED-SOURCE-JOB-123"
    incident_id = "FAILED-INCIDENT-456"
    successor_job_id = "CERTIFIED-SUCCESSOR-JOB-789"

    _write(
        incident_dir,
        "superseded.json",
        {
            "incident_id": incident_id,
            "state": "SUPERSEDED",
            "source_job_id": source_job_id,
            "superseded_reason": (
                "SUPERSEDED_BY_CERTIFIED_SUCCESSOR:"
                + successor_job_id
            ),
            "attempts": 0,
            "production_touched": False,
        },
    )
    _write(
        results_dir,
        successor_job_id + ".json",
        {
            "job_id": successor_job_id,
            "status": "INTEGRATED",
            "certification": "CERTIFIED",
            "quality_gate": "PASS",
            "tests": "PASS",
            "percent_complete": 100,
            "production_touched": False,
        },
    )

    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    monkeypatch.setattr(audit, "RESULTS_DIR", results_dir)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ())
    monkeypatch.setattr(
        registry,
        "iter_learned_capabilities",
        lambda: (),
    )

    report = audit.collect(source_job_id)
    match = report["focused_linkage"]["matches"][0]
    assert match["state"] == "SUPERSEDED"
    assert match["certified_successor_observed"] is True
    assert (
        match["supersession"]["reason_class"]
        == "CERTIFIED_SUCCESSOR"
    )
    assert (
        match["supersession"]["successor_result"]["certification"]
        == "CERTIFIED"
    )

    serialized = json.dumps(report)
    for raw_identifier in (
        source_job_id,
        incident_id,
        successor_job_id,
    ):
        assert raw_identifier not in serialized


def test_g4_learned_registry_projects_reusable_and_reuse_without_raw_ids(
    tmp_path,
    monkeypatch,
):
    incident_dir = tmp_path / "incidents"
    incident_dir.mkdir()

    origin_incident = "ORIGIN-INCIDENT-123"
    reuse_incident = "REUSE-INCIDENT-456"
    source_job_id = "ORIGIN-SOURCE-JOB-789"
    repair_job_id = "ORIGIN-REPAIR-JOB-999"

    _write(
        incident_dir,
        "origin.json",
        {
            "incident_id": origin_incident,
            "state": "CERTIFIED",
            "problem_signature": "REUSABLE_SIGNATURE",
            "capability_code": "LEARNED_REUSABLE_TEST",
            "source_job_id": source_job_id,
            "repair_job_id": repair_job_id,
            "attempts": 1,
            "production_touched": False,
        },
    )
    _write(
        incident_dir,
        "reuse.json",
        {
            "incident_id": reuse_incident,
            "state": "REPAIR_REQUIRED",
            "problem_signature": "REUSABLE_SIGNATURE",
            "capability_code": "LEARNED_REUSABLE_TEST",
            "source_job_id": "SECOND-SOURCE-JOB-111",
            "attempts": 0,
            "production_touched": False,
        },
    )

    learned = SimpleNamespace(
        code="LEARNED_REUSABLE_TEST",
        problem_signature="REUSABLE_SIGNATURE",
        incident_ids=(origin_incident,),
        incident_patterns=(),
        learned_from_incident=origin_incident,
        reusable=True,
        evidence={
            "source_job_id": source_job_id,
            "repair_job_id": repair_job_id,
            "certified": True,
            "certification": "CERTIFIED",
        },
    )

    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ())
    monkeypatch.setattr(
        registry,
        "iter_learned_capabilities",
        lambda: (learned,),
    )

    report = audit.collect()
    summary = report["learned_registry"]
    assert summary["count"] == 1
    assert summary["reusable_count"] == 1
    assert summary["reuse_observed_count"] == 1
    item = summary["capabilities"][0]
    assert item["code"] == "LEARNED_REUSABLE_TEST"
    assert item["evidence_certified"] is True
    assert item["reusable"] is True
    assert item["reuse_observed"] is True
    assert item["reuse_incident_count"] == 1
    assert item["reuse_certified_count"] == 0
    assert item["reuse_certification_status"] == "HISTORICAL_MATCH_ONLY"

    serialized = json.dumps(summary)
    for raw_identifier in (
        origin_incident,
        reuse_incident,
        source_job_id,
        repair_job_id,
    ):
        assert raw_identifier not in serialized


def test_g5_registry_only_reference_is_not_certified_linkage(tmp_path, monkeypatch):
    _mock_synthetic_canonical_result(monkeypatch)
    incident_dir = tmp_path / "incidents"
    result_dir = tmp_path / "results"
    incident_dir.mkdir()
    result_dir.mkdir()
    source, incident, repair = "SOURCE-REGISTRY-ONLY-123", "INCIDENT-MISSING-234", "REPAIR-CERTIFIED-345"
    _write(result_dir, repair + ".json", {
        "job_id": repair, "status": "INTEGRATED",
        "certification": "CERTIFIED", "quality_gate": "PASS",
        "tests": "PASS", "production_touched": False,
    })
    learned = SimpleNamespace(
        code="REGISTRY_ONLY_CAPABILITY", problem_signature="REGISTRY_ONLY_FAILURE",
        learned_from_incident=incident, incident_ids=(incident,), reusable=True,
        incident_patterns=(),
        evidence={"source_job_id": source, "repair_job_id": repair,
                  "certified": True, "certification": "CERTIFIED"},
    )
    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    monkeypatch.setattr(audit, "RESULTS_DIR", result_dir)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ())
    monkeypatch.setattr(registry, "iter_learned_capabilities", lambda: (learned,))
    focused = audit.collect(source)["focused_linkage"]
    assert focused["match_count"] == 0
    assert focused["lookup_status"] == "REGISTRY_REFERENCE_NOT_INDEXED"
    row = focused["registry_only_links"][0]
    assert row["repair_terminal_certified"] is True
    assert row["linkage_certified"] is False
    assert row["linkage_status"] == "INCIDENT_NOT_IN_ACTIVE_INDEX"
    encoded = json.dumps(focused)
    assert source not in encoded and incident not in encoded and repair not in encoded


def test_g5_reuse_requires_matching_certified_result(tmp_path, monkeypatch):
    _mock_synthetic_canonical_result(monkeypatch)
    incident_dir = tmp_path / "incidents"
    result_dir = tmp_path / "results"
    incident_dir.mkdir()
    result_dir.mkdir()
    origin = "INCIDENT-ORIGIN-123"
    for name, state, capability, repair in (
        (origin, "CERTIFIED", "LEARNED_TEST", "REPAIR-ORIGIN"),
        ("INCIDENT-MATCH-ONLY", "REPAIR_REQUIRED", "LEARNED_TEST", None),
        ("INCIDENT-OTHER-CAPABILITY", "CERTIFIED", "OTHER_CODE", "REPAIR-OTHER"),
        ("INCIDENT-VERIFIED-REUSE", "CERTIFIED", "LEARNED_TEST", "REPAIR-REUSE"),
    ):
        _write(incident_dir, name + ".json", {
            "incident_id": name, "state": state, "problem_signature": "COMMON_SIGNATURE",
            "capability_code": capability, "repair_job_id": repair,
            "attempts": 1, "production_touched": False,
        })
    for repair in ("REPAIR-OTHER", "REPAIR-REUSE"):
        _write(result_dir, repair + ".json", {
            "job_id": repair, "status": "INTEGRATED",
            "certification": "CERTIFIED", "quality_gate": "PASS",
            "tests": "PASS", "production_touched": False,
        })
    learned = SimpleNamespace(
        code="LEARNED_TEST", problem_signature="COMMON_SIGNATURE",
        learned_from_incident=origin, incident_ids=(origin,), reusable=True,
        incident_patterns=(),
        evidence={"source_job_id": "SOURCE-ORIGIN", "repair_job_id": "REPAIR-ORIGIN",
                  "certified": True, "certification": "CERTIFIED"},
    )
    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incident_dir)
    monkeypatch.setattr(audit, "RESULTS_DIR", result_dir)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ())
    monkeypatch.setattr(registry, "iter_learned_capabilities", lambda: (learned,))
    row = audit.collect()["learned_registry"]["capabilities"][0]
    assert row["reuse_incident_count"] == 3
    assert row["reuse_certified_count"] == 1
    assert row["reuse_certification_status"] == "CERTIFIED_REPAIR_REUSE"


def test_g5_mismatched_job_or_missing_production_flag_fails_closed(tmp_path, monkeypatch):
    _mock_synthetic_canonical_result(monkeypatch)
    result_dir = tmp_path / "results"
    result_dir.mkdir()
    monkeypatch.setattr(audit, "RESULTS_DIR", result_dir)
    _write(result_dir, "REPAIR-TEST-123.json", {
        "job_id": "WRONG-ID-999", "status": "INTEGRATED",
        "certification": "CERTIFIED", "quality_gate": "PASS",
        "tests": "PASS", "production_touched": False,
    })
    assert audit._safe_result_summary("REPAIR-TEST-123") is None
    _write(result_dir, "REPAIR-TEST-123.json", {
        "job_id": "REPAIR-TEST-123", "status": "INTEGRATED",
        "certification": "CERTIFIED", "quality_gate": "PASS", "tests": "PASS",
    })
    result = audit._safe_result_summary("REPAIR-TEST-123")
    assert result["production_touched"] is None
    assert audit._terminal_repair_certified(result) is False


def test_g6_history_delegates_to_canonical_certification(tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    job = "REPAIR-CANONICAL-RECONCILED"
    _write(results, job + ".json", {
        "job_id": job,
        "status": "INTEGRATED",
        "certification": "PENDING_AUDIT_EVIDENCE",
        "quality_gate": "PASS", "tests": "PASS",
        "percent_complete": 95, "production_touched": False,
    })
    monkeypatch.setattr(audit, "RESULTS_DIR", results)
    observed = []
    def canonical(path, *, expected_job_id):
        observed.append((path.name, expected_job_id))
        return SimpleNamespace(
            terminal_result_valid=True,
            payload={"job_id": expected_job_id, "status": "INTEGRATED",
                     "certification": "CERTIFIED", "quality_gate": "PASS",
                     "tests": "PASS", "percent_complete": 100,
                     "production_touched": False},
        )
    monkeypatch.setattr(audit, "read_canonical_result", canonical)
    summary = audit._safe_result_summary(job)
    assert observed == [(job + ".json", job)]
    assert summary["certification"] == "CERTIFIED"
    assert summary["percent_complete"] == 100
    assert audit._terminal_repair_certified(summary) is True


def test_failure_context_distinguishes_live_writers_and_ownership_loss():
    original = {"slot_class": "MUTATION", "git_guard_error": {
        "owner_pid_alive": True, "lock_owner": {"owner": "worker-control-plane", "job_id": "PRIVATE"}}}
    result = audit._execution_context(original, "GIT_LOCK_BUSY", None)
    assert result == {"slot_class": "MUTATION", "writer_conflict": "LIVE_WRITER",
                      "writer_role": "worker-control-plane"}
    original["git_guard_error"] = {"reason": "LOCK_OWNERSHIP_MISMATCH", "current": "PRIVATE"}
    assert audit._execution_context(original, "GIT_LOCK_BUSY", None)["writer_conflict"] == "OWNERSHIP_LOST"
    original["git_guard_error"] = {"lock_dir": "PRIVATE"}
    assert audit._execution_context(original, "GIT_LOCK_BUSY", None)["writer_conflict"] == "DIRECTORY_EXISTS"
    assert audit._execution_context({"slot_class": "PRIVATE"}, "BLOCKED", None) == {}


def test_keyerror_context_rejects_free_text_ambiguous_and_truncated_traces():
    trace = ("E   KeyError: 'status'\nbackend/tests/test_private.py:91: KeyError\n"
             "FAILED backend/tests/test_private.py::test_case[PRIVATE] - KeyError: 'status'\n")
    def diagnose(output):
        return audit._execution_context({}, "GIT_TESTS_FAILED",
                                        [{"type": "pytest", "status": "FAIL", "output": output}])
    assert diagnose(trace) == {"pytest_binding": "SINGLE_TRACE_ONLY", "reported_contract_field": "status"}
    for text in (trace * 2, trace.replace("'status'", "'private'"),
                 trace.replace("test_private", "test_other", 1), "x" * 12000 + "\n" + trace):
        assert diagnose(text) == {"pytest_binding": "UNRESOLVED"}
    assert diagnose("No traceback") == {}


def test_exact_reverse_history_uses_both_keys_and_never_certifies(tmp_path, monkeypatch):
    from tools.mirror_sync import worker_control_plane as control
    _mock_synthetic_canonical_result(monkeypatch)
    monkeypatch.setattr(audit, "RESULTS_DIR", tmp_path)
    inc, src = "PRIVATE-INC", "PRIVATE-SOURCE"
    def inspect():
        item = {"repair_terminal_certified": False, "successor_terminal_certified": False}
        audit._exact_history_references({(inc, src): item})
        assert "PRIVATE" not in json.dumps(item)
        assert not item["repair_terminal_certified"] and not item["successor_terminal_certified"]
        return item["result_index"]

    def add(job, **changes):
        row = dict(job_id=job, source_job_id=src, incident_id=inc, production_touched=False,
                   status="INTEGRATED", certification="CERTIFIED", work_completion="COMPLETE",
                   quality_gate="PASS", tests="PASS", blockers=[], percent_complete=100,
                   reconciliation_status="RECONCILED_CERTIFIED", published_certification_verified=True,
                   attestation_sha256="a" * 64, published_result_sha256="b" * 64)
        _write(tmp_path, job + ".json", {**row, **changes})

    add("PRIVATE-OLDER")
    for n in range(68):
        add("OTHER-" + str(n), source_job_id="OTHER-SOURCE", incident_id="OTHER-INC")
    add(src)
    add("PRIVATE-ONE-SIDE", incident_id=None)
    add("PRIVATE-MIX", source_job_id="OTHER")
    add("PRIVATE-BLOCKED", production_touched=True)
    add("PRIVATE-BRANCH", target_branch="OTHER")
    add("PRIVATE-PENDING", published_certification_verified=False)
    result = inspect()
    assert result["coverage"] == "FILE_SNAPSHOT" and result["checked"] == result["listed"] == 75
    assert result["partial_or_conflicting"] == 2 and result["excluded"] == 2
    assert result["exact"] == 2 and result["published"] == 1
    assert result["candidate_fingerprint"] == audit._fingerprint("PRIVATE-OLDER")
    monkeypatch.setattr(control, "automatic_repair_result_is_certified_successor", lambda row: True)
    add("PRIVATE-FOLLOW", repair_job_id="PRIVATE-OLDER")
    result = inspect()
    assert result["linked_followups"] == 1 and result["published"] == 2
    assert "candidate_fingerprint" not in result
    (tmp_path / "PRIVATE-LINK.json").symlink_to(tmp_path / "PRIVATE-OLDER.json")
    (tmp_path / "PRIVATE-BAD.json").write_text("{", encoding="utf-8")
    result = inspect()
    assert result["coverage"] == "PARTIAL" and result["skipped"] == 2
    assert result["listed"] == result["checked"] + result["skipped"]
    monkeypatch.setattr(audit, "MAX_BYTES", 32)
    assert inspect()["coverage"] == "PARTIAL" and inspect()["published"] == 0
    monkeypatch.setattr(audit, "MAX_FILES", 2)
    assert inspect() == {"coverage": "FILE_LIMIT"}


def test_archived_test_reference_is_a_hint_only():
    checks = [{"type": "pytest", "status": "FAIL", "output":
               "E    KeyError: 'private'\nbackend/tests/test_worker_sample.py:6: KeyError\n"
               "FAILED backend/tests/test_worker_sample.py::test_example\n"}]
    action = dict(path="backend/tests/test_worker_sample.py", replacement="def test_example():\n    pass")
    def hint(actions):
        return audit._current_worker_test(checks, archived_job={"actions": actions})
    assert hint([action]) == {"trace_change": "DEFINITION_TEXT_IN_PROPOSAL"}
    assert hint([dict(action, replacement="def test_example_other(): pass")]) == {"trace_change": "NO_DEFINITION_TEXT"}
    assert hint([action, action]) == {"trace_change": "MULTIPLE_ACTIONS"}
    assert hint([dict(action, path="tests/test_worker_other.py")]) == {"trace_change": "NO_DIRECT_PATH"}
    assert hint([dict(action, text="private")]) == {"trace_change": "BODY_UNCONFIRMED"}
    assert hint(None) == {"trace_change": "ACTIONS_UNAVAILABLE"}


def test_g12_archive_and_processing_events_are_scoped_to_original(tmp_path, monkeypatch):
    from tools.mirror_sync import worker_control_plane as control

    job = "PRIVATE-SOURCE"
    failure = dict(job_id=job, status="BLOCKED", certification="NOT_CERTIFIED", quality_gate="FAIL",
                   blockers=["processing_stale_after_single_requeue"], production_touched=False,
                   completed_at_utc="2026-12-16T12:04:00Z")
    monkeypatch.setattr(audit, "RESULTS_DIR", tmp_path / "results")
    rejected, done = tmp_path / "rejected", tmp_path / "done"
    for directory in (rejected, done, audit.RESULTS_DIR):
        directory.mkdir()
    name = job + ".json"
    request = dict(job={"job_id": job, "production_allowed": False, "target_branch": control.DEV_BRANCH},
                   _worker_stale_requeue_count=1, note="PRIVATE-NOTE")
    read = audit._archived_source_evidence
    assert read(job, failure)["archive_status"] == "NOT_IN_DONE_OR_REJECTED"
    _write(rejected, name, request)
    info = read(job, failure)
    assert info["archive_requeue"] == "ONE" and info["archive_location"] == "REJECTED"
    assert "PRIVATE" not in json.dumps(info)
    assert read(job, dict(failure, _worker_stale_requeue_count=2))["archive_requeue"] == "RESULT_CONFLICT"
    assert read(job, dict(failure, production_touched=True))["archive_status"] == "SOURCE_UNVERIFIED"
    _write(done, name, request)
    assert read(job, failure)["archive_status"] == "MULTIPLE_RECORDS"
    (done / name).unlink()
    for changes, reason in (({"job_id": "OTHER"}, "JOB_BINDING_MISMATCH"),
                            ({"production_allowed": True}, "SCOPE_UNVERIFIED"),
                            ({"target_branch": "OTHER"}, "SCOPE_UNVERIFIED")):
        _write(rejected, name, dict(request, job={**request["job"], **changes}))
        assert read(job, failure)["archive_status"] == reason
    _write(rejected, name, dict(request, _worker_stale_requeue_count=True))
    assert read(job, failure)["archive_requeue"] == "INVALID_OR_CONFLICTING"
    (rejected / name).rename(done / "other.json")
    (rejected / name).symlink_to(done / "other.json")
    assert read(job, failure)["archive_status"] == "ARCHIVE_UNSAFE"

    log = tmp_path / "control-plane-audit.jsonl"
    monkeypatch.setattr(control, "AUDIT", log)
    def inspect(limit=100000):
        return audit._requeue_audit(job, failure, {"remaining": limit})

    assert inspect()["processing_audit"] == "UNAVAILABLE"
    first = dict(event="STALE_PROCESSING_REQUEUED", job_file=name, age_seconds=135, retry_count=1,
                 production_touched=False, at_utc="2026-12-16T12:00:00Z")
    last = dict(first, event="STALE_PROCESSING_TERMINATED", age_seconds=240, at_utc="2026-12-16T12:04:01Z")
    deferred = dict(first, event="STALE_PROCESSING_DEFERRED_ACTIVE_OWNERSHIP", ownership="PRIVATE-NOTE")
    def write_events(*events):
        log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    write_events(first, dict(first, job_file="X" + name), deferred, last)
    view = inspect()
    assert view["seconds_between_events"] == 241 and view["terminal_file_age_seconds"] == 240
    assert view["deferred_events"] == 1 and "PRIVATE" not in json.dumps(view)
    assert view["deferrals_before_requeue_record"] == 0 and view["deferrals_between_records"] == 1
    write_events(deferred, deferred, first, last)
    assert inspect()["deferrals_before_requeue_record"] == 2 and inspect()["deferrals_between_records"] == 0
    assert inspect(0)["processing_audit"] == "UNAVAILABLE"
    assert inspect(16)["processing_audit"] == "TAIL"
    write_events(first, first, last)
    assert inspect()["processing_audit"] == "AMBIGUOUS_OR_INVALID"
    write_events(first, dict(last, production_touched=True))
    assert inspect()["processing_audit"] == "UNVERIFIED"
    write_events(first, dict(last, at_utc="2026-12-16T12:07:00Z"))
    assert inspect()["processing_audit"] == "TERMINAL_TIME_UNCONFIRMED"
    log.rename(tmp_path / "other.log")
    log.symlink_to(tmp_path / "other.log")
    assert inspect()["processing_audit"] == "UNAVAILABLE"


def test_g12_line_drift_keeps_unverified_test_and_values_private(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    folder = tmp_path / "backend" / "tests"
    folder.mkdir(parents=True)
    path = folder / "test_worker_example.py"
    trace = ("tests/test_worker_example.py:32: in test_contract\nE   KeyError: 'PRIVATE'\n"
             "FAILED tests/test_worker_example.py::test_contract - KeyError: 'PRIVATE'\n")
    def check(body=trace):
        return audit._execution_context({}, "GIT_TESTS_FAILED", [
            {"type": "pytest", "status": "FAIL", "output": body}
        ], include_trace_gap=True)
    assert check()["trace_scope"] == "TEST_FILE_ABSENT"
    path.write_text("def test_contract():\n    pass\n", encoding="utf-8")
    moved = check()
    assert moved["trace_scope"] == "TEST_LINE_DRIFT" and moved["historical_line"] == 32
    assert "test_symbol" not in moved and "PRIVATE" not in json.dumps(moved)
    allowed = check(trace.replace("'PRIVATE'", "'status'"))
    assert allowed["reported_contract_field"] == "status" and allowed["pytest_binding"] == "SINGLE_TRACE_ONLY"
    assert "reported_contract_field" not in check(trace.replace("in test_contract", "in test_other"))
    assert "reported_contract_field" not in check(trace + trace)
    path.write_text("def test_other():\n    pass\n", encoding="utf-8")
    assert check()["trace_scope"] == "SYMBOL_ABSENT"
    path.write_text("def test_contract():\n    pass\n" * 2, encoding="utf-8")
    assert check()["trace_scope"] == "AMBIGUOUS_SYMBOL"
    path.write_text("def incomplete(", encoding="utf-8")
    assert check()["trace_scope"] == "TEST_SOURCE_UNREADABLE"


def test_g11_same_incident_pair_needs_both_publications_and_exclusive_references(tmp_path, monkeypatch):
    from tools.mirror_sync import worker_control_plane as control

    src, fix, follow, inc = "PRIVATE-SOURCE", "PRIVATE-FIX", "PRIVATE-FOLLOW", "PRIVATE-INCIDENT"
    fp = audit._fingerprint
    pair = (fp(inc), fp(src))
    reason = "SUPERSEDED_BY_CERTIFIED_SUCCESSOR:" + follow
    monkeypatch.setattr(audit, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(audit, "verified_knowledge_lessons", lambda *args: [])
    monkeypatch.setattr(audit, "_prior_evidence", lambda *args: {})
    monkeypatch.setattr(audit, "_failure_evidence", lambda *args: {})
    original = dict(job_id=src, status="FAILED", production_touched=False,
                    quality_gate="FAIL", tests="FAIL", certification="NOT_CERTIFIED",
                    completed_at_utc="2026-12-18T08:00:00Z")
    published = dict(job_id=fix, source_job_id=src, incident_id=inc, status="INTEGRATED",
                     certification="CERTIFIED", work_completion="COMPLETE", tests="PASS",
                     quality_gate="PASS", production_touched=False, blockers=[], percent_complete=100,
                     reconciliation_status="RECONCILED_CERTIFIED", published_certification_verified=True,
                     attestation_sha256="a" * 64, published_result_sha256="b" * 64,
                     completed_at_utc="2026-12-18T09:00:00Z", git_sync_status="CERTIFIED_GIT_SYNC",
                     development_sha="c" * 40, files_changed=["one"])
    after = dict(published, job_id=follow, repair_job_id=fix, completed_at_utc="2026-12-18T10:00:00Z",
                 attestation_sha256="d" * 64, published_result_sha256="e" * 64, development_sha="f" * 40)
    rows = {src: original, fix: published, follow: after}
    monkeypatch.setattr(audit, "_safe_terminal_payload", rows.get)

    def project(label=reason, fix_count=1, next_count=1):
        candidate = (src, fix, label, "SUPERSEDED", True, (inc, ["one"], None, None))
        item, = audit._history_links([pair], {fp(inc): [candidate]}, {fp(src): 1},
                                     {fp(fix): fix_count}, (), {fp(follow): next_count})
        assert "PRIVATE-" not in json.dumps(item)
        return item

    result = project()
    assert result["gap"] == "NONE" and result["source_failure_verified"]
    assert result["repair_terminal_certified"] and result["successor_terminal_certified"]
    assert result["repair_job_fingerprint"] == fp(fix) and result["successor_job_fingerprint"] == fp(follow)
    assert audit._explicit_successor("SUPERSEDED_BY_CERTIFIED_SUCCESSOR:../bad") is None
    for invalid in (project(fix_count=2), project(next_count=2), project("CERTIFIED_SUCCESSOR_RESULT"),
                    project("SUPERSEDED_BY_CANDIDATE_SUCCESSOR:" + follow),
                    project("SUPERSEDED_BY_CERTIFIED_SUCCESSOR:" + fix)):
        assert invalid["gap"] == "CONFLICTING_LINKS"
        assert not invalid["repair_terminal_certified"] and not invalid["successor_terminal_certified"]
    for key, change in (
        (src, {"quality_gate": "PASS", "tests": "PASS"}),
        (fix, {"job_id": src}), (fix, {"source_job_id": "OTHER"}), (fix, {"incident_id": "OTHER"}),
        (fix, {"published_certification_verified": False}), (fix, {"production_touched": True}),
        (follow, {"repair_job_id": "OTHER"}), (follow, {"blockers": ["FAILED"]}),
        (follow, {"completed_at_utc": published["completed_at_utc"]}),
        (follow, {"tests": "FAIL"}), (follow, {"certification": "NOT_CERTIFIED"}),
        (follow, {"production_touched": None}), (follow, {"percent_complete": 99})
    ):
        before = rows[key]
        rows[key] = dict(before, **change)
        failed = project()
        assert failed["gap"] == "CONFLICTING_LINKS"
        assert not failed["repair_terminal_certified"] and not failed["successor_terminal_certified"]
        rows[key] = before
    monkeypatch.setattr(control, "automatic_repair_result_is_certified_successor", lambda row: False)
    assert project()["gap"] == "CONFLICTING_LINKS"


def test_g11_only_bounded_labels_for_unresolved_test_and_requeue():
    trace = "E   KeyError: 'PRIVATE-FIELD'\nFAILED tests/test_foreign.py::test_private\n"
    result = audit._failure_evidence({"status": "GIT_TESTS_FAILED", "checks": [
        {"status": "FAIL", "type": "pytest", "output": trace}]}, [], (), None)
    assert result["trace_scope"] == "OUTSIDE_WORKER_TEST_CONTRACT"
    assert result["pytest_binding"] == "UNRESOLVED" and "PRIVATE" not in json.dumps(result)
    failed = {"status": "BLOCKED", "blockers": ["PROCESSING_STALE_AFTER_SINGLE_REQUEUE"]}
    missing = audit._failure_evidence(failed, [], (), None)
    assert missing["requeue_count_evidence"] == "ABSENT" and "elapsed_seconds" not in missing
    assert missing["timing_evidence"] == "UNAVAILABLE" and not missing["slot_recovery_recorded"]
    failed.update(_worker_stale_requeue_count=1, slot_recovery={"owner": "PRIVATE"},
                  started_at_utc="2026-12-18T10:00:00Z", completed_at_utc="2026-12-18T10:05:00Z")
    details = audit._failure_evidence(failed, [], (), None)
    assert details["elapsed_seconds"] == 300 and details["requeue_count_evidence"] == "ONE"
    assert details["slot_recovery_recorded"] and "PRIVATE" not in json.dumps(details)
    failed.update(_worker_stale_requeue_count=True, completed_at_utc="2026-12-18T09:05:00Z")
    inconsistent = audit._failure_evidence(failed, [], (), None)
    assert inconsistent["requeue_count_evidence"] == inconsistent["timing_evidence"] == "INCONSISTENT"
    assert "elapsed_seconds" not in inconsistent


def test_only_cross_checked_current_worker_symbols_are_returned(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    folder = tmp_path / "backend" / "tests"
    folder.mkdir(parents=True)
    path = folder / "test_worker_example.py"
    path.write_text("def test_contract():\n    assert {}['field']\n", encoding="utf-8")
    trace = ("tests/test_worker_example.py:2: in test_contract\nE   KeyError: 'PRIVATE'\n"
             "FAILED tests/test_worker_example.py::test_contract[PRIVATE] - KeyError: 'PRIVATE'\n")

    def inspect_trace(text):
        return audit._execution_context({}, "GIT_TESTS_FAILED", [
            {"type": "pytest", "status": "FAIL", "output": text}
        ])

    context = inspect_trace(trace)
    assert context["trace_scope"] == "CURRENT_TEST_ONLY"
    assert context["test_symbol"] == "test_contract" and context["test_line"] == 2
    assert context["pytest_binding"] == "UNRESOLVED"
    assert "PRIVATE" not in json.dumps(context)
    for bad in (trace + trace, trace.replace(":2:", ":20:"), trace.replace("test_contract", "test_unknown"),
                trace.replace("test_worker_example", "../other"), "a" * 12000 + trace):
        assert "test_symbol" not in inspect_trace(bad)
    path.rename(folder / "another.py")
    path.symlink_to(folder / "another.py")
    assert "test_symbol" not in inspect_trace(trace)


def test_successor_candidate_is_not_a_repair_or_successor_certificate(monkeypatch):
    monkeypatch.setattr(audit, "_safe_result_summary",
                        lambda job: {"publication_verified": True, "percent_complete": 100})
    proof = audit._superseded_linkage("SUPERSEDED_BY_CANDIDATE_SUCCESSOR:PRIVATE-CANDIDATE")
    assert proof["candidate_published"] and not proof["successor_certified"]
    assert "PRIVATE" not in json.dumps(proof)
    assert audit._superseded_linkage("CERTIFIED_SUCCESSOR_RESULT")["reason_class"] == "LEGACY_NO_REFERENCE"
    assert audit._superseded_linkage("SUPERSEDED_BY_CURRENT_HEAD")["reason_class"] == "HEAD_ONLY"
    assert audit._superseded_linkage("SUPERSEDED_BY_CANDIDATE_SUCCESSOR:../bad") == {
        "reason_class": "INVALID_CANDIDATE"
    }
    rows = [{"selected_candidate_fingerprint": "shared"},
            {"successor_job_fingerprint": "shared", "successor_terminal_certified": True},
            {"scope_candidate_fingerprint": "unique"}]
    audit._mark_shared_candidates(rows)
    assert rows[0]["shared_candidate"] and rows[1]["shared_candidate"]
    assert not rows[1]["successor_terminal_certified"]
    assert "shared_candidate" not in rows[2]


def test_legacy_hint_never_promotes_shared_or_partial_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "RESULTS_DIR", tmp_path)
    row = dict(status="INTEGRATED", certification="CERTIFIED", production_touched=False,
               quality_gate="PASS", tests="PASS", percent_complete=100, blockers=[],
               published_certification_verified=True, reconciliation_status="RECONCILED_CERTIFIED",
               attestation_sha256="a" * 64, published_result_sha256="b" * 64, work_completion="COMPLETE",
               git_sync_status="CERTIFIED_GIT_SYNC", development_sha="c" * 40,
               completed_at_utc="2026-12-19T12:00:00Z", files_changed=["one", "two"])
    docs = {"PRIVATE-ONE": row, "PRIVATE-MISSING": dict(row, published_certification_verified=False),
            "PRIVATE-PARTIAL": dict(row, files_changed=["one"])}
    for job in docs:
        _write(tmp_path, job + ".json", {})
    monkeypatch.setattr(audit, "_safe_terminal_payload", docs.get)
    scopes = audit._recent_published_scopes()
    assert len(scopes) == 2
    pair = (audit._fingerprint("PRIVATE-I"), audit._fingerprint("PRIVATE-S"))
    reverse = {pair: set()}
    docs["PRIVATE-ONE"] = dict(row, job_id="PRIVATE-ONE", incident_id="PRIVATE-I", source_job_id="PRIVATE-S")
    docs["PRIVATE-PARTIAL"].update(job_id="PRIVATE-PARTIAL", incident_id="OTHER", source_job_id="PRIVATE-S")
    assert len(audit._recent_published_scopes(reverse)) == 2
    assert reverse[pair] == {audit._fingerprint("PRIVATE-ONE")}
    assert "PRIVATE" not in str(reverse)
    original = {"completed_at_utc": "2026-12-18T12:00:00Z"}
    single = audit._legacy_scope_hint(original, ["one", "two"], scopes)
    assert single["scope_hits_in_window"] == 1 and single["scope_candidate_fingerprint"]
    assert "PRIVATE" not in json.dumps(single)
    assert "successor_terminal_certified" not in single
    multiple = audit._legacy_scope_hint(original, ["one"], scopes)
    assert multiple["scope_hits_in_window"] == 2 and "scope_candidate_fingerprint" not in multiple
    assert audit._legacy_scope_hint(row, ["one"], scopes)["scope_hits_in_window"] == 0
    monkeypatch.setattr(audit, "MAX_FILES", 1)
    assert audit._recent_published_scopes() is None


def test_g8_classifies_failures_without_exporting_raw_details():
    failure = {
        "status": "GIT_TESTS_FAILED",
        "blockers": ["check_failed:pytest", "PRIVATE-BLOCKER-86"],
        "checks": [
            {"status": "FAIL", "type": "pytest", "output": "E   AssertionError: PRIVATE-DETAIL"},
            {"status": "PASS", "type": "py_compile", "output": "NameError: PRIVATE-OTHER"},
            {"status": "FAIL", "type": "PRIVATE-CHECK"},
        ],
    }
    paths = ["tools/mirror_sync/PRIVATE-PATH.py"]
    scope = {"valid": True, "enabled": True, "production_allowed": False, "adopted_job_ids": []}
    result = audit._failure_evidence(dict(failure, production_touched=False), paths, (), scope)
    assert result["classification"] == "TEST_FAILURE"
    assert result["failed_checks"] == ["other", "pytest"]
    assert result["exception_types"] == ["AssertionError"]
    assert result["blocker_codes"] == ["CHECK_FAILED"]
    assert result["automation_boundary"] == "RESULT_COMPLETED_AT_INVALID"
    assert result["group_hint"] and "PRIVATE-" not in json.dumps(result)
    changed = audit._failure_evidence(failure, ["OTHER"], (), None)
    assert result["group_hint"] != changed["group_hint"]
    unknown = audit._failure_evidence({"status": "PRIVATE-STATE", "blockers": None}, [], (), None)
    assert unknown["status"] == "OTHER" and unknown["group_hint"] is None
    assert "PRIVATE-" not in json.dumps(unknown)


def test_g8_prior_repairs_are_candidates_only(tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr(audit, "RESULTS_DIR", results)
    incident, source, repair = "LOCAL-INCIDENT", "LOCAL-SOURCE", "LOCAL-REPAIR"
    learned = SimpleNamespace(learned_from_incident=incident, evidence={
        "source_job_id": source, "repair_job_id": repair})
    wrong = SimpleNamespace(learned_from_incident="OTHER", evidence=learned.evidence)
    lesson = {"source_job_id": source, "problem_signature": "SIG-A", "certified_repair_job_id": repair}
    def read(history=(), caps=(), lessons=()):
        return audit._prior_evidence(incident, source, "SIG-A", history, caps, lessons)
    assert read([], [wrong])["candidate_count"] == 0
    one = read([], [learned], [lesson])
    assert one["sources"] == ["LESSON", "REGISTRY"] and one["candidate_count"] == 1
    assert one["published_terminal"] is False
    assert one["candidate_fingerprint"] == audit._fingerprint(repair)
    history = [{"job_id": "LOCAL-OLD", "terminal_state": "REJECTED"}]
    assert read(history)["sources"] == ["REJECTED"]
    pending = tmp_path / "pending"
    pending.mkdir()
    job = planner.deterministic_repair_job_id(incident, 1)
    _write(pending, job + ".json", {"job_id": job})
    found = read(history, [learned], [lesson])
    assert found["candidate_count"] == 3 and "PENDING" in found["sources"]
    assert "candidate_fingerprint" not in found
    assert "LOCAL-" not in json.dumps([found, one]) and job not in json.dumps(found)
    assert not list(results.iterdir())


def test_g7_reconcile_certified_sample(tmp_path, monkeypatch):
    _mock_synthetic_canonical_result(monkeypatch)
    incidents, results = tmp_path / "incidents", tmp_path / "results"
    incidents.mkdir()
    results.mkdir()
    monkeypatch.setattr(maintenance, "INCIDENT_DIR", incidents)
    monkeypatch.setattr(audit, "RESULTS_DIR", results)
    monkeypatch.setattr(planner, "registered_capabilities", lambda: ())
    monkeypatch.setattr(registry, "iter_learned_capabilities", lambda: ())
    for index in range(12):
        _write(incidents, f"{index:02}.json", {
            "incident_id": f"PRIVATE-INC-{index}", "source_job_id": f"PRIVATE-SRC-{index}",
            "production_touched": False, "state": "REPAIR_REQUIRED",
            "problem_signature": "SHARED-PATTERN",
        })
    history = audit.collect()
    job = "PRIVATE-HISTORY"
    envelope = {
        "job_id": job, "status": "READ_ONLY_COMPLETE", "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False, "quality_gate": "PASS", "tests": "PASS",
        "percent_complete": 100, "files_changed": [], "blockers": [],
        "checks": [{"type": "worker_maintenance_history_readonly", "status": "PASS",
                    "maintenance_history_evidence": history}],
    }
    _write(results, job + ".json", envelope)

    def update(index, **changes):
        name = f"{index:02}.json"
        row = json.loads((incidents / name).read_text(encoding="utf-8"))
        _write(incidents, name, dict(row, **changes))

    def terminal(key, **changes):
        row = dict(job_id=key, status="INTEGRATED", certification="CERTIFIED",
                   production_touched=False, quality_gate="PASS", tests="PASS", percent_complete=100,
                   published_certification_verified=True, reconciliation_status="RECONCILED_CERTIFIED",
                   attestation_sha256="a" * 64, published_result_sha256="b" * 64,
                   work_completion="COMPLETE")
        _write(results, key + ".json", dict(row, **changes))

    _write(results, "PRIVATE-SRC-0.json", {
        "job_id": "PRIVATE-SRC-0", "status": "FAILED", "certification": "NOT_CERTIFIED",
        "production_touched": False, "quality_gate": "FAIL", "tests": "FAIL",
    })
    terminal("PRIVATE-REPAIR")
    terminal("PRIVATE-NEXT")
    update(0, state="CERTIFIED", repair_job_id="PRIVATE-REPAIR")
    update(1, state="SUPERSEDED", superseded_reason="SUPERSEDED_BY_CERTIFIED_SUCCESSOR:PRIVATE-NEXT")
    update(2, state="SUPERSEDED", superseded_reason="SUPERSEDED_BY_CERTIFIED_INCIDENT:PRIVATE-INC-0")
    update(3, source_job_id="PRIVATE-DIFFERENT")
    update(4, repair_job_id="PRIVATE-UNAVAILABLE")
    update(5, production_touched=True, repair_job_id="PRIVATE-FORBIDDEN")
    update(6, state="CERTIFIED", repair_job_id="PRIVATE-SHARED")
    update(7, state="CERTIFIED", repair_job_id="PRIVATE-SHARED")
    update(8, source_job_id="PRIVATE-SRC-9")
    (incidents / "10.json").unlink()
    report = audit.collect(job)
    batch = report["history_reconciliation"]
    assert "PRIVATE-" not in json.dumps(report)
    assert len(batch) == 12
    assert batch[0]["source_failure_verified"] is True
    update(0, repair_job_id=None)
    projection = audit.collect(job)["history_reconciliation"][0]
    assert projection["result_index"]["coverage"] == "FILE_SNAPSHOT"
    assert projection["result_index"]["exact"] == 0 and projection["gap"] == "NO_EXPLICIT_LINK"
    update(0, repair_job_id="PRIVATE-REPAIR")
    assert batch[0]["diagnosis"]["status"] == "FAILED"
    assert batch[0]["prior_repair_evidence"]["candidate_count"] == 0
    assert "diagnosis" not in batch[1] and "prior_repair_evidence" not in batch[1]
    assert batch[1]["source_terminal_available"] is False
    assert batch[0]["repair_terminal_certified"] is True and not batch[0]["successor_terminal_certified"]
    assert batch[1]["successor_terminal_certified"] is True and not batch[1]["repair_terminal_certified"]
    assert [item["gap"] for item in batch[2:]] == [
        "SUCCESSOR_UNVERIFIED", "UNVERIFIED_BINDING", "REPAIR_UNVERIFIED", "UNVERIFIED_BINDING",
        "AMBIGUOUS_REPAIR", "AMBIGUOUS_REPAIR", "UNVERIFIED_BINDING", "AMBIGUOUS_REFERENCE",
        "INCIDENT_NOT_INDEXED", "NO_EXPLICIT_LINK",
    ]
    assert not any(row["repair_terminal_certified"] or row["successor_terminal_certified"] for row in batch[2:])
    assert report["certification"] == "EVIDENCE_ONLY_NOT_G4_CERTIFIED"
    assert audit.collect()["history_reconciliation"] is None

    _write(incidents, "extra.json", {
        "incident_id": "PRIVATE-INC-0", "source_job_id": "PRIVATE-OTHER",
        "production_touched": False, "state": "REPAIR_REQUIRED",
    })
    assert audit.collect(job)["history_reconciliation"][0]["gap"] == "AMBIGUOUS_REFERENCE"
    (incidents / "extra.json").unlink()

    for change in ({"published_certification_verified": False}, {"attestation_sha256": None},
                   {"reconciliation_status": "CERTIFIED_DIRECT"}, {"tests": "FAIL"}, {"production_touched": None}, {"percent_complete": 95},
                   {"status": "SUBMITTED"}, {"job_id": "OTHER"}, {"certification": "NOT_CERTIFIED"}):
        terminal("PRIVATE-REPAIR", **change)
        terminal("PRIVATE-NEXT", **change)
        batch = audit.collect(job)["history_reconciliation"]
        assert not batch[0]["repair_terminal_certified"] and not batch[1]["successor_terminal_certified"]

    for change in ({"pending_total": 13}, {"pending_sample": history["pending_sample"][:1] * 12},
                   {"pending_sample": [dict(history["pending_sample"][0], incident_fingerprint="unsafe")],
                    "pending_total": 1}):
        envelope["checks"][0]["maintenance_history_evidence"] = dict(history, **change)
        _write(results, job + ".json", envelope)
        assert audit.collect(job)["history_reconciliation"] is None
    envelope["checks"][0]["maintenance_history_evidence"] = history
    _write(results, job + ".json", dict(envelope, certification="NOT_CERTIFIED"))
    assert audit.collect(job)["history_reconciliation"] is None


def test_g6_history_rejects_invalid_canonical_result(tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    job = "REPAIR-CANONICAL-INVALID"
    _write(results, job + ".json", {
        "job_id": job, "status": "INTEGRATED",
        "certification": "PENDING_AUDIT_EVIDENCE",
        "production_touched": False,
    })
    monkeypatch.setattr(audit, "RESULTS_DIR", results)
    monkeypatch.setattr(
        audit, "read_canonical_result",
        lambda path, *, expected_job_id: SimpleNamespace(
            terminal_result_valid=False,
            payload={"job_id": expected_job_id, "certification": "CERTIFIED"},
        ),
    )
    assert audit._safe_result_summary(job) is None
    monkeypatch.setattr(
        audit, "read_canonical_result",
        lambda path, *, expected_job_id: SimpleNamespace(
            terminal_result_valid=True,
            payload={"job_id": "OTHER-JOB", "certification": "CERTIFIED"},
        ),
    )
    assert audit._safe_result_summary(job) is None
    monkeypatch.setattr(
        audit, "read_canonical_result",
        lambda path, *, expected_job_id: (_ for _ in ()).throw(ValueError("tampered")),
    )
    assert audit._safe_result_summary(job) is None
    (results / (job + ".json")).unlink()
    (results / (job + ".json")).symlink_to(tmp_path / "sensitive.txt")
    assert audit._safe_result_summary(job) is None
