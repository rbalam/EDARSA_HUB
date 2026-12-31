#!/usr/bin/env python3
"""Bounded, non-mutating G4 Maintenance inventory for the existing Universal Worker.

No caller-supplied paths, commands, SQL, or raw incident payloads are accepted.
Only aggregate and pseudonymized evidence leaves the shared Git common directory.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.mirror_sync import worker_maintenance_runtime as maintenance
from tools.mirror_sync import worker_repair_capability_registry as registry
from tools.mirror_sync import worker_repair_planner as planner
from tools.mirror_sync.worker_result_reader import read_canonical_result

MAX_FILES = 5000
MAX_BYTES = 1_000_000
SAFE_CODE = re.compile(r"^[A-Z][A-Z0-9_.:-]{2,119}$")
SAFE_JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")
RESULTS_DIR = (
    maintenance.GIT_COMMON_DIR
    / "universal-worker-queue"
    / "results"
)


def _fingerprint(value: str) -> str:
    return sha256(value.encode("utf-8", errors="replace")).hexdigest()[:20]


def _bounded_code(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value if SAFE_CODE.fullmatch(value) else "HASH:" + _fingerprint(value)


def _safe_file(path: Path, directory: Path) -> dict:
    # Explicitly reject links and oversized/unparseable records; never follow arbitrary paths.
    if path.is_symlink() or not path.is_file() or path.parent != directory:
        raise ValueError("G4_UNSAFE_INCIDENT_PATH")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("G4_INCIDENT_TOO_LARGE")
    with path.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    if not isinstance(payload, dict):
        raise ValueError("G4_INCIDENT_NOT_OBJECT")
    return payload



def _safe_terminal_payload(repair_job_id: object) -> dict | None:
    if not isinstance(repair_job_id, str) or not SAFE_JOB_ID.fullmatch(repair_job_id):
        return None
    path = RESULTS_DIR / f"{repair_job_id}.json"
    if (
        path.is_symlink()
        or not path.is_file()
        or path.parent != RESULTS_DIR
        or path.stat().st_size > MAX_BYTES
    ):
        return None
    try:
        canonical = read_canonical_result(path, expected_job_id=repair_job_id)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if not canonical.terminal_result_valid or not isinstance(canonical.payload, dict):
        return None
    payload = canonical.payload
    if payload.get("job_id") != repair_job_id:
        return None
    return payload


def _safe_result_summary(repair_job_id: object) -> dict | None:
    payload = _safe_terminal_payload(repair_job_id)
    if payload is None:
        return None
    percent = payload.get("percent_complete")
    return {
        "publication_verified": _published_repair_verified(payload),
        "status": _bounded_code(payload.get("status")),
        "certification": _bounded_code(payload.get("certification")),
        "quality_gate": _bounded_code(payload.get("quality_gate")),
        "tests": _bounded_code(payload.get("tests")),
        "percent_complete": (
            percent if type(percent) is int and 0 <= percent <= 100 else None
        ),
        "production_touched": (
            payload.get("production_touched")
            if type(payload.get("production_touched")) is bool
            else None
        ),
    }



def _terminal_repair_certified(result: dict | None) -> bool:
    return bool(
        result
        and result.get("status") == "INTEGRATED"
        and result.get("certification") == "CERTIFIED"
        and result.get("quality_gate") == "PASS"
        and result.get("tests") == "PASS"
        and result.get("production_touched") is False
    )


def _published_repair_verified(repaired: dict) -> bool:
    """Apply the Knowledge Loop publication requirements to both reports and lessons."""
    return (
        _terminal_repair_certified(repaired)
        and repaired.get("work_completion") == "COMPLETE"
        and repaired.get("reconciliation_status") == "RECONCILED_CERTIFIED"
        and repaired.get("published_certification_verified") is True
        and all(isinstance(repaired.get(k), str) and re.fullmatch(r"[0-9a-f]{64}", repaired[k]) for k in (
            "attestation_sha256", "published_result_sha256",
        ))
    )


def verified_knowledge_lessons(state_root: Path, *, proposed_lesson: dict | None = None) -> list[dict]:
    """Return lessons backed by canonical terminal repair provenance."""
    from itertools import islice

    def records(directory: Path) -> list[dict]:
        if directory.is_symlink() or not directory.is_dir():
            return []
        paths = list(islice(directory.glob("*.json"), MAX_FILES + 1))
        if len(paths) > MAX_FILES:
            return []
        rows = []
        for path in paths:
            try:
                rows.append(_safe_file(path, directory))
            except (OSError, ValueError, TypeError):
                continue
        return rows

    def result(job_id: str):
        path = state_root / "results" / f"{job_id}.json"
        try:
            _safe_file(path, path.parent)
            return read_canonical_result(path, expected_job_id=job_id)
        except (OSError, ValueError, TypeError, OverflowError):
            return None

    incidents = {}
    for row in records(state_root / "maintenance" / "incidents"):
        source = row.get("source_job_id")
        repair = row.get("repair_job_id")
        signature = row.get("problem_signature")
        if (
            row.get("state") == "CERTIFIED"
            and row.get("production_touched") is False
            and all(isinstance(v, str) and SAFE_JOB_ID.fullmatch(v) for v in (source, repair))
            and source != repair
            and isinstance(signature, str) and signature
        ):
            incidents.setdefault((source, repair, signature.upper()), []).append(row)

    verified = []
    candidates = [proposed_lesson] if proposed_lesson is not None else records(state_root / "maintenance" / "knowledge_lessons")
    for lesson in candidates:
        if (
            lesson.get("schema") != "edarsahub.worker-knowledge-lesson.v1"
            or lesson.get("certification") != "CERTIFIED"
            or lesson.get("production_touched") is not False
        ):
            continue
        source, repair, signature = (lesson.get(k) for k in (
            "source_job_id", "certified_repair_job_id", "problem_signature",
        ))
        if not all(isinstance(v, str) and v for v in (source, repair, signature)):
            continue
        rows = incidents.get((source, repair, signature.upper()), [])
        if not rows:
            continue
        source_read = result(source)
        repair_read = result(repair)
        if not source_read or not repair_read or not source_read.terminal_result_valid or not repair_read.terminal_result_valid:
            continue
        failed = source_read.payload or {}
        repaired = repair_read.payload or {}
        if (
            failed.get("production_touched") is not False
            or failed.get("certification") != "NOT_CERTIFIED"
            or (failed.get("quality_gate") != "FAIL" and failed.get("tests") != "FAIL")
            or not _published_repair_verified(repaired)
        ):
            continue
        commit = repaired.get("certified_source_sha")
        if (
            not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or lesson.get("certified_commit_sha") != commit
        ):
            continue
        if any(
            row.get("repair_commit_sha") == commit
            and row.get("repair_result_sha256") == repair_read.result_sha256
            for row in rows
        ):
            verified.append(lesson)
    return verified


def count_verified_knowledge_lessons(state_root: Path) -> int:
    """Count unique, terminally verified repair links, not declarations."""
    return len({(row["source_job_id"], row["certified_repair_job_id"]) for row in verified_knowledge_lessons(state_root)})


def _superseded_linkage(reason: object) -> dict | None:
    if not isinstance(reason, str) or not reason.strip():
        return None
    value = reason.strip()
    successor_prefix = "SUPERSEDED_BY_CERTIFIED_SUCCESSOR:"
    incident_prefix = "SUPERSEDED_BY_CERTIFIED_INCIDENT:"

    candidate_prefix = "SUPERSEDED_BY_CANDIDATE_SUCCESSOR:"
    if value.startswith(candidate_prefix):
        candidate = value[len(candidate_prefix):]
        if not SAFE_JOB_ID.fullmatch(candidate):
            return {"reason_class": "INVALID_CANDIDATE"}
        terminal = _safe_result_summary(candidate)
        return {
            "reason_class": "CANDIDATE_SUCCESSOR",
            "candidate_fingerprint": _fingerprint(candidate),
            "candidate_published": bool(terminal and terminal["publication_verified"]
                                        and terminal["percent_complete"] == 100),
            "successor_certified": False,
        }
    if value in ("SUPERSEDED_BY_CURRENT_HEAD", "CERTIFIED_SUCCESSOR_RESULT"):
        return {"reason_class": "HEAD_ONLY" if value == "SUPERSEDED_BY_CURRENT_HEAD" else "LEGACY_NO_REFERENCE"}

    if value.startswith(successor_prefix):
        successor_job_id = value[len(successor_prefix):].strip()
        safe_job_id = (
            successor_job_id
            if SAFE_JOB_ID.fullmatch(successor_job_id)
            else None
        )
        result = _safe_result_summary(safe_job_id)
        return {
            "reason_class": "CERTIFIED_SUCCESSOR",
            "successor_job_fingerprint": (
                _fingerprint(safe_job_id)
                if safe_job_id
                else None
            ),
            "successor_result": result,
            "successor_certified": bool(
                result
                and result.get("certification") == "CERTIFIED"
                and result.get("quality_gate") == "PASS"
                and result.get("tests") == "PASS"
                and result.get("production_touched") is False
            ),
        }

    if value.startswith(incident_prefix):
        successor_incident_id = value[len(incident_prefix):].strip()
        return {
            "reason_class": "CERTIFIED_INCIDENT",
            "successor_incident_fingerprint": (
                _fingerprint(successor_incident_id)
                if successor_incident_id
                else None
            ),
        }

    return {
        "reason_class": "OTHER",
        "reason_fingerprint": _fingerprint(value),
    }


def _learned_registry_summary(
    *,
    files: list[Path],
    directory: Path,
    learned_capabilities: tuple,
) -> dict:
    rows: list[dict] = []
    for file in files:
        payload = _safe_file(file, directory)
        inner = payload.get("incident")
        incident = inner if isinstance(inner, dict) else payload
        incident_id = incident.get("incident_id") or payload.get("incident_id")
        if not isinstance(incident_id, str) or not incident_id:
            continue
        rows.append({
            "incident_id": incident_id,
            "problem_signature": (
                incident.get("problem_signature")
                or payload.get("problem_signature")
            ),
            "capability_code": (
                incident.get("capability_code")
                or payload.get("capability_code")
            ),
            "state": str(
                payload.get("state") or incident.get("state") or "UNKNOWN"
            ).upper(),
            "repair_job_id": (
                payload.get("repair_job_id") or incident.get("repair_job_id")
            ),
        })

    capabilities: list[dict] = []
    for capability in learned_capabilities:
        code = str(getattr(capability, "code", "") or "")
        problem_signature = str(
            getattr(capability, "problem_signature", "") or ""
        )
        learned_from = str(
            getattr(capability, "learned_from_incident", "") or ""
        )
        evidence = getattr(capability, "evidence", {}) or {}
        reuse_rows = [
            row
            for row in rows
            if row["incident_id"] != learned_from
            and (
                (code and row["capability_code"] == code)
                or (
                    problem_signature
                    and row["problem_signature"] == problem_signature
                )
            )
        ]
        # A matching signature is not evidence of certified repair reuse.
        certified_reuse_rows = [
            row for row in reuse_rows
            if row["capability_code"] == code
            and row["state"] == "CERTIFIED"
            and _terminal_repair_certified(
                _safe_result_summary(row["repair_job_id"])
            )
        ]
        source_job_id = evidence.get("source_job_id")
        repair_job_id = evidence.get("repair_job_id")
        capabilities.append({
            "code": _bounded_code(code),
            "problem_signature": (
                "SIG:" + _fingerprint(problem_signature)
                if problem_signature
                else None
            ),
            "learned_from_incident_fingerprint": (
                _fingerprint(learned_from)
                if learned_from
                else None
            ),
            "evidence_source_job_fingerprint": (
                _fingerprint(source_job_id)
                if isinstance(source_job_id, str) and source_job_id
                else None
            ),
            "evidence_repair_job_fingerprint": (
                _fingerprint(repair_job_id)
                if isinstance(repair_job_id, str) and repair_job_id
                else None
            ),
            "evidence_certified": (
                evidence.get("certified") is True
                and str(evidence.get("certification") or "").upper()
                == "CERTIFIED"
            ),
            "reusable": bool(
                getattr(capability, "reusable", False)
            ),
            "incident_pattern_count": len(
                tuple(getattr(capability, "incident_patterns", ()) or ())
            ),
            "registered_incident_count": len(
                tuple(getattr(capability, "incident_ids", ()) or ())
            ),
            "reuse_observed": bool(reuse_rows),
            "reuse_incident_count": len(reuse_rows),
            "reuse_certified_count": len(certified_reuse_rows),
            "reuse_certification_status": (
                "CERTIFIED_REPAIR_REUSE" if certified_reuse_rows
                else "HISTORICAL_MATCH_ONLY" if reuse_rows
                else "NOT_OBSERVED"
            ),
            "reuse_certified_incident_fingerprints": [
                _fingerprint(row["incident_id"])
                for row in certified_reuse_rows[:10]
            ],
            "reuse_incident_fingerprints": [
                _fingerprint(row["incident_id"])
                for row in reuse_rows[:10]
            ],
        })

    return {
        "count": len(capabilities),
        "reusable_count": sum(
            1 for item in capabilities if item["reusable"]
        ),
        "reuse_observed_count": sum(
            1 for item in capabilities if item["reuse_observed"]
        ),
        "capabilities": capabilities[:50],
        "raw_identifiers_exposed": False,
    }


def _focused_linkage(
    source_job_id: str,
    *,
    files: list[Path],
    directory: Path,
    learned_capabilities: tuple,
) -> dict:
    if not SAFE_JOB_ID.fullmatch(source_job_id):
        raise ValueError("G4_SOURCE_JOB_INVALID")

    rows: list[dict] = []
    by_incident: dict[str, dict] = {}
    for file in files:
        payload = _safe_file(file, directory)
        inner = payload.get("incident")
        incident = inner if isinstance(inner, dict) else payload
        incident_id = incident.get("incident_id") or payload.get("incident_id")
        if not isinstance(incident_id, str) or not incident_id:
            continue
        row = {
            "incident_id": incident_id,
            "source_job_id": (
                incident.get("source_job_id")
                or payload.get("source_job_id")
            ),
            "state": str(
                payload.get("state")
                or incident.get("state")
                or "UNKNOWN"
            ).upper(),
            "problem_signature": (
                incident.get("problem_signature")
                or payload.get("problem_signature")
            ),
            "capability_code": (
                incident.get("capability_code")
                or payload.get("capability_code")
            ),
            "repair_job_id": (
                payload.get("repair_job_id")
                or incident.get("repair_job_id")
            ),
            "superseded_reason": (
                payload.get("superseded_reason")
                or incident.get("superseded_reason")
            ),
        }
        rows.append(row)
        by_incident[incident_id] = row

    selected_ids = {
        row["incident_id"]
        for row in rows
        if row["source_job_id"] == source_job_id
    }
    for capability in learned_capabilities:
        evidence = getattr(capability, "evidence", {}) or {}
        learned_from = str(
            getattr(capability, "learned_from_incident", "") or ""
        )
        if evidence.get("source_job_id") == source_job_id and learned_from:
            selected_ids.add(learned_from)

    known_codes = set(planner.registered_capabilities()) | {
        str(getattr(capability, "code", "") or "")
        for capability in learned_capabilities
    }
    matches: list[dict] = []
    for incident_id in sorted(selected_ids):
        row = by_incident.get(incident_id)
        if row is None:
            continue

        capability_rows = []
        effective_repair_job_id = row["repair_job_id"]
        for capability in learned_capabilities:
            learned_from_match = (
                getattr(capability, "learned_from_incident", None)
                == incident_id
            )
            incident_ids = tuple(
                getattr(capability, "incident_ids", ()) or ()
            )
            if not learned_from_match and incident_id not in incident_ids:
                continue

            evidence = getattr(capability, "evidence", {}) or {}
            if not effective_repair_job_id:
                candidate_repair = evidence.get("repair_job_id")
                if (
                    isinstance(candidate_repair, str)
                    and SAFE_JOB_ID.fullmatch(candidate_repair)
                ):
                    effective_repair_job_id = candidate_repair

            code = str(getattr(capability, "code", "") or "")
            problem_signature = str(
                getattr(capability, "problem_signature", "") or ""
            )
            reuse_rows = [
                other
                for other in rows
                if other["incident_id"] != incident_id
                and (
                    other["capability_code"] == code
                    or (
                        problem_signature
                        and other["problem_signature"] == problem_signature
                    )
                )
            ]
            capability_rows.append({
                "code": _bounded_code(code),
                "learned_from_incident_match": learned_from_match,
                "evidence_source_job_match": (
                    evidence.get("source_job_id") == source_job_id
                ),
                "evidence_repair_job_match": (
                    isinstance(effective_repair_job_id, str)
                    and evidence.get("repair_job_id")
                    == effective_repair_job_id
                ),
                "evidence_certified": (
                    evidence.get("certified") is True
                    and str(evidence.get("certification") or "").upper()
                    == "CERTIFIED"
                ),
                "reusable": bool(getattr(capability, "reusable", False)),
                "reuse_observed": bool(reuse_rows),
                "reuse_incident_count": len(reuse_rows),
                "reuse_incident_fingerprints": [
                    _fingerprint(other["incident_id"])
                    for other in reuse_rows[:10]
                ],
            })

        repair_summary = _safe_result_summary(effective_repair_job_id)
        supersession = _superseded_linkage(
            row.get("superseded_reason")
        )
        signature = row["problem_signature"]
        capability_code = row["capability_code"]
        matches.append({
            "incident_fingerprint": _fingerprint(incident_id),
            "state": _bounded_code(row["state"]),
            "signature": (
                "SIG:" + _fingerprint(signature)
                if isinstance(signature, str) and signature
                else None
            ),
            "capability": (
                _bounded_code(capability_code)
                if isinstance(capability_code, str) and capability_code
                else None
            ),
            "capability_registered": (
                isinstance(capability_code, str)
                and capability_code in known_codes
            ),
            "repair_job_fingerprint": (
                _fingerprint(effective_repair_job_id)
                if isinstance(effective_repair_job_id, str)
                and effective_repair_job_id
                else None
            ),
            "repair_result": repair_summary,
            "supersession": supersession,
            "certified_successor_observed": bool(
                supersession
                and supersession.get("reason_class")
                == "CERTIFIED_SUCCESSOR"
                and supersession.get("successor_certified") is True
            ),
            "learned_capabilities": capability_rows,
            "linkage_certified": bool(
                repair_summary
                and repair_summary.get("certification") == "CERTIFIED"
                and repair_summary.get("quality_gate") == "PASS"
                and repair_summary.get("tests") == "PASS"
                and repair_summary.get("production_touched") is False
                and any(
                    item["learned_from_incident_match"]
                    and item["evidence_source_job_match"]
                    and item["evidence_certified"]
                    and item["evidence_repair_job_match"]
                    for item in capability_rows
                )
            ),
        })

    registry_only_links: list[dict] = []
    for capability in learned_capabilities:
        evidence = getattr(capability, "evidence", {}) or {}
        if evidence.get("source_job_id") != source_job_id:
            continue
        incident_id = getattr(capability, "learned_from_incident", None)
        if not isinstance(incident_id, str) or not incident_id:
            continue
        if incident_id in by_incident:
            continue
        repair_job_id = evidence.get("repair_job_id")
        result = _safe_result_summary(repair_job_id)
        registry_only_links.append({
            "capability": _bounded_code(str(getattr(capability, "code", "") or "")),
            "incident_fingerprint": _fingerprint(incident_id),
            "repair_job_fingerprint": (
                _fingerprint(repair_job_id)
                if isinstance(repair_job_id, str)
                and SAFE_JOB_ID.fullmatch(repair_job_id)
                else None
            ),
            "registry_claims_certified": (
                evidence.get("certified") is True
                and str(evidence.get("certification") or "").upper() == "CERTIFIED"
            ),
            "repair_result": result,
            "repair_terminal_certified": _terminal_repair_certified(result),
            "linkage_certified": False,
            "linkage_status": "INCIDENT_NOT_IN_ACTIVE_INDEX",
        })

    return {
        "source_job_fingerprint": _fingerprint(source_job_id),
        "match_count": len(matches),
        "matches": matches,
        "registry_only_links": registry_only_links[:50],
        "lookup_status": (
            "PARTIAL_INCIDENT_INDEX" if matches and registry_only_links
            else "INCIDENT_LINKS_FOUND" if matches
            else "REGISTRY_REFERENCE_NOT_INDEXED" if registry_only_links
            else "NO_MATCH_IN_ACTIVE_INDEX"
        ),
        "raw_identifiers_exposed": False,
    }


def _history_pairs(job_id: str) -> list[tuple[str, str]] | None:
    """Read the original pairs only from a complete certified maintenance report."""
    result = _safe_terminal_payload(job_id)
    if not result or (
        result.get("status") != "READ_ONLY_COMPLETE"
        or result.get("certification") != "CERTIFIED_READ_ONLY"
        or result.get("quality_gate") != "PASS" or result.get("tests") != "PASS"
        or result.get("percent_complete") != 100 or result.get("production_touched") is not False
        or result.get("files_changed") != [] or result.get("blockers") != []
    ):
        return None
    checks = result.get("checks")
    if not isinstance(checks, list):
        return None
    reports = [
        c.get("maintenance_history_evidence") for c in checks
        if isinstance(c, dict) and c.get("type") == "worker_maintenance_history_readonly"
        and c.get("status") == "PASS"
    ]
    if len(reports) != 1 or not isinstance(reports[0], dict):
        return None
    history = reports[0]
    sample = history.get("pending_sample")
    if (
        history.get("schema") != "edarsahub.worker-maintenance-history-readonly.v1"
        or history.get("status") != "PASS" or history.get("production_allowed") is not False
        or not isinstance(sample, list) or not 1 <= len(sample) <= 50
        or type(history.get("pending_total")) is not int or len(sample) != history["pending_total"]
    ):
        return None
    pairs = []
    for item in sample:
        if not isinstance(item, dict) or item.get("state") not in ("REPAIR_REQUIRED", "REJECTED"):
            return None
        key = item.get("incident_fingerprint"), item.get("source_job_fingerprint")
        if not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{20}", v) for v in key):
            return None
        pairs.append(key)
    if len({i for i, _ in pairs}) != len(pairs) or len({s for _, s in pairs}) != len(pairs):
        return None
    return pairs


def _failure_evidence(result, paths, learned, automation):
    """Closed labels only. Classification describes the observed failure, never authority to run."""
    from tools.mirror_sync.worker_repair_auto_loop import classify_failure_taxonomy

    status = result.get("status")
    if status not in ("GIT_LOCK_BUSY", "GIT_TESTS_FAILED", "GIT_SCOPE_VIOLATION",
                      "GIT_DIVERGENCE_BLOCKED", "GIT_PUSH_FAILED", "BLOCKED", "REJECTED",
                      "FAILED", "CONCURRENT_SCOPE_CONFLICT", "REMOTE_MOVED_RETRY_REQUIRED"):
        status = "OTHER"
    raw = result.get("blockers")
    blockers = sorted({x.strip().upper() for x in raw if isinstance(x, str) and x.strip()}) if isinstance(raw, list) else []
    error = result.get("error_code")
    failure = classify_failure_taxonomy(status=status, blockers=blockers,
                                        error_code=error if isinstance(error, str) else "")
    allowed = ("CHECK_FAILED", "GIT_LOCK_BUSY", "GIT_TESTS_FAILED", "GIT_DIVERGENCE_BLOCKED",
               "GIT_SCOPE_VIOLATION", "GIT_PUSH_FAILED", "CONCURRENT_SCOPE_CONFLICT",
               "AGENT_GUARD_CLAIM_FAILED", "AGENT_GUARD_RELEASE_FAILED", "DISPATCHER_EXCEPTION",
               "PRE_EXECUTE_AUTHORIZATION_DENIED", "PRE_INTEGRATE_AUTHORIZATION_DENIED",
               "CONCURRENT_REPLAY_EXHAUSTED", "GIT_WRITER_LOCK_RELEASE_FAILED",
               "PROCESSING_STALE_DURING_LONG_RUNNING_CHECK_WITHOUT_SLOT_HEARTBEAT",
               "PROCESSING_STALE_AFTER_SINGLE_REQUEUE",
               "GIT_PUSH_FAILED:PRE_PUSH_OWN_CLAIM_RELEASE_FAILED",
               "GIT_DIVERGENCE_BLOCKED:BASE_NO_LONGER_REMOTE_TIP",
               "GIT_DIVERGENCE_BLOCKED:CANDIDATE_NOT_FAST_FORWARD",
               "GIT_SCOPE_VIOLATION:REPOSITORY_ARTIFACT_GUARD_FAILED")
    labels = sorted({tag for tag in allowed if any(b == tag or b.startswith(tag + ":") for b in blockers)})
    checks = result.get("checks")
    failed, errors = set(), set()
    for check in checks if isinstance(checks, list) else ():
        if not isinstance(check, dict) or check.get("status") != "FAIL":
            continue
        kind = check.get("type")
        failed.add(kind if kind in ("pytest", "py_compile", "git_diff_check", "frontend_build",
                                    "sql_readonly_audit", "repository_contract_audit",
                                    "worker_maintenance_history_readonly") else "other")
        output = check.get("output")
        if isinstance(output, str):
            errors.update(re.findall(
                r"(?m)^(?:E +)?(AssertionError|ImportError|ModuleNotFoundError|SyntaxError|TypeError|"
                r"AttributeError|KeyError|PermissionError|FileNotFoundError|ValueError|TimeoutError|"
                r"RuntimeError|IndentationError|NameError)(?=:|$)", output[-12000:]))
    for blocker in blockers:
        if blocker.startswith("DISPATCHER_EXCEPTION:"):
            code = blocker.split(":", 2)[1]
            if code in ("VALUEERROR", "RUNTIMEERROR", "OSERROR", "TIMEOUTEXPIRED", "GITGUARDERROR",
                        "PERMISSIONERROR", "KEYERROR", "TYPEERROR", "FILENOTFOUNDERROR"):
                errors.add(code)
    matches = [c for c in learned if c.reusable and
               str((c.evidence or {}).get("blocker_signature") or "").strip().upper() in blockers]
    matches = registry._filter_superseded_capabilities(matches) if matches else []
    key = ("CAPABILITY", matches[0].code) if len(matches) == 1 else ("BLOCKERS", blockers)
    scope = sorted({v.strip() for v in paths if isinstance(v, str) and v.strip()}) if isinstance(paths, list) else []
    boundary = "NOT_EVALUATED"
    if automation is not None:
        from tools.mirror_sync.worker_control_plane import automatic_repair_result_is_eligible
        _, boundary = automatic_repair_result_is_eligible(result, automation)
    if status == "BLOCKED" and "PROCESSING_STALE_AFTER_SINGLE_REQUEUE" in labels:
        # A missing snapshot is not proof of lost ownership or a missing heartbeat.
        count = result.get("_worker_stale_requeue_count")
        details = {
            "requeue_count_evidence": ("ONE" if type(count) is int and count == 1 else
                                       "ABSENT" if count is None else "INCONSISTENT"),
            "slot_recovery_recorded": isinstance(result.get("slot_recovery"), dict),
            "timing_evidence": "UNAVAILABLE",
        }
        from tools.mirror_sync import worker_control_plane as control
        start = control._parse_canonical_utc(result.get("started_at_utc"))
        end = control._parse_canonical_utc(result.get("completed_at_utc"))
        if start and end:
            details["timing_evidence"] = "ORDERED" if end >= start else "INCONSISTENT"
            if end >= start:
                details["elapsed_seconds"] = int((end - start).total_seconds())
    else:
        details = {}
    return {
        **details,
        **_execution_context(result, status, checks, include_trace_gap=True),
        "status": status, "classification": failure["failure_class"], "category": failure["category"],
        "blocker_codes": labels[:5], "failed_checks": sorted(failed), "exception_types": sorted(errors)[:5],
        "automation_boundary": boundary, "capability_matches": len(matches),
        "group_hint": (_fingerprint(json.dumps([status, key, scope], sort_keys=True))
                       if scope and (blockers or matches) and len(matches) <= 1 else None),
    }


def _reported_keyerror(checks):
    """Match just one pytest failure to a closed contract field. Never export test output."""
    failed = [x.get("output") for x in checks if isinstance(x, dict)
              and x.get("status") == "FAIL" and x.get("type") == "pytest"]
    if len(failed) != 1 or not isinstance(failed[0], str):
        return {}
    output = failed[0][-12000:]
    lines = re.findall(r"(?m)^(?:E +)?KeyError: (.*)$", output)
    if not lines:
        return {}
    hint = {"pytest_binding": "UNRESOLVED"}
    if len(lines) != 1 or len(output) >= 12000 or len(re.findall(r"(?m)^FAILED ", output)) != 1:
        return hint
    match = re.fullmatch(r"'([a-z][a-z0-9_]{0,63})'", lines[0])
    fields = {
        "schema", "ok", "status", "certification", "quality_gate", "blockers", "tests",
        "production_touched", "production_allowed", "percent_complete", "files_changed", "job_id",
        "source_job_id", "repair_job_id", "mode", "slot_id", "slot_class", "state", "owner_pid",
        "checks", "result", "error_code", "capability", "capability_code", "incident_id",
        "evidence", "summary", "paths", "details", "data", "code", "reason", "success",
    }
    if not match or match[1] not in fields:
        return hint
    field = match[1]
    frame = re.findall(r"(?m)^(?:backend/)?tests/(test_[a-zA-Z0-9_]{1,160}\.py):([1-9][0-9]{0,5}): KeyError$", output)
    node = re.findall(r"(?m)^FAILED (?:backend/)?tests/(test_[a-zA-Z0-9_]{1,160}\.py)::"
                      r"(?:[A-Za-z_]\w*::)?(test_[a-zA-Z0-9_]{1,180})(?:\[[^\n]*\])?(?: - .*)?$", output)
    if len(node) != 1:
        return hint
    if not frame and node[0][0].startswith("test_worker_"):
        # pytest also reports a single named frame. Only report a closed field, never an exception value.
        names = re.findall(r"(?m)^(?:backend/)?tests/(test_worker_[a-zA-Z0-9_]{1,153}\.py):"
                           r"([1-9][0-9]{0,5}): in (test_[a-zA-Z0-9_]{1,180})$", output)
        if len(names) == 1 and names[0][0] == node[0][0] and names[0][2] == node[0][1]:
            frame = [(names[0][0], names[0][1])]
    if len(frame) != 1 or frame[0][0] != node[0][0]:
        return hint
    hint.update({"pytest_binding": "SINGLE_TRACE_ONLY", "reported_contract_field": field})
    # A traceback is a diagnostic clue, never a certification or a repair instruction.
    return hint


def _current_worker_test(checks, *, archived_job=None):
    """Cross-check one unambiguous trace against current test code, never execute it."""
    import ast

    failed = [c.get("output") for c in checks if isinstance(c, dict)
              and c.get("type") == "pytest" and c.get("status") == "FAIL"]
    if len(failed) != 1 or not isinstance(failed[0], str):
        return {}
    output = failed[0]
    if len(output) >= 12000:
        return {"trace_scope": "POSSIBLY_TRUNCATED"}
    if (len(re.findall(r"(?m)^FAILED ", output)) != 1
            or len(re.findall(r"(?m)^(?:E +)?KeyError:", output)) != 1):
        return {"trace_scope": "AMBIGUOUS_OR_INCOMPLETE"}
    nodes = re.findall(r"(?m)^FAILED (?:backend/)?tests/(test_worker_[a-z0-9_]{1,120}\.py)::"
                       r"(?:[A-Za-z_]\w*::)?(test_[a-z0-9_]{1,160})(?:\[[^\n]*\])?(?: - .*)?$", output)
    if len(nodes) != 1:
        return {"trace_scope": "OUTSIDE_WORKER_TEST_CONTRACT"}
    filename, name = nodes[0]
    frames = re.findall(r"(?m)^(?:backend/)?tests/" + re.escape(filename)
                        + r":([1-9]\d{0,5}): (?:in " + re.escape(name) + r"|KeyError)$", output)
    if len(set(frames)) != 1:
        return {"trace_scope": "NO_UNIQUE_FRAME"}
    if archived_job is not None:
        # Look only for syntax in a proposed change to the very same test file, never run the patch.
        actions = archived_job.get("actions")
        if not isinstance(actions, list) or len(actions) > 64:
            return {"trace_change": "ACTIONS_UNAVAILABLE"}
        matched = [a for a in actions if isinstance(a, dict)
                   and a.get("path") in ("backend/tests/" + filename, "tests/" + filename)]
        if len(matched) != 1:
            return {"trace_change": "MULTIPLE_ACTIONS" if matched else "NO_DIRECT_PATH"}
        texts = [matched[0][k] for k in ("content", "replacement", "new_text", "text")
                 if isinstance(matched[0].get(k), str)]
        if len(texts) != 1 or len(texts[0]) > MAX_BYTES:
            return {"trace_change": "BODY_UNCONFIRMED"}
        symbol = re.search(r"(?m)^[ \t]*(?:async[ \t]+)?def[ \t]+" + re.escape(name) + r"[ \t]*\(", texts[0])
        return {"trace_change": "DEFINITION_TEXT_IN_PROPOSAL" if symbol else "NO_DEFINITION_TEXT"}
    line = int(frames[0])
    folder = ROOT / "backend" / "tests"
    path = folder / filename
    unknown = {"trace_scope": "SOURCE_UNCONFIRMED"}
    try:
        if folder.parent.is_symlink() or folder.is_symlink() or path.is_symlink():
            return unknown
        if not path.exists():
            return {"trace_scope": "TEST_FILE_ABSENT"}
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return unknown
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError, RecursionError):
        return {"trace_scope": "TEST_SOURCE_UNREADABLE"}
    tests = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and n.name == name]
    if not tests:
        return {"trace_scope": "SYMBOL_ABSENT"}
    if len(tests) != 1:
        return {"trace_scope": "AMBIGUOUS_SYMBOL"}
    if not tests[0].lineno <= line <= tests[0].end_lineno:
        return {"trace_scope": "TEST_LINE_DRIFT", "historical_line": line,
                "current_first_line": tests[0].lineno, "current_last_line": tests[0].end_lineno}
    # Only a repository symbol and a coordinate. No exception value, arguments or job IDs.
    return {"trace_scope": "CURRENT_TEST_ONLY", "test_module": path.stem,
            "test_symbol": tests[0].name, "test_line": line}


def _execution_context(result, status, checks, *, include_trace_gap=False):
    context = {}
    slot = result.get("slot_class")
    if slot in ("READ_ONLY", "MUTATION"):
        context["slot_class"] = slot
    if status == "GIT_TESTS_FAILED" and isinstance(checks, list):
        context.update(_reported_keyerror(checks))
        if context.get("pytest_binding") == "UNRESOLVED":
            trace = _current_worker_test(checks)
            if include_trace_gap or trace.get("trace_scope") == "CURRENT_TEST_ONLY":
                context.update(trace)
    if status != "GIT_LOCK_BUSY":
        return context
    evidence = result.get("git_guard_error")
    if not isinstance(evidence, dict):
        return context
    owner = evidence.get("lock_owner")
    reason = evidence.get("reason")
    if reason in ("LOCK_OWNERSHIP_MISMATCH", "LOCK_DIRECTORY_MISSING",
                  "LOCAL_AHEAD_RECOVERY_REQUIRES_OWNED_WRITER_LOCK", "FAST_FORWARD_REQUIRES_OWNED_WRITER_LOCK"):
        context["writer_conflict"] = "OWNERSHIP_LOST"
    elif reason == "LOCK_CHANGED":
        context["writer_conflict"] = "LOCK_CHANGED"
    elif isinstance(owner, dict) and not reason:
        live = evidence.get("owner_pid_alive")
        context["writer_conflict"] = "LIVE_WRITER" if live is True else "OWNER_UNCONFIRMED"
        role = owner.get("owner")
        if role in ("universal-worker", "worker-control-plane"):
            context["writer_role"] = role
    elif set(evidence) == {"lock_dir"}:
        context["writer_conflict"] = "DIRECTORY_EXISTS"
    return context


def _prior_evidence(incident_id, source, signature, archive, learned, lessons):
    """Check explicit references and deterministic attempt slots without creating or replaying jobs."""
    root = RESULTS_DIR.parent
    if root.is_symlink() or (root / "maintenance").is_symlink():
        return {"candidate_count": None, "sources": ["UNSAFE"]}
    found = {}
    def add(job, label):
        if isinstance(job, str) and SAFE_JOB_ID.fullmatch(job) and job != source:
            found.setdefault(job, set()).add(label)

    if isinstance(archive, list):
        for row in archive:
            if isinstance(row, dict):
                add(row.get("job_id"), "REJECTED" if row.get("terminal_state") == "REJECTED" else "ARCHIVE")
    for cap in learned:
        evidence = cap.evidence or {}
        if cap.learned_from_incident == incident_id and evidence.get("source_job_id") == source:
            add(evidence.get("repair_job_id"), "REGISTRY")
    for lesson in lessons:
        if lesson.get("source_job_id") == source:
            same = isinstance(signature, str) and signature and str(lesson.get("problem_signature")).upper() == signature.upper()
            add(lesson.get("certified_repair_job_id"), "LESSON" if same else "SOURCE_ONLY")

    for attempt in range(1, maintenance.MAX_REPAIR_ATTEMPTS + 1):
        job = planner.deterministic_repair_job_id(incident_id, attempt)
        for folder in ("drafts", "pending", "processing", "done", "rejected", "results", "maintenance/repair_specs"):
            directory = root / folder
            path = directory / (job + ".json")
            if directory.is_symlink() or path.is_symlink():
                add(job, "UNSAFE")
            elif path.is_file():
                add(job, directory.name.upper())

    evidence = {"candidate_count": len(found), "sources": sorted(set().union(*found.values()))}
    if len(found) == 1:
        job = next(iter(found))
        evidence["candidate_fingerprint"] = _fingerprint(job)
        terminal = None if "UNSAFE" in found[job] else _safe_result_summary(job)
        evidence["published_terminal"] = bool(terminal and terminal["publication_verified"]
                                               and terminal["percent_complete"] == 100)
    return evidence


def _recent_published_scopes(reverse=None):
    """Bounded diagnostic window. Never infer a link from an overlapping change."""
    from itertools import islice
    from tools.mirror_sync import worker_control_plane as control

    if RESULTS_DIR.is_symlink() or RESULTS_DIR.parent.is_symlink() or not RESULTS_DIR.is_dir():
        return None
    files = list(islice(RESULTS_DIR.glob("*.json"), MAX_FILES + 1))
    if len(files) > MAX_FILES:
        return None
    ranked = []
    for path in files:
        if not SAFE_JOB_ID.fullmatch(path.stem) or path.is_symlink():
            continue
        try:
            stat = path.stat()
            if path.is_file() and stat.st_size <= MAX_BYTES:
                ranked.append((stat.st_mtime_ns, path.stem, stat.st_size))
        except OSError:
            continue
    remaining = 16 * MAX_BYTES
    scopes = []
    for _, job_id, size in sorted(ranked, reverse=True)[:64]:
        if size > remaining:
            break
        remaining -= size
        try:
            row = _safe_terminal_payload(job_id)
        except OSError:
            continue
        if (not row or not _published_repair_verified(row) or row.get("percent_complete") != 100
                or row.get("blockers") != [] or not control.automatic_repair_result_is_certified_successor(row)):
            continue
        if reverse is not None and row.get("job_id") == job_id and row.get("production_touched") is False:
            incident, source = row.get("incident_id"), row.get("source_job_id")
            if (isinstance(incident, str) and incident and isinstance(source, str)
                    and SAFE_JOB_ID.fullmatch(source) and source != job_id):
                pair = (_fingerprint(incident), _fingerprint(source))
                if pair in reverse:
                    reverse[pair].add(_fingerprint(job_id))
        paths = row.get("files_changed")
        completed = control._parse_canonical_utc(row.get("completed_at_utc"))
        if completed and isinstance(paths, list) and paths and all(isinstance(p, str) and p for p in paths):
            scopes.append((_fingerprint(job_id), completed, frozenset(paths)))
    return scopes


def _legacy_scope_hint(original, paths, scopes):
    from tools.mirror_sync import worker_control_plane as control

    completed = control._parse_canonical_utc(original.get("completed_at_utc"))
    if (not completed or scopes is None or not isinstance(paths, list) or not paths
            or not all(isinstance(p, str) and p for p in paths)):
        return {"scope_search": "UNAVAILABLE"}
    hits = {fingerprint for fingerprint, when, changed in scopes
            if when > completed and set(paths).issubset(changed)}
    result = {"scope_search": "RECENT_SCOPE_AND_TIME_ONLY", "scope_hits_in_window": len(hits)}
    if len(hits) == 1:
        result["scope_candidate_fingerprint"] = next(iter(hits))
    return result


def _mark_shared_candidates(links):
    def fingerprints(item):
        return {item[key] for key in ("successor_job_fingerprint", "scope_candidate_fingerprint",
                                      "selected_candidate_fingerprint") if item.get(key)}
    refs = Counter(fp for item in links for fp in fingerprints(item))
    for item in links:
        if any(refs[fp] > 1 for fp in fingerprints(item)):
            item["shared_candidate"] = True
            if item.get("successor_job_fingerprint"):
                item["successor_terminal_certified"] = False
                item["gap"] = "SHARED_SUCCESSOR_REQUIRES_INDIVIDUAL_EVIDENCE"


def _explicit_successor(reason):
    prefix = "SUPERSEDED_BY_CERTIFIED_SUCCESSOR:"
    if isinstance(reason, str) and reason.startswith(prefix):
        job = reason[len(prefix):]
        if SAFE_JOB_ID.fullmatch(job):
            return job
    return None


def _published_chain(original, source, incident, repair, successor, source_refs, repair_refs, successor_refs):
    """Read-only projection. Require the entire chain, including explicit reverse links."""
    from tools.mirror_sync import worker_control_plane as control

    if (not isinstance(repair, str) or not SAFE_JOB_ID.fullmatch(repair) or not successor
            or original.get("job_id") != source or original.get("incident_id", incident) != incident
            or original.get("production_touched") is not False
            or original.get("certification") != "NOT_CERTIFIED"
            or "FAIL" not in (original.get("quality_gate"), original.get("tests"))):
        return {}
    origin, fix, follow = map(_fingerprint, (source, repair, successor))
    if (len({origin, fix, follow}) != 3
            or source_refs.get(origin) != 1 or repair_refs.get(fix) != 1 or successor_refs.get(follow) != 1
            or source_refs.get(fix) or source_refs.get(follow) or repair_refs.get(follow)
            or successor_refs.get(fix) or repair_refs.get(origin) or successor_refs.get(origin)):
        return {}
    repaired = _safe_terminal_payload(repair)
    later = _safe_terminal_payload(successor)
    for job, row in ((repair, repaired), (successor, later)):
        if (not row or row.get("job_id") != job or row.get("source_job_id") != source
                or row.get("incident_id") != incident or row.get("production_touched") is not False
                or row.get("quality_gate") != "PASS" or row.get("tests") != "PASS"
                or row.get("status") != "INTEGRATED" or row.get("certification") != "CERTIFIED"
                or row.get("blockers") != [] or row.get("percent_complete") != 100
                or not _published_repair_verified(row)):
            return {}
    if (later.get("repair_job_id") != repair
            or repaired.get("repair_job_id", repair) != repair
            or repaired.get("successor_job_id", successor) != successor
            or not control.automatic_repair_result_is_certified_successor(later)):
        return {}
    times = [control._parse_canonical_utc(r.get("completed_at_utc")) for r in (original, repaired, later)]
    if not all(times) or not times[0] < times[1] < times[2]:
        return {}
    return {"gap": "NONE", "repair_job_fingerprint": fix, "successor_job_fingerprint": follow,
            "repair_terminal_certified": True, "successor_terminal_certified": True}


def _archived_source_evidence(source, original):
    """Inspect only the verified original request. Never execute or promote archived jobs."""
    if (not isinstance(source, str) or not SAFE_JOB_ID.fullmatch(source)
            or original.get("job_id") != source or original.get("production_touched") is not False
            or original.get("certification") != "NOT_CERTIFIED"
            or "FAIL" not in (original.get("quality_gate"), original.get("tests"))):
        return {"archive_status": "SOURCE_UNVERIFIED"}
    from tools.mirror_sync import worker_control_plane as control

    root = RESULTS_DIR.parent
    unsafe = {"archive_status": "ARCHIVE_UNSAFE"}
    try:
        if root.is_symlink() or RESULTS_DIR.is_symlink():
            return unsafe
        found = []
        for name in ("done", "rejected"):
            folder = root / name
            path = folder / (source + ".json")
            if folder.is_symlink() or path.is_symlink():
                return unsafe
            if path.is_file():
                found.append((name, path))
        if len(found) != 1:
            return {"archive_status": "MULTIPLE_RECORDS" if found else "NOT_IN_DONE_OR_REJECTED"}
        name, path = found[0]
        envelope = _safe_file(path, root / name)
    except (OSError, ValueError, RecursionError):
        return unsafe

    job = envelope.get("job", envelope)
    if (not isinstance(job, dict) or job.get("job_id") != source
            or envelope.get("job_id", source) != source):
        return {"archive_status": "JOB_BINDING_MISMATCH"}
    if (job.get("production_allowed", envelope.get("production_allowed")) is not False
            or any(row.get("production_allowed", False) is not False
                   or row.get("production_touched", False) is not False
                   or row.get("target_branch", control.DEV_BRANCH) != control.DEV_BRANCH
                   for row in (envelope, job))):
        return {"archive_status": "SCOPE_UNVERIFIED"}

    info = {"archive_status": "MATCHED", "archive_location": name.upper()}
    if original.get("status") == "GIT_TESTS_FAILED" and isinstance(original.get("checks"), list):
        hint = _current_worker_test(original["checks"], archived_job=job)
        if "trace_change" in hint:
            info["trace_change"] = hint["trace_change"]
    if original.get("status") == "BLOCKED":
        key = "_worker_stale_requeue_count"
        seen = [r[key] for r in (envelope, job) if key in r]
        if not seen:
            info["archive_requeue"] = "ABSENT"
        elif any(type(n) is not int or n < 0 for n in seen) or len(set(seen)) != 1:
            info["archive_requeue"] = "INVALID_OR_CONFLICTING"
        elif key in original and (type(original[key]) is not int or original[key] != seen[0]):
            info["archive_requeue"] = "RESULT_CONFLICT"
        else:
            info["archive_requeue"] = "ONE" if seen[0] == 1 else "OTHER_COUNT"
    # A reference on a request cannot substitute for a published result.
    for key, label in (("repair_job_id", "archive_repair_ref"), ("successor_job_id", "archive_successor_ref")):
        refs = [r[key] for r in (envelope, job) if r.get(key) is not None]
        if refs:
            if all(isinstance(x, str) and SAFE_JOB_ID.fullmatch(x) and x != source for x in refs) and len(set(refs)) == 1:
                info[label] = _fingerprint(refs[0])
            else:
                info[label + "_invalid"] = True
    return info


def _requeue_audit(source, original, budget):
    """Look up only this exact terminal failure in the Control Plane log within a shared byte cap."""
    from tools.mirror_sync import worker_control_plane as control

    root = RESULTS_DIR.parent
    log = control.AUDIT
    unavailable = {"processing_audit": "UNAVAILABLE"}
    if (not isinstance(source, str) or not SAFE_JOB_ID.fullmatch(source)
            or original.get("job_id") != source or original.get("production_touched") is not False
            or original.get("certification") != "NOT_CERTIFIED" or original.get("status") != "BLOCKED"
            or log.parent != root or root.is_symlink() or log.is_symlink() or not log.is_file()):
        return unavailable
    name = source + ".json"
    key = name.encode("ascii")
    events = {"STALE_PROCESSING_REQUEUED": [], "STALE_PROCESSING_TERMINATED": []}
    deferred = before_requeue = between_events = 0
    try:
        size = log.stat().st_size
        take = min(size, budget["remaining"])
        if take <= 0:
            return unavailable
        budget["remaining"] -= take
        tail = size > take
        with log.open("rb") as stream:
            stream.seek(size - take)
            if tail:
                stream.readline(take)
            while stream.tell() < size:
                raw = stream.readline(min(MAX_BYTES + 1, size - stream.tell()))
                if not raw or len(raw) > MAX_BYTES or not raw.endswith(b"\n"):
                    return {"processing_audit": "INCOMPLETE"}
                if key not in raw or b"STALE_PROCESSING_" not in raw:
                    continue
                row = json.loads(raw)
                if not isinstance(row, dict) or row.get("job_file") != name:
                    continue
                event = row.get("event")
                if not isinstance(event, str) or row.get("production_touched") is not False:
                    return {"processing_audit": "UNVERIFIED"}
                if event == "STALE_PROCESSING_DEFERRED_ACTIVE_OWNERSHIP":
                    deferred += 1
                    if not events["STALE_PROCESSING_REQUEUED"]:
                        before_requeue += 1
                    elif not events["STALE_PROCESSING_TERMINATED"]:
                        between_events += 1
                if event not in events:
                    continue
                at = control._parse_canonical_utc(row.get("at_utc"))
                age = row.get("age_seconds")
                if (not at or type(age) is not int or age < 0 or events[event]
                        or (event == "STALE_PROCESSING_REQUEUED" and
                            (type(row.get("retry_count")) is not int or row["retry_count"] != 1))):
                    return {"processing_audit": "AMBIGUOUS_OR_INVALID"}
                events[event].append((at, age))
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return unavailable

    start, end = events.values()
    out = {"processing_audit": "TAIL" if tail else "FILE_SNAPSHOT", "deferred_events": deferred,
           "requeue_observed": bool(start), "termination_observed": bool(end)}
    terminal = control._parse_canonical_utc(original.get("completed_at_utc"))
    if end and (not terminal or not 0 <= (end[0][0] - terminal).total_seconds() <= 60):
        return {"processing_audit": "TERMINAL_TIME_UNCONFIRMED"}
    if start and terminal and start[0][0] > terminal:
        return {"processing_audit": "TIME_CONFLICT"}
    if end:
        out["terminal_file_age_seconds"] = end[0][1]
    if start and end:
        out["deferrals_before_requeue_record"] = before_requeue
        out["deferrals_between_records"] = between_events
        out["first_file_age_seconds"] = start[0][1]
        out["seconds_between_events"] = int((end[0][0] - start[0][0]).total_seconds())
    return out


def _exact_history_references(targets):
    """Find explicit reverse links beyond the latest 64 results. Never promote candidates."""
    from itertools import islice
    from tools.mirror_sync import worker_control_plane as control

    if not targets:
        return
    for item in targets.values():
        item["result_index"] = {"coverage": "UNAVAILABLE"}
    if RESULTS_DIR.is_symlink() or RESULTS_DIR.parent.is_symlink() or not RESULTS_DIR.is_dir():
        return
    try:
        files = list(islice(RESULTS_DIR.glob("*.json"), MAX_FILES + 1))
    except OSError:
        return
    if len(files) > MAX_FILES:
        for item in targets.values():
            item["result_index"]["coverage"] = "FILE_LIMIT"
        return

    sources = {pair[1]: pair for pair in targets}
    incidents = {pair[0]: pair for pair in targets}
    counts = {pair: Counter() for pair in targets}
    published = {pair: set() for pair in targets}
    budget, checked, skipped, incomplete = 96 * MAX_BYTES, 0, 0, 0
    for position, path in enumerate(sorted(files), 1):
        job = path.stem
        try:
            if not SAFE_JOB_ID.fullmatch(job) or path.is_symlink() or not path.is_file():
                skipped += 1
                continue
            size = path.stat().st_size
            if size > MAX_BYTES or size > budget:
                skipped += 1
                continue
            budget -= size
            row = _safe_file(path, RESULTS_DIR)
            if path.stat().st_size != size or row.get("job_id") != job:
                skipped += 1
                continue
            checked += 1
            inc, src = row.get("incident_id"), row.get("source_job_id")
            a = incidents.get(inc) if isinstance(inc, str) else None
            b = sources.get(src) if isinstance(src, str) else None
            if not (a or b) or job in sources:
                continue
            if (row.get("production_touched") is not False or row.get("production_allowed", False) is not False
                    or row.get("target_branch", control.DEV_BRANCH) != control.DEV_BRANCH):
                counts[a or b]["excluded"] += 1
                continue
            if a != b:
                for pair in (a, b):
                    if pair:
                        counts[pair]["partial_or_conflicting"] += 1
                continue
            counts[a]["exact"] += 1
            if size > budget:
                incomplete += 1
                continue
            budget -= size
            result = _safe_terminal_payload(job)
            if not result or result.get("job_id") != job or result.get("incident_id") != inc or result.get("source_job_id") != src:
                counts[a]["unverified"] += 1
                continue
            if (result.get("production_allowed", False) is False and result.get("target_branch", control.DEV_BRANCH) == control.DEV_BRANCH
                    and _published_repair_verified(result) and result.get("percent_complete") == 100 and result.get("blockers") == []):
                published[a].add(_fingerprint(job))
                if result.get("repair_job_id") not in (None, job) and control.automatic_repair_result_is_certified_successor(result):
                    ref = result["repair_job_id"]
                    if isinstance(ref, str) and SAFE_JOB_ID.fullmatch(ref) and ref not in sources:
                        counts[a]["linked_followups"] += 1
        except (OSError, ValueError, RecursionError, TypeError, OverflowError):
            if checked + skipped == position:
                incomplete += 1
            else:
                skipped += 1

    for pair, item in targets.items():
        view = {"coverage": "PARTIAL" if skipped or incomplete else "FILE_SNAPSHOT", "listed": len(files),
                "checked": checked, "skipped": skipped, "validation_errors": incomplete, "exact": counts[pair]["exact"],
                "published": len(published[pair]), **counts[pair]}
        if len(published[pair]) == 1:
            view["candidate_fingerprint"] = next(iter(published[pair]))
        item["result_index"] = view


def _history_links(pairs, candidates, source_refs, repair_references, learned, successor_refs=None) -> list[dict]:
    """Report distinct evidence for direct repairs and supersessions. Never close incidents."""
    from tools.mirror_sync import worker_control_plane as control

    root = RESULTS_DIR.parent
    automation = None
    state = control.repair_automation_state_path()
    if (state == root / "maintenance" / "automation_state.json"
            and not root.is_symlink() and not state.parent.is_symlink() and not state.is_symlink()
            and state.is_file() and state.stat().st_size <= MAX_BYTES):
        automation = control.load_repair_automation_state()
    lessons = verified_knowledge_lessons(root) if not (root / "maintenance").is_symlink() else []
    links = []
    exact_targets = {}
    recent_scopes = None
    audit_budget = {"remaining": 32 * MAX_BYTES}
    reverse = {pair: set() for pair in pairs}
    scanned = False
    for incident_fp, source_fp in pairs:
        item = {"incident_fingerprint": incident_fp, "source_job_fingerprint": source_fp,
                "repair_terminal_certified": False, "successor_terminal_certified": False}
        links.append(item)
        rows = candidates[incident_fp]
        if not rows:
            item["gap"] = "INCIDENT_NOT_INDEXED"
            continue
        if len(rows) != 1 or source_refs[source_fp] > 1:
            item["gap"] = "AMBIGUOUS_REFERENCE"
            continue
        source, repair, reason, state, consistent, context = rows[0]
        if (not consistent or not isinstance(source, str) or not SAFE_JOB_ID.fullmatch(source)
                or _fingerprint(source) != source_fp or source_refs[source_fp] != 1):
            item["gap"] = "UNVERIFIED_BINDING"
            continue
        item["state"] = state
        original = _safe_terminal_payload(source)
        item["source_terminal_available"] = original is not None
        item["source_failure_verified"] = bool(
            original and original.get("production_touched") is False
            and original.get("certification") == "NOT_CERTIFIED"
            and (original.get("quality_gate") == "FAIL" or original.get("tests") == "FAIL")
        )
        if item["source_failure_verified"]:
            incident_id, paths, signature, archive = context
            if not repair and not _explicit_successor(reason) and isinstance(incident_id, str) and incident_id:
                exact_targets[(incident_id, source)] = item
            item["diagnosis"] = _failure_evidence(original, paths, learned, automation)
            item["archive_evidence"] = _archived_source_evidence(source, original)
            if "PROCESSING_STALE_AFTER_SINGLE_REQUEUE" in item["diagnosis"].get("blocker_codes", ()):
                item["archive_evidence"].update(_requeue_audit(source, original, audit_budget))
            item["prior_repair_evidence"] = _prior_evidence(
                incident_id, source, signature, archive, learned, lessons
            )
        if repair and (reason or state == "SUPERSEDED"):
            item["gap"] = "CONFLICTING_LINKS"
            if item["source_failure_verified"] and state == "SUPERSEDED" and successor_refs:
                item.update(_published_chain(original, source, incident_id, repair, _explicit_successor(reason),
                                             source_refs, repair_references, successor_refs))
        elif repair:
            if (not isinstance(repair, str) or not SAFE_JOB_ID.fullmatch(repair)
                    or _fingerprint(repair) == source_fp or repair_references[_fingerprint(repair)] != 1):
                item["gap"] = "AMBIGUOUS_REPAIR"
                continue
            item["repair_job_fingerprint"] = _fingerprint(repair)
            terminal = _safe_result_summary(repair)
            item["repair_terminal_certified"] = bool(terminal and terminal["publication_verified"] and terminal["percent_complete"] == 100)
            item["gap"] = "SUCCESSOR_NOT_BOUND" if item["repair_terminal_certified"] else "REPAIR_UNVERIFIED"
        elif state == "SUPERSEDED" and reason:
            link = _superseded_linkage(reason) or {}
            item["supersession_kind"] = link.get("reason_class", "UNVERIFIED")
            if item["source_failure_verified"]:
                if link.get("reason_class") == "CANDIDATE_SUCCESSOR":
                    if link.get("candidate_fingerprint") != source_fp:
                        item["selected_candidate_fingerprint"] = link.get("candidate_fingerprint")
                        item["selected_candidate_published"] = link.get("candidate_published") is True
                elif link.get("reason_class") in ("HEAD_ONLY", "LEGACY_NO_REFERENCE"):
                    if not scanned:
                        recent_scopes = _recent_published_scopes(reverse)
                        scanned = True
                    item.update(_legacy_scope_hint(original, paths, recent_scopes))
            successor = link.get("successor_job_fingerprint")
            terminal = link.get("successor_result")
            if successor and successor != source_fp:
                item["successor_job_fingerprint"] = successor
                item["successor_terminal_certified"] = bool(terminal and terminal["publication_verified"] and terminal["percent_complete"] == 100)
            item["gap"] = "REPAIR_NOT_BOUND" if item["successor_terminal_certified"] else "SUCCESSOR_UNVERIFIED"
        else:
            item["gap"] = "NO_EXPLICIT_LINK"
    # Reuse the one bounded read. An explicit reverse reference is a lead, never a certificate.
    if not scanned and any(x.get("source_failure_verified") and x.get("gap") == "NO_EXPLICIT_LINK"
                           for x in links):
        recent_scopes = _recent_published_scopes(reverse)
        scanned = True
    if scanned:
        for item in links:
            if not item.get("source_failure_verified"):
                continue
            if recent_scopes is None:
                item["reverse_search"] = "UNAVAILABLE"
                continue
            hits = reverse[(item["incident_fingerprint"], item["source_job_fingerprint"])]
            item["reverse_search"] = "BOUNDED_WINDOW_ONLY"
            item["reverse_count_in_window"] = len(hits)
            if len(hits) == 1:
                item["reverse_candidate_fingerprint"] = next(iter(hits))
    _exact_history_references(exact_targets)
    _mark_shared_candidates(links)
    return links


def collect(source_job_id: str | None = None) -> dict:
    if source_job_id is not None:
        if not isinstance(source_job_id, str) or not SAFE_JOB_ID.fullmatch(source_job_id):
            raise ValueError("G4_SOURCE_JOB_INVALID")
    directory = maintenance.INCIDENT_DIR
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("G4_CANONICAL_INCIDENT_DIR_UNAVAILABLE")
    files = sorted(directory.glob("*.json"))
    if len(files) > MAX_FILES:
        raise ValueError("G4_INCIDENT_LIMIT_EXCEEDED")

    # Reuse the registered Repair Planner and persistent Capability Registry.
    builtins = set(planner.registered_capabilities())
    learned_capabilities = tuple(
        registry.iter_learned_capabilities()
    )
    learned = {cap.code for cap in learned_capabilities}
    known = builtins | learned
    statuses: Counter[str] = Counter()
    signatures: Counter[str] = Counter()
    used_capabilities: Counter[str] = Counter()
    missing: Counter[str] = Counter()
    attempts: Counter[str] = Counter()
    repair_references: Counter[str] = Counter()
    source_refs: Counter[str] = Counter()
    pairs = _history_pairs(source_job_id) if source_job_id else None
    successor_refs = Counter()
    candidates = {incident: [] for incident, _ in pairs or ()}
    pending: list[dict] = []
    production_flags = 0

    for file in files:
        payload = _safe_file(file, directory)
        inner = payload.get("incident")
        incident = inner if isinstance(inner, dict) else payload
        state = str(payload.get("state") or incident.get("state") or "UNKNOWN").upper()
        state = state if state in {"REPAIR_REQUIRED", "REJECTED", "SUPERSEDED", "REPAIRED_PENDING_AUDIT", "CERTIFIED", "AUDITED", "CLOSED"} else "UNKNOWN"
        statuses[state] += 1
        signature = incident.get("problem_signature") or payload.get("problem_signature")
        capability = incident.get("capability_code") or payload.get("capability_code")
        source_id = incident.get("source_job_id") or payload.get("source_job_id")
        repair_id = payload.get("repair_job_id") or incident.get("repair_job_id")
        incident_id = incident.get("incident_id") or payload.get("incident_id")
        if not isinstance(incident_id, str) or not incident_id:
            missing["incident_id"] += 1
        if not isinstance(signature, str) or not signature:
            missing["problem_signature"] += 1
        else:
            signatures["SIG:" + _fingerprint(signature)] += 1
        if not isinstance(capability, str) or not capability:
            missing["capability_code"] += 1
        else:
            used_capabilities[_bounded_code(capability) if capability in known else "UNKNOWN:" + _fingerprint(capability)] += 1
        if not isinstance(source_id, str) or not source_id:
            missing["source_job_id"] += 1
        else:
            source_refs[_fingerprint(source_id)] += 1
        if not isinstance(repair_id, str) or not repair_id:
            missing["repair_job_id"] += 1
        else:
            repair_references[_fingerprint(repair_id)] += 1
        if pairs:
            # Count references across the index, including incidents outside the requested sample.
            for name in {_explicit_successor(row.get("superseded_reason")) for row in (payload, incident)}:
                if name:
                    successor_refs[_fingerprint(name)] += 1
        if isinstance(incident_id, str) and incident_id and _fingerprint(incident_id) in candidates:
            reason = payload.get("superseded_reason") or incident.get("superseded_reason")
            consistent = (
                payload.get("production_touched") is False
                and incident.get("production_touched", False) is False
                and all(payload[k] == incident[k] for k in (
                    "incident_id", "source_job_id", "repair_job_id", "state", "superseded_reason"
                ) if k in payload and k in incident)
            )
            context = (incident_id, payload.get("target_paths") or incident.get("target_paths"),
                       signature, payload.get("repair_job_history") or incident.get("repair_job_history"))
            candidates[_fingerprint(incident_id)].append((source_id, repair_id, reason, state, consistent, context))
        raw_attempts = payload.get("attempts", incident.get("attempts", 0))
        if type(raw_attempts) is not int or raw_attempts < 0:
            missing["invalid_attempts"] += 1
        else:
            attempts[str(min(raw_attempts, 3)) if raw_attempts < 3 else "3_plus"] += 1
        if payload.get("production_touched") is True or incident.get("production_touched") is True:
            production_flags += 1
        if state in {"REPAIR_REQUIRED", "REJECTED"}:
            pending.append({
                "incident_fingerprint": _fingerprint(incident_id or file.stem),
                "state": state,
                "signature": ("SIG:" + _fingerprint(signature)) if isinstance(signature, str) else None,
                "capability": _bounded_code(capability) if isinstance(capability, str) and capability in known else None,
                "capability_registered": capability in known if isinstance(capability, str) else False,
                "source_job_fingerprint": _fingerprint(source_id) if isinstance(source_id, str) else None,
                "repair_job_fingerprint": _fingerprint(repair_id) if isinstance(repair_id, str) else None,
                "attempts": raw_attempts if type(raw_attempts) is int and 0 <= raw_attempts <= 100 else None,
            })

    return {
        "schema": "edarsahub.worker-maintenance-history-readonly.v1",
        "mode": "READ_ONLY",
        "status": "PASS",
        "certification": "EVIDENCE_ONLY_NOT_G4_CERTIFIED",
        "production_allowed": False,
        "incident_count": len(files),
        "states": dict(sorted(statuses.items())),
        "missing_fields": dict(sorted(missing.items())),
        "attempts": dict(sorted(attempts.items())),
        "recurring_signatures": [
            {"signature": key, "count": count}
            for key, count in signatures.most_common(25) if count > 1
        ],
        "duplicate_source_refs": sum(n - 1 for n in source_refs.values() if n > 1),
        "duplicate_repair_refs": sum(n - 1 for n in repair_references.values() if n > 1),
        "registry_builtin_count": len(builtins),
        "registry_learned_count": len(learned),
        "unregistered_referenced_capabilities": sorted(
            key for key in used_capabilities if key not in known
        )[:50],
        "pending_total": len(pending),
        "history_reconciliation": (
            _history_links(pairs, candidates, source_refs, repair_references, learned_capabilities, successor_refs) if pairs else None
        ),
        "pending_sample": pending[:50],
        "production_touched_records": production_flags,
        "learned_registry": _learned_registry_summary(
            files=files,
            directory=directory,
            learned_capabilities=learned_capabilities,
        ),
        "focused_linkage": (
            _focused_linkage(
                source_job_id,
                files=files,
                directory=directory,
                learned_capabilities=learned_capabilities,
            )
            if source_job_id
            else None
        ),
        "limitations": [
            "SUPERSEDED does not prove a certified repair",
            "Missing repair_job_id does not prove that a repair was never attempted",
            "Result artifacts are read only for bounded sanitized summaries; they are never mutated",
            "Only hashes of incident and job identifiers are exported",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-job-id")
    args = parser.parse_args()
    try:
        result = collect(args.source_job_id)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        # Do not disclose local paths or contents on errors.
        print(json.dumps({"status": "FAIL", "error_code": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
