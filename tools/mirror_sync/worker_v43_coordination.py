#!/usr/bin/env python3
"""Universal Worker V4.3 — Cross-Domain Coordination & Stalled Handoff Resolver (Megamultibloque C).

Reuses canonical `worker_cross_domain_handoff.py` and `semantic_capabilities.py`
without duplicating handoff storage, queues, or RBAC rules.

Key invariants:
- A registered handoff is NEVER treated as executed or certified work.
- Resolving an executor NEVER grants target-domain permissions (`grants_target_permissions=False`).
- Global deduplication inspects handoffs, prepared changes, and certified results before new work.
- Semantic satisfaction requires verifiable SHA-bound or certified terminal evidence (fail-closed).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

try:
    from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
except ModuleNotFoundError:
    import worker_cross_domain_handoff as handoff_mod  # type: ignore

COORDINATION_SCHEMA = "edarsahub.worker-v43-coordination.v1"

# Read-only safe capability ranking for automatic executor assignment (least privilege first)
_READONLY_CAPABILITY_PRIORITY: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("WORKER_RESULT_DETAIL_READ", ("recuperar resultado", "result_detail", "sem-request-", "evidencia terminal")),
    ("SQL_READONLY_PROFILE_AUDIT", ("sql", "esquema", "tabla", "stored procedure", "permisos sql", "rbac sql")),
    ("PREPARED_CHANGE_LIFECYCLE", ("prepared_change", "sha256", "reconcili", "borrador", "paquete preparado")),
    ("AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE", ("convergencia", "align_head", "worker 15", "diagnostico", "macromultibloque", "megamultibloque")),
    ("REPOSITORY_CONTRACT_AUDIT_BOUNDED", ("auditoria", "inventario", "reutilizar", "contrato", "criterios", "coordinar", "gobernanza", "finops", "ux", "certificacion")),
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _objective_fingerprint(source_domain: str, target_domain: str, objective: str) -> str:
    norm = " ".join(_clean(objective).lower().split())
    raw = f"{_clean(source_domain).upper()}|{_clean(target_domain).upper()}|{norm[:240]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def resolve_executor_for_handoff(
    handoff: Mapping[str, Any],
    *,
    authorized_actor_scopes: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Select the least-privilege compatible executor capability without granting permissions."""
    handoff_id = _clean(handoff.get("handoff_id"))
    mode = _clean(handoff.get("handoff_mode") or "READ_ONLY").upper()
    target_domain = _clean(handoff.get("target_domain") or handoff.get("owner_domain")).upper()
    objective = _clean(handoff.get("source_objective")).lower()
    existing_cap = _clean(handoff.get("requested_capability")).upper()

    # Reuse canonical capability resolver when available
    compatible = list(handoff.get("compatible_capabilities") or [])
    if not compatible and target_domain:
        try:
            compatible = list(
                handoff_mod.resolve_compatible_capabilities(
                    target_domain=target_domain,
                    handoff_mode=mode,
                )
            )
        except Exception:
            compatible = []

    compat_by_code = {
        _clean(item.get("code")).upper(): item
        for item in compatible
        if isinstance(item, Mapping) and _clean(item.get("code"))
    }

    if mode == "MUTATION":
        auth_ver = handoff.get("authorization_verification")
        verified = isinstance(auth_ver, Mapping) and auth_ver.get("verified") is True
        if not verified:
            return {
                "handoff_id": handoff_id,
                "resolved": False,
                "recommended_capability": existing_cap or "DEVELOPMENT_MUTATION_BOUNDED",
                "auto_dispatch_allowed": False,
                "reason": "MUTATION_REQUIRES_VERIFIED_AUTHORIZATION",
                "grants_target_permissions": False,
                "requires_human_decision": True,
                "production_touched": False,
            }

    if existing_cap and existing_cap in compat_by_code:
        cap_meta = compat_by_code[existing_cap]
        return {
            "handoff_id": handoff_id,
            "resolved": True,
            "recommended_capability": existing_cap,
            "auto_dispatch_allowed": bool(cap_meta.get("auto_dispatch_safe") is True and mode == "READ_ONLY"),
            "reason": "EXISTING_COMPATIBLE_CAPABILITY_CONFIRMED",
            "grants_target_permissions": False,
            "requires_human_decision": False,
            "production_touched": False,
        }

    # Match semantic objective against safe READ_ONLY capabilities
    for cap_code, keywords in _READONLY_CAPABILITY_PRIORITY:
        if cap_code not in compat_by_code:
            continue
        if any(kw in objective for kw in keywords):
            cap_meta = compat_by_code[cap_code]
            scopes = {str(s).strip() for s in (authorized_actor_scopes or ())}
            has_read_scope = (not scopes) or ("worker:status" in scopes or "worker:submit" in scopes)
            return {
                "handoff_id": handoff_id,
                "resolved": True,
                "recommended_capability": cap_code,
                "auto_dispatch_allowed": bool(cap_meta.get("auto_dispatch_safe") is True and has_read_scope and mode == "READ_ONLY"),
                "reason": "SEMANTIC_CAPABILITY_MATCHED",
                "grants_target_permissions": False,
                "requires_human_decision": False,
                "production_touched": False,
            }

    if "REPOSITORY_CONTRACT_AUDIT_BOUNDED" in compat_by_code and mode == "READ_ONLY":
        return {
            "handoff_id": handoff_id,
            "resolved": True,
            "recommended_capability": "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
            "auto_dispatch_allowed": True,
            "reason": "DEFAULT_SAFE_READONLY_AUDIT_CAPABILITY",
            "grants_target_permissions": False,
            "requires_human_decision": False,
            "production_touched": False,
        }

    return {
        "handoff_id": handoff_id,
        "resolved": False,
        "recommended_capability": None,
        "auto_dispatch_allowed": False,
        "reason": "NO_COMPATIBLE_CAPABILITY_FOUND",
        "grants_target_permissions": False,
        "requires_human_decision": True,
        "production_touched": False,
    }


