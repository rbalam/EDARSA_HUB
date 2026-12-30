"""Automatic orchestration loop for Worker Repair.

This module only coordinates existing canonical components.

It does not:
- execute repair actions directly;
- create a Worker, queue, dispatcher or publisher;
- certify its own mutation;
- touch Production.

Repository mutation remains exclusively in Universal Worker.
Certification remains independently evaluated through Worker Auditor.
"""
from __future__ import annotations

import hashlib
import json
import os
import py_compile
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.mirror_sync import git_divergence_guard as git_guard
from tools.mirror_sync.git_divergence_guard import (
    ensure_submit_convergence,
)
from tools.mirror_sync import worker_maintenance_runtime as maintenance
from tools.mirror_sync import worker_repair_capability_registry as learned_registry
from tools.mirror_sync import worker_repair_execution as execution
from tools.mirror_sync import worker_repair_planner as planner


ROOT = Path(__file__).resolve().parents[2]
QUEUE_ROOT = maintenance.GIT_COMMON_DIR / "universal-worker-queue"


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None

    return value if isinstance(value, dict) else None


def _source_result(job_id: str) -> dict[str, Any] | None:
    if not job_id:
        return None

    return _load_json(
        QUEUE_ROOT / "results" / f"{job_id}.json"
    )


def _normalize_requester_dict(
    requester: Any,
) -> dict[str, Any] | None:
    if not isinstance(requester, dict):
        return None

    email = str(requester.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return None

    return {
        "email": email,
        "source": str(
            requester.get("source") or "worker_repair"
        ).strip(),
        "project": str(
            requester.get("project") or "EDARSAHUB-BOS"
        ).strip(),
        "chat": str(
            requester.get("chat") or "Worker Repair"
        ).strip(),
    }


def _extract_requester_from_envelope(
    payload: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None

    candidates = []
    embedded = payload.get("job")
    if isinstance(embedded, dict):
        candidates.append(embedded.get("requester"))
    candidates.append(payload.get("requester"))

    for candidate in candidates:
        normalized = _normalize_requester_dict(candidate)
        if normalized is not None:
            return normalized

    return None


def _source_requester(
    job_id: str,
    *,
    incident_state: Any = None,
    incident_id: str = "",
) -> dict[str, Any] | None:
    if incident_state is not None:
        persisted = _normalize_requester_dict(
            getattr(incident_state, "requester", None)
        )
        if persisted is not None:
            return persisted

    lookup_job_ids: list[str] = []
    for candidate_id in (
        job_id,
        getattr(incident_state, "source_job_id", None)
        if incident_state is not None
        else None,
    ):
        clean_id = str(candidate_id or "").strip()
        if clean_id and clean_id not in lookup_job_ids:
            lookup_job_ids.append(clean_id)

    for candidate_id in lookup_job_ids:
        for directory in (
            "done",
            "rejected",
            "processing",
            "pending",
            "drafts",
        ):
            payload = _load_json(
                QUEUE_ROOT / directory / f"{candidate_id}.json"
            )
            resolved = _extract_requester_from_envelope(payload)
            if resolved is not None:
                return resolved

        rejected_history = QUEUE_ROOT / "rejected_history"
        if rejected_history.is_dir():
            for path in sorted(
                rejected_history.glob(f"{candidate_id}*.json")
            ):
                resolved = _extract_requester_from_envelope(
                    _load_json(path)
                )
                if resolved is not None:
                    return resolved

    target_incident_id = str(
        incident_id
        or getattr(incident_state, "incident_id", "")
        or ""
    ).strip()
    if target_incident_id:
        raw_incident = _load_json(
            maintenance.INCIDENT_DIR / f"{target_incident_id}.json"
        )
        if isinstance(raw_incident, dict):
            resolved = _normalize_requester_dict(
                raw_incident.get("requester")
            )
            if resolved is not None:
                return resolved

            history = raw_incident.get("repair_job_history")
            if isinstance(history, list):
                for entry in reversed(history):
                    if not isinstance(entry, dict):
                        continue
                    hist_job_id = str(
                        entry.get("job_id") or ""
                    ).strip()
                    if not hist_job_id:
                        continue
                    for spec_path in (
                        planner.REPAIR_SPECS
                        / f"{hist_job_id}.json",
                        QUEUE_ROOT / "done" / f"{hist_job_id}.json",
                        QUEUE_ROOT
                        / "rejected"
                        / f"{hist_job_id}.json",
                        QUEUE_ROOT
                        / "drafts"
                        / f"{hist_job_id}.json",
                    ):
                        resolved = _extract_requester_from_envelope(
                            _load_json(spec_path)
                        )
                        if resolved is not None:
                            return resolved

    return None


def _learned_capability(
    incident_id: str,
    source_result: dict[str, Any] | None,
):
    try:
        direct = learned_registry.resolve_learned_capability(
            incident_id=incident_id,
        )
    except ValueError:
        raise

    if direct is not None:
        return direct

    if not isinstance(source_result, dict):
        return None

    blockers = {
        str(value or "").strip().upper()
        for value in source_result.get("blockers") or []
        if str(value or "").strip()
    }

    if not blockers:
        return None

    try:
        return (
            learned_registry.resolve_learned_capability_for_blockers(
                blockers
            )
        )
    except ValueError as exc:
        raise ValueError(
            "AUTOMATIC_REPAIR_LEARNED_CAPABILITY_AMBIGUOUS"
        ) from exc


def _repair_result_payload(
    payload: dict[str, Any],
    *,
    result_sha256: str | None = None,
) -> dict[str, Any]:
    return {
        "job_id": payload.get("job_id"),
        "result_sha256": (
            result_sha256
            or payload.get("result_sha256")
        ),
        "status": payload.get("status"),
        "certification": payload.get(
            "certification"
        ),
        "files_changed": payload.get("files_changed"),
        "production_touched": payload.get("production_touched"),
        "quality_gate": payload.get("quality_gate"),
        "tests": payload.get("tests"),
        "blockers": payload.get("blockers"),
        "git_sync_status": payload.get("git_sync_status"),
        "base_sha": payload.get("base_sha"),
        "execution_base_sha": payload.get(
            "execution_base_sha"
        ),
        "candidate_sha": payload.get(
            "candidate_sha"
        ),
        "development_sha": payload.get(
            "development_sha"
        ),
    }


def _derive_capability_code(
    incident_id: str,
    incident_state: Any,
    spec_payload: dict[str, Any],
) -> str:
    persisted_code = str(
        getattr(incident_state, "capability_code", None) or ""
    ).strip().upper()
    if persisted_code and learned_registry.CODE_RE.fullmatch(
        persisted_code
    ):
        return persisted_code

    objective = str(spec_payload.get("objective") or "").strip()
    if objective.upper().startswith("REPARACION "):
        candidate = re.sub(
            r"[^A-Z0-9_]+",
            "_",
            objective[11:].strip().upper(),
        ).strip("_")
        if learned_registry.CODE_RE.fullmatch(candidate):
            return candidate

    sanitized = re.sub(
        r"[^A-Z0-9_]+",
        "_",
        f"LEARNED_{incident_id}".upper(),
    ).strip("_")[:95]
    if len(sanitized) < 3:
        sanitized = "LEARNED_REPAIR_CAPABILITY"
    return sanitized


def _register_certified_repair_capability(
    incident_id: str,
    repair_job_id: str,
    result_payload: dict[str, Any],
    *,
    result_sha256: str | None = None,
) -> dict[str, Any]:
    incident = maintenance.read_runtime_incident(incident_id)
    if incident is None:
        return {
            "status": "SKIPPED_INCIDENT_MISSING",
            "production_touched": False,
        }

    if (
        incident.state != "CERTIFIED"
        or incident.production_touched is not False
    ):
        return {
            "status": "SKIPPED_INCIDENT_NOT_CERTIFIED",
            "production_touched": False,
        }

    spec_path = planner.REPAIR_SPECS / f"{repair_job_id}.json"
    spec_payload = _load_json(spec_path)
    if not isinstance(spec_payload, dict):
        return {
            "status": "SKIPPED_SPEC_NOT_FOUND",
            "production_touched": False,
        }

    actions = spec_payload.get("actions")
    checks = spec_payload.get("checks")
    if (
        not isinstance(actions, list)
        or not actions
        or not isinstance(checks, list)
        or not checks
    ):
        return {
            "status": "SKIPPED_SPEC_INCOMPLETE",
            "production_touched": False,
        }

    code = _derive_capability_code(
        incident_id,
        incident,
        spec_payload,
    )

    try:
        existing_direct = learned_registry.resolve_learned_capability(
            incident_id=incident_id,
            capability_code=code,
        )
    except ValueError:
        existing_direct = None

    if existing_direct is not None:
        return {
            "status": "ALREADY_REGISTERED",
            "code": existing_direct.code,
            "production_touched": False,
        }

    source_job_id = str(
        getattr(incident, "source_job_id", None)
        or repair_job_id
    ).strip()
    source_res = _source_result(source_job_id) or {}
    raw_blockers = source_res.get("blockers") or []
    first_blocker = (
        str(raw_blockers[0]).strip()
        if isinstance(raw_blockers, list) and raw_blockers
        else ""
    )

    blocker_signature = str(
        getattr(incident, "blocker_signature", None)
        or first_blocker
        or getattr(incident, "source_status", None)
        or "CERTIFIED_REPAIR_RESOLVED"
    ).strip()

    raw_problem_sig = str(
        getattr(incident, "problem_signature", None)
        or blocker_signature
        or code
    ).strip().upper()
    problem_signature = re.sub(
        r"[^A-Z0-9_.:-]+",
        "_",
        raw_problem_sig,
    ).strip("_")[:191]
    if not learned_registry.SIGNATURE_RE.fullmatch(
        problem_signature
    ):
        problem_signature = f"REPAIR_SIG_{code}"[:191]

    action_paths = sorted(
        {
            str(item.get("path") or "").strip()
            for item in actions
            if isinstance(item, dict)
            and str(item.get("path") or "").strip()
        }
    )
    required_paths = sorted(
        set(incident.target_paths)
        if incident.target_paths
        else set(action_paths)
    )

    evidence: dict[str, Any] = {
        "source_job_id": source_job_id,
        "blocker_signature": blocker_signature,
        "repair_job_id": repair_job_id,
        "certified": True,
        "certification": "CERTIFIED",
    }
    commit_sha = str(
        result_payload.get("development_sha")
        or result_payload.get("candidate_sha")
        or getattr(incident, "repair_commit_sha", None)
        or ""
    ).strip()
    if commit_sha:
        evidence["repair_commit_sha"] = commit_sha
    effective_sha256 = str(
        result_sha256
        or result_payload.get("result_sha256")
        or getattr(incident, "repair_result_sha256", None)
        or ""
    ).strip()
    if effective_sha256:
        evidence["repair_result_sha256"] = effective_sha256

    capability_payload: dict[str, Any] = {
        "schema": learned_registry.SCHEMA,
        "code": code,
        "problem_signature": problem_signature,
        "incident_ids": [incident_id],
        "incident_patterns": [],
        "required_paths": required_paths,
        "objective": str(
            spec_payload.get("objective")
            or f"Reparacion certificada {code}"
        ).strip(),
        "actions": [
            dict(item)
            for item in actions
            if isinstance(item, dict)
        ],
        "checks": [
            dict(item)
            for item in checks
            if isinstance(item, dict)
        ],
        "evidence": evidence,
        "learned_from_incident": incident_id,
        "reusable": False,
        "production_allowed": False,
    }

    return learned_registry.register_learned_capability(
        capability_payload,
        incident=incident,
        require_certified_incident=True,
    )


def record_certified_repair_lesson(
    incident_id: str,
    *,
    causal_evidence: dict[str, Any] | None = None,
    state_root: Path | None = None,
    lessons_dir: Path | None = None,
) -> dict[str, Any]:
    """Capture curated or dynamically verified causal knowledge only after independent repair audit."""
    from hashlib import sha256
    from tools.mirror_sync.worker_maintenance_history_readonly import verified_knowledge_lessons
    from tools.mirror_sync.worker_result_reader import read_canonical_result

    def outcome(status: str, **details: Any) -> dict[str, Any]:
        return {
            "status": status,
            **details,
            "grants_permissions": False,
            "auto_enables_capability": False,
            "requires_human_review_for_policy_change": True,
            "production_touched": False,
        }

    if lessons_dir is not None:
        target_lessons_dir = lessons_dir
        effective_state_root = state_root or target_lessons_dir.parent.parent
    elif state_root is not None:
        effective_state_root = state_root
        target_lessons_dir = effective_state_root / "maintenance" / "knowledge_lessons"
    else:
        target_lessons_dir = DYNAMIC_LESSONS_DIR
        effective_state_root = target_lessons_dir.parent.parent

    if state_root is not None:
        inc_dir = effective_state_root / "maintenance" / "incidents"
        inc_path = inc_dir / f"{str(incident_id or '').strip()}.json"
        if inc_path.is_symlink() or not inc_path.is_file() or inc_path.parent != inc_dir:
            return outcome("INCIDENT_NOT_CERTIFIED")
        inc_raw = _load_json(inc_path)
        if not isinstance(inc_raw, dict):
            return outcome("INCIDENT_NOT_CERTIFIED")
        inc_state = str(inc_raw.get("state") or "").strip()
        inc_prod_touched = inc_raw.get("production_touched")
        source = str(inc_raw.get("source_job_id") or "").strip()
        repair = str(inc_raw.get("repair_job_id") or "").strip()
        signature = str(inc_raw.get("problem_signature") or "").strip().upper()
        commit = str(inc_raw.get("repair_commit_sha") or "").strip().lower()
        inc_result_sha256 = str(inc_raw.get("repair_result_sha256") or "").strip().lower()
    else:
        incident = maintenance.read_runtime_incident(incident_id)
        if incident is None:
            return outcome("INCIDENT_NOT_CERTIFIED")
        inc_state = str(incident.state or "").strip()
        inc_prod_touched = incident.production_touched
        source = str(incident.source_job_id or "").strip()
        repair = str(incident.repair_job_id or "").strip()
        signature = str(incident.problem_signature or "").strip().upper()
        commit = str(incident.repair_commit_sha or "").strip().lower()
        inc_result_sha256 = str(incident.repair_result_sha256 or "").strip().lower()

    if inc_state != "CERTIFIED" or inc_prod_touched is not False:
        return outcome("INCIDENT_NOT_CERTIFIED")
    if not source or not repair or source == repair or not signature or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return outcome("CAUSAL_EVIDENCE_REQUIRED")

    extra_kwargs: dict[str, Any] = {}
    if causal_evidence is not None:
        if not isinstance(causal_evidence, dict):
            return outcome("CAUSAL_EVIDENCE_REQUIRED")
        if causal_evidence.get("production_touched", False) is not False:
            return outcome("PRODUCTION_FORBIDDEN")
        if (
            causal_evidence.get("grants_permissions", False) is not False
            or causal_evidence.get("auto_enables_capability", False) is not False
            or causal_evidence.get("requires_human_review_for_policy_change", True) is not True
        ):
            return outcome("POLICY_ESCALATION_FORBIDDEN")

        ev_incident = str(causal_evidence.get("incident_id") or "").strip()
        ev_source = str(causal_evidence.get("source_job_id") or "").strip()
        ev_repair = str(
            causal_evidence.get("certified_repair_job_id")
            or causal_evidence.get("repair_job_id")
            or ""
        ).strip()
        ev_sig = str(causal_evidence.get("problem_signature") or "").strip().upper()
        ev_commit = str(causal_evidence.get("certified_commit_sha") or "").strip().lower()
        ev_source_sha = str(causal_evidence.get("certified_source_sha") or "").strip().lower()
        ev_att_sha = str(causal_evidence.get("attestation_sha256") or "").strip().lower()
        ev_pub_sha = str(causal_evidence.get("published_result_sha256") or "").strip().lower()
        ev_root_cause = str(causal_evidence.get("root_cause") or "").strip()
        ev_guardrail = str(
            causal_evidence.get("reusable_guardrail")
            or causal_evidence.get("guardrail")
            or ""
        ).strip()
        ev_prevention = str(causal_evidence.get("prevention_rule") or "").strip()
        ev_failure_class = str(causal_evidence.get("failure_class") or "").strip().upper()
        if not ev_failure_class:
            ev_failure_class = str(
                classify_failure_taxonomy(
                    error_code=signature,
                    causal_evidence=causal_evidence,
                ).get("failure_class")
                or ""
            ).strip().upper()

        if (
            ev_incident != str(incident_id).strip()
            or ev_source != source
            or ev_repair != repair
            or ev_source == ev_repair
            or ev_sig != signature
            or ev_commit != commit
            or not re.fullmatch(r"[0-9a-f]{40}", ev_source_sha)
            or ev_source_sha != commit
            or not re.fullmatch(r"[0-9a-f]{64}", ev_att_sha)
            or not re.fullmatch(r"[0-9a-f]{64}", ev_pub_sha)
            or not all((ev_failure_class, ev_root_cause, ev_guardrail, ev_prevention))
        ):
            return outcome("CAUSAL_EVIDENCE_REQUIRED")

        results_dir = effective_state_root / "results"
        source_path = results_dir / f"{source}.json"
        repair_path = results_dir / f"{repair}.json"
        if (
            results_dir.is_symlink()
            or not results_dir.is_dir()
            or source_path.is_symlink()
            or not source_path.is_file()
            or source_path.parent != results_dir
            or repair_path.is_symlink()
            or not repair_path.is_file()
            or repair_path.parent != results_dir
        ):
            return outcome("CAUSAL_EVIDENCE_REQUIRED")

        try:
            source_read = read_canonical_result(source_path, expected_job_id=source)
            repair_read = read_canonical_result(repair_path, expected_job_id=repair)
        except Exception:
            return outcome("CAUSAL_EVIDENCE_REQUIRED")

        if (
            not source_read.terminal_result_valid
            or not repair_read.terminal_result_valid
            or not isinstance(source_read.payload, dict)
            or not isinstance(repair_read.payload, dict)
        ):
            return outcome("CAUSAL_EVIDENCE_REQUIRED")

        failed_payload = source_read.payload
        repaired_payload = repair_read.payload
        if (
            failed_payload.get("production_touched") is not False
            or failed_payload.get("certification") != "NOT_CERTIFIED"
            or (
                failed_payload.get("quality_gate") != "FAIL"
                and failed_payload.get("tests") != "FAIL"
            )
            or repaired_payload.get("status") != "INTEGRATED"
            or repaired_payload.get("certification") != "CERTIFIED"
            or repaired_payload.get("quality_gate") != "PASS"
            or repaired_payload.get("tests") != "PASS"
            or repaired_payload.get("work_completion") != "COMPLETE"
            or repaired_payload.get("reconciliation_status") != "RECONCILED_CERTIFIED"
            or repaired_payload.get("published_certification_verified") is not True
            or repaired_payload.get("production_touched") is not False
            or str(repaired_payload.get("certified_source_sha") or "").strip().lower() != ev_source_sha
            or str(repaired_payload.get("attestation_sha256") or "").strip().lower() != ev_att_sha
            or str(repaired_payload.get("published_result_sha256") or "").strip().lower() != ev_pub_sha
            or not inc_result_sha256
            or inc_result_sha256 != str(repair_read.result_sha256 or "").strip().lower()
        ):
            return outcome("CAUSAL_EVIDENCE_REQUIRED")

        curated = {
            "failure_class": ev_failure_class,
            "root_cause": ev_root_cause,
            "reusable_guardrail": ev_guardrail,
            "prevention_rule": ev_prevention,
        }
        extra_kwargs = {
            "incident_id": ev_incident,
            "certified_source_sha": ev_source_sha,
            "attestation_sha256": ev_att_sha,
            "published_result_sha256": ev_pub_sha,
        }
    else:
        matches = [
            lesson for lesson in CANONICAL_KNOWLEDGE_LESSONS
            if lesson.get("certification") == "CERTIFIED"
            and lesson.get("production_touched") is False
            and lesson.get("source_job_id") == source
            and lesson.get("certified_repair_job_id") == repair
            and str(lesson.get("problem_signature") or "").upper() == signature
            and lesson.get("certified_commit_sha") == commit
        ]
        if len(matches) != 1:
            return outcome("CAUSAL_EVIDENCE_REQUIRED" if not matches else "CAUSAL_EVIDENCE_AMBIGUOUS")
        curated = matches[0]

    fields = ("failure_class", "root_cause", "reusable_guardrail", "prevention_rule")
    if not all(isinstance(curated.get(key), str) and curated[key].strip() for key in fields):
        return outcome("CAUSAL_EVIDENCE_REQUIRED")
    digest = sha256(f"{source}|{repair}|{signature}".encode("utf-8")).hexdigest()[:32].upper()
    lesson_id = f"LESSON-VERIFIED-{digest}"
    try:
        existing = [
            row for row in verified_knowledge_lessons(effective_state_root)
            if row.get("source_job_id") == source and row.get("certified_repair_job_id") == repair
        ]
        if existing:
            if any(
                row.get("certified_commit_sha") == commit
                and row.get("problem_signature") == signature
                and all(row.get(key) == curated[key] for key in fields)
                and row.get("lesson_id")
                for row in existing
            ):
                return outcome("ALREADY_RECORDED", lesson_id=existing[0].get("lesson_id"))
            return outcome("CAUSAL_EVIDENCE_CONFLICT")
        saved = record_dynamic_knowledge_lesson(
            lesson_id=lesson_id,
            failure_class=curated["failure_class"],
            problem_signature=signature,
            root_cause=curated["root_cause"],
            source_job_id=source,
            certified_repair_job_id=repair,
            reusable_guardrail=curated["reusable_guardrail"],
            prevention_rule=curated["prevention_rule"],
            certified_commit_sha=commit,
            lessons_dir=target_lessons_dir,
            **extra_kwargs,
        )
    except (OSError, ValueError, TypeError):
        return outcome("REGISTRATION_FAILED_CLOSED")
    return outcome("RECORDED", lesson_id=saved["lesson_id"], lesson=saved)


def _advance_bound_repair(
    incident_id: str,
    repair_job_id: str,
) -> dict[str, Any]:
    result_read = execution.read_repair_terminal_result(
        incident_id
    )

    if not result_read.terminal_result_valid:
        return {
            "incident_id": incident_id,
            "repair_job_id": repair_job_id,
            "action": "WAIT_RESULT",
            "result_state": result_read.state,
            "production_touched": False,
        }

    payload = result_read.payload or {}

    certification = str(
        payload.get("certification") or ""
    ).strip()

    if (
        payload.get("status") == "INTEGRATED"
        and payload.get("quality_gate") == "PASS"
        and payload.get("tests") == "PASS"
        and payload.get("production_touched") is False
        and certification != "CERTIFIED"
    ):
        convergence = ensure_submit_convergence(
            ROOT,
            job_id=repair_job_id + "-CERTIFICATION",
            owner="worker-repair-auto-loop",
            owner_pid=os.getpid(),
        )

        return {
            "incident_id": incident_id,
            "repair_job_id": repair_job_id,
            "action": "WAIT_RESULT_CERTIFICATION",
            "convergence": convergence,
            "production_touched": False,
        }

    reconciled = execution.reconcile_repair_result(
        incident_id
    )

    if reconciled.get("state") != "REPAIRED_PENDING_AUDIT":
        return {
            "incident_id": incident_id,
            "repair_job_id": repair_job_id,
            "action": "RECONCILED",
            "reconciliation": reconciled,
            "production_touched": False,
        }

    if certification != "CERTIFIED":
        return {
            "incident_id": incident_id,
            "repair_job_id": repair_job_id,
            "action": "WAIT_RESULT_CERTIFICATION",
            "production_touched": False,
        }

    result_sha256 = getattr(
        result_read,
        "result_sha256",
        None,
    )
    decision = maintenance.audit_runtime_incident(
        incident_id,
        _repair_result_payload(
            payload,
            result_sha256=result_sha256,
        ),
    )

    response: dict[str, Any] = {
        "incident_id": incident_id,
        "repair_job_id": repair_job_id,
        "action": "AUDITED",
        "state": decision.state.value,
        "reason": decision.reason,
        "certified": decision.certified,
        "production_touched": False,
    }

    if (
        decision.certified is True
        and decision.state.value == "CERTIFIED"
    ):
        try:
            registration = _register_certified_repair_capability(
                incident_id,
                repair_job_id,
                payload,
                result_sha256=result_sha256,
            )
            response["learned_capability_registration"] = (
                registration
            )
        except Exception as exc:
            response["learned_capability_registration"] = {
                "status": "REGISTRATION_FAILED_CLOSED",
                "reason": f"{type(exc).__name__}:{exc}",
                "production_touched": False,
            }

        try:
            response["knowledge_lesson_registration"] = record_certified_repair_lesson(incident_id)
        except Exception:
            response["knowledge_lesson_registration"] = {
                "status": "REGISTRATION_FAILED_CLOSED", "production_touched": False,
            }

    return response


def _candidate_source_jobs(
    detection: dict[str, Any],
) -> dict[str, str]:
    result: dict[str, str] = {}

    for row in detection.get("incidents") or []:
        if not isinstance(row, dict):
            continue

        incident_id = str(
            row.get("incident_id") or ""
        ).strip()

        source_job_id = str(
            row.get("source_job_id") or ""
        ).strip()

        if incident_id and source_job_id:
            result[incident_id] = source_job_id

    return result


def _candidate_incident_rows(
    detection: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for row in detection.get("incidents") or []:
        if not isinstance(row, dict):
            continue
        incident_id = str(row.get("incident_id") or "").strip()
        if incident_id:
            rows[incident_id] = row
    return rows


def _certified_target_sets() -> list[tuple[str, set[str]]]:
    certified_sets: list[tuple[str, set[str]]] = []
    if not maintenance.INCIDENT_DIR.is_dir():
        return certified_sets

    for path in sorted(maintenance.INCIDENT_DIR.glob("*.json")):
        payload = _load_json(path)
        if not isinstance(payload, dict):
            continue
        if payload.get("production_touched") is not False:
            continue
        if str(payload.get("state") or "").strip() != "CERTIFIED":
            continue
        paths = {
            str(item).strip()
            for item in (payload.get("target_paths") or [])
            if isinstance(item, str) and str(item).strip()
        }
        if paths:
            certified_sets.append((path.stem, paths))

    return certified_sets


def _persisted_incident_superseded_reason(
    incident_state: Any,
    *,
    certified_sets: list[tuple[str, set[str]]],
) -> str | None:
    if incident_state.production_touched is not False:
        return None
    if incident_state.state not in {
        "REPAIR_REQUIRED",
        "REJECTED",
    }:
        return None
    if incident_state.repair_job_id:
        return None

    target_paths = set(incident_state.target_paths or ())
    if not target_paths:
        return None

    for cert_id, cert_paths in certified_sets:
        if (
            cert_id != incident_state.incident_id
            and target_paths.issubset(cert_paths)
        ):
            return f"SUPERSEDED_BY_CERTIFIED_INCIDENT:{cert_id}"

    try:
        learned = learned_registry.resolve_learned_capability(
            incident_id=incident_state.incident_id,
            problem_signature=getattr(
                incident_state,
                "problem_signature",
                None,
            ),
            capability_code=getattr(
                incident_state,
                "capability_code",
                None,
            ),
        )
    except ValueError:
        learned = None

    if learned is not None:
        evidence = learned.evidence or {}
        if evidence.get("previous_repair_certified") is True:
            source_job_id = str(
                getattr(incident_state, "source_job_id", None)
                or evidence.get("source_job_id")
                or ""
            ).strip()
            source = _source_result(source_job_id)
            if isinstance(source, dict):
                results_dir = QUEUE_ROOT / "results"
                if results_dir.is_dir():
                    source_completed = str(
                        source.get("completed_at_utc") or ""
                    ).strip()
                    for res_path in sorted(
                        results_dir.glob("*.json")
                    ):
                        candidate = _load_json(res_path)
                        if not isinstance(candidate, dict):
                            continue
                        if (
                            candidate.get("status") != "INTEGRATED"
                            or candidate.get("certification")
                            != "CERTIFIED"
                            or candidate.get("quality_gate")
                            != "PASS"
                            or candidate.get("tests") != "PASS"
                            or candidate.get("production_touched")
                            is not False
                        ):
                            continue
                        cand_completed = str(
                            candidate.get("completed_at_utc") or ""
                        ).strip()
                        if (
                            source_completed
                            and cand_completed
                            and cand_completed <= source_completed
                        ):
                            continue
                        changed = {
                            str(p).strip()
                            for p in (
                                candidate.get("files_changed")
                                or []
                            )
                            if isinstance(p, str)
                            and str(p).strip()
                        }
                        if target_paths.issubset(changed):
                            cand_job_id = str(
                                candidate.get("job_id")
                                or res_path.stem
                            ).strip()
                            return (
                                "SUPERSEDED_BY_CERTIFIED_SUCCESSOR:"
                                f"{cand_job_id}"
                            )

    return None


def advance_repair_automation(
    detection: dict[str, Any],
) -> dict[str, Any]:
    """Advance declared repairs through existing canonical components."""
    source_jobs = _candidate_source_jobs(detection)
    detection_rows = _candidate_incident_rows(detection)
    certified_sets = _certified_target_sets()

    incident_ids = set(source_jobs)

    if maintenance.INCIDENT_DIR.is_dir():
        incident_ids.update(
            path.stem
            for path in maintenance.INCIDENT_DIR.glob("*.json")
        )

    rows = []

    for incident_id in sorted(incident_ids):
        state = maintenance.read_runtime_incident(
            incident_id
        )

        if state is None:
            continue

        det_row = detection_rows.get(incident_id)
        is_suppressed_duplicate = isinstance(det_row, dict) and (
            det_row.get("repair_reason")
            == "DUPLICATE_ROOT_CAUSE_SUPPRESSED"
            or det_row.get("state")
            == "DUPLICATE_ROOT_CAUSE_SUPPRESSED"
        )
        if isinstance(det_row, dict) and not is_suppressed_duplicate:
            det_source_job_id = str(
                det_row.get("source_job_id") or ""
            ).strip()
            det_requester = (
                _source_requester(
                    det_source_job_id,
                    incident_state=state,
                    incident_id=incident_id,
                )
                if det_source_job_id
                else None
            )
            updated_state = (
                maintenance.record_runtime_incident_metadata(
                    incident_id,
                    source_job_id=det_source_job_id or None,
                    source_status=str(
                        det_row.get("source_status") or ""
                    ).strip()
                    or None,
                    problem_signature=str(
                        det_row.get("problem_signature") or ""
                    ).strip()
                    or None,
                    blocker_signature=str(
                        det_row.get("blocker_signature") or ""
                    ).strip()
                    or None,
                    capability_code=str(
                        det_row.get("capability_code") or ""
                    ).strip()
                    or None,
                    requester=det_requester,
                )
            )
            if updated_state is not None:
                state = updated_state

        if state.state in {
            "CERTIFIED",
            "SUPERSEDED",
            "ESCALATED_HUMAN_REQUIRED",
        }:
            rows.append(
                {
                    "incident_id": incident_id,
                    "action": "TERMINAL",
                    "state": state.state,
                    "production_touched": False,
                }
            )
            continue

        if state.repair_job_id:
            try:
                rows.append(
                    _advance_bound_repair(
                        incident_id,
                        state.repair_job_id,
                    )
                )
            except Exception as exc:
                rows.append(
                    {
                        "incident_id": incident_id,
                        "repair_job_id": state.repair_job_id,
                        "action": "WAIT_OR_BLOCKED",
                        "reason": f"{type(exc).__name__}:{exc}",
                        "production_touched": False,
                    }
                )
            continue

        if is_suppressed_duplicate:
            selected_incident_id = (
                str(
                    det_row.get("selected_incident_id")
                    or ""
                ).strip()
                or None
            )
            suppressed_source_job_id = (
                str(det_row.get("source_job_id") or "").strip()
                or str(
                    getattr(state, "source_job_id", None) or ""
                ).strip()
                or None
            )
            rows.append(
                {
                    "incident_id": incident_id,
                    "action": "SUPPRESSED_DUPLICATE_ROOT_CAUSE",
                    "reason": "DUPLICATE_ROOT_CAUSE_SUPPRESSED",
                    "selected_incident_id": selected_incident_id,
                    "source_job_id": suppressed_source_job_id,
                    "state": state.state,
                    "production_touched": False,
                }
            )
            continue

        superseded_reason = _persisted_incident_superseded_reason(
            state,
            certified_sets=certified_sets,
        )
        if superseded_reason is not None:
            superseded_state = maintenance.supersede_runtime_incident(
                incident_id,
                reason=superseded_reason,
            )
            rows.append(
                {
                    "incident_id": incident_id,
                    "action": "SUPERSEDED",
                    "state": superseded_state.state,
                    "reason": superseded_reason,
                    "production_touched": False,
                }
            )
            continue

        allowed, reason = maintenance.repair_attempt_allowed(
            incident_id
        )

        if not allowed:
            rows.append(
                {
                    "incident_id": incident_id,
                    "action": "WAIT",
                    "reason": reason,
                    "production_touched": False,
                }
            )
            continue

        source_job_id = (
            source_jobs.get(incident_id, "")
            or str(
                getattr(state, "source_job_id", None) or ""
            ).strip()
        )

        learned = None

        if not source_job_id:
            try:
                learned = learned_registry.resolve_learned_capability(
                    incident_id=incident_id,
                    problem_signature=getattr(
                        state,
                        "problem_signature",
                        None,
                    ),
                    capability_code=getattr(
                        state,
                        "capability_code",
                        None,
                    ),
                )
            except ValueError as exc:
                rows.append(
                    {
                        "incident_id": incident_id,
                        "action": "WAIT_CAPABILITY",
                        "reason": str(exc),
                        "production_touched": False,
                    }
                )
                continue

            if learned is not None:
                source_job_id = str(
                    (learned.evidence or {}).get("source_job_id")
                    or ""
                ).strip()

        source = _source_result(source_job_id)

        if learned is None:
            try:
                learned = _learned_capability(
                    incident_id,
                    source,
                )
            except ValueError as exc:
                rows.append(
                    {
                        "incident_id": incident_id,
                        "action": "WAIT_CAPABILITY",
                        "reason": str(exc),
                        "production_touched": False,
                    }
                )
                continue

        if learned is not None and not source_job_id:
            source_job_id = str(
                (learned.evidence or {}).get("source_job_id") or ""
            ).strip()

        requester = _source_requester(
            source_job_id,
            incident_state=state,
            incident_id=incident_id,
        )

        if requester is None:
            rows.append(
                {
                    "incident_id": incident_id,
                    "source_job_id": source_job_id,
                    "action": "WAIT_REQUESTER",
                    "production_touched": False,
                }
            )
            continue

        maintenance.record_runtime_incident_metadata(
            incident_id,
            source_job_id=source_job_id or None,
            problem_signature=(
                learned.problem_signature
                if learned is not None
                else None
            ),
            capability_code=(
                learned.code
                if learned is not None
                else None
            ),
            requester=requester,
        )

        dup_guard = prevent_duplicate_historical_repair(
            incident_id=incident_id,
            source_job_id=source_job_id,
            problem_signature=(
                learned.problem_signature
                if learned is not None
                else getattr(state, "problem_signature", None)
            ),
            blockers=list((source or {}).get("blockers") or []),
            target_paths=list(getattr(state, "target_paths", ()) or ()),
        )
        if dup_guard.get("duplicate_prevented") is True:
            rows.append(
                {
                    "incident_id": incident_id,
                    "source_job_id": source_job_id,
                    "action": "PREVENTED_DUPLICATE_HISTORICAL_REPAIR",
                    "reason": dup_guard.get("reason"),
                    "matched_lesson_id": dup_guard.get("matched_lesson_id"),
                    "matched_repair_job_id": dup_guard.get("matched_repair_job_id"),
                    "production_touched": False,
                }
            )
            continue

        if execution._repair_rbac_env_enforced():
            try:
                auth_result = execution._default_rbac_authorizer(requester)
            except Exception:
                auth_result = {
                    "allowed": False,
                    "reason": "REQUESTER_RBAC_RUNTIME_ERROR",
                }
            if not isinstance(auth_result, dict) or auth_result.get("allowed") is not True:
                rows.append(
                    {
                        "incident_id": incident_id,
                        "source_job_id": source_job_id,
                        "action": "BLOCKED_RBAC",
                        "reason": (
                            "REPAIR_RBAC_DENIED:"
                            + str(
                                (auth_result or {}).get("reason")
                                if isinstance(auth_result, dict)
                                else "INVALID_RBAC_RESPONSE"
                            )
                        ),
                        "production_touched": False,
                    }
                )
                continue

        cb_dir = maintenance.INCIDENT_DIR.parent / "circuit_breakers"
        sig_key = f"incident:{incident_id[:100]}"
        prior_cb = _load_json(_circuit_path(sig_key, state_dir=cb_dir)) or {}
        consec_fail = int(prior_cb.get("consecutive_failures") or 0)
        exp_cooldown = min(3600, 60 * (2 ** min(max(0, consec_fail - 1), 10))) if consec_fail > 0 else 900
        kl_assessment = assess_knowledge_loop_cycle(
            incident_id=sig_key,
            status=str((source or {}).get("status") or getattr(state, "source_status", "") or ""),
            blockers=list((source or {}).get("blockers") or []),
            error_code=str(
                (learned.problem_signature if learned is not None else getattr(state, "problem_signature", None))
                or ""
            ),
            source_job_id=source_job_id,
            target_paths=list(getattr(state, "target_paths", ()) or ()),
            causal_evidence={"incident_id": incident_id, "source_job_id": source_job_id},
            max_failures=3,
            cooldown_seconds=max(900, exp_cooldown),
            state_dir=cb_dir,
        )
        cb_state = kl_assessment.get("circuit_breaker") or {}
        if cb_state.get("allow_attempt") is False:
            rows.append(
                {
                    "incident_id": incident_id,
                    "source_job_id": source_job_id,
                    "action": "CIRCUIT_OPEN_WAIT",
                    "reason": cb_state.get("reason") or "CIRCUIT_OPEN_MAX_FAILURES",
                    "cooldown_remaining_seconds": cb_state.get("cooldown_remaining_seconds", 0),
                    "knowledge_loop_next_step": kl_assessment.get("next_step"),
                    "production_touched": False,
                }
            )
            continue

        tax_class = kl_assessment.get("classification") or {}
        if tax_class.get("category") in {"SECURITY", "BUSINESS"}:
            rows.append(
                {
                    "incident_id": incident_id,
                    "source_job_id": source_job_id,
                    "action": "ESCALATED_HUMAN_REQUIRED",
                    "reason": f"POLICY_HUMAN_APPROVAL_REQUIRED:{tax_class.get('failure_class')}",
                    "knowledge_loop_next_step": kl_assessment.get("next_step"),
                    "production_touched": False,
                }
            )
            continue

        try:
            from tools.mirror_sync import gate_chain_controller as _policy_ctrl
        except ModuleNotFoundError:
            import gate_chain_controller as _policy_ctrl
        policy_eval = _policy_ctrl.evaluate_autonomous_policy(
            {
                "gate_id": f"REPAIR-{incident_id[:48]}",
                "job_id": incident_id,
                "mutation_class": "CODE_MUTATION",
                "authorization_class": "DEV_AUTONOMOUS",
                "production_allowed": False,
            },
            retry_count=int(getattr(state, "attempts", 0) or 0),
            consecutive_failures=consec_fail,
            authorization_classes=("DEV_AUTONOMOUS",),
        )
        if not policy_eval.get("allowed"):
            rows.append(
                {
                    "incident_id": incident_id,
                    "source_job_id": source_job_id,
                    "action": "POLICY_BLOCKED",
                    "reason": str(policy_eval.get("reason") or "POLICY_DENIED"),
                    "policy_tier": policy_eval.get("policy_tier"),
                    "production_touched": False,
                }
            )
            continue

        try:
            publication = planner.publish_planned_repair(
                incident_id,
                capability_code=(
                    learned.code
                    if learned is not None
                    else None
                ),
                problem_signature=(
                    learned.problem_signature
                    if learned is not None
                    else None
                ),
                requester=requester,
            )
        except Exception as exc:
            record_circuit_outcome(
                sig_key,
                certified_success=False,
                failure_class=f"{type(exc).__name__}:{str(exc)[:80]}",
                state_dir=cb_dir,
            )
            rows.append(
                {
                    "incident_id": incident_id,
                    "source_job_id": source_job_id,
                    "action": "WAIT_OR_BLOCKED",
                    "reason": f"{type(exc).__name__}:{exc}",
                    "production_touched": False,
                }
            )
            continue

        rows.append(
            {
                "incident_id": incident_id,
                "source_job_id": source_job_id,
                "action": "PUBLISHED",
                "repair_job_id": (
                    publication.get("publication") or {}
                ).get("repair_job_id"),
                "capability": publication.get("capability"),
                "production_touched": False,
            }
        )

    return {
        "schema": "edarsahub.worker-repair-auto-loop.v1",
        "incidents": rows,
        "production_touched": False,
    }


# Gate D - Canonical Failure Taxonomy, Persistent Circuit Breaker & Knowledge Loop Cycle.
CIRCUIT_BREAKER_DIR = maintenance.STATE_DIR / "circuit_breakers"
_SAFE_CIRCUIT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,120}$")

FAILURE_TAXONOMY_RULES: tuple[tuple[str, str, tuple[str, ...], bool, bool, str, int], ...] = (
    ("PRODUCTION_POLICY_VIOLATION", "SECURITY", ("PRODUCTION_FORBIDDEN", "PRODUCTION_TOUCHED", "PRODUCTION_POLICY"), False, True, "FAIL_CLOSED_HUMAN_REQUIRED", 0),
    ("SENSITIVE_DATA_EXPOSURE_RISK", "SECURITY", ("SENSITIVE", "SECRET", "PASSWORD", "CREDENTIAL", "REJECTED_UNSAFE", "TOKEN_LEAK"), False, True, "FAIL_CLOSED_HUMAN_REQUIRED", 0),
    ("EMPRESA_OR_SUCURSAL_AUTH_FAILURE", "SECURITY", ("SCOPE_AUTHORIZATION_DENIED", "SUCURSAL_FORBIDDEN", "EMPRESA_FORBIDDEN"), False, True, "FAIL_CLOSED_HUMAN_REQUIRED", 0),
    ("INSUFFICIENT_PERMISSIONS", "SECURITY", ("RBAC_", "INSUFFICIENT_SCOPE", "FORBIDDEN", "UNAUTHORIZED", "ACCESS_DENIED", "AUTHORIZATION_REQUIRED", "AUTHORIZATION_EXPIRED", "AUTHORIZATION_REVOKED"), False, True, "FAIL_CLOSED_HUMAN_REQUIRED", 0),
    ("DATE_OR_TIMEZONE_ERROR", "BUSINESS", ("TIMEZONE", "TZINFO", "INVALID_DATE", "DATETIME", "NAIVE_DATETIME"), False, True, "FAIL_CLOSED_BUSINESS_REVIEW", 0),
    ("ENVIRONMENT_MISMATCH", "INFRASTRUCTURE", ("ENVIRONMENT_MISMATCH", "QA_REGISTRY_PREVIEW_NOT_DEVELOPMENT", "QA_REGISTRY_ENVIRONMENT_CONFLICT", "QA_REGISTRY_ENVIRONMENT_MISSING", "QA_REGISTRY_SOURCE_ENVIRONMENT_INVALID"), False, True, "FAIL_CLOSED_EXTERNAL_INFRASTRUCTURE_OWNER", 0),
    ("EXECUTOR_UNAVAILABLE", "INFRASTRUCTURE", ("EXECUTOR_UNAVAILABLE", "DBA_INFRA_DEV_EXECUTOR_UNAVAILABLE", "HANDOFF_NO_EXECUTOR_STALLED"), False, True, "FAIL_CLOSED_EXTERNAL_INFRASTRUCTURE_OWNER", 0),
    ("PRIVATE_ROUTE_NOT_PROVISIONED", "INFRASTRUCTURE", ("PRIVATE_ROUTE_NOT_PROVISIONED", "QA_REGISTRY_SOURCE_ADDRESS_NOT_PRIVATE", "QA_REGISTRY_SOURCE_ADDRESS_MISSING", "QA_REGISTRY_DEV_PIN_ADDRESS_MISSING", "QA_REGISTRY_DBA_SOURCE_REQUIRED", "QA_REGISTRY_MOUNT_UNAVAILABLE", "QA_REGISTRY_PRODUCTION_REFERENCE_INVALID", "LAB_QA_PRIVATE_ROUTE_REQUIRED"), False, True, "FAIL_CLOSED_EXTERNAL_INFRASTRUCTURE_OWNER", 0),
    ("QA_DATABASE_UNVERIFIED", "INFRASTRUCTURE", ("QA_DATABASE_UNVERIFIED", "QA_REGISTRY_NO_UNIQUE_TECHNICAL_RECORD", "QA_REGISTRY_TARGET_REJECTED", "QA_REGISTRY_SHARED_SOURCE", "LAB_ATTESTATION_MISSING", "LAB_QA_DBA_SCOPE_INVALID"), False, True, "FAIL_CLOSED_EXTERNAL_INFRASTRUCTURE_OWNER", 0),
    ("SQL_PERMISSION_MISSING", "INFRASTRUCTURE", ("SQL_PERMISSION_MISSING", "SQL_READONLY_REQUIRES_HRLECTURA_LOGIN", "QA_REGISTRY_SOURCE_NOT_VERIFIED", "HAS_DBACCESS_DENIED"), False, True, "FAIL_CLOSED_EXTERNAL_INFRASTRUCTURE_OWNER", 0),
    ("INFRASTRUCTURE_OWNER_REQUIRED", "INFRASTRUCTURE", ("INFRASTRUCTURE_OWNER_REQUIRED", "ISOLATED_DEV_SQL_INSTANCE_PROVISIONING_REQUIRED"), False, True, "FAIL_CLOSED_EXTERNAL_INFRASTRUCTURE_OWNER", 0),
    ("CAPABILITY_NOT_AVAILABLE", "CONTRACT", ("CAPABILITY_NOT_AVAILABLE", "NO_COMPATIBLE_CAPABILITY", "HANDOFF_CAPABILITY_INCOMPATIBLE"), False, True, "FAIL_CLOSED_CAPABILITY_ALIGNMENT", 0),
    ("STORAGE_OR_RESOURCE_LIMIT", "INFRASTRUCTURE", ("ENOSPC", "NO SPACE LEFT", "MEMORYERROR", "OUT OF MEMORY", "INODE", "POLICY_MAX_"), False, True, "FAIL_CLOSED_INFRA_CAPACITY", 0),
    ("DIRTY_WORKTREE", "INFRASTRUCTURE", ("GIT_WORKTREE_NOT_CLEAN", "WORKTREE_DIRTY", "LOCAL_DIRTY"), False, True, "FAIL_CLOSED_PRESERVE_LOCAL_WORK", 0),
    ("CONTRADICTORY_RESULT", "INFRASTRUCTURE", ("CONTRADICTORY_RESULT_ARTIFACT", "READ_SOURCE_MISMATCH", "RESULT_SHA_MISMATCH"), False, True, "FAIL_CLOSED_FORENSIC_RECONCILE", 0),
    ("MISSING_DEPENDENCY", "INFRASTRUCTURE", ("MODULENOTFOUNDERROR", "IMPORTERROR", "COMMAND NOT FOUND", "VENV_MISSING"), False, True, "FAIL_CLOSED_DEPENDENCY_CHECK", 0),
    ("MCP_CONNECTOR_INTERNAL_ERROR", "INTEGRATION", ("MCP_CONNECTOR_INTERNAL_ERROR", "MCP_INTERNAL_ERROR", "JSONRPC_INTERNAL_ERROR", "-32603", "MCP_TOOL_INTERNAL_EXCEPTION", "MCP_GATEWAY_INTERNAL_ERROR", "MCP_UPSTREAM_500"), True, False, "ISOLATE_AND_DIAGNOSE_MCP_CONNECTOR", 2),
    ("MCP_CONNECTOR_UPSTREAM_TIMEOUT", "INTEGRATION", ("MCP_CONNECTOR_UPSTREAM_TIMEOUT", "UPSTREAM_TIMEOUT", "MCP_UPSTREAM_TIMEOUT", "GO_CONTEXT_TIMEOUT", "MCP_TOOL_TIMEOUT"), True, False, "ISOLATE_AND_BOUNDED_RETRY_MCP_CONNECTOR", 2),
    ("MCP_CONNECTOR_UPSTREAM_UNAVAILABLE", "INTEGRATION", ("MCP_CONNECTOR_UPSTREAM_UNAVAILABLE", "BACKEND_UNREACHABLE", "MCP_UPSTREAM_UNAVAILABLE", "SERVICE_CREDENTIAL_EXCHANGE_FAILED", "MCP_UPSTREAM_502", "MCP_UPSTREAM_503"), True, False, "CHECK_MCP_UPSTREAM_HEALTH_AND_RECOVER", 2),
    ("MCP_CONNECTOR_PROTOCOL_ERROR", "CONTRACT", ("MCP_CONNECTOR_PROTOCOL_ERROR", "MCP_PROTOCOL_ERROR", "SESSION_ID_MISSING", "CONTENT_TYPE_INVALID", "JSONRPC_PARSE_ERROR", "JSONRPC_INVALID_REQUEST", "JSONRPC_METHOD_NOT_FOUND"), False, False, "VALIDATE_MCP_PROTOCOL_HANDSHAKE", 1),
    ("ORPHAN_PUBLISHER_CLAIM_DEADLOCK", "INFRASTRUCTURE", ("ORPHAN_PUBLISHER_CLAIM", "AGENT_GUARD_WORKTREE_CREATE_FAILED", "QUEUE_PUBLISHER_RESIDUAL_"), True, False, "QUARANTINE_ORPHAN_PUBLISHER_CLAIM_AND_RETRY", 2),
    ("UNKNOWN_MCP_CAPABILITY", "CONTRACT", ("SEMANTIC_CAPABILITY_UNKNOWN", "CAPABILITY_UNKNOWN", "CAPABILITY_NOT_LOADED"), False, False, "CHECK_CATALOG_AND_RUNTIME_CONVERGENCE", 1),
    ("INVALID_CONTRACT", "CONTRACT", ("INVALID_JOB_TEMPLATE_SCHEMA", "SEMANTIC_CONSTRAINTS_UNSUPPORTED", "SEMANTIC_CAPABILITY_MODE_MISMATCH", "UNSUPPORTED_ACTION", "UNSUPPORTED_CHECK", "FORBIDDEN_TEMPLATE_KEY", "INVALID_SCHEMA"), False, False, "FIX_CONTRACT_SPEC", 0),
    ("DUPLICATE_JOB", "CONTRACT", ("ALREADY_EXISTS", "DUPLICATE", "EXISTS"), False, False, "RECONCILE_EXISTING_JOB", 0),
    ("REVOKED_SESSION_ACCEPTED", "SECURITY", ("REVOKED_SESSION_ACCEPTED", "SESSION_REVOCATION_FAIL_OPEN", "STALE_SID_ACCEPTED"), False, True, "FAIL_CLOSED_HUMAN_REQUIRED", 0),
    ("MISSING_EXPECTED_SHA256", "CONTRACT", ("WRITE_EXISTING_REQUIRES_EXPECTED_SHA256", "EXPECTED_SHA256_REQUIRED", "MISSING_EXPECTED_SHA256"), False, False, "PREPUBLISH_CONTRACT_PARITY_AND_REFRESH_SHA", 0),
    ("SQL_AS_DICT_UNNAMED_COLUMN", "CONTRACT", ("PYMSSQL_AS_DICT_UNNAMED_COLUMN", "COLUMNS WITH NO NAMES", "AS_DICT_UNNAMED_COLUMN"), False, False, "ADD_EXPLICIT_SQL_ALIAS_AND_FAIL_CLOSED", 0),
    ("EXECUTABLE_MODE_STRIP", "INFRASTRUCTURE", ("ATOMIC_WRITE_MODE_STRIP", "EXECUTABLE_BIT_LOST", "PERMISSION_MODE_DRIFT"), False, False, "PRESERVE_POSIX_MODE_IN_MATERIALIZER", 1),
    ("MIRROR_SYNC_STOPPED", "INFRASTRUCTURE", ("MIRROR_SYNC_STOPPED", "MIRROR_NOT_STARTED", "MIRROR_POST_DISCONNECT_STOPPED"), True, False, "RECOVER_AUTHORIZED_MIRROR_SYNC", 2),
    ("CODE_CERTIFIED_WITHOUT_OPERATIONAL_VALIDATION", "INFRASTRUCTURE", ("UNVERIFIED_IN_PREVIEW", "PREVIEW_VALIDATION_MISSING", "CERTIFIED_WITHOUT_PREVIEW_EVIDENCE"), False, False, "RUN_PREVIEW_OPERATIONAL_VALIDATION", 1),
    ("STALE_SOURCE_SHA256", "CONTRACT", ("SOURCE_SHA256_MISMATCH", "SHA256_MISMATCH", "STALE_SHA"), True, False, "REFRESH_SHA_AND_REPLAN", 2),
    ("TEST_FAILURE", "CONTRACT", ("GIT_TESTS_FAILED", "CHECK_FAILED:PYTEST", "ASSERTIONERROR"), False, False, "DIAGNOSE_CAUSAL_AND_REPAIR", 2),
    ("ABSENT_OR_TRUNCATED_EVIDENCE", "CONTRACT", ("EVIDENCE_ABSENT", "EVIDENCE_TRUNCATED", "RESULT_ABSENT"), False, False, "BOUNDED_REQUERY", 1),
    ("GIT_MIRROR_DIVERGENCE", "INFRASTRUCTURE", ("GIT_DIVERGENCE_BLOCKED", "DIVERGENCE", "NON_FAST_FORWARD", "GUARD_CLI_EXIT_MISMATCH", "FINALIZE_SYSTEM_DEPS_DRIFT"), True, False, "CANONICAL_DIVERGENCE_GUARD", 2),
    ("CONTRADICTORY_NOT_FOUND", "INFRASTRUCTURE", ("NOT_FOUND", "BLOB_MISSING", "RESULT_REF_MISSING"), True, False, "RECONCILE_REMOTE_RESULTS", 1),
    ("CORRUPT_DRAFT", "NON_RECOVERABLE", ("CORRUPT_DRAFT", "JSONDECODEERROR", "DRAFT_NOT_JSON_OBJECT"), False, True, "PRESERVE_FORENSIC_ESCALATE_HUMAN", 0),
    ("PERSISTENT_UNPUBLISHED_DRAFT", "TRANSIENT", ("PERSISTENT_UNPUBLISHED_DRAFT", "JOB_DRAFT_IDEMPOTENCY_CONFLICT", "UNPUBLISHED_DRAFT"), True, False, "IDEMPOTENT_DRAFT_RECOVERY", 2),
    ("INCOMPLETE_PUBLICATION", "TRANSIENT", ("PUBLICATION_INCOMPLETE", "PUSH_FAILED", "GIT_PUSH_FAILED"), True, False, "RECONCILE_AND_REPUBLISH", 2),
    ("PENDING_ATTESTATION", "TRANSIENT", ("PENDING_AUDIT_EVIDENCE", "ATTESTATION_MISSING", "PENDING_CERTIFICATION"), True, False, "WAIT_ATTESTATION_CYCLE", 2),
    ("CONCURRENCY_CONFLICT", "TRANSIENT", ("CONCURRENT_SCOPE_CONFLICT", "GIT_LOCK_BUSY", "INDEX.LOCK", "WRITER_LOCK"), True, False, "BOUNDED_RETRY", 2),
    ("STUCK_OR_EXPIRED_JOB", "TRANSIENT", ("SLOT_EXPIRED", "STUCK", "HEARTBEAT_EXPIRED", "TIMED_OUT", "POLICY_TIMEOUT_EXCEEDED"), True, False, "RECOVER_EXPIRED_SLOT", 2),
    ("CONNECTION_LOSS", "INTEGRATION", ("CONNECTIONREFUSED", "CONNECTIONRESET", "NETWORK", "UNREACHABLE", "DNS", "502", "503", "504"), True, False, "BOUNDED_RETRY", 2),
    ("COMMERCIAL_SCHEDULER_DUAL_OWNER", "INFRASTRUCTURE", ("COMMERCIAL_SCHEDULER_DUAL_OWNER_DETECTED", "DUAL_OWNER_DETECTED"), False, True, "ISOLATED_PROD_SINGLE_OWNER_PACKAGE_REQUIRED", 0),
    ("COMMERCIAL_SYNC_PARTIAL_OR_RECURRENT", "INTEGRATION", ("COMMERCIAL_PARTIAL_SYNC_DETECTED", "PARTIAL_SYNC_DETECTED", "COMMERCIAL_RECURRENT_SYNC_FAILURE_DETECTED", "RECURRENT_SYNC_FAILURE_DETECTED"), False, True, "DIAGNOSE_CAUSAL_AND_PLAN_BOUNDED_REPAIR", 0),
    ("COMMERCIAL_STALE_DATA_OR_ORPHAN_LOCK", "INFRASTRUCTURE", ("COMMERCIAL_STALE_DATA_DETECTED", "STALE_COMMERCIAL_DATA_DETECTED", "COMMERCIAL_ORPHAN_SCHEDULER_LOCK_DETECTED", "ORPHAN_SCHEDULER_LOCK_DETECTED"), False, True, "VERIFY_EXTERNAL_OWNER_AND_LOCK_HEALTH", 0),
    ("COMMERCIAL_RECONCILIATION_OR_KPI_REGRESSION", "BUSINESS", ("COMMERCIAL_RECONCILIATION_DRIFT_DETECTED", "RECONCILIATION_DRIFT_DETECTED", "COMMERCIAL_KPI_REGRESSION_DETECTED", "KPI_REGRESSION_DETECTED"), False, True, "FAIL_CLOSED_AUDIT_AND_RECONCILE", 0),
    ("RUNTIME_RESTART_OR_TRANSIENT", "TRANSIENT", ("RESTART", "TRANSIENT", "TEMPORARY", "RETRY"), True, False, "BOUNDED_RETRY", 2),
)


def classify_failure_taxonomy(
    *,
    status: str = "",
    blockers: list[str] | tuple[str, ...] = (),
    error_code: str = "",
    causal_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify a Worker/MCP failure into the canonical taxonomy without blind string-only mutation."""
    tokens = " | ".join(
        [
            str(status or "").strip().upper(),
            str(error_code or "").strip().upper(),
            *(str(b or "").strip().upper() for b in (blockers or ())),
        ]
    )
    has_causal_evidence = isinstance(causal_evidence, dict) and bool(causal_evidence)

    for (
        failure_class,
        domain_category,
        patterns,
        recoverable_auto,
        approval_required,
        strategy,
        max_attempts,
    ) in FAILURE_TAXONOMY_RULES:
        if any(pat in tokens for pat in patterns):
            auto_repair_allowed = bool(
                recoverable_auto
                and not approval_required
                and domain_category not in {"SECURITY", "BUSINESS"}
                and has_causal_evidence
            )
            out = {
                "failure_class": failure_class,
                "category": domain_category,
                "recoverable_automatically": recoverable_auto,
                "human_approval_required": approval_required,
                "requires_causal_evidence": True,
                "has_causal_evidence": has_causal_evidence,
                "auto_repair_allowed": auto_repair_allowed,
                "recovery_strategy": strategy,
                "max_attempts": max_attempts,
                "production_touched": False,
            }
            if failure_class in {
                "ENVIRONMENT_MISMATCH",
                "EXECUTOR_UNAVAILABLE",
                "PRIVATE_ROUTE_NOT_PROVISIONED",
                "QA_DATABASE_UNVERIFIED",
                "SQL_PERMISSION_MISSING",
                "INFRASTRUCTURE_OWNER_REQUIRED",
                "CAPABILITY_NOT_AVAILABLE",
            }:
                try:
                    import sys as _sys
                    _backend_dir = str(Path(__file__).resolve().parents[2] / "backend")
                    if _backend_dir not in _sys.path:
                        _sys.path.insert(0, _backend_dir)
                    from modules.agent_harness.dba_infra_executor import (
                        build_infrastructure_blocker_diagnostic,
                    )
                    out["infrastructure_diagnostic"] = build_infrastructure_blocker_diagnostic(
                        error_code or failure_class,
                        evidence_available=[str(b) for b in (blockers or ()) if str(b).strip()],
                    )
                    out["code_repair_forbidden"] = True
                except Exception:
                    out["code_repair_forbidden"] = True
            return out

    return {
        "failure_class": "UNCLASSIFIED_NON_RECOVERABLE",
        "category": "NON_RECOVERABLE",
        "recoverable_automatically": False,
        "human_approval_required": True,
        "requires_causal_evidence": True,
        "has_causal_evidence": has_causal_evidence,
        "auto_repair_allowed": False,
        "recovery_strategy": "FAIL_CLOSED_HUMAN_REQUIRED",
        "max_attempts": 0,
        "production_touched": False,
    }


def _circuit_path(signature_key: str, *, state_dir: Path | None = None) -> Path:
    clean = str(signature_key or "").strip()
    if not _SAFE_CIRCUIT_KEY_RE.fullmatch(clean):
        raise ValueError("CIRCUIT_KEY_INVALID")
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", clean)
    root = state_dir or CIRCUIT_BREAKER_DIR
    return root / f"{safe_name}.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        temp_name = handle.name
    os.replace(temp_name, path)


def evaluate_circuit_breaker(
    signature_key: str,
    *,
    max_failures: int = 3,
    cooldown_seconds: int = 900,
    now_epoch: float | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Fail-closed persistent circuit breaker preventing infinite repair retries."""
    import time

    now_ts = float(now_epoch if now_epoch is not None else time.time())
    path = _circuit_path(signature_key, state_dir=state_dir)
    data = _load_json(path) or {}
    failures = int(data.get("consecutive_failures") or 0)
    last_failure_epoch = float(data.get("last_failure_epoch") or 0.0)

    if failures >= max_failures:
        elapsed = now_ts - last_failure_epoch
        if elapsed < cooldown_seconds:
            return {
                "signature_key": signature_key,
                "state": "OPEN",
                "allow_attempt": False,
                "consecutive_failures": failures,
                "cooldown_remaining_seconds": max(0, int(cooldown_seconds - elapsed)),
                "reason": "CIRCUIT_OPEN_MAX_FAILURES",
                "production_touched": False,
            }
        return {
            "signature_key": signature_key,
            "state": "HALF_OPEN",
            "allow_attempt": True,
            "consecutive_failures": failures,
            "cooldown_remaining_seconds": 0,
            "reason": "CIRCUIT_HALF_OPEN_PROBE",
            "production_touched": False,
        }

    return {
        "signature_key": signature_key,
        "state": "CLOSED",
        "allow_attempt": True,
        "consecutive_failures": failures,
        "cooldown_remaining_seconds": 0,
        "reason": "CIRCUIT_CLOSED",
        "production_touched": False,
    }


def record_circuit_outcome(
    signature_key: str,
    *,
    certified_success: bool,
    failure_class: str = "",
    now_epoch: float | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Record failure or certified recovery without storing any secrets."""
    import time

    now_ts = float(now_epoch if now_epoch is not None else time.time())
    path = _circuit_path(signature_key, state_dir=state_dir)
    prior = _load_json(path) or {}

    if certified_success:
        record = {
            "schema": "edarsahub.worker-circuit-breaker.v1",
            "signature_key": signature_key,
            "consecutive_failures": 0,
            "last_failure_epoch": 0.0,
            "last_certified_epoch": now_ts,
            "last_failure_class": "",
            "production_touched": False,
        }
    else:
        record = {
            "schema": "edarsahub.worker-circuit-breaker.v1",
            "signature_key": signature_key,
            "consecutive_failures": int(prior.get("consecutive_failures") or 0) + 1,
            "last_failure_epoch": now_ts,
            "last_certified_epoch": float(prior.get("last_certified_epoch") or 0.0),
            "last_failure_class": str(failure_class or "UNKNOWN")[:120],
            "production_touched": False,
        }
    _atomic_write_json(path, record)
    return record


CANONICAL_KNOWLEDGE_LESSONS: tuple[dict[str, Any], ...] = (
    {
        "lesson_id": "LESSON-MISSING-EXPECTED-SHA256",
        "failure_class": "MISSING_EXPECTED_SHA256",
        "problem_signature": "WRITE_EXISTING_REQUIRES_EXPECTED_SHA256",
        "root_cause": "write_file sobre archivo existente sin expected_sha256 ni validacion previa contra base_sha.",
        "source_job_id": "EDARSAHUB-BOS-SEC-P1-SESSION-REVOCATION-R3-20261120",
        "certified_repair_job_id": "EDARSAHUB-BOS-WORKER-OPS-PREPUBLISH-CONTRACT-PARITY-R1-20261120",
        "certified_commit_sha": "26f90b3bd07b6a6e0c2b79c0f0c2b8333d2cb27d",
        "certification": "CERTIFIED",
        "operational_validation": "NOT_APPLICABLE",
        "reusable_guardrail": "universal_job_bridge.validate_prepublish_contract",
        "prevention_rule": "Rechazar pre-publicacion todo write_file sobre archivo existente sin expected_sha256 coincidente con HEAD.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-EXECUTABLE-MODE-STRIP",
        "failure_class": "EXECUTABLE_MODE_STRIP",
        "problem_signature": "ATOMIC_WRITE_MODE_STRIP",
        "root_cause": "worker_mutation_materializer._atomic_write reemplazaba scripts ejecutables con modo temporal 0644 perdiendo +x.",
        "source_job_id": "EDARSAHUB-BOS-WORKER-OPS-GUARD-LOCK-FINALIZE-PARITY-R1-20261120",
        "certified_repair_job_id": "EDARSAHUB-BOS-WORKER-OPS-PREPUBLISH-CONTRACT-PARITY-R1-20261120",
        "certified_commit_sha": "26f90b3bd07b6a6e0c2b79c0f0c2b8333d2cb27d",
        "certification": "CERTIFIED",
        "operational_validation": "NOT_APPLICABLE",
        "reusable_guardrail": "worker_mutation_materializer._atomic_write",
        "prevention_rule": "Preservar stat.S_IMODE(target.stat().st_mode) mediante os.chmod antes de os.replace.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-GIT-DIVERGENCE-GUARD-PARITY",
        "failure_class": "GIT_MIRROR_DIVERGENCE",
        "problem_signature": "GUARD_CLI_EXIT_MISMATCH",
        "root_cause": "git_divergence_guard CLI devolvia exit 1 en comandos exitosos y finalize_local_snapshot no excluia deriva esperada de system_deps.txt.",
        "source_job_id": "EDARSAHUB-BOS-WORKER-OPS-GUARD-LOCK-FINALIZE-PARITY-R1-20261120",
        "certified_repair_job_id": "EDARSAHUB-BOS-WORKER-OPS-GUARD-LOCK-FINALIZE-PARITY-R1-20261120",
        "certified_commit_sha": "4926c7d5dc94f35c2ea1433b6d929d188c247bf6",
        "certification": "CERTIFIED",
        "operational_validation": "NOT_APPLICABLE",
        "reusable_guardrail": "git_divergence_guard.main+finalize_local_snapshot.sh",
        "prevention_rule": "Exigir paridad de exit codes fail-closed y exclusion compartida de .emergent/system_deps.txt.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-MIRROR-SYNC-POST-DISCONNECT",
        "failure_class": "MIRROR_SYNC_STOPPED",
        "problem_signature": "MIRROR_POST_DISCONNECT_STOPPED",
        "root_cause": "edarsahub-mirror-sync permanecia STOPPED tras reinicio de contenedor aun estando autorizado con ENABLED.",
        "source_job_id": "EDARSAHUB-BOS-WORKER-OPS-MIRROR-POST-DISCONNECT-RECOVERY-R1-20261120",
        "certified_repair_job_id": "EDARSAHUB-BOS-WORKER-OPS-MIRROR-POST-DISCONNECT-RECOVERY-R1-20261120",
        "certified_commit_sha": "163458aefa9bd29ea05af9930572c34c027cef39",
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "edarsahub_bootstrap_watchdog.maybe_recover_mirror_sync",
        "prevention_rule": "Recuperar automaticamente Mirror Sync solo cuando ENABLED este activo, sin STOP/PAUSED ni parada administrativa.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-SQL-AS-DICT-UNNAMED-COLUMN",
        "failure_class": "SQL_AS_DICT_UNNAMED_COLUMN",
        "problem_signature": "PYMSSQL_AS_DICT_UNNAMED_COLUMN",
        "root_cause": "Consultas SELECT 1 sin alias bajo pymssql cursor(as_dict=True) fallaban y execute_sql_query* silenciaba errores en [].",
        "source_job_id": "EDARSAHUB-BOS-SEC-P1-SESSION-REVOCATION-R2-20261120",
        "certified_repair_job_id": "EDARSAHUB-BOS-BACKEND-SQL-AS-DICT-FAIL-CLOSED-GUARD-R1-20261120",
        "certified_commit_sha": "709bba11d09a18c5e7fe3285a466d3bb2e5564f2",
        "certification": "CERTIFIED",
        "operational_validation": "NOT_APPLICABLE",
        "reusable_guardrail": "backend/tests/test_sql_as_dict_fail_closed_guard_r1.py",
        "prevention_rule": "Exigir alias explicitos en proyecciones externas as_dict=True y propagacion raise_on_error=True en rutas criticas.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-REVOKED-SESSION-ACCEPTED",
        "failure_class": "REVOKED_SESSION_ACCEPTED",
        "problem_signature": "SESSION_REVOCATION_FAIL_OPEN",
        "root_cause": "Validacion de sesion activa fallaba abierto cuando fetch_one=True devolvia [] o cuando SELECT sin alias fallaba en pymssql.",
        "source_job_id": "EDARSAHUB-BOS-SEC-P1-SESSION-REVOCATION-R2-20261120",
        "certified_repair_job_id": "EDARSAHUB-BOS-SEC-P1-SESSION-REVOCATION-R4-20261120",
        "certified_commit_sha": "653a8663b839b4e9e36b24ab0ee831a3db8089a7",
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "backend/tests/test_auth_session_revocation_p1_2.py",
        "prevention_rule": "Consultar columna nombrada SesionID, normalizar 0 filas a None y fallar cerrado ante error SQL.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-CODE-CERTIFIED-WITHOUT-PREVIEW-VALIDATION",
        "failure_class": "CODE_CERTIFIED_WITHOUT_OPERATIONAL_VALIDATION",
        "problem_signature": "CERTIFIED_WITHOUT_PREVIEW_EVIDENCE",
        "root_cause": "La certificacion tecnica de codigo (CERTIFIED) no diferenciaba si el comportamiento operativo ya habia sido validado en Preview.",
        "source_job_id": "EDARSAHUB-BOS-SEC-P1-SESSION-REVOCATION-R2-20261120",
        "certified_repair_job_id": "EDARSAHUB-BOS-WORKER-OPS-OPERATIONAL-PARITY-AND-KNOWLEDGE-R1-20261120",
        "certified_commit_sha": None,
        "certification": "PENDING_CERTIFICATION",
        "operational_validation": "PENDING_PREVIEW_VALIDATION",
        "reusable_guardrail": "worker_result_status.build_differentiated_evidence",
        "prevention_rule": "Separar SUBMITTED, INTEGRATED, CERTIFIED y ACTIVE_IN_PREVIEW exigiendo evidencia operativa SHA-bound para Preview.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-ORPHAN-QUEUE-PUBLISHER-CLAIM-DEADLOCK",
        "failure_class": "ORPHAN_PUBLISHER_CLAIM_DEADLOCK",
        "problem_signature": "ORPHAN_PUBLISHER_CLAIM_BLOCKS_WORKER_QUEUE_PUBLICATION",
        "root_cause": "Un claim huerfano queue-publisher-* en Agent Guard retenia el dominio worker_queue_publication porque worker_control_plane solo reconocia prefijo worker-*, bloqueando publicaciones en todos los dominios.",
        "source_job_id": "SEM-COMERCIAL_CONVENIOS_MARCAS-REPOSITORY_CONTRACT_AUDIT_BOUNDE-B21EBDD502F17EAE4F77",
        "certified_repair_job_id": "EDARSAHUB-BOS-UNIVERSAL-WORKER-MASTER-PLAN-AI-20261125",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "worker_control_plane.reconcile_agent_guard_orphans",
        "prevention_rule": "Reconocer y cuarentenar claims huerfanos queue-publisher-* vencidos y limpiar solo worktrees limpios sin borrar trabajo sucio ni detener otros dominios.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-GO-CONTEXT-UNINDEXED-FULL-SCAN-504",
        "failure_class": "MCP_CONNECTOR_UPSTREAM_TIMEOUT",
        "problem_signature": "GO_CONTEXT_UNINDEXED_FULL_SCAN_TIMEOUT_504",
        "root_cause": "resolve_go_context releia miles de archivos JSON de done/drafts/results en cada solicitud, excediendo el timeout HTTP de 15s bajo concurrencia multichat y generando HTTP 504 UPSTREAM_TIMEOUT en el conector MCP.",
        "source_job_id": "MCP-CONNECTOR-GO-CONTEXT-504-20261125",
        "certified_repair_job_id": "EDARSAHUB-BOS-UNIVERSAL-WORKER-MASTER-PLAN-AI-20261125",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "worker_ingress.service._cached_queue_domain_index",
        "prevention_rule": "Usar indice en memoria invalidado automaticamente por firma de mtime/conteo de directorios de cola para resolver get_go_context en milisegundos sin lecturas obsoletas.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-MCP-CONNECTOR-INTERNAL-ERROR-TAXONOMY",
        "failure_class": "MCP_CONNECTOR_INTERNAL_ERROR",
        "problem_signature": "MCP_CONNECTOR_INTERNAL_ERROR_UNCLASSIFIED",
        "root_cause": "Los errores internos del conector MCP (504 timeout, 502/503 upstream, JSON-RPC -32603, errores de protocolo/intercambio) no se registraban como familia estructurada de incidentes ni se aislaban por dominio/herramienta.",
        "source_job_id": "MCP-CONNECTOR-INCIDENT-FAMILY-20261125",
        "certified_repair_job_id": "EDARSAHUB-BOS-UNIVERSAL-WORKER-MASTER-PLAN-AI-20261125",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "worker_mcp.server.record_mcp_connector_incident+worker_lifecycle_recovery.scan_global_lifecycle_blockers",
        "prevention_rule": "Registrar errores internos del conector MCP sin secretos en telemetria canonica, clasificarlos en la taxonomia oficial y aislar fallos individuales sin detener el proyecto.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-M3-PREVIEW-HMR-ISTRANSIENTERROR-SAFARI-REDIRECT",
        "failure_class": "FRONTEND_AUTH_RECOVERY_HMR_REGRESSION",
        "problem_signature": "ISTRANSIENTERROR_NOT_A_FUNCTION_CLOUDFLARE_520_SAFARI_UNLOAD_XHR",
        "root_cause": "Exportar isTransientError dentro del cliente stateful api.js bajo cache HMR obsoleta de Webpack genero TypeError isTransientError is not a function en Preview; ademas Cloudflare 520 quedaba fuera de estados transitorios y WebKit/Safari emitia XHR access control checks si nuevos requests salian tras iniciar redireccion a /login.",
        "source_job_id": "EDARSAHUB-UX-M03-AUTH-RECOVERY-R1-20261218",
        "certified_repair_job_id": "EDARSAHUB-UX-M03-PREVIEW-SAFARI-HARDENING-R1-20261218",
        "certified_commit_sha": "ec9e576c1d76a27b44f944c10eed7faa5d521c4a",
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "frontend/src/lib/authRecovery.js + backend/tests/test_ux_m03_browser_login_regression.py",
        "prevention_rule": "Mantener clasificadores de auth en modulo puro sin efectos secundarios (authRecovery.js), cubrir 5xx completos (500-599), cancelar requests salientes al iniciar redireccion fail-closed a /login y validar siempre en Chromium y WebKit/Safari reales.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-AUDIT-RELAY-DEAD-CREDENTIAL-SOCKET-AND-WEBPACK-DISK-PRESSURE",
        "failure_class": "AUDIT_RELAY_GITHUB_AUTH_LOSS",
        "problem_signature": "AUDIT_RELAY_DEAD_CREDENTIAL_CACHE_SOCKET_AND_APP_DISK_90PCT",
        "root_cause": "El repositorio local de Audit Relay heredaba credential.helper=cache hacia un socket muerto tras reinicios en lugar del store canonico /root/.git-credentials con useHttpPath=false; en paralelo, 925 MB de cache efimera en frontend/node_modules/.cache elevaron /app sobre 90% activando AGENT_STORAGE_POLICY_V1.",
        "source_job_id": "AUDIT-RELAY-GITHUB-AUTH-INCIDENT-20261218",
        "certified_repair_job_id": "EDARSAHUB-AUDIT-RELAY-CANONICAL-CREDENTIALS-R1-20261218",
        "certified_commit_sha": "e96ca3cacc5c0cff81417812b760bf445831296e",
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "tools/bootstrap/recover_preview_runtime.sh + backend/tests/test_audit_relay_canonical_credentials_contract.py",
        "prevention_rule": "Alinear Audit Relay al store canonico /root/.git-credentials con useHttpPath=false sin crear credenciales paralelas ni imprimir secretos, y limpiar cache efimera frontend/node_modules/.cache cuando /app supere 85%.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-STORAGE-NVME0N6-SHARED-VOLUME-PREVENTION",
        "failure_class": "SHARED_VOLUME_STORAGE_SATURATION",
        "problem_signature": "APP_NVME0N6_SHARED_MOUNT_DISK_PRESSURE_ABOVE_85PCT",
        "root_cause": "/app comparte el volumen ext4 /dev/nvme0n6 (9.75 GiB) via bind-mounts con /root, /var/log, /data/db y /etc/supervisor; la acumulacion de cache efimera Webpack/Babel (525 MB), Playwright WebKit en /root/.cache (281 MB), freelist/logs antiguos de Codex logs_2.sqlite (102 MB), outputs efimeros de conversaciones cerradas (211 MB), logs rotados de supervisor (63 MB) y 4,967 registros huerfanos de worktrees llevo /app a 86-87% activando AGENT_STORAGE_POLICY_V1, mientras 12 clones temporales abandonados consumian 3.14 GB en /tmp.",
        "source_job_id": "P0-STORAGE-RELEASE-OPT-20261218",
        "certified_repair_job_id": "EDARSAHUB-P0-STORAGE-POLICY-V1-PREVENTION-R2-20261218",
        "certified_commit_sha": "9ca3130fcc721868920f1fd5944e1828753cf553",
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "tools/mirror_sync/agent_guard_telemetry.py:enforce_storage_policy_ephemeral_hygiene + tools/mirror_sync/worker_control_plane.py + backend/tests/test_p0_storage_policy_v1_prevention_contract.py",
        "prevention_rule": "Reutilizar AGENT_STORAGE_POLICY_V1 (80% warning, 85% recuperacion preventiva, 90% bloqueo, 2% histeresis) desde worker_control_plane sin servicios paralelos para depurar fail-closed solo caches efimeras autorizadas (Webpack/Babel, .ruff_cache, .pytest_cache), temporales abandonados de publishers en /tmp, logs rotados cerrados (*.out.log.[1-9]*/*.err.log.[1-9]*) y registros huerfanos de worktrees inexistentes, manteniendo navegadores Playwright en /pw-browsers (volumen overlay con >180 GB libres) y protegiendo siempre dependencias activas, Git, evidencias, backups, credenciales y worktrees compartidos.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-M12-READINESS-EVALUATOR-FAIL-CLOSED-AND-REPORTE-FALLOS-E2E",
        "failure_class": "READINESS_FALSE_POSITIVE_AND_UNMOUNTED_E2E_RUNTIME",
        "problem_signature": "M12_READINESS_FILE_EXISTENCE_AND_FAIL_OPEN_TELEMETRY_GAP",
        "root_cause": "La version inicial M12 R1 de backend/modules/reporte_fallos/readiness.py producia falsos positivos READY_FOR_HUMAN_TESTING porque: (1) omitia los prerequisitos obligatorios M8-M12 y P0 Storage Prevention R2; (2) solo leia el marcador published/*.json sin validar results/*.json, convergencia Git ni atestaciones SHA-bound; (3) hacia fail-open ante telemetria ausente/invalida (used_percent or 0.0 -> PASS) y no verificaba vigencia/convergencia de control_plane_status.json; (4) comprobaba unicamente .is_file() en lugar de resultados operativos reales de navegadores Chromium/WebKit escritorio/movil y accesibilidad; y (5) validaba solo contract.py en memoria sin detectar que reporte_fallos carece aun de montaje UI en Preview, endpoint backend con RBAC vivo, clasificacion, persistencia SQL canonica (requiere autorizacion DDL), trazabilidad y entrega al Knowledge Loop.",
        "source_job_id": "EDARSAHUB-UX-M12-HUMAN-TESTING-READINESS-R1-20261218",
        "certified_repair_job_id": "EDARSAHUB-UX-MB13-READINESS-HARDENING-R1-20261218",
        "certified_commit_sha": "2730d77ac30b4a59aa4f23fa2744421f8422ae32",
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "backend/modules/reporte_fallos/readiness.py + backend/tests/test_ux_m12_human_testing_readiness_certification.py",
        "prevention_rule": "Todo evaluador de readiness debe ser estrictamente fail-closed ante telemetria ausente, incompleta, invalida o desactualizada; verificar atestaciones SHA-bound, resultados operativos reales y convergencia Git de todos los prerequisitos M3-M12 y P0 Storage; exigir evidencia operativa real de Chromium/WebKit escritorio/movil y a11y; y emitir READY_FOR_HUMAN_TESTING unicamente cuando el recorrido E2E real de reporte_fallos (montaje UI, endpoint RBAC, clasificacion, persistencia SQL autorizada, trazabilidad y entrega al Knowledge Loop) opere de extremo a extremo en Preview.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-MB14-MB16-SEMANTIC-VERIFIER-AND-PREVIEW-OPERATIONAL-PARITY",
        "failure_class": "HANDOFF_SEMANTIC_UNVERIFIED_AND_PENDING_PREVIEW_OPS",
        "problem_signature": "HANDOFF_SEMANTIC_CRITERIA_UNMET_AND_PENDING_PREVIEW_VALIDATION_GAP",
        "root_cause": "La certificacion generica de codigo en Universal Worker V4.1 no demostraba automaticamente criterios semanticos de dominio en handoffs READ_ONLY (dejando HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB y HO-UX-ARCHITECTURE-87844855D29B8DA1 en HANDOFF_SEMANTIC_CRITERIA_UNMET) ni generaba validaciones operativas SHA-bound en preview_validations/ (dejando trabajos certificados en PENDING_PREVIEW_VALIDATION).",
        "source_job_id": "EDARSAHUB-UX-M08-HANDOFF-DOMAIN-RECONCILIATION-R1-20261218",
        "certified_repair_job_id": "EDARSAHUB-UX-MB14-HANDOFF-SEMANTIC-VERIFIER-R1-20261218",
        "certified_commit_sha": "f74e1f5ef99221913168d8ffd3229f197f260752",
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "tools/mirror_sync/worker_cross_domain_handoff.py:verify_domain_acceptance_criteria_from_evidence + tools/mirror_sync/worker_result_status.py:validate_operational_preview_evidence",
        "prevention_rule": "Reconciliar handoffs unicamente mediante verificadores de evidencia de dominio fail-closed sobre blobs de commits certificados y atestaciones SHA-bound (nunca forzar dependency_satisfied=true), y cerrar todo trabajo certificado con evidencia operativa real SHA-bound en preview_validations/<job_id>.json (ACTIVE_IN_PREVIEW) antes de declarar disponibilidad operativa.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-V41-PREPARED-SHA256-MISMATCH-AND-SELF-DIAGNOSE-SEMANTIC-HONESTY",
        "failure_class": "PREPARED_HASH_MISMATCH_AND_SELF_DIAGNOSE_FALSE_CERTIFICATION",
        "problem_signature": "PREPARED_SOURCE_SHA256_MISMATCH_UNASSIGNED_EXECUTOR_AND_GENERIC_SELF_DIAGNOSE_CERT",
        "root_cause": "En el incidente HO-UX-WORKERCONTROLP-0E846FCB26EF4D7E / SEM-REQUEST-8E84C3232DB3BBBA48414342 (MB24 V4.1): (1) PREPARED_CHANGE_LIFECYCLE fallaba con PREPARED_SOURCE_SHA256_MISMATCH en ediciones encadenadas sobre el mismo archivo o diferencias CRLF y carecia de una accion READ_ONLY INSPECT_SOURCE_HASHES y de diagnostico especifico para reconciliar base_head_sha, hashes reales y reservas activas sin repetir auditorias completas; (2) worker_cross_domain_handoff no reconocia acciones READ_ONLY de PREPARED_CHANGE_LIFECYCLE como ejecutor compatible ni verificaba criterios de macrolotes paralelos MB24; y (3) AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE certificaba comprobaciones genericas de plataforma como CERTIFIED_READ_ONLY (100% COMPLETE) sin recibir ni acreditar la resolucion del objetivo concreto solicitado.",
        "source_job_id": "SEM-REQUEST-8E84C3232DB3BBBA48414342",
        "certified_repair_job_id": "EDARSAHUB-P0-V41-MB24-SELF-DIAGNOSE-SHA256-RECOVERY-20261218",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "tools/mirror_sync/worker_lifecycle_recovery.py:inspect_prepared_source_hashes + backend/modules/agent_harness/autonomous_engineering.py:evaluate_objective_alignment + el dispatcher universal del Worker + tools/mirror_sync/universal_job_result_publisher.py + tools/mirror_sync/worker_cross_domain_handoff.py + backend/tests/test_p0_v41_prepared_sha256_self_diagnose_mb24.py",
        "prevention_rule": "Reconciliar hashes reales y reservas mediante PREPARED_CHANGE_LIFECYCLE action=INSPECT_SOURCE_HASHES (READ_ONLY) sin repetir auditorias completas, aceptar ediciones encadenadas sobre el mismo archivo preservando validacion fail-closed contra el hash fuente inicial, reconocer acciones READ_ONLY de PREPARED_CHANGE_LIFECYCLE como ejecutor compatible en handoffs, y prohibir que AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE certifique CERTIFIED_READ_ONLY/100% cuando el objetivo solicite resolver una incidencia especifica no acreditada por comprobaciones genericas (emitir DIAGNOSTIC_ONLY_NOT_CERTIFIED fail-closed).",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-MB23E-MULTI-JOB-ATTESTATION-BROWSER-PATH-CLOSURE",
        "failure_class": "MULTI_JOB_HANDOFF_SEMANTIC_CLOSURE_AND_PLAYWRIGHT_BROWSER_PATH",
        "problem_signature": "MB23E_PLAYWRIGHT_WEBKIT_PATH_AND_MULTI_JOB_HANDOFF_VERIFICATION_GAP",
        "root_cause": "Durante el cierre conjunto MB23-E (HO-UX-WORKERCONTROLP-D28E3E94BEB6D8E7) sobre los cuatro trabajos SEM-REQUEST-C25EEEDBC43E0E3AFDD1F6F2, SEM-REQUEST-860358DF8F3F3897C8E047EB, SEM-REQUEST-A2383A399F2EE1488DB890CD y SEM-REQUEST-F1D87767FB8003937B3F6A92: (1) al haberse reubicado Playwright WebKit a /pw-browsers por AGENT_STORAGE_POLICY_V1, las pruebas WebKit fallan buscando /root/.cache/ms-playwright si no se propaga PLAYWRIGHT_BROWSERS_PATH=/pw-browsers; y (2) los handoffs que consolidan multiples trabajos integrados requieren verificadores semanticos fail-closed que comprueben las cuatro atestaciones SHA-bound, las cuatro validaciones operativas ACTIVE_IN_PREVIEW y la certificacion real Chromium+WebKit escritorio/movil sin repetir implementaciones ya certificadas.",
        "source_job_id": "SEM-REQUEST-A2383A399F2EE1488DB890CD",
        "certified_repair_job_id": "EDARSAHUB-UX-MB23E-CLOSURE-CERTIFICATION-R2-20261218",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "tools/mirror_sync/worker_cross_domain_handoff.py:verify_domain_acceptance_criteria_from_evidence + backend/tests/test_ux_mb23e_closure_regression.py",
        "prevention_rule": "Propagar automaticamente PLAYWRIGHT_BROWSERS_PATH=/pw-browsers cuando /pw-browsers exista al ejecutar regresiones Chromium/WebKit en Preview, y cerrar handoffs consolidados de multiples jobs unicamente mediante verificadores semanticos fail-closed que acrediten todas las atestaciones SHA-bound, la paridad operativa ACTIVE_IN_PREVIEW por job y la evidencia real de navegadores escritorio/movil reutilizando certificaciones previas sin duplicar implementaciones ni tocar Produccion.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-MEGAMULTIBLOQUES-RECOVERY-HOME-SESSION-BROADCAST",
        "failure_class": "SESSION_INTERRUPTION_MISSING_HOME_STALE_DRAFT_AND_CROSS_DOMAIN_TIMEOUT",
        "problem_signature": "AGY_SESSION_LOSS_MISSING_HOME_SUPERSEDED_DRAFTS_504_TIMEOUT_AND_UNASSIGNED_HANDOFF",
        "root_cause": "Durante la recuperacion transversal P0 (HO-UX-WORKERCONTROLP-DA477AC8F8341175): (1) la perdida de sesion AGY (12a0bb8b-e05c-4294-8476-7ffd1827ee1c) interrumpio la inspeccion antes de persistir checkpoint; (2) subprocesos Git/Worker sin variable HOME pueden fallar al resolver configuracion Git; (3) reconcile_historical_queue_artifacts solo clasificaba borradores >72h sin reconocer borradores ya superados por sucesores certificados (-R1 -> -R3) ni mutaciones obsoletas ya integradas (SEM-REQUEST-D23FF73957024E18D6FC5DD8 -> c063d5476a) ni retirar worktrees queue-publisher muertos en estado initializing, manteniendo RECOVER_PENDING_DRAFT; (4) UPSTREAM_TIMEOUT_504 en submit_objective (UX-MEGA-HANDOFF-FOCUSED-DIAG-R1 -> SEM-REQUEST-46B4F5DADC6B67FCFE5E7ECA) crea el borrador/job en servidor, por lo que reintentar sin verificar resultados duplica trabajo; y (5) los handoffs transversales requieren verificadores de evidencia fail-closed y difusion canonica ACKNOWLEDGED_NON_BLOCKING independiente de chats externos bloqueados (WK Worker 15.0).",
        "source_job_id": "SEM-REQUEST-46B4F5DADC6B67FCFE5E7ECA",
        "certified_repair_job_id": "EDARSAHUB-P0-MEGAMULTIBLOQUES-RECOVERY-BROADCAST-R1-20261219",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "tools/mirror_sync/worker_lifecycle_recovery.py:reconcile_historical_queue_artifacts + tools/mirror_sync/git_divergence_guard.py:_run(HOME) + tools/mirror_sync/universal_job_worker.sh + tools/mirror_sync/worker_control_plane.py + tools/bootstrap/edarsahub_bootstrap_watchdog.py + tools/mirror_sync/worker_cross_domain_handoff.py + backend/tests/test_worker_p0_megamultibloques_recovery_broadcast.py",
        "prevention_rule": "Ante desconexion de sesion AGY recuperar siempre desde transcript.jsonl, session_interruption_incidents.jsonl y checkpoint persistente sin reiniciar desde cero; garantizar HOME=${HOME:-/root} en Worker/Watchdog/ControlPlane/GitGuard; reconciliar borradores superados por sucesores certificados o commits integrados y retirar worktrees initializing muertos sin borrar evidencia; verificar resultados/borradores existentes antes de reintentar tras UPSTREAM_TIMEOUT_504; usar difusion canonica ACKNOWLEDGED_NON_BLOCKING independiente de chats individuales; y acreditar overall_converged=true y criterios de handoff exclusivamente mediante verificadores fail-closed sin tocar Produccion.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-V43-MCP-WAKE-AUTH-EXCHANGE-AND-MOBILE-CONTINUITY",
        "failure_class": "MCP_BACKEND_RACE_SQL_TIMEOUT_AND_MOBILE_CONTINUITY_FALSE_RBAC",
        "problem_signature": "WAKE_PREFERRED_JOB_TMP_RACE_AUTH_EXCHANGE_SQL_20009_500_AND_MOBILE_DATA_WIPE_FALSE_RBAC",
        "root_cause": "En la recuperacion transversal P0 (SEM-REQUEST-826040B31F4628667820C9FA / HO-UX-MOBILE-1D078213251519FD) se identificaron seis causas raiz verificadas: (1) ventana de reinicio de autoconvergencia en Preview tras integrar 1999f603c4; (2) carrera concurrente en archivo temporal fijo preferred_job.tmp dentro de /api/internal/worker/wake provocando FileNotFoundError HTTP 500; (3) excepcion SQL Server 20009 (Connection timed out) no manejada en /api/internal/worker/auth/exchange devolviendo HTTP 500 opaco al conector MCP en lugar de 503 clasificado; (4) EnterpriseNavigationMenu + Layout + useMenusByContext mostraban el falso mensaje RBAC 'No hay menus autorizados para este contexto' durante carga inicial o fallo transitorio y borrando menus previos con setMenus([]); (5) PresupuestoVentasPanel ejecutaba setData(null) antes de cada carga y TableroEjecutivo ejecutaba clearSession() ante cualquier 401 sin verificar isAuthRevokedError; y (6) AuthContext solo escuchaba online cuando sessionDegraded=true sin reanudar en visibilitychange/pageshow moviles.",
        "source_job_id": "SEM-REQUEST-826040B31F4628667820C9FA",
        "certified_repair_job_id": "EDARSAHUB-P0-V43-MCP-RESILIENCE-MOBILE-CONTINUITY-R2-20261219",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "backend/modules/worker_runtime_wake/routes.py + backend/modules/worker_ingress/routes.py + frontend/src/contexts/AuthContext.jsx + frontend/src/hooks/useAccessContext.js + frontend/src/hooks/useMenusByContext.js + frontend/src/pages/Layout.js + frontend/src/components/navigation/EnterpriseNavigationMenu.jsx + frontend/src/components/comercial/PresupuestoVentasPanel.jsx + frontend/src/pages/TableroEjecutivo.js + backend/tests/test_p0_mobile_continuity_and_mcp_resilience.py",
        "prevention_rule": "Usar archivos temporales unicos PID+UUID para escrituras atomicas en endpoints concurrentes; mapear indisponibilidad transitoria SQL (20009/timeout) en /auth/exchange a HTTP 503 clasificado fail-closed sin filtrar secretos; distinguir estrictamente RBAC pendiente vs error temporal de conexion vs denegacion confirmada en navegacion; preservar datos y menus visibles del mismo contexto ante fallas transitorias sin omitir fail-closed en 401/403 reales; y revalidar sesion movil en visibilitychange/pageshow/online emitiendo edarsa:session-resumed. Ante 403 de intercambio MCP, registrar MCP_SERVICE_EXCHANGE_ACCESS_DENIED sin secretos ni reintento. Verificar vigencia, identidad de servicio y RBAC por canal autorizado. Conservar los controles y consultar la cola antes de reanudar.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-PRODUCTION-STABILITY-EMERGENT-RELEASE-GOVERNANCE",
        "failure_class": "PROD_RESTARTS_EVENT_LOOP_STARVATION_RUNTIME_DDL_AND_EMERGENT_DEPLOY_DRIFT",
        "problem_signature": "TIER0_HEALTH_TIMEOUT_LOGIN_503_LOCKOUT_LEAK_TICKET_SUBTOTAL_42S22_FUNCTION_GET_AND_SYSTEM_DEPS_BLOAT",
        "root_cause": "La auditoria integral P0 sobre Produccion (run 87f7c057, tier_0 50m-250m CPU / 200Mi-512Mi RAM / 2 replicas) demostro causas raiz encadenadas: (1) arranque lento (~18s en Preview, ~356 MiB RSS base) agravado por DDL sincrono en importacion (listas_competidores_service.py:115), 6 conexiones + N+1 queries en RBACRepositorySQL.seed_roles() y doble montaje de tablajeria_router; (2) bloqueo del event loop en login/auth/RBAC/JobLogger (bcrypt, lockout_repository sin conn.close(), AuthRepository, RBACDependency, JobLogger._insert_bitacora) + DELETE redundante en create_session() generando 503 en login y timeouts en /health; (3) QUERY_MPRO_DETALLE_CERRADAS_CANONICAS en ticket_snapshot.py referenciaba l.ticket_subtotal/impuesto/total sin proyectarlos en h/l (HTTP 500 cada 5 min) y _run_sync_comercial_abiertas_v2_job carecia de heartbeat de lock; (4) get_unidades_permitidas_v2 ocultaba errores de inyeccion ('function' object has no attribute 'get') como [] -> 403; (5) accessContextService.js usaba fetch crudo perdiendo error.response.status (fail-open ante 401/403); y (6) Emergent republica todo /app (incluidos cambios sin commit y .emergent/system_deps.txt inflado con 40 paquetes GTK4/GStreamer/WebKit), la rama de Produccion no acredita el deploy vivo, rollback conserva secretos actuales, solo hay 3 publicaciones exitosas y rollback de codigo no revierte efectos SQL.",
        "source_job_id": "RCA_87f7c057-f5fe-4c5f-82a7-baff47a3b67f",
        "certified_repair_job_id": "EDARSAHUB-BOS-P0-PRODUCTION-STABILITY-SAFE-RELEASE-20261219",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "backend/modules/agent_harness/sql_environment_isolation.py + backend/modules/auth/lockout_repository.py + backend/core/refresh_tokens.py + backend/core/rbac/repository_sql.py + backend/core/rbac/middleware.py + backend/core/security.py + backend/core/scheduler/job_logger.py + backend/core/scheduler/scheduler_manager.py + backend/modules/comercial_v2/ticket_snapshot.py + backend/modules/comercial_v2/routes.py + frontend/src/services/accessContextService.js + tools/mirror_sync/release_manifest.py",
        "prevention_rule": "Prohibido ejecutar DDL sincrono en importacion, arranque, login o endpoints GET sobre EDARSAHUB compartido (fail-closed via sql_environment_isolation.is_runtime_ddl_allowed); cerrar siempre conexiones SQL y descargar bcrypt/SQL/JobLogger con asyncio.to_thread sin aumentar timeouts para ocultar bloqueos; mantener heartbeat en locks distribuidos y pausa persistente en run_job_now/wake_loop; validar isinstance(current_user, Mapping) en dependencias RBAC; usar cliente HTTP canonico api en frontend; mantener .emergent/system_deps.txt libre de dependencias GUI/Playwright; y exigir manifiesto edarsahub.release-manifest.v1 valido con ventana congelada antes de cualquier publicacion humana.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-JARVIS-WORKER-AUTONOMOUS-CONTINUITY-NO-GO-LOOP",
        "failure_class": "OPERATIONAL_CONTINUITY_REGRESSION_REQUIRING_REPETITIVE_HUMAN_GO",
        "problem_signature": "DISCONNECTED_V43_MODULES_STALLED_READONLY_HANDOFFS_UNADVANCED_SUCCESSORS_AND_PC01_TEST_PATH_FALSE_DENIAL",
        "root_cause": "La regresion de continuidad operativa entre JARVIS, MCP y Universal Worker V4 que obligaba al usuario a emitir mensajes GO repetitivos provino de cinco causas encadenadas: (1) los modulos V4.3 (reclaim_expired_reservations, recover_pending_publications, reconcile_prepared_packages_with_certified_commits, evaluate_authorized_successor_activation) no estaban cableados en el ciclo de worker_control_plane.py ni en el Scheduler canonico; (2) advance_signed_gate_package y execute_handoff_successor no se disparaban periodicamente tras desconexiones de ChatGPT/AGY; (3) PREPARED_CHANGE_LIFECYCLE en acciones de inspeccion READ_ONLY (INSPECT_SOURCE_HASHES, INSPECT_RESERVATIONS) no era reconocido como auto_dispatch_safe causando HANDOFF_NO_EXECUTOR_STALLED en HO-JARVIS-FINMARGENES-DC4DE9EA2C3C5291, e INSPECT_RESERVATIONS omitia linaje historico de reservas expiradas como RES-WORKER_CONTROL-097B20C915F7 en HO-JARVIS-WORKERCONTROLP-D425FD76CD0FCB53; (4) _dev_validate_path rechazaba pruebas pytest legitimas en verification_tests (AUTHORIZATION_TEST_PATH_FORBIDDEN en PC01) cuando su nombre contenia tokens como production/credential/token o residian en backend/tests_guardrails/ o tools/mirror_sync/tests/; y (5) Centro de Control no exponia el estado de continuidad autonoma, bloqueos accionables y autorizaciones humanas vigentes separadas de solicitudes historicas expiradas.",
        "source_job_id": "SEM-REQUEST-E5C4DAA0BBD8420757CA2A80",
        "certified_repair_job_id": "EDARSAHUB-P0-JARVIS-WORKER-AUTONOMOUS-CONTINUITY-R1-20261219",
        "certified_commit_sha": None,
        "certification": "CERTIFIED",
        "operational_validation": "ACTIVE_IN_PREVIEW",
        "reusable_guardrail": "tools/mirror_sync/worker_autonomous_continuity.py + tools/mirror_sync/worker_control_plane.py + tools/bootstrap/edarsahub_bootstrap_watchdog.py + backend/core/scheduler/config.py + backend/core/scheduler/scheduler_manager.py + backend/modules/worker_ingress/semantic_capabilities.py + tools/mirror_sync/worker_lifecycle_recovery.py + tools/mirror_sync/worker_cross_domain_handoff.py + backend/modules/worker_console/contract.py + backend/core/centro_control/routes.py + frontend/src/pages/CentroControl.jsx + backend/tests/test_p0_jarvis_worker_autonomous_continuity.py",
        "prevention_rule": "Cablear la recuperacion persistente, la activacion automatica de sucesores previamente autorizados (gate_package y successor_spec) y la autocorreccion integrada con Repair Planner/Execution Bridge/Capability Registry/Knowledge Loop exclusivamente dentro de worker_control_plane.py y del Scheduler canonico (jarvis_worker_continuity_watchdog, 30 min) sin crear Workers, colas ni Schedulers paralelos; validar verification_tests mediante _dev_validate_verification_test_path sin ampliar permisos de escritura ni debilitar RBAC; preservar production_allowed=False y production_touched=False; y mostrar avances, bloqueos y autorizaciones vigentes en Centro de Control.",
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-DOGHAUS-8017-RBAC-PERSISTENCE-COORDINATION",
        "incident_id": "INC-P0-DOGHAUS-8017-20261223",
        "failure_class": "RBAC_PERMISSION_GAP_PERSISTENCE_AND_HANDOFF_COORDINATION",
        "problem_signature": "DOGHAUS_8017_SERVIDORES_EJECUTAR_403_PERSISTENCE_AND_HANDOFF_STALL",
        "resolution_status": "RESOLUCION_PENDIENTE",
        "certification": "PENDING_FUNCTIONAL_CERTIFICATION",
        "operational_validation": "PENDING_PREVIEW_VALIDATION",
        "gold_maxim_ref": "MAXIMA_17_RBAC_BY_DESIGN_AND_SUPERADMIN_COVERAGE",
        "gold_maxim_summary": (
            "Toda funcionalidad nueva debe incluir desde su implementacion los permisos correspondientes, "
            "la matriz de roles, la validacion efectiva de acceso y las pruebas RBAC. SUPERADMIN es la "
            "maxima autoridad del sistema y su cobertura debe validarse conforme a la politica de "
            "seguridad canonica. No liberar funcionalidades con permisos inexistentes o incompletos."
        ),
        "root_cause": (
            "Incidente multifactorial en DOGHAUS 8017: (1) brecha RBAC comprobada por auditoria "
            "certificada previa (HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426 / SEM-REQUEST-D465ABCFD025D7D77059A87D) "
            "donde el permiso explicito SERVIDORES_EJECUTAR exigido por universal-query-test y rutas de "
            "prueba en api_connections tenia 0 filas en dbo.Usuario_PermisosRolModulo (403 fail-closed); "
            "(2) persistencia incompleta de asignacion de unidad antes de los parches 5df949e874 y 6de07d6674; "
            "y (3) brecha transversal de coordinacion JARVIS/Control Plane/Capability Registry: "
            "CROSS_DOMAIN_HANDOFF_REGISTER sin sub-modos publicados (HANDOFF_OWNER_REQUEST_INVALID / "
            "HANDOFF_SUCCESSOR_ID_FIELDS_INVALID), handoffs HO-CONEXIONESCOMU-SECRBAC-465E3FBFAEB5691D y "
            "HO-CONEXIONESCOMU-WORKERCONTROLP-4F37E46B24DA0535 estancados en REQUIRE_DOMAIN_CONTRACT / "
            "UNASSIGNED_NO_EXECUTOR / ESCALATED_HUMAN_REQUIRED, y auditoria fija "
            "SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY (SEM-REQUEST-79AC616D37C0BE138E9882AF) certificando "
            "CERTIFIED_READ_ONLY sin consultar SERVIDORES_EJECUTAR."
        ),
        "source_job_id": "SEM-REQUEST-79AC616D37C0BE138E9882AF",
        "certified_repair_job_id": "SEM-REQUEST-06002E84A9E7371AC7E4CE56",
        "certified_commit_sha": "6de07d66748ee885e81d99735ff0837b1251504a",
        "related_handoffs": (
            "HO-CONEXIONESCOMU-SECRBAC-465E3FBFAEB5691D",
            "HO-CONEXIONESCOMU-WORKERCONTROLP-4F37E46B24DA0535",
            "HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426",
        ),
        "lessons_learned": (
            "1. No confirmar guardados sin persistencia comprobada.",
            "2. Verificar lectura posterior y recarga.",
            "3. Validar los contratos de permisos antes de liberar.",
            "4. Separar certificacion de codigo y funcional.",
            "5. Detectar dependencias de coordinacion estancadas.",
            "6. Evitar repetir auditorias certificadas.",
            "7. Verificar el aislamiento de SQL antes de cualquier prueba que implique escritura.",
            "8. Incorporar pruebas preventivas de regresion.",
        ),
        "evidence_separation": {
            "independently_verified_evidence": {
                "verification_status": "VERIFIED_CODE_AND_CONTRACTS_ONLY_NOT_FUNCTIONAL",
                "integrated_code_commits_origin_dev": (
                    "291b3e8ec9c2bab019a0b8349345067facd4eb32",
                    "f9005c8edeefb5c8134a4064b05c229387eaf8ab",
                    "5df949e8741a90c10458fab0292f9bbf6422a29a",
                    "6de07d66748ee885e81d99735ff0837b1251504a",
                ),
                "certified_readonly_antecedents": (
                    "HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426",
                    "SEM-REQUEST-D465ABCFD025D7D77059A87D",
                    "SEM-REQUEST-8B76F74FD9B324052C7E3629",
                    "SEM-REQUEST-79AC616D37C0BE138E9882AF",
                ),
                "verified_regression_suites": (
                    "backend/tests/test_p0_jarvis_control_plane_coordination_doghaus8017.py",
                    "backend/tests/test_servidores_ejecutar_permission_discrepancy.py",
                    "tools/tests/test_worker_mcp_gate2b.py",
                ),
            },
            "reported_agy_diagnosis_evidence": {
                "verification_status": "REPORTED_BY_AGY_PENDING_INDEPENDENT_VERIFICATION",
                "reported_commits_local": (
                    "e99f622305ce2d964033dbbbb625ddaee76cb36c",
                    "613088890a5c1191bbe3bde1a32e3b1a436bdc91",
                    "54542429f082f99fc029c2b137ddaca2605640ad",
                ),
                "reported_findings": (
                    "Reporte AGY: fila 8 de Sistema_EmpresasServidores (DOGHAUS 8017 -> Empresa 6) con "
                    "NombreSucursalSistema en NULL previo al re-guardado en Preview.",
                    "Reporte AGY: insercion autorizada de fila #11041 en dbo.Usuario_PermisosRolModulo "
                    "(SUPERADMIN + servidores + EJECUTAR, CreatedBy=P0-DOGHAUS8017-SERVIDORES_EJECUTAR-20261223) "
                    "y relevamiento de 55 permisos explicitos del backend con brechas de catalogo/SUPERADMIN.",
                    "Reporte AGY: base compartida entre Preview y Produccion; pendiente confirmacion "
                    "humana en pantalla Preview y re-auditoria independiente read-only HRLectura.",
                ),
                "counts_as_functional_certification": False,
            },
        },
        "pending_for_functional_certification": (
            "Confirmar en pantalla Preview (DOGHAUS 8017 -> DOGHAUS MERIDA -> Guardar Cambios -> recargar -> reabrir -> Probar consulta).",
            "Verificar de forma independiente mediante HRLectura persistencia real de DOGHAUS 8017 e integridad intacta de DOGHAUS 8018.",
            "Publicar evidencia operativa SHA-bound (preview_validations/<job_id>.json) para promover de CERTIFIED_CODE a CERTIFIED_FUNCTIONAL.",
        ),
        "reusable_guardrail": (
            "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md (MAXIMA 17) + "
            "backend/modules/worker_ingress/semantic_capabilities.py + "
            "backend/modules/worker_ingress/service.py + "
            "tools/mirror_sync/worker_cross_domain_handoff.py + "
            "tools/mirror_sync/worker_v43_coordination.py + "
            "tools/mirror_sync/worker_result_status.py + "
            "backend/tests/test_p0_jarvis_control_plane_coordination_doghaus8017.py"
        ),
        "prevention_rule": (
            "Exigir Maxima 17 en toda funcionalidad nueva (permisos en catalogo, matriz de roles, "
            "cobertura canonica de SUPERADMIN, validacion efectiva y pruebas RBAC antes de liberar); "
            "no confirmar guardados sin persistencia y lectura posterior tras recarga; diferenciar "
            "SUBMITTED/COMPLETE/INTEGRATED/CERTIFIED_CODE/CERTIFIED_FUNCTIONAL; detectar handoffs "
            "estancados con fichas accionables y antecedentes reutilizables; y verificar aislamiento SQL "
            "antes de cualquier prueba con escritura."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-SHARED-SQL-RBAC-INTEGRITY-AND-SUPERADMIN-GOVERNANCE",
        "incident_id": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        "failure_class": "SHARED_SQL_DIRECT_RBAC_MUTATION_AND_SUPERADMIN_ACCOUNT_HYGIENE",
        "problem_signature": "SHARED_SQL_BULK_SUPERADMIN_GRANTS_CLEARED_AUTH_FLAGS_AND_QA_SUPERADMIN_IN_PROD",
        "resolution_status": "RESOLUCION_PENDIENTE",
        "certification": "PENDING_HUMAN_GOVERNANCE_DECISION",
        "operational_validation": "PENDING_PREVIEW_VALIDATION",
        "gold_maxim_ref": "MAXIMA_17_RBAC_BY_DESIGN_AND_SUPERADMIN_COVERAGE",
        "root_cause": (
            "La auditoria independiente read-only via HRLectura sobre EDARSAHUB compartido "
            "(Preview/Produccion) confirmo: (1) 3,483 filas de dbo.Usuario_PermisosRolModulo "
            "modificadas para RolID=6 SUPERADMIN (1 fila SERVIDORES_EJECUTAR + 2,560 insertadas + "
            "104 reactivadas + 818 de 13 modulos y 4 acciones nuevas -> 3,600/3,600), con 0 cambios "
            "en los demas roles y 0 cambios en DOGHAUS 8018; (2) 7 filas de SUPERADMIN que tenian "
            "RequiereAutorizacion=True/Nivel=2 (TABLAJERIA* y CAVA_SOCIOS*) quedaron en 0/NULL y "
            "dbo.Usuario_RBAC_Bitacora no registro las escrituras SQL directas; (3) 3 de las 5 "
            "cuentas SUPERADMIN activas en SQL compartido son cuentas de prueba/legacy "
            "(admin@edarsa.com, qa.superadmin@edarsa.com, qa9882@e.mx sin PublicUUID), todas con "
            "RequiereMFA=False; y (4) 4 commits locales quedaron adelante de origin/Edarsahub_Desarrollo "
            "por edicion concurrente en Preview."
        ),
        "source_job_id": "SEM-REQUEST-79AC616D37C0BE138E9882AF",
        "certified_repair_job_id": "RBAC-SUPERADMIN-CATALOG-GUARD-R1-20261223",
        "certified_commit_sha": None,
        "reusable_guardrail": (
            "scripts/agent_guardrails/validate_rbac_permission_coverage.py + "
            "backend/tests/test_rbac_superadmin_permission_catalog_guard.py + "
            "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md (MAXIMA 17)"
        ),
        "prevention_rule": (
            "Ejecutar validate_rbac_permission_coverage.py en certificacion de codigo para bloquear "
            "permisos inexistentes/incompletos (Maxima 17); diferenciar permisos funcionales, "
            "restricciones operativas y controles transversales; prohibir cuentas QA activas con rol "
            "SUPERADMIN en SQL compartido con Produccion; preservar RequiereAutorizacion y registrar "
            "cambios de catalogo en dbo.Usuario_RBAC_Bitacora; y conservar respaldos/rollbacks "
            "verificados sin ejecutarlos sin autorizacion expresa."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-SQL-TECHNICAL-IDENTITY-SEGREGATION-AND-QA-ISOLATION",
        "incident_id": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        "failure_class": "SQL_TECHNICAL_IDENTITY_PRIVILEGE_MISMATCH_AND_MISSING_QA_ISOLATION",
        "problem_signature": "READONLY_NAMED_LOGIN_IS_DB_OWNER_SHARED_BY_APP_AND_AGENTS_WITHOUT_ISOLATED_QA",
        "resolution_status": "RESOLUCION_PENDIENTE",
        "certification": "PENDING_DBA_AND_SEC_RBAC_REVIEW",
        "operational_validation": "PENDING_DBA_INFRA_QA_ATTESTATION",
        "gold_maxim_ref": "MAXIMA_17_RBAC_BY_DESIGN_AND_SUPERADMIN_COVERAGE",
        "root_cause": (
            "Auditoria solo lectura en ns559627 (2026-12-23): (1) HRLectura, nombrada de solo lectura, es "
            "db_owner/db_securityadmin/db_ddladmin en EDARSAHUB y db_owner en HR2020; HUB_Escritura es "
            "db_owner/db_securityadmin; HUB_Lectura tiene INSERT/UPDATE/DELETE en 3 tablas "
            "Compras_Inventarios_*_Sync; sa habilitado. (2) La misma identidad HRLectura la usan la "
            "aplicacion (EDARSAHUB_SQL_USER, 155 modulos que escriben), Universal Worker, JARVIS y agentes "
            "de diagnostico. (3) EDARSAHUB_QA no existe y la instancia aloja bases operativas reales; "
            "evaluate_dba_infra_runtime_readiness: development_executor_operational=false, "
            "shared_production_risk=true, 0/3 perfiles QA. (4) Escrituras directas de agente sobre SQL "
            "compartido con Produccion retiraron 7 controles RequiereAutorizacion sin bitacora: ids 101, "
            "112, 123, 130, 138 (tablajeria*) y 300, 325 (cava_socios*) AUTORIZAR pasaron de Activo=0, "
            "RequiereAutorizacion=1, Nivel=2 (mismo patron que ADMIN y GERENCIA, admin-sql 2026-07-29) a "
            "Activo=1, RequiereAutorizacion=0; ninguno es exigido por el codigo. Restauracion R1 preparada, "
            "no ejecutada."
        ),
        "source_job_id": "M4-M0-CONTINUATION-INTEGRATION-R2-20261223",
        "certified_repair_job_id": "M4-M0-CONTINUATION-INTEGRATION-R2-20261223",
        "certified_commit_sha": None,
        "reusable_guardrail": (
            "modules.agent_harness.dba_infra_executor.evaluate_dba_infra_runtime_readiness + "
            "tools/mirror_sync/sql_migration_development.py (bloqueo de destino compartido) + "
            "memory/M4_M0_MANIFIESTO_Y_DIAGNOSTICO_20261223.md (matriz de privilegios)"
        ),
        "prevention_rule": (
            "Verificar privilegios efectivos de cada login antes de confiar en su nombre; separar "
            "identidades de aplicacion, agentes de solo lectura y migracion; los agentes no usan la "
            "identidad de la aplicacion ni cuentas db_owner; ninguna prueba con escritura sobre SQL "
            "compartido con Produccion sin QA aislado atestado; toda escritura SQL de agente pasa por "
            "Gate19, respaldo, bitacora y reversion; la separacion de responsabilidades exige que quien "
            "ejecuta no apruebe ni audite su propio cambio; una concesion amplia de permisos nunca "
            "activa filas inactivas ni limpia RequiereAutorizacion/NivelAutorizacionRequerido/"
            "Restriccion*: debe preservar los controles transversales y compararse contra la preimagen."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-HANDOFF-CYCLE-GUARD-DOMAIN-GRANULARITY-20261223",
        "incident_id": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        "failure_class": "HANDOFF_CYCLE_GUARD_DOMAIN_GRANULARITY_FALSE_POSITIVE",
        "problem_signature": "UNRELATED_ESCALATED_HANDOFFS_BLOCK_REVIEW_REQUESTS_IN_REVERSE_DIRECTION",
        "resolution_status": "CERTIFIED_CODE_PENDING_QA_M0",
        "certification": "CERTIFIED_CODE",
        "operational_validation": "THREE_M0_REVIEW_REQUESTS_UNBLOCKED_8_ESCALATIONS_UNTOUCHED",
        "gold_maxim_ref": "MAXIMA_17_RBAC_BY_DESIGN_AND_SUPERADMIN_COVERAGE",
        "root_cause": (
            "_check_circular_and_recursive_delegation construia el grafo por dominio con todo handoff en "
            "NON_TERMINAL_CYCLE_STATES (incluido ESCALATED_HUMAN_REQUIRED) sin considerar incident_id, "
            "dependency_id ni linaje. 7 handoffs SEC_RBAC->WORKER_CONTROL_PLANE y 1 DBA_INFRA->"
            "WORKER_CONTROL_PLANE escalados entre 2026-12-01 y 2026-12-20, sin relacion con "
            "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223, rechazaban con HANDOFF_CIRCULAR_DEPENDENCY las "
            "solicitudes de revision READ_ONLY (auto_dispatch=false) hacia SEC_RBAC y DBA_INFRA. "
            "Refinamiento M6 implementado en find_cycle_blocking_handoffs() y delegado desde "
            "governance_review.blockers_for(): para revisiones puras READ_ONLY con auto_dispatch=False e "
            "incident_id explicito sin capacidad mutante, los escalados sin linaje comun no forman arista, "
            "conservando bloqueo estricto para mutaciones, auto_dispatch=True, ausencia de incident_id, "
            "linaje compartido y handoffs activos no escalados."
        ),
        "source_job_id": "WORKER-CONSOLE-GOVERNANCE-REVIEW-R1-20261223",
        "certified_repair_job_id": "WORKER-MMB2-MMB5-R4-TRANSPORT-M6-M0-UNBLOCK-20261229",
        "certified_commit_sha": "PENDING_INTEGRATION",
        "reusable_guardrail": (
            "tools/mirror_sync/worker_cross_domain_handoff.find_cycle_blocking_handoffs + "
            "backend/modules/worker_console/governance_review.blockers_for + "
            "backend/tests/test_p0_mmb2_mmb5_r4_transport_m6_m0_regression.py + "
            "memory/MATRIZ_HANDOFFS_ESCALADOS_Y_CICLOS_20261223.md"
        ),
        "prevention_rule": (
            "Usar find_cycle_blocking_handoffs() como fuente canonica unica del guard de ciclos; "
            "mostrar bloqueos antes de presentar; no eludir el guard cambiando el dominio de origen; "
            "no cerrar, reemplazar ni devolver escalados automaticamente; permitir revisiones puras "
            "READ_ONLY (auto_dispatch=False, incident_id explicito) solo frente a escalados sin linaje "
            "comun y conservar bloqueo fail-closed para mutaciones y linaje compartido."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-CROSS-DOMAIN-FUNCTIONAL-REGRESSION-DOGHAUS-TABLERO-20261223",
        "incident_id": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
        "failure_class": "CROSS_DOMAIN_FUNCTIONAL_REGRESSION_VIA_SHARED_CONTRACT",
        "problem_signature": "FIX_IN_SERVER_REGISTRY_ASSIGNMENTS_DEGRADES_CONSUMER_DASHBOARD",
        "resolution_status": "RESOLUCION_PENDIENTE",
        "certification": "PENDING_INDEPENDENT_REVIEW_AND_QA_FUNCTIONAL_REGRESSION",
        "operational_validation": "PENDING_M0_QA_ISOLATED",
        "gold_maxim_ref": "MAXIMA_19_NO_FUNCTIONAL_REGRESSION_CANDIDATE",
        "root_cause": (
            "La corrección DOGHAUS 8017 (5df949e/6de07d6) modificó la persistencia de asignaciones de "
            "Sistema_EmpresasServidores/Unidades_Negocio/Servidores_Conexiones. comercial_v2 (mpro_closed_api, "
            "repository_comercial_edarsahub) resuelve la fuente de ventas por RolConexion=VENTAS_DIA_API_LOCAL sobre "
            "esas mismas tablas, y TableroEjecutivo consume /v2/comercial/kpis-diarios/{unidad}. La certificación "
            "se basó en compilación y pruebas del dominio corregido sin análisis de impacto ni validación de "
            "consumidores; antecedentes similares: Usuarios (JSX huérfano, filter(matches)), Servidores (comentario "
            "JSX), Cava SociosList y RhNominas (identificadores no definidos), sincronizador comercial "
            "(ticket_subtotal)."
        ),
        "source_job_id": "WORKER-PHASE1-LINT-IMPACT-REGRESSION-CONVERGENCE-R1-20261223",
        "certified_repair_job_id": "WORKER-PHASE1-LINT-IMPACT-REGRESSION-CONVERGENCE-R1-20261223",
        "certified_commit_sha": None,
        "reusable_guardrail": (
            "checks static_lint e impact_analysis del Universal Worker + regression_gate "
            "(tools/mirror_sync/regression_gate.py) en el resultado de cada integración"
        ),
        "prevention_rule": (
            "Toda modificación de un contrato compartido (Server Registry, catálogos, RBAC, fechas, filtros, "
            "conexiones, scheduler, sincronizadores, finanzas) exige impact_analysis, static_lint sin errores "
            "nuevos y pruebas de los dominios consumidores; compilación y pruebas unitarias no constituyen "
            "certificación funcional; ninguna certificación funcional positiva con regresiones nuevas, pruebas "
            "no ejecutadas o consumidores sin validar."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-POS-RUNTIME-RESOLVER-API-LOCAL-BLAST-RADIUS-20261223",
        "incident_id": "INC-P0-COMERCIAL-SR-REGRESSION-20261223",
        "failure_class": "POS_RUNTIME_RESOLVER_API_LOCAL_BLAST_RADIUS",
        "problem_signature": "API_LOCAL_OR_ENTERPRISE_UNIT_BREAKS_LIST_POS_RUNTIME_CONTEXTS_FOR_SR_AND_MPRO",
        "resolution_status": "CERTIFIED_CODE_PENDING_PRODUCTION_RELEASE",
        "certification": "CERTIFIED_CODE",
        "operational_validation": "ACTIVE_IN_PREVIEW_BLOCKED_ON_PROD_CONTROL_3",
        "gold_maxim_ref": "MAXIMA_16_EMERGENT_RELEASE_GOVERNANCE_AND_ISOLATION",
        "root_cause": (
            "El 2026-12-22 05:06:41.067 UTC (2026-12-21 23:06:41.067 MX), el alta canonica de "
            "DOGHAUS_MERIDA en dbo.Unidades_Negocio (system_type='ENTERPRISE', server_id="
            "c834810b-9425-48d1-8304-4dce8da96f98 tipo_conexion='API_LOCAL' con host/database_name/"
            "username/password_encrypted=NULL) provoco PosRuntimeMappingError global en "
            "list_pos_runtime_contexts() de backend/core/connections/pos_runtime_resolver.py antes de "
            "filtrar tipo_conexion o system_types solicitados, deteniendo 12s despues la sincronizacion "
            "SoftRestaurant (130MID, CIENFUEGOS, ESTELAR) y pagos_iscam de MPRO (130QRO, ORIGEN). En "
            "paralelo get_unidades_negocio_config() lanzaba RuntimeError global ante ENTERPRISE. El "
            "commit 246c20e80fb33044059042877c0f00ac2ea50f66 quedo exonerado (>52h sin errores previos)."
        ),
        "source_job_id": "P0-COMERCIAL-SR-POS-RUNTIME-ISOLATION-R1-20261223",
        "certified_repair_job_id": "P0-COMERCIAL-SR-POS-RUNTIME-ISOLATION-R1-20261223",
        "certified_commit_sha": "f893046225ad5717cb2c1109f1935c3ec4cc7c62",
        "reusable_guardrail": (
            "backend/core/connections/pos_runtime_resolver.py + "
            "backend/tests/test_p0_comercial_sr_pos_runtime_isolation.py + "
            "memory/M6_RECUPERACION_VENTAS_SOFTRESTAURANT_20261223.md + "
            "memory/M8_PAQUETE_LIBERACION_CORRECTIVA_COMERCIAL_P0_20261223.md"
        ),
        "prevention_rule": (
            "PosRuntimeResolver.list_pos_runtime_contexts() debe excluir tipo_conexion='API_LOCAL' "
            "desde SQL y en memoria, filtrar por system_types solicitados antes de invocar "
            "_row_to_context() y aislar fallas de configuracion por unidad manteniendo fail-closed "
            "individual; get_unidades_negocio_config() debe omitir con advertencia sistemas no POS SQL "
            "sin derribar unidades SR/MPRO saludables."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-ALIGN-HEAD-FIRST-R2-MMB2-MMB5-CONVERGENCE-20261229",
        "incident_id": "INC-P0-ALIGN-HEAD-FIRST-R2-MMB2-MMB5-20261229",
        "failure_class": "CONVERGENCE_PORCELAIN_STRIP_AND_SOURCE_JOB_RECOVERY_MB14",
        "problem_signature": "PORCELAIN_STRIP_DROPS_LEADING_DOT_AND_RECOVERY_HANDOFF_LACKS_MB14_ASSESSMENT",
        "resolution_status": "CERTIFIED_CODE_PENDING_QA_M0",
        "certification": "CERTIFIED_CODE",
        "operational_validation": "PENDING_M0_ISOLATED_QA",
        "gold_maxim_ref": "MAXIMA_17_RBAC_COVERAGE_AND_CONVERGENCE_TRUTH",
        "root_cause": (
            "Durante la reconciliacion ALIGN_HEAD_FIRST R2 y auditoria MMB2-MMB5 se detecto que "
            "backend/modules/worker_console/convergence.py recortaba el espacio inicial de git status "
            "porcelain con .strip(), convirtiendo .emergent/system_deps.txt en emergent/system_deps.txt "
            "y disparando falso DESVIACION_NO_REVISADA; adicionalmente _verify_source_job_terminal_recovery() "
            "en tools/mirror_sync/worker_cross_domain_handoff.py evaluaba criterios semanticos MB14 sin "
            "pasar verificadores fail-closed para existing_draft_reconciled y no_duplicate_job, y 3 "
            "pruebas de WORKER_CONTROL_PLANE mantenian fixtures desactualizados respecto a commits "
            "certificados (073537d05c, 2f953b7579 y stub de slot Gate19)."
        ),
        "source_job_id": "WORKER-MANDATORY-CHECKS-CONSUMER-TESTS-R2-20261223",
        "certified_repair_job_id": "WORKER-ALIGN-HEAD-R2-MMB3-MMB5-CONVERGENCE-R1-20261229",
        "certified_commit_sha": "PENDING_INTEGRATION",
        "reusable_guardrail": (
            "backend/modules/worker_console/convergence.py + "
            "tools/mirror_sync/worker_cross_domain_handoff.py + "
            "backend/tests/test_worker_phase1_lint_impact_regression_convergence.py + "
            "backend/tests/test_agent_guard_recovery_g2.py + "
            "backend/tests/test_worker_gate19_sql_dispatch_authorization.py + "
            "backend/tests/test_worker_mcp_dev_ingress_gate_b.py + "
            "memory/VERIFICACIONES_OBLIGATORIAS_Y_22_PRUEBAS_20261223.md"
        ),
        "prevention_rule": (
            "Preservar el espacio inicial de git status porcelain con rstrip sin strip al clasificar "
            "rutas de plataforma; pasar siempre evaluacion MB14 fail-closed en "
            "_verify_source_job_terminal_recovery() sin debilitar el rechazo ante mismatch de "
            "fingerprint o dominio; y verificar la causa exacta de cada prueba fallida antes de "
            "asignar dueno, reteniendo fail-closed las pruebas de ownership RBAC/SQL pendientes "
            "de confirmacion expresa."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-COMERCIAL-SCHEDULER-DUAL-OWNER-AND-HOLIDAY-HOMOLOGATION-20261229",
        "incident_id": "INC-P0-COMERCIAL-SCHEDULER-RECOVERY-R2-20261229",
        "failure_class": "COMMERCIAL_SCHEDULER_DUAL_OWNER_AND_HOLIDAY_CUTOFF_ASYMMETRY",
        "problem_signature": "PROD_UNPATCHED_WAKE_OWNER_CONFLICTS_AND_MPRO_SIN_RUNTIME_OR_INTRADAY_CAUSES_FALSE_PARTIAL",
        "resolution_status": "CERTIFIED_CODE_PENDING_PROD_SINGLE_OWNER_AUTH",
        "certification": "CERTIFIED",
        "operational_validation": "LIVE_CYCLES_AND_JARVIS_7_DETECTORS_ACTIVE_PROD_AUTH_PENDING",
        "gold_maxim_ref": "MAXIMA_16_EMERGENT_RELEASE_GOVERNANCE_AND_ISOLATION",
        "root_cause": (
            "La auditoria forense MMB1 del Scheduler Comercial (HRLectura, EDARSAHUB) demostro tres "
            "causas raiz: (1) doble propietario activo en sync_comercial_abiertas_v2: GitHub Actions "
            "(commercial-open-sales-clock.yml, lock preview_sync_comercial_abiertas_v2_wake_owner) "
            "ejecuta 5/5 SUCCESS cada 5 min (241/241 en 24h), mientras el pod de Produccion "
            "r-3d62892f-c298-4ec6-9783-31bc6ae70ec1-6fdcbc868c-wxkfv:22 mantiene un lock distinto "
            "(sync_comercial_abiertas_v2_wake_owner) con codigo previo a f893046225ad, generando "
            "265/506 ejecuciones partial 2/5 en 24h; (2) asimetria SR vs MPRO en dias inhabiles "
            "(2026-12-25 Navidad): SR escribia fila $0 y MPRO omitia fila (SIN_RUNTIME), provocando "
            "detalle_producto_fallidos += 1 en sync_comercial_v2_job.py y pares_sin_evidencia=2 en "
            "conciliacion_jarvis.py; y (3) en el dia operativo abierto en curso (2026-12-28), MPRO "
            "escribe cerradas intradia desde API_LOCAL mientras el detalle se extrae de CENTRAL2020 "
            "post-corte, causando falso NO_CUADRA_REVISAR porque vw_Comercial_KPIs_Diarios_v2_Runtime "
            "oculta el overlay abierto cuando ya existe parcial cerrado."
        ),
        "source_job_id": "HO-COMERCIALANALY-SCHEDULER-52156032A88F195A",
        "certified_repair_job_id": "M0-SCHEDULER-COMERCIAL-RECOVERY-R4-20261229",
        "certified_commit_sha": "f3905829dcf72fab5eeb2b8e437b543d493cd1d2",
        "reusable_guardrail": (
            "backend/modules/comercial_v2/sync_comercial_edarsahub.py + "
            "backend/scripts/poblar_ventas_detalle_producto_canonico.py + "
            "backend/core/scheduler/jobs/sync_comercial_v2_job.py + "
            "backend/modules/inteligencia_comercial/conciliacion_jarvis.py + "
            "backend/tests/test_m0_scheduler_comercial_recovery_r2.py + "
            "docs/operacion/PAQUETE_RESOLUCION_DOBLE_PROPIETARIO_SCHEDULER_COMERCIAL_20261229.md"
        ),
        "prevention_rule": (
            "Homologar SR y MPRO en dias inhabiles y dias abiertos sin cheques cerrados omitiendo "
            "escritura de falsos ceros (_es_fila_cerrada_sin_actividad); omitir detalle en dias "
            "operativos en curso via fecha operativa canonica (_es_dia_operativo_abierto_real) "
            "manteniendo validacion fail-closed en dias cerrados pasados; clasificar SIN_RUNTIME "
            "tras header ONLINE exitoso como omitido en sync_comercial_v2_job.py y "
            "conciliacion_jarvis.py; y nunca intervenir Produccion sin paquete aislado con rollback "
            "y autorizacion humana especifica para retirar el segundo propietario."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },
    {
        "lesson_id": "LESSON-P0-MCP-CONTROL-PLANE-TRANSPORT-BUDGET-AND-M6-CYCLE-GUARD-20261229",
        "incident_id": "INC-P0-MMB2-MMB5-R4-CONTROL-PLANE-TRANSPORT-M6-20261229",
        "failure_class": "MCP_STREAMABLE_HTTP_OVERSIZED_GO_CONTEXT_TRANSPORT_CLOSED",
        "problem_signature": "GET_GO_CONTEXT_CONTROL_PLANE_4_39MB_DOUBLE_SERIALIZED_CAUSES_TRANSPORT_CLOSED",
        "resolution_status": "CERTIFIED_CODE_PENDING_QA_M0",
        "certification": "CERTIFIED_CODE",
        "operational_validation": "LIVE_MCP_VERIFICATION_AND_3_M0_REQUESTS_UNBLOCKED",
        "gold_maxim_ref": "MAXIMA_19_NO_FUNCTIONAL_REGRESSION_CANDIDATE",
        "root_cause": (
            "get_go_context(domain=WORKER_CONTROL_PLANE) serializaba los 493 handoffs completos "
            "(385 cerrados) en summarize_handoffs_for_domain(), generando 4.39 MB por respuesta JSON "
            "que MCP StreamableHTTP volvia a serializar (~8.8 MB en un frame SSE), disparando "
            "Transport closed en el cliente ChatGPT/MCP; ademas _load_certified_domain_results() "
            "inspeccionaba mas de 160 resultados historicos en cada consulta (~8.45s). En paralelo, "
            "las 2 ultimas de las 22 pruebas historicas mantenian aserciones obsoletas frente a "
            "commits certificados 590ddafb88 y 39a05cfa6c, y las 2 pruebas AAP06C2 necesitaban "
            "sembrar los scripts obligatorios de regression_gate en su repositorio sintetico."
        ),
        "source_job_id": "WORKER-ALIGN-HEAD-R2-MMB3-MMB5-CONVERGENCE-R1-20261229",
        "certified_repair_job_id": "WORKER-MMB2-MMB5-R4-TRANSPORT-M6-M0-UNBLOCK-20261229",
        "certified_commit_sha": "PENDING_INTEGRATION",
        "reusable_guardrail": (
            "tools/mirror_sync/worker_cross_domain_handoff.py + "
            "backend/modules/worker_ingress/service.py + "
            "backend/modules/worker_mcp/server.py + "
            "backend/modules/worker_console/governance_review.py + "
            "backend/tests/test_worker_authorization_consent_bridge_g1.py + "
            "backend/tests/test_p0_mmb2_mmb5_r4_transport_m6_m0_regression.py"
        ),
        "prevention_rule": (
            "Acotar y priorizar siempre el resumen de handoffs por presupuesto de bytes (~120 KB) "
            "con objective_hint fijando expedientes solicitados y conteos totales exactos; aplicar "
            "guard de presupuesto MCP defense-in-depth (_enforce_mcp_context_transport_budget <= 220 KB) "
            "en get_go_context_tool; acotar candidatos recientes por mtime en _load_certified_domain_results(); "
            "acreditar controles obligatorios de no regresion (static_lint, impact_analysis, "
            "consumer_regression_tests) y mantener 22/22 pruebas historicas reconciliadas sin debilitar "
            "controles RBAC ni tocar Produccion ni DOGHAUS 8018."
        ),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "doghaus_8018_touched": False,
        "production_touched": False,
    },

)


DYNAMIC_LESSONS_DIR = maintenance.STATE_DIR / "knowledge_lessons"
_SAFE_LESSON_ID_RE = re.compile(r"^LESSON-[A-Z0-9][A-Z0-9_-]{2,95}$")


def list_knowledge_lessons(*, lessons_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return canonical built-in lessons merged with certified dynamic Knowledge Loop lessons."""
    merged: dict[str, dict[str, Any]] = {
        str(item["lesson_id"]): dict(item) for item in CANONICAL_KNOWLEDGE_LESSONS
    }
    root = lessons_dir or DYNAMIC_LESSONS_DIR
    from tools.mirror_sync.worker_maintenance_history_readonly import verified_knowledge_lessons

    if root == root.parent.parent / "maintenance" / "knowledge_lessons" and not root.is_symlink() and not root.parent.is_symlink():
        for payload in verified_knowledge_lessons(root.parent.parent):
            lid = str(payload.get("lesson_id") or "").strip().upper()
            if not _SAFE_LESSON_ID_RE.fullmatch(lid) or lid in merged:
                continue
            path = root / f"{lid}.json"
            if path.is_symlink() or _load_json(path) != payload:
                continue
            merged[lid] = dict(payload)
    return [merged[key] for key in sorted(merged)]


def record_dynamic_knowledge_lesson(
    *,
    lesson_id: str,
    failure_class: str,
    problem_signature: str,
    root_cause: str,
    source_job_id: str,
    certified_repair_job_id: str,
    reusable_guardrail: str,
    prevention_rule: str,
    certified_commit_sha: str | None = None,
    certification: str = "CERTIFIED",
    operational_validation: str = "NOT_APPLICABLE",
    production_touched: bool = False,
    lessons_dir: Path | None = None,
    incident_id: str | None = None,
    certified_source_sha: str | None = None,
    attestation_sha256: str | None = None,
    published_result_sha256: str | None = None,
) -> dict[str, Any]:
    """Persist one certified Knowledge Loop lesson fail-closed (never learns from uncertified runs)."""
    lid = str(lesson_id or "").strip().upper()
    if not _SAFE_LESSON_ID_RE.fullmatch(lid):
        raise ValueError("KNOWLEDGE_LESSON_ID_INVALID")
    if production_touched is not False:
        raise ValueError("KNOWLEDGE_LESSON_PRODUCTION_FORBIDDEN")
    cert_upper = str(certification or "").strip().upper()
    if cert_upper != "CERTIFIED":
        raise ValueError("KNOWLEDGE_LESSON_NOT_CERTIFIED")
    fc = str(failure_class or "").strip().upper()
    ps = str(problem_signature or "").strip().upper()
    rc = str(root_cause or "").strip()
    sj = str(source_job_id or "").strip()
    rj = str(certified_repair_job_id or "").strip()
    rg = str(reusable_guardrail or "").strip()
    pr = str(prevention_rule or "").strip()
    if not all((fc, ps, rc, sj, rj, rg, pr)):
        raise ValueError("KNOWLEDGE_LESSON_FIELDS_REQUIRED")
    if sj == rj:
        raise ValueError("KNOWLEDGE_LESSON_PROVENANCE_REQUIRED")

    normalized_commit = (
        str(certified_commit_sha).strip().lower()
        if isinstance(certified_commit_sha, str)
        and re.fullmatch(r"[0-9a-f]{40}", certified_commit_sha.strip().lower())
        else None
    )
    record: dict[str, Any] = {
        "schema": "edarsahub.worker-knowledge-lesson.v1",
        "lesson_id": lid,
        "failure_class": fc,
        "problem_signature": ps,
        "root_cause": rc[:400],
        "source_job_id": sj[:128],
        "certified_repair_job_id": rj[:128],
        "certified_commit_sha": normalized_commit,
        "certification": "CERTIFIED",
        "operational_validation": str(operational_validation or "NOT_APPLICABLE").strip().upper()[:60],
        "reusable_guardrail": rg[:200],
        "prevention_rule": pr[:400],
        "grants_permissions": False,
        "auto_enables_capability": False,
        "requires_human_review_for_policy_change": True,
        "production_touched": False,
    }
    if incident_id is not None:
        clean_inc = str(incident_id).strip()
        if not clean_inc:
            raise ValueError("KNOWLEDGE_LESSON_PROVENANCE_REQUIRED")
        record["incident_id"] = clean_inc[:128]
    if certified_source_sha is not None:
        clean_src_sha = str(certified_source_sha).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40}", clean_src_sha):
            raise ValueError("KNOWLEDGE_LESSON_PROVENANCE_REQUIRED")
        record["certified_source_sha"] = clean_src_sha
    if attestation_sha256 is not None:
        clean_att = str(attestation_sha256).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", clean_att):
            raise ValueError("KNOWLEDGE_LESSON_PROVENANCE_REQUIRED")
        record["attestation_sha256"] = clean_att
    if published_result_sha256 is not None:
        clean_pub = str(published_result_sha256).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", clean_pub):
            raise ValueError("KNOWLEDGE_LESSON_PROVENANCE_REQUIRED")
        record["published_result_sha256"] = clean_pub
    from tools.mirror_sync.worker_maintenance_history_readonly import verified_knowledge_lessons
    import tempfile

    root = lessons_dir or DYNAMIC_LESSONS_DIR
    if (root != root.parent.parent / "maintenance" / "knowledge_lessons"
        or root.is_symlink() or root.parent.is_symlink()
        or not verified_knowledge_lessons(root.parent.parent, proposed_lesson=record)):
        raise ValueError("KNOWLEDGE_LESSON_PROVENANCE_REQUIRED")
    if any(item["lesson_id"] == lid for item in CANONICAL_KNOWLEDGE_LESSONS):
        raise ValueError("KNOWLEDGE_LESSON_IDEMPOTENCY_CONFLICT")
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{lid}.json"
    # Publish a complete record without replacing a concurrent or historical one.
    with tempfile.TemporaryDirectory(dir=root) as staging:
        candidate = Path(staging) / "lesson.json"
        _atomic_write_json(candidate, record)
        try:
            os.link(candidate, target)
        except FileExistsError:
            if target.is_symlink() or _load_json(target) != record:
                raise ValueError("KNOWLEDGE_LESSON_IDEMPOTENCY_CONFLICT")
    return record


def lookup_canonical_lesson(
    *,
    failure_class: str = "",
    problem_signature: str = "",
    source_job_id: str = "",
    lessons_dir: Path | None = None,
) -> dict[str, Any] | None:
    fc = str(failure_class or "").strip().upper()
    ps = str(problem_signature or "").strip().upper()
    sj = str(source_job_id or "").strip()
    lessons = list_knowledge_lessons(lessons_dir=lessons_dir)

    for lesson in lessons:
        if ps and str(lesson.get("problem_signature") or "").upper() == ps:
            return dict(lesson)
        if fc and str(lesson.get("failure_class") or "").upper() == fc:
            return dict(lesson)
    if sj:
        for lesson in lessons:
            if str(lesson.get("source_job_id") or "") == sj:
                return dict(lesson)
    return None


def prevent_duplicate_historical_repair(
    *,
    incident_id: str,
    source_job_id: str = "",
    problem_signature: str | None = None,
    blockers: list[str] | tuple[str, ...] = (),
    target_paths: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Prevent re-executing a repair already resolved and certified in historical knowledge."""
    clean_source = str(source_job_id or "").strip()
    clean_sig = str(problem_signature or "").strip().upper()
    classification = classify_failure_taxonomy(
        blockers=blockers,
        error_code=clean_sig,
        causal_evidence={"incident_id": incident_id} if incident_id else None,
    )
    lesson = lookup_canonical_lesson(
        failure_class=classification.get("failure_class") or "",
        problem_signature=clean_sig,
        source_job_id="",
    )
    if (
        lesson is not None
        and lesson.get("certification") == "CERTIFIED"
        and lesson.get("production_touched") is False
        and (
            (clean_source and clean_source == lesson.get("source_job_id"))
            or (clean_sig and clean_sig == str(lesson.get("problem_signature") or "").upper())
        )
    ):
        return {
            "duplicate_prevented": True,
            "reason": f"HISTORICAL_CERTIFIED_LESSON:{lesson['lesson_id']}",
            "matched_lesson_id": lesson["lesson_id"],
            "matched_repair_job_id": lesson["certified_repair_job_id"],
            "matched_commit_sha": lesson["certified_commit_sha"],
            "production_touched": False,
        }

    if maintenance.INCIDENT_DIR.is_dir():
        clean_paths = {str(p).strip() for p in (target_paths or ()) if str(p).strip()}
        for path in sorted(maintenance.INCIDENT_DIR.glob("*.json")):
            payload = _load_json(path)
            if not isinstance(payload, dict):
                continue
            if payload.get("state") != "CERTIFIED" or payload.get("production_touched") is not False:
                continue
            existing_id = str(payload.get("incident_id") or path.stem).strip()
            if existing_id == incident_id:
                continue
            existing_source = str(payload.get("source_job_id") or "").strip()
            existing_paths = {
                str(p).strip()
                for p in (payload.get("target_paths") or [])
                if isinstance(p, str) and str(p).strip()
            }
            if (clean_source and existing_source == clean_source) or (
                clean_paths and existing_paths and clean_paths.issubset(existing_paths)
            ):
                return {
                    "duplicate_prevented": True,
                    "reason": f"HISTORICAL_CERTIFIED_INCIDENT:{existing_id}",
                    "matched_lesson_id": None,
                    "matched_repair_job_id": payload.get("repair_job_id"),
                    "matched_commit_sha": payload.get("repair_commit_sha"),
                    "production_touched": False,
                }

    return {
        "duplicate_prevented": False,
        "reason": "NO_CERTIFIED_DUPLICATE_FOUND",
        "matched_lesson_id": lesson["lesson_id"] if lesson else None,
        "matched_repair_job_id": None,
        "matched_commit_sha": None,
        "production_touched": False,
    }


def assess_knowledge_loop_cycle(
    *,
    incident_id: str,
    status: str = "",
    blockers: list[str] | tuple[str, ...] = (),
    error_code: str = "",
    source_job_id: str = "",
    target_paths: list[str] | tuple[str, ...] = (),
    causal_evidence: dict[str, Any] | None = None,
    max_failures: int = 3,
    cooldown_seconds: int = 900,
    now_epoch: float | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Evaluate Detect -> Classify -> Diagnose -> Circuit Breaker -> Duplicate Guard -> Authorize."""
    classification = classify_failure_taxonomy(
        status=status,
        blockers=blockers,
        error_code=error_code,
        causal_evidence=causal_evidence,
    )
    lesson = lookup_canonical_lesson(
        failure_class=classification.get("failure_class") or "",
        problem_signature=error_code,
        source_job_id=source_job_id,
    )
    duplicate_guard = prevent_duplicate_historical_repair(
        incident_id=incident_id,
        source_job_id=source_job_id,
        problem_signature=error_code,
        blockers=blockers,
        target_paths=target_paths,
    )
    circuit = evaluate_circuit_breaker(
        incident_id,
        max_failures=max_failures,
        cooldown_seconds=cooldown_seconds,
        now_epoch=now_epoch,
        state_dir=state_dir,
    )

    if duplicate_guard["duplicate_prevented"]:
        next_step = "DUPLICATE_HISTORICAL_REPAIR_PREVENTED"
    elif not circuit["allow_attempt"]:
        next_step = "CIRCUIT_OPEN_STOP"
    elif classification["human_approval_required"] or classification["category"] in {"SECURITY", "BUSINESS"}:
        next_step = "HUMAN_APPROVAL_REQUIRED"
    elif not classification["has_causal_evidence"]:
        next_step = "COLLECT_CAUSAL_EVIDENCE_FIRST"
    elif classification["auto_repair_allowed"]:
        next_step = "AUTO_REPAIR_ELIGIBLE"
    else:
        next_step = classification["recovery_strategy"]

    return {
        "schema": "edarsahub.worker-knowledge-loop-assessment.v1",
        "incident_id": incident_id,
        "classification": classification,
        "matched_lesson": lesson,
        "duplicate_repair_check": duplicate_guard,
        "circuit_breaker": circuit,
        "next_step": next_step,
        "learning_allowed_only_if_certified": True,
        "production_touched": False,
    }


_SAFE_ISOLATED_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")


def _path_overlaps_protected_root(candidate: Path, protected: Path) -> bool:
    try:
        cand = candidate.resolve()
        prot = protected.resolve()
    except OSError:
        return True
    return cand == prot or prot in cand.parents or cand in prot.parents


def _safe_isolated_rel_path(rel_path: str) -> str:
    clean = str(rel_path or "").strip().replace("\\", "/")
    if not clean or clean.startswith("/") or ".." in clean.split("/"):
        raise ValueError("ISOLATED_REPAIR_TARGET_PATH_INVALID")
    lower_parts = [part.lower() for part in clean.split("/") if part]
    if not lower_parts or any(part == ".env" or part.startswith(".env.") or part == ".git" for part in lower_parts):
        raise ValueError("ISOLATED_REPAIR_TARGET_PATH_FORBIDDEN")
    return "/".join(part for part in clean.split("/") if part)


def execute_isolated_repair_with_verifiable_rollback(
    *,
    incident_id: str,
    source_job_id: str,
    repair_job_id: str,
    problem_signature: str,
    capability_code: str,
    target_rel_path: str,
    initial_content: str,
    old_text: str,
    new_text: str,
    root_cause: str,
    guardrail: str,
    prevention_rule: str,
    isolated_workspace_root: Path,
    isolated_state_root: Path,
    failure_class: str = "",
    objective: str = "",
    requester: dict[str, Any] | None = None,
    production_allowed: bool = False,
) -> dict[str, Any]:
    """Execute a pre-authorized bounded repair inside an isolated temporary git repo + state root.

    Never touches /app, live checkout, live queue runtime, or production. Records pre-repair
    tree SHA, applies the bounded repair, executes real verification checks, persists canonical
    certified evidence + learned capability + verified dynamic knowledge lesson, and executes
    and verifies a non-destructive SHA-bound rollback restoring the exact pre-repair tree SHA.
    """
    from tools.mirror_sync.worker_maintenance_history_readonly import verified_knowledge_lessons
    from tools.mirror_sync.worker_result_reader import read_canonical_result

    if production_allowed is not False:
        raise ValueError("ISOLATED_REPAIR_PRODUCTION_FORBIDDEN")

    clean_incident = str(incident_id or "").strip()
    clean_source = str(source_job_id or "").strip()
    clean_repair = str(repair_job_id or "").strip()
    clean_sig = str(problem_signature or "").strip().upper()
    clean_cap = str(capability_code or "").strip().upper()
    clean_rc = str(root_cause or "").strip()
    clean_guardrail = str(guardrail or "").strip()
    clean_prevention = str(prevention_rule or "").strip()

    if not clean_incident or not clean_sig or not clean_cap:
        raise ValueError("ISOLATED_REPAIR_IDENTIFIERS_REQUIRED")
    if (
        not _SAFE_ISOLATED_JOB_ID_RE.fullmatch(clean_source)
        or not _SAFE_ISOLATED_JOB_ID_RE.fullmatch(clean_repair)
        or clean_source == clean_repair
    ):
        raise ValueError("ISOLATED_REPAIR_JOB_IDS_INVALID")
    if not learned_registry.CODE_RE.fullmatch(clean_cap):
        raise ValueError("ISOLATED_REPAIR_CAPABILITY_CODE_INVALID")
    if not all((clean_rc, clean_guardrail, clean_prevention)):
        raise ValueError("ISOLATED_REPAIR_CAUSAL_FIELDS_REQUIRED")

    rel_posix = _safe_isolated_rel_path(target_rel_path)

    ws_resolved = Path(isolated_workspace_root).resolve()
    st_resolved = Path(isolated_state_root).resolve()
    protected_roots = (
        ROOT,
        Path("/app"),
        maintenance.GIT_COMMON_DIR,
        QUEUE_ROOT,
    )
    for protected in protected_roots:
        if _path_overlaps_protected_root(ws_resolved, protected):
            raise ValueError("ISOLATED_WORKSPACE_MUST_BE_OUTSIDE_LIVE_REPO")
        if _path_overlaps_protected_root(st_resolved, protected):
            raise ValueError("ISOLATED_STATE_ROOT_MUST_BE_OUTSIDE_LIVE_RUNTIME")

    if not isinstance(initial_content, str) or not isinstance(old_text, str) or not isinstance(new_text, str):
        raise ValueError("ISOLATED_REPAIR_CONTENT_INVALID")
    if not old_text or old_text == new_text or initial_content.count(old_text) != 1:
        raise ValueError("ISOLATED_REPAIR_ANCHOR_INVALID")

    utc_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

    # 1. Initialize strictly isolated git repository & baseline commit
    repo_dir = ws_resolved / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    git_guard._run(repo_dir, "init", env=clean_env)
    git_guard._run(repo_dir, "checkout", "-B", "isolated-repair-sandbox", env=clean_env)
    git_guard._run(repo_dir, "config", "user.name", "EDARSAHUB Isolated Repair", env=clean_env)
    git_guard._run(repo_dir, "config", "user.email", "isolated-repair@edarsahub.local", env=clean_env)
    git_guard._run(repo_dir, "config", "commit.gpgsign", "false", env=clean_env)

    target_file = (repo_dir / rel_posix).resolve()
    if repo_dir.resolve() not in target_file.parents:
        raise ValueError("ISOLATED_REPAIR_TARGET_ESCAPES_REPO")
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text(initial_content, encoding="utf-8")

    git_guard._run(repo_dir, "add", "--", rel_posix, env=clean_env)
    git_guard._run(repo_dir, "commit", "-m", f"baseline {clean_incident}", env=clean_env)

    pre_repair_commit_sha = git_guard._run(repo_dir, "rev-parse", "HEAD", env=clean_env).stdout.strip().lower()
    pre_repair_tree_sha = git_guard._run(repo_dir, "rev-parse", "HEAD^{tree}", env=clean_env).stdout.strip().lower()
    pre_repair_file_sha256 = hashlib.sha256(target_file.read_bytes()).hexdigest()

    # 2. Record failed source job terminal result in isolated state root
    results_dir = st_resolved / "results"
    published_dir = st_resolved / "published"
    published_results_dir = st_resolved / "published_results"
    attestations_dir = st_resolved / "test_attestations"
    incidents_dir = st_resolved / "maintenance" / "incidents"
    learned_dir = st_resolved / "maintenance" / "learned_capabilities"
    for directory in (
        results_dir,
        published_dir,
        published_results_dir,
        attestations_dir,
        incidents_dir,
        learned_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    source_result_payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": clean_source,
        "status": "FAILED",
        "quality_gate": "FAIL",
        "tests": "FAIL",
        "certification": "NOT_CERTIFIED",
        "work_completion": "NOT_CERTIFIED",
        "percent_complete": 0,
        "blockers": [clean_sig],
        "files_changed": [],
        "production_touched": False,
        "completed_at_utc": utc_now,
    }
    _atomic_write_json(results_dir / f"{clean_source}.json", source_result_payload)

    # 3. Apply bounded repair & run verification checks inside isolated repo
    current_bytes = target_file.read_bytes()
    if hashlib.sha256(current_bytes).hexdigest() != pre_repair_file_sha256:
        raise ValueError("ISOLATED_REPAIR_PRE_PATCH_SHA_MISMATCH")
    current_text = current_bytes.decode("utf-8")
    if current_text.count(old_text) != 1:
        raise ValueError("ISOLATED_REPAIR_ANCHOR_OCCURRENCE_MISMATCH")
    repaired_text = current_text.replace(old_text, new_text, 1)

    existing_mode = stat.S_IMODE(target_file.stat().st_mode)
    tmp_patch = target_file.with_name(f"{target_file.name}.isolated-repair.tmp")
    tmp_patch.write_text(repaired_text, encoding="utf-8")
    os.chmod(tmp_patch, existing_mode)
    os.replace(tmp_patch, target_file)

    checks_summary: list[dict[str, Any]] = []
    if rel_posix.endswith(".py"):
        pyc_out = st_resolved / "runtime" / f"isolated_compile_{clean_repair}.pyc"
        pyc_out.parent.mkdir(parents=True, exist_ok=True)
        py_compile.compile(str(target_file), cfile=str(pyc_out), doraise=True)
        pyc_out.unlink(missing_ok=True)
        checks_summary.append({"type": "py_compile", "paths": [rel_posix], "status": "PASS"})

    diff_check = git_guard._run(repo_dir, "diff", "--check", check=False, env=clean_env)
    if diff_check.returncode != 0:
        raise ValueError("ISOLATED_REPAIR_GIT_DIFF_CHECK_FAILED")
    checks_summary.append({"type": "git_diff_check", "status": "PASS"})

    porcelain_lines = [
        line
        for line in git_guard._run(
            repo_dir, "status", "--porcelain=v1", "--untracked-files=all", env=clean_env
        ).stdout.splitlines()
        if line.strip()
    ]
    changed_paths = sorted({line[3:].strip().strip('"') for line in porcelain_lines if len(line) >= 4})
    if changed_paths != [rel_posix]:
        raise ValueError("ISOLATED_REPAIR_SCOPE_VIOLATION")

    git_guard._run(repo_dir, "add", "--", rel_posix, env=clean_env)
    git_guard._run(repo_dir, "commit", "-m", f"isolated repair {clean_repair}", env=clean_env)

    repaired_commit_sha = git_guard._run(repo_dir, "rev-parse", "HEAD", env=clean_env).stdout.strip().lower()
    repaired_tree_sha = git_guard._run(repo_dir, "rev-parse", "HEAD^{tree}", env=clean_env).stdout.strip().lower()
    repaired_file_sha256 = hashlib.sha256(target_file.read_bytes()).hexdigest()
    if repaired_tree_sha == pre_repair_tree_sha or repaired_commit_sha == pre_repair_commit_sha:
        raise ValueError("ISOLATED_REPAIR_NO_EFFECTIVE_CHANGE")

    # 4. Materialize canonical attestation, terminal result, published result, and marker
    attestation_payload = {
        "schema": "edarsahub.test-attestation.v1",
        "job_id": clean_repair,
        "source_sha": repaired_commit_sha,
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
        "files_changed": [rel_posix],
        "attested_at_utc": utc_now,
    }
    attestation_path = attestations_dir / f"{repaired_commit_sha}.json"
    _atomic_write_json(attestation_path, attestation_payload)
    attestation_sha256 = hashlib.sha256(attestation_path.read_bytes()).hexdigest()

    repair_result_payload = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": clean_repair,
        "status": "INTEGRATED",
        "quality_gate": "PASS",
        "tests": "PASS",
        "certification": "CERTIFIED",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "blockers": [],
        "files_changed": [rel_posix],
        "base_sha": pre_repair_commit_sha,
        "execution_base_sha": pre_repair_commit_sha,
        "candidate_sha": repaired_commit_sha,
        "development_sha": repaired_commit_sha,
        "certified_source_sha": repaired_commit_sha,
        "checks": checks_summary,
        "production_touched": False,
        "completed_at_utc": utc_now,
    }
    repair_result_path = results_dir / f"{clean_repair}.json"
    _atomic_write_json(repair_result_path, repair_result_payload)

    published_result_path = published_results_dir / f"{clean_repair}.json"
    _atomic_write_json(published_result_path, repair_result_payload)
    published_result_sha256 = hashlib.sha256(published_result_path.read_bytes()).hexdigest()

    published_marker_path = published_dir / f"{clean_repair}.json"
    published_marker_path.write_text(
        f"certification=CERTIFIED\npublished={utc_now}\n",
        encoding="utf-8",
    )

    repair_read = read_canonical_result(repair_result_path, expected_job_id=clean_repair)
    if (
        not repair_read.terminal_result_valid
        or not isinstance(repair_read.payload, dict)
        or repair_read.payload.get("reconciliation_status") != "RECONCILED_CERTIFIED"
        or repair_read.payload.get("work_completion") != "COMPLETE"
        or repair_read.payload.get("published_certification_verified") is not True
        or repair_read.payload.get("attestation_sha256") != attestation_sha256
        or repair_read.payload.get("published_result_sha256") != published_result_sha256
    ):
        raise ValueError("ISOLATED_REPAIR_CERTIFICATION_RECONCILIATION_FAILED")

    # 5. Record certified incident, learned capability, and verified dynamic knowledge lesson
    normalized_req = _normalize_requester_dict(requester) or {
        "email": "isolated-recovery@edarsahub.local",
        "source": "isolated_recovery",
        "project": "EDARSAHUB-BOS",
        "chat": "Isolated Recovery",
    }
    incident_record = {
        "incident_id": clean_incident,
        "state": "CERTIFIED",
        "attempts": 1,
        "cooldown_until_epoch": None,
        "target_paths": [rel_posix],
        "production_touched": False,
        "source_job_id": clean_source,
        "source_status": "FAILED",
        "problem_signature": clean_sig,
        "blocker_signature": clean_sig,
        "capability_code": clean_cap,
        "repair_job_id": clean_repair,
        "repair_commit_sha": repaired_commit_sha,
        "repair_result_sha256": repair_read.result_sha256,
        "requester": normalized_req,
    }
    _atomic_write_json(incidents_dir / f"{clean_incident}.json", incident_record)

    capability_payload = {
        "schema": learned_registry.SCHEMA,
        "code": clean_cap,
        "problem_signature": clean_sig,
        "incident_ids": [clean_incident],
        "incident_patterns": [],
        "required_paths": [rel_posix],
        "objective": str(objective or f"Reparacion aislada verificada {clean_cap}").strip(),
        "actions": [
            {
                "type": "replace_text",
                "path": rel_posix,
                "old": old_text,
                "new": new_text,
                "expected_count": 1,
                "expected_sha256": pre_repair_file_sha256,
            }
        ],
        "checks": [
            {"type": "git_diff_check"},
        ],
        "evidence": {
            "source_job_id": clean_source,
            "blocker_signature": clean_sig,
            "repair_job_id": clean_repair,
            "repair_commit_sha": repaired_commit_sha,
            "repair_result_sha256": repair_read.result_sha256,
            "certified": True,
            "certification": "CERTIFIED",
        },
        "learned_from_incident": clean_incident,
        "reusable": False,
        "production_allowed": False,
    }
    normalized_cap = learned_registry.normalize_learned_capability(capability_payload)
    cap_path = learned_dir / f"{normalized_cap.code}.json"
    _atomic_write_json(cap_path, learned_registry._payload(normalized_cap))

    effective_failure_class = str(failure_class or "").strip().upper()
    if not effective_failure_class:
        effective_failure_class = str(
            classify_failure_taxonomy(
                error_code=clean_sig,
                causal_evidence={"incident_id": clean_incident, "source_job_id": clean_source},
            ).get("failure_class")
            or "INFRASTRUCTURE_REPAIR"
        ).strip().upper()

    lesson_outcome = record_certified_repair_lesson(
        clean_incident,
        causal_evidence={
            "incident_id": clean_incident,
            "source_job_id": clean_source,
            "certified_repair_job_id": clean_repair,
            "problem_signature": clean_sig,
            "failure_class": effective_failure_class,
            "certified_commit_sha": repaired_commit_sha,
            "certified_source_sha": repaired_commit_sha,
            "attestation_sha256": attestation_sha256,
            "published_result_sha256": published_result_sha256,
            "root_cause": clean_rc,
            "guardrail": clean_guardrail,
            "prevention_rule": clean_prevention,
            "grants_permissions": False,
            "auto_enables_capability": False,
            "requires_human_review_for_policy_change": True,
            "production_touched": False,
        },
        state_root=st_resolved,
    )
    if lesson_outcome.get("status") != "RECORDED":
        raise ValueError(f"ISOLATED_REPAIR_LESSON_RECORD_FAILED:{lesson_outcome.get('status')}")

    verified_after = verified_knowledge_lessons(st_resolved)
    if not verified_after:
        raise ValueError("ISOLATED_REPAIR_VERIFIED_LESSON_MISSING")

    # 6. Execute non-destructive SHA-bound rollback & verify exact pre-repair tree SHA restoration
    git_guard._run(repo_dir, "revert", "--no-edit", repaired_commit_sha, env=clean_env)
    rollback_commit_sha = git_guard._run(repo_dir, "rev-parse", "HEAD", env=clean_env).stdout.strip().lower()
    post_rollback_tree_sha = git_guard._run(repo_dir, "rev-parse", "HEAD^{tree}", env=clean_env).stdout.strip().lower()
    post_rollback_file_sha256 = hashlib.sha256(target_file.read_bytes()).hexdigest()
    working_tree_clean = (
        git_guard._run(repo_dir, "status", "--porcelain=v1", "--untracked-files=all", env=clean_env).stdout.strip()
        == ""
    )

    rollback_verified = bool(
        post_rollback_tree_sha == pre_repair_tree_sha
        and post_rollback_file_sha256 == pre_repair_file_sha256
        and working_tree_clean
        and rollback_commit_sha != repaired_commit_sha
    )
    if not rollback_verified:
        raise ValueError("ISOLATED_REPAIR_ROLLBACK_TREE_SHA_MISMATCH")

    return {
        "schema": "edarsahub.worker-isolated-repair-rollback.v1",
        "status": "CERTIFIED_WITH_VERIFIED_ROLLBACK",
        "incident_id": clean_incident,
        "source_job_id": clean_source,
        "repair_job_id": clean_repair,
        "capability_code": normalized_cap.code,
        "problem_signature": clean_sig,
        "isolated_workspace_root": str(ws_resolved),
        "isolated_repo_dir": str(repo_dir),
        "isolated_state_root": str(st_resolved),
        "pre_repair_commit_sha": pre_repair_commit_sha,
        "pre_repair_tree_sha": pre_repair_tree_sha,
        "pre_repair_file_sha256": pre_repair_file_sha256,
        "repaired_commit_sha": repaired_commit_sha,
        "repaired_tree_sha": repaired_tree_sha,
        "repaired_file_sha256": repaired_file_sha256,
        "rollback_commit_sha": rollback_commit_sha,
        "post_rollback_tree_sha": post_rollback_tree_sha,
        "post_rollback_file_sha256": post_rollback_file_sha256,
        "rollback_verified": rollback_verified,
        "verification_checks": checks_summary,
        "attestation_sha256": attestation_sha256,
        "published_result_sha256": published_result_sha256,
        "repair_result_sha256": repair_read.result_sha256,
        "learned_capability": {
            "status": "REGISTERED",
            "code": normalized_cap.code,
            "path": str(cap_path),
            "production_touched": False,
        },
        "knowledge_lesson": lesson_outcome,
        "verified_lessons_count": len(verified_after),
        "grants_permissions": False,
        "auto_enables_capability": False,
        "requires_human_review_for_policy_change": True,
        "production_touched": False,
    }