def detect_global_duplicates(
    *,
    state_root: Path,
    candidate_requests: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect duplicate work globally across handoffs, prepared changes, and candidate requests."""
    handoffs = handoff_mod.list_handoffs(state_root=state_root)
    by_request_key: dict[str, list[str]] = defaultdict(list)
    by_core_fp: dict[str, list[str]] = defaultdict(list)
    by_obj_fp: dict[str, list[str]] = defaultdict(list)
    certified_by_domain: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for h in handoffs:
        hid = _clean(h.get("handoff_id"))
        state = _clean(h.get("lifecycle_state")).upper()
        if state == "SUPERSEDED":
            continue
        rk = _clean(h.get("request_key"))
        if rk:
            by_request_key[rk].append(hid)
        cfp = _clean(h.get("core_fingerprint"))
        if cfp:
            by_core_fp[cfp].append(hid)
        ofp = _objective_fingerprint(
            _clean(h.get("source_domain")),
            _clean(h.get("target_domain")),
            _clean(h.get("source_objective")),
        )
        by_obj_fp[ofp].append(hid)
        if h.get("dependency_satisfied") is True and _clean(h.get("resolution_job_id")):
            certified_by_domain[_clean(h.get("target_domain")).upper()].append(
                {
                    "handoff_id": hid,
                    "request_key": rk,
                    "resolution_job_id": _clean(h.get("resolution_job_id")),
                    "evidence_link": h.get("evidence_link"),
                }
            )

    # Scan active prepared changes for path-level collisions/duplication
    prep_dir = state_root / "maintenance" / "prepared_changes"
    active_prepared_by_key: dict[str, list[str]] = defaultdict(list)
    active_prepared_by_path: dict[str, list[str]] = defaultdict(list)
    if prep_dir.is_dir():
        for pf in sorted(prep_dir.glob("*.json")):
            try:
                pdoc = json.loads(pf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if _clean(pdoc.get("status")).upper() not in {"PREPARED", "READY", "ACTIVE"}:
                continue
            pid = _clean(pdoc.get("prepared_id") or pf.stem)
            rk = _clean(pdoc.get("request_key"))
            if rk:
                active_prepared_by_key[rk].append(pid)
            for tp in pdoc.get("target_paths") or []:
                active_prepared_by_path[_clean(tp)].append(pid)

    duplicate_request_keys = {k: sorted(v) for k, v in by_request_key.items() if len(v) > 1}
    duplicate_core_fingerprints = {k: sorted(v) for k, v in by_core_fp.items() if len(v) > 1}
    duplicate_objectives = {k: sorted(v) for k, v in by_obj_fp.items() if len(v) > 1}
    duplicate_prepared_paths = {k: sorted(v) for k, v in active_prepared_by_path.items() if len(v) > 1}

    candidate_verdicts: list[dict[str, Any]] = []
    for cand in candidate_requests or ():
        rk = _clean(cand.get("request_key"))
        src = _clean(cand.get("source_domain")).upper()
        tgt = _clean(cand.get("target_domain")).upper()
        obj = _clean(cand.get("objective") or cand.get("source_objective"))
        ofp = _objective_fingerprint(src, tgt, obj)
        paths = [_clean(p) for p in (cand.get("target_paths") or []) if _clean(p)]

        reasons: list[str] = []
        matched_ids: list[str] = []
        if rk and rk in by_request_key:
            reasons.append("DUPLICATE_REQUEST_KEY_IN_HANDOFFS")
            matched_ids.extend(by_request_key[rk])
        if rk and rk in active_prepared_by_key:
            reasons.append("DUPLICATE_REQUEST_KEY_IN_PREPARED_CHANGES")
            matched_ids.extend(active_prepared_by_key[rk])
        if ofp in by_obj_fp:
            reasons.append("DUPLICATE_SEMANTIC_OBJECTIVE")
            matched_ids.extend(by_obj_fp[ofp])
        for tp in paths:
            if tp in active_prepared_by_path:
                reasons.append(f"OVERLAPPING_PREPARED_PATH:{tp}")
                matched_ids.extend(active_prepared_by_path[tp])

        candidate_verdicts.append(
            {
                "request_key": rk,
                "target_domain": tgt,
                "is_duplicate": bool(reasons),
                "reasons": sorted(set(reasons)),
                "matched_artifacts": sorted(set(matched_ids)),
                "reusable_certified_in_domain": certified_by_domain.get(tgt, [])[:5],
            }
        )

    return {
        "schema": COORDINATION_SCHEMA,
        "checked_at_utc": utc_now(),
        "total_active_handoffs_scanned": sum(len(v) for v in by_obj_fp.values()),
        "duplicate_request_keys": duplicate_request_keys,
        "duplicate_core_fingerprints": duplicate_core_fingerprints,
        "duplicate_objectives_count": len(duplicate_objectives),
        "duplicate_prepared_paths": duplicate_prepared_paths,
        "candidate_verdicts": candidate_verdicts,
        "duplicates_prevented_count": sum(1 for v in candidate_verdicts if v["is_duplicate"]),
        "production_touched": False,
    }


def diagnose_and_plan_stalled_handoffs(
    *,
    state_root: Path,
    handoff_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Diagnose HANDOFF_NO_EXECUTOR_STALLED and unassigned handoffs and build safe recovery plans.

    Never mutates handoff status to RESOLVED/CERTIFIED without verifiable execution evidence.
    """
    all_handoffs = handoff_mod.list_handoffs(state_root=state_root)
    by_id = {_clean(h.get("handoff_id")): h for h in all_handoffs if _clean(h.get("handoff_id"))}

    # Index certified handoffs per target domain for evidence reuse lookup
    certified_by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for h in all_handoffs:
        if h.get("dependency_satisfied") is True and _clean(h.get("resolution_job_id")):
            certified_by_target[_clean(h.get("target_domain")).upper()].append(h)

    selected: list[dict[str, Any]] = []
    if handoff_ids is not None:
        for hid in handoff_ids:
            if _clean(hid) in by_id:
                selected.append(by_id[_clean(hid)])
    else:
        for h in all_handoffs:
            exc_code = _clean(h.get("exception_code")).upper()
            exec_status = _clean(h.get("executor_status")).upper()
            state = _clean(h.get("lifecycle_state")).upper()
            if state in {"RETURNED_TO_SOURCE", "ACKNOWLEDGED_NON_BLOCKING", "SUPERSEDED"}:
                continue
            if exc_code in {"HANDOFF_NO_EXECUTOR_STALLED", "TECHNICAL_RESOLUTION_PLAN_REQUIRED"} or exec_status == "UNASSIGNED_NO_EXECUTOR":
                selected.append(h)

    plans: list[dict[str, Any]] = []
    for h in sorted(selected, key=lambda item: _clean(item.get("handoff_id"))):
        hid = _clean(h.get("handoff_id"))
        tgt = _clean(h.get("target_domain") or h.get("owner_domain")).upper()
        exec_res = resolve_executor_for_handoff(h)
        reusable = [
            {
                "handoff_id": _clean(ch.get("handoff_id")),
                "request_key": _clean(ch.get("request_key")),
                "resolution_job_id": _clean(ch.get("resolution_job_id")),
                "certification": (ch.get("evidence_link") or {}).get("certification"),
            }
            for ch in certified_by_target.get(tgt, [])
        ]

        if h.get("dependency_satisfied") is True:
            recovery_action = "ALREADY_SATISFIED_CERTIFIED"
        elif exec_res["resolved"]:
            recovery_action = "ASSIGN_COMPATIBLE_EXECUTOR_AND_VERIFY_EVIDENCE"
        else:
            recovery_action = "ESCALATE_MISSING_CAPABILITY_TO_OWNER"

        plans.append(
            {
                "handoff_id": hid,
                "request_key": _clean(h.get("request_key")),
                "source_domain": _clean(h.get("source_domain")).upper(),
                "target_domain": tgt,
                "current_lifecycle_state": _clean(h.get("lifecycle_state")),
                "current_executor_status": _clean(h.get("executor_status")),
                "current_exception_code": _clean(h.get("exception_code")) or None,
                "executed_or_certified": bool(h.get("dependency_satisfied") is True and _clean(h.get("resolution_job_id"))),
                "executor_resolution": exec_res,
                "reusable_certified_domain_evidence": reusable[:5],
                "recommended_recovery_action": recovery_action,
                "blocker_owner_domain": tgt,
                "grants_target_permissions": False,
            }
        )

    return {
        "schema": COORDINATION_SCHEMA,
        "analyzed_at_utc": utc_now(),
        "stalled_or_unassigned_count": len(plans),
        "resolvable_with_compatible_executor_count": sum(
            1 for p in plans if p["executor_resolution"]["resolved"]
        ),
        "plans": plans,
        "production_touched": False,
    }


def verify_handoff_evidence_bundle(
    handoff: Mapping[str, Any],
    result_doc: Mapping[str, Any] | None,
    *,
    published_marker_exists: bool = False,
) -> dict[str, Any]:
    """Verify semantic resolution of a handoff against verifiable execution evidence (fail-closed)."""
    handoff_id = _clean(handoff.get("handoff_id"))
    criteria = [str(c).strip() for c in (handoff.get("acceptance_criteria") or []) if str(c).strip()]

    if not isinstance(result_doc, Mapping) or not result_doc:
        return {
            "handoff_id": handoff_id,
            "satisfied": False,
            "reason": "NO_EXECUTION_EVIDENCE_HANDOFF_NOT_EXECUTED",
            "met_criteria": [],
            "unmet_criteria": criteria or ["execution_evidence_required"],
            "production_touched": False,
        }

    if result_doc.get("production_touched") is not False:
        return {
            "handoff_id": handoff_id,
            "satisfied": False,
            "reason": "PRODUCTION_TOUCHED_FORBIDDEN",
            "met_criteria": [],
            "unmet_criteria": criteria or ["production_touched_false"],
            "production_touched": True,
        }

    status = _clean(result_doc.get("status")).upper()
    tests = _clean(result_doc.get("tests")).upper()
    qg = _clean(result_doc.get("quality_gate")).upper()
    cap = _clean(result_doc.get("capability")).upper()

    if cap == "READ_ONLY_CANARY" and any(c != "production_touched_false" for c in criteria):
        return {
            "handoff_id": handoff_id,
            "satisfied": False,
            "reason": "READ_ONLY_CANARY_CANNOT_SATISFY_DOMAIN_CRITERIA",
            "met_criteria": ["production_touched_false"] if "production_touched_false" in criteria else [],
            "unmet_criteria": [c for c in criteria if c != "production_touched_false"],
            "production_touched": False,
        }

    if tests != "PASS" or qg != "PASS" or status not in {"READ_ONLY_COMPLETE", "INTEGRATED", "OPERATIONAL_COMPLETE"}:
        return {
            "handoff_id": handoff_id,
            "satisfied": False,
            "reason": f"RESULT_NOT_TERMINAL_PASS:{status}:{tests}:{qg}",
            "met_criteria": [],
            "unmet_criteria": criteria,
            "production_touched": False,
        }

    if not published_marker_exists:
        return {
            "handoff_id": handoff_id,
            "satisfied": False,
            "reason": "MISSING_PUBLISHED_ATTESTATION_MARKER",
            "met_criteria": [],
            "unmet_criteria": criteria,
            "production_touched": False,
        }

    # Check domain evidence payload exists
    checks = result_doc.get("checks") or []
    has_evidence = bool(result_doc.get("development_sha") or result_doc.get("commit_created"))
    for chk in checks:
        if isinstance(chk, Mapping):
            repo_ev = chk.get("repository_evidence")
            if isinstance(repo_ev, Mapping) and (repo_ev.get("evidence") or []):
                has_evidence = True
                break

    if not has_evidence:
        return {
            "handoff_id": handoff_id,
            "satisfied": False,
            "reason": "EMPTY_VERIFIABLE_EVIDENCE",
            "met_criteria": ["production_touched_false"] if "production_touched_false" in criteria else [],
            "unmet_criteria": [c for c in criteria if c != "production_touched_false"],
            "production_touched": False,
        }

    return {
        "handoff_id": handoff_id,
        "satisfied": True,
        "reason": "SEMANTIC_EVIDENCE_VERIFIED",
        "met_criteria": criteria,
        "unmet_criteria": [],
        "resolution_job_id": _clean(result_doc.get("job_id")),
        "production_touched": False,
    }


def propagate_dependencies_and_attribute_blockers(
    dependency_graph: Mapping[str, Iterable[str]],
    *,
    state_root: Path,
) -> dict[str, Any]:
    """Propagate handoff dependency state across workfronts and attribute exact root blocker owners."""
    handoffs = {
        _clean(h.get("handoff_id")): h
        for h in handoff_mod.list_handoffs(state_root=state_root)
        if _clean(h.get("handoff_id"))
    }
    workfront_status: dict[str, dict[str, Any]] = {}
    auto_continuable: list[str] = []

    for workfront_id, dep_handoff_ids in sorted(dependency_graph.items()):
        deps = [_clean(d) for d in dep_handoff_ids if _clean(d)]
        unsatisfied: list[dict[str, Any]] = []
        satisfied: list[str] = []
        for hid in deps:
            h = handoffs.get(hid)
            if h is None:
                unsatisfied.append(
                    {
                        "handoff_id": hid,
                        "owner_domain": "UNKNOWN",
                        "reason": "HANDOFF_NOT_FOUND",
                    }
                )
                continue
            if h.get("dependency_satisfied") is True and _clean(h.get("resolution_job_id")):
                satisfied.append(hid)
            else:
                unsatisfied.append(
                    {
                        "handoff_id": hid,
                        "owner_domain": _clean(h.get("target_domain") or h.get("owner_domain")).upper(),
                        "lifecycle_state": _clean(h.get("lifecycle_state")),
                        "exception_code": _clean(h.get("exception_code")) or "DEPENDENCY_PENDING",
                        "requires_human_intervention": bool(h.get("requires_human_intervention")),
                    }
                )
        can_continue = len(unsatisfied) == 0
        if can_continue:
            auto_continuable.append(workfront_id)
        workfront_status[workfront_id] = {
            "workfront_id": workfront_id,
            "dependencies_total": len(deps),
            "dependencies_satisfied": satisfied,
            "blocking_dependencies": unsatisfied,
            "blocker_owners": sorted({u["owner_domain"] for u in unsatisfied}),
            "auto_continuation_ready": can_continue,
        }

    return {
        "schema": COORDINATION_SCHEMA,
        "evaluated_at_utc": utc_now(),
        "workfronts": workfront_status,
        "auto_continuable_workfronts": auto_continuable,
        "production_touched": False,
    }


def build_canonical_domain_communication_plan(
    *,
    registered_domains: Iterable[str],
    target_domains: Iterable[str],
    message_key: str,
    summary: str,
    existing_handoffs: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Route cross-domain notices strictly via canonical registered domains, avoiding duplicate notices."""
    registered = {_clean(d).upper() for d in registered_domains if _clean(d)}
    existing_keys = {
        (_clean(h.get("target_domain")).upper(), _clean(h.get("request_key")))
        for h in (existing_handoffs or ())
        if _clean(h.get("lifecycle_state")).upper() != "SUPERSEDED"
    }

    reachable: list[dict[str, Any]] = []
    deduplicated: list[str] = []
    unreachable: list[str] = []

    for raw_dom in sorted({_clean(d).upper() for d in target_domains if _clean(d)}):
        if raw_dom not in registered:
            unreachable.append(raw_dom)
            continue
        dom_key = f"{_clean(message_key)}-{raw_dom}"
        if (raw_dom, dom_key) in existing_keys:
            deduplicated.append(raw_dom)
            continue
        reachable.append(
            {
                "target_domain": raw_dom,
                "request_key": dom_key,
                "channel": "CROSS_DOMAIN_HANDOFF_REGISTER",
                "mode": "READ_ONLY",
                "grants_target_permissions": False,
                "summary": _clean(summary),
            }
        )

    return {
        "schema": COORDINATION_SCHEMA,
        "message_key": _clean(message_key),
        "reachable_notices": reachable,
        "deduplicated_domains": deduplicated,
        "unreachable_or_unregistered_domains": unreachable,
        "production_touched": False,
    }


_SUBMODE_ALLOWED_KEYS: dict[str, tuple[str, ...]] = {
    "CONTINUE_PENDING_BY_ID": (
        "existing_handoff_id",
        "target_domain",
        "dependency_id",
        "source_job_id",
        "requested_capability",
        "requested_constraints",
        "auto_dispatch",
        "resolution_job_id",
        "authorization_ref",
    ),
    "CLAIM_SEMANTIC_OWNER": (
        "existing_handoff_id",
        "dependency_id",
        "target_domain",
        "resolution_job_id",
        "assign_semantic_owner",
    ),
    "RECORD_SEMANTIC_ASSESSMENT_BY_ID": (
        "existing_handoff_id",
        "semantic_assessment",
        "resolution_job_id",
        "target_domain",
        "dependency_id",
    ),
    "REGISTER_SUCCESSOR_BY_ID": (
        "existing_handoff_id",
        "successor_spec",
        "target_domain",
        "dependency_id",
    ),
}


def plan_jarvis_handoff(record: Mapping[str, Any]) -> dict[str, Any]:
    """JARVIS continuity V1. Pure planning over a single canonical handoff.

    This is advisory. Ownership, RBAC, idempotency, publication and certification
    stay with the existing handoff engine. Never turn text into executable scope.
    """
    hid = _clean(record.get("handoff_id"))
    dep_id = _clean(record.get("dependency_id")) or (f"DEP-{hid}" if hid else None)
    target = _clean(record.get("target_domain")).upper()
    state = _clean(record.get("lifecycle_state")).upper()
    exec_status = _clean(record.get("executor_status")).upper()
    exc_code = _clean(record.get("exception_code")).upper()
    requested = _clean(record.get("requested_capability")).upper()
    assigned = _clean(record.get("assigned_capability")).upper()
    semantic = record.get("semantic_validation") or {}
    criteria = record.get("acceptance_criteria") or []
    unmet = semantic.get("unmet_criteria") or criteria
    pending = [x for x in unmet if x not in handoff_mod._GENERIC_ACCEPTANCE_CRITERIA]

    def decision(
        step: str,
        candidate: str | None = None,
        *,
        reason_code: str | None = None,
        verified_cause: str | None = None,
        required_action: str | None = None,
        recommended_sub_mode: str = "NONE",
    ) -> dict[str, Any]:
        allowed_keys = list(_SUBMODE_ALLOWED_KEYS.get(recommended_sub_mode, ()))
        return {
            "schema": COORDINATION_SCHEMA,
            "owner_domain": target,
            "action": step,
            "candidate": candidate,
            "grants_target_permissions": False,
            "source_job_id": record.get("source_job_id"),
            "pending_criteria": pending,
            "reason_code": reason_code or step,
            "affected_component": f"handoff:{hid}" if hid else f"domain:{target or 'UNKNOWN'}",
            "verified_cause": verified_cause or f"Handoff en estado {state or 'UNKNOWN'} ({exc_code or exec_status or step}).",
            "pending_dependency": dep_id,
            "required_action": required_action or step,
            "required_evidence_to_close": list(pending),
            "recommended_sub_mode": recommended_sub_mode,
            "exact_allowed_constraint_keys": allowed_keys,
        }

    if record.get("dependency_satisfied") is True or state in handoff_mod._CLOSED_NON_BLOCKING_STATES:
        pending = []
        return decision(
            "PRESERVE_EXISTING_STATE",
            reason_code="HANDOFF_ALREADY_CLOSED_OR_SATISFIED",
            verified_cause=f"Handoff ya resuelto o no bloqueante ({state}).",
            required_action="NONE",
            recommended_sub_mode="REGISTER_SUCCESSOR_BY_ID" if (record.get("dependency_satisfied") is True and not record.get("successor_spec")) else "NONE",
        )
    if (record.get("production_allowed") is not False or record.get("production_touched") is not False
            or record.get("grants_target_permissions") is not False
            or state in {"BLOCKED_POLICY", "WAITING_AUTHORIZATION"}
            or record.get("handoff_mode") != "READ_ONLY"):
        return decision(
            "REQUIRE_POLICY_REVIEW",
            reason_code="POLICY_OR_AUTHORIZATION_BOUNDARY",
            verified_cause=f"El handoff requiere revisión de política o autorización explícita en {target} ({state or record.get('handoff_mode')}).",
            required_action="OBTAIN_OWNER_AUTHORIZATION_OR_POLICY_REVIEW",
        )
    if semantic.get("satisfied") is False:
        can_claim_owner = (
            state == "ESCALATED_HUMAN_REQUIRED"
            and exc_code == "HANDOFF_SEMANTIC_CRITERIA_UNMET"
            and bool(_clean(record.get("resolution_job_id")))
            and not record.get("has_executor")
        )
        return decision(
            "REQUIRE_DOMAIN_EVIDENCE",
            reason_code="SEMANTIC_CRITERIA_UNMET_AWAITING_DOMAIN_DELIVERY",
            verified_cause=(
                f"La auditoría previa ({_clean(record.get('resolution_job_id')) or 'sin job'}) no acreditó "
                f"{len(pending)} criterio(s) específicos del dominio propietario {target}."
            ),
            required_action=(
                "CLAIM_SEMANTIC_OWNER_OR_LINK_DOMAIN_EVIDENCE"
                if can_claim_owner
                else "DELIVER_DOMAIN_SPECIFIC_EVIDENCE_OR_REASSIGN_CAPABILITY"
            ),
            recommended_sub_mode="CLAIM_SEMANTIC_OWNER" if can_claim_owner else "CONTINUE_PENDING_BY_ID",
        )
    if record.get("resolution_job_id"):
        return decision(
            "FOLLOW_EXISTING_RESULT",
            reason_code="RESOLUTION_JOB_BOUND",
            verified_cause=f"Existe trabajo vinculado ({record.get('resolution_job_id')}); seguir resultado terminal sin duplicar.",
            required_action="WAIT_OR_RECONCILE_BOUND_RESULT",
        )
    if requested:
        is_auto = record.get("auto_dispatch") is True
        return decision(
            "FOLLOW_DECLARED_CONTRACT" if is_auto else "PRESERVE_DISABLED_DISPATCH",
            requested,
            reason_code="DECLARED_CAPABILITY_AUTO_DISPATCH" if is_auto else "DECLARED_CAPABILITY_DISPATCH_DISABLED",
            verified_cause=(
                f"Capacidad {requested} declarada con auto_dispatch activo."
                if is_auto
                else f"Capacidad {requested} declarada pero auto_dispatch=false; requiere activación explícita por {target}."
            ),
            required_action="DISPATCH_DECLARED_CAPABILITY" if is_auto else "ACTIVATE_AUTO_DISPATCH_BY_ID",
            recommended_sub_mode="NONE" if is_auto else "CONTINUE_PENDING_BY_ID",
        )
    # Escalated incident reviews need owner evidence before any technical binding.
    if (
        hid and target and pending and state == "ESCALATED_HUMAN_REQUIRED"
        and _clean(record.get("source_domain")).upper() == "WORKER_CONTROL_PLANE"
        and _clean(record.get("owner_domain")).upper() == target
        and exec_status == "UNASSIGNED_NO_EXECUTOR"
        and exc_code == "HANDOFF_NO_EXECUTOR_STALLED"
        and record.get("requires_human_intervention") is True
        and not assigned and not record.get("assigned_executor")
        and not record.get("has_executor") and not record.get("source_job_id")
        and not record.get("requested_constraints")
        and handoff_mod._is_pure_readonly_incident_review(
            handoff_mode=record.get("handoff_mode"),
            auto_dispatch=record.get("auto_dispatch"),
            requested_capability=requested,
            incident_id=record.get("incident_id"),
        )
    ):
        return decision(
            "REQUIRE_OWNER_REVIEW",
            reason_code="INCIDENT_REVIEW_PENDING_OWNER_EVIDENCE",
            verified_cause=f"Revisión escalada de {target} sin resultado ni capacidad declarada. Despacho automático desactivado.",
            required_action=(
                f"{target}: emitir dictamen sobre los {len(pending)} criterios de {hid}. "
                "En Revisiones, vincular únicamente evidencia certificada aplicable al expediente existente. "
                "Si falta evidencia, mantener pendiente y especificar el contrato técnico autorizado."
            ),
        )
    if not criteria or pending or set(criteria) != handoff_mod._GENERIC_ACCEPTANCE_CRITERIA:
        stalled_reason = (
            "NO_EXECUTOR_STALLED_REQUIRES_OWNER_CONTRACT"
            if exc_code == "HANDOFF_NO_EXECUTOR_STALLED"
            else (
                "TECHNICAL_PLAN_REQUIRED_IN_INFRA_DOMAIN"
                if exc_code == "TECHNICAL_RESOLUTION_PLAN_REQUIRED"
                else "DOMAIN_SPECIFIC_CRITERIA_WITHOUT_CAPABILITY"
            )
        )
        return decision(
            "REQUIRE_DOMAIN_CONTRACT",
            reason_code=stalled_reason,
            verified_cause=(
                f"Handoff sin capacidad/ejecutor asignado ({exec_status or 'UNASSIGNED_NO_EXECUTOR'}) y con "
                f"{len(pending)} criterio(s) específicos de {target}; JARVIS no infiere capacidades desde texto libre. "
                "No usar assign_semantic_owner (requiere resolution_job_id con HANDOFF_SEMANTIC_CRITERIA_UNMET)."
            ),
            required_action=(
                f"El propietario {target} debe continuar este handoff existente mediante CONTINUE_PENDING_BY_ID "
                "(existing_handoff_id + requested_capability + requested_constraints + auto_dispatch o resolution_job_id certificado), "
                "sin incluir acceptance_criteria ni duplicar el handoff."
            ),
            recommended_sub_mode="CONTINUE_PENDING_BY_ID",
        )
    if (record.get("auto_dispatch") is not True or record.get("requires_human_intervention")
            or state not in {"REGISTERED", "CLASSIFIED", "QUEUED_IN_TARGET_DOMAIN"}
            or record.get("exception_code") not in (None, "TECHNICAL_RESOLUTION_PLAN_REQUIRED")
            or record.get("handoff_kind") or record.get("superseded_by_handoff_id")
            or record.get("source_resumed") or record.get("resumed_job_id")
            or record.get("prior_insufficient_resolutions") or record.get("dispatch_attempts")
            or record.get("successor_spec") or record.get("authorization_ref")
            or record.get("incident_id") or record.get("evidence_link")
            or not target or _clean(record.get("owner_domain")).upper() != target):
        return decision(
            "PRESERVE_EXISTING_STATE",
            reason_code="PRECONDITIONS_NOT_ELIGIBLE_FOR_AUTO_BINDING",
            verified_cause=f"El estado actual ({state}) o auto_dispatch=false impide vinculación automática sin intervención del propietario {target}.",
            required_action="CONTINUE_PENDING_BY_ID_IF_AUTHORIZED",
            recommended_sub_mode="CONTINUE_PENDING_BY_ID",
        )

    # No unbounded reads, inferred SQL, canaries or selection by free-text ranking.
    scope = record.get("requested_constraints")
    if not isinstance(scope, Mapping) or not scope:
        return decision(
            "REQUIRE_EXPLICIT_SCOPE",
            reason_code="EXPLICIT_CONSTRAINTS_REQUIRED",
            verified_cause="Faltan requested_constraints explícitos; JARVIS no ejecuta lecturas sin alcance acotado.",
            required_action="PROVIDE_EXPLICIT_REQUESTED_CONSTRAINTS_BY_ID",
            recommended_sub_mode="CONTINUE_PENDING_BY_ID",
        )
    options = []
    for cap in record.get("compatible_capabilities") or ():
        required = set(cap.get("required_constraints") or ())
        code = _clean(cap.get("code")).upper()
        if (code in handoff_mod.SAFE_REUSABLE_READONLY_CAPABILITIES
                and cap.get("auto_dispatch_safe") is True and cap.get("modes") == ["READ_ONLY"]
                and required and required <= set(scope) <= set(cap.get("allowed_constraints") or ())
                and all(scope[key] for key in required)):
            options.append(code)
    if assigned or record.get("assigned_executor"):
        if (record.get("executor_status") != "EXECUTOR_ASSIGNED_GOVERNED"
                or record.get("assigned_executor") != f"universal-worker-v4:{target}:{assigned}"
                or assigned not in options):
            return decision(
                "REQUIRE_OWNER_REVIEW",
                reason_code="ASSIGNED_EXECUTOR_CONTRACT_MISMATCH",
                verified_cause=f"El ejecutor asignado no coincide con una capacidad READ_ONLY compatible en {target}.",
                required_action="REVIEW_AND_BIND_COMPATIBLE_CAPABILITY",
                recommended_sub_mode="CONTINUE_PENDING_BY_ID",
            )
        options = [assigned]
    if len(options) != 1:
        return decision(
            "REQUIRE_UNAMBIGUOUS_CAPABILITY",
            reason_code="AMBIGUOUS_COMPATIBLE_CAPABILITIES",
            verified_cause=f"Se encontraron {len(options)} capacidades candidatas; se requiere selección explícita sin ambigüedad.",
            required_action="SPECIFY_SINGLE_REQUESTED_CAPABILITY_BY_ID",
            recommended_sub_mode="CONTINUE_PENDING_BY_ID",
        )
    if "source_job_id" in scope and scope["source_job_id"] != record.get("source_job_id"):
        return decision(
            "REQUIRE_OWNER_REVIEW",
            reason_code="SOURCE_JOB_ID_SCOPE_MISMATCH",
            verified_cause="source_job_id en requested_constraints no coincide con el handoff.",
            required_action="RECONCILE_SOURCE_JOB_ID_WITH_OWNER",
            recommended_sub_mode="CONTINUE_PENDING_BY_ID",
        )
    choice = resolve_executor_for_handoff({**record, "requested_capability": options[0]})
    if choice.get("resolved") is not True or choice.get("auto_dispatch_allowed") is not True:
        return decision(
            "REQUIRE_OWNER_REVIEW",
            reason_code="EXECUTOR_RESOLUTION_NOT_AUTO_DISPATCHABLE",
            verified_cause=f"La capacidad candidata {options[0]} no es auto-despachable sin revisión del propietario {target}.",
            required_action="OWNER_CONFIRM_OR_EXECUTE_CAPABILITY",
            recommended_sub_mode="CONTINUE_PENDING_BY_ID",
        )
    return decision(
        "VALIDATE_READONLY_BINDING",
        options[0],
        reason_code="UNAMBIGUOUS_READONLY_BINDING_READY",
        verified_cause=f"Capacidad READ_ONLY unívoca {options[0]} lista para vinculación gobernada.",
        required_action="BIND_AND_DISPATCH_READONLY",
        recommended_sub_mode="CONTINUE_PENDING_BY_ID",
    )
