"""Registered semantic capabilities for the remote Worker ingress.

The public semantic boundary never accepts raw Worker actions/checks. Each
capability expands an objective into one deterministic Worker request.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping


class SemanticCapabilityError(ValueError):
    pass


@dataclass(frozen=True)
class SemanticCapability:
    code: str
    modes: tuple[str, ...]
    builder: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None
    submitter: Callable[
        [Mapping[str, Any], Mapping[str, Any]],
        dict[str, Any],
    ] | None = None


_CAPABILITIES: dict[str, SemanticCapability] = {}


def register_capability(capability: SemanticCapability) -> None:
    code = str(capability.code or "").strip().upper()
    if not code:
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_CODE_REQUIRED")
    if code in _CAPABILITIES:
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_DUPLICATE")
    if not capability.modes:
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_MODE_REQUIRED")
    if (capability.builder is None) == (capability.submitter is None):
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_HANDLER_INVALID")
    _CAPABILITIES[code] = capability


def registered_capabilities() -> tuple[str, ...]:
    return tuple(sorted(_CAPABILITIES))


def resolve_capability(code: str) -> SemanticCapability:
    value = str(code or "").strip().upper()
    capability = _CAPABILITIES.get(value)
    if capability is None:
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_UNKNOWN")
    return capability


def _read_only_canary_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    constraints = request.get("constraints")
    constraints = dict(constraints) if isinstance(constraints, Mapping) else {}
    if constraints:
        unknown = sorted(constraints)
        raise SemanticCapabilityError(
            "SEMANTIC_CONSTRAINTS_UNSUPPORTED:" + ",".join(unknown)
        )

    bounded_context = str(request.get("bounded_context") or "").strip().upper()
    return {
        "actions": [],
        "checks": [{"type": "git_diff_check"}],
        "scheduling": {
            "project_id": "EDARSAHUB",
            "bounded_context": bounded_context,
            "priority_class": "NORMAL",
            "fairness_weight": 1,
            "max_parallelism": 1,
            "resource_claims": [],
            "conflict_domains": [bounded_context],
        },
    }


register_capability(
    SemanticCapability(
        code="READ_ONLY_CANARY",
        modes=("READ_ONLY",),
        builder=_read_only_canary_builder,
    )
)

# Bounded repository inspection only. No caller-supplied paths, search terms,
# actions or checks cross the semantic boundary.
_RH_OFFBOARDING_AUDIT_REQUEST = {
    "paths": ["backend/modules", "frontend/src", "tools/mirror_sync"],
    "search_terms": [
        "finiquito", "liquidacion", "liquidación", "baja", "offboarding",
        "nomina", "nómina", "payroll", "clearance", "entrega de equipo",
        "desvinculacion", "desvinculación", "prestaciones",
    ],
    "max_results": 200,
}


def _repository_contract_audit_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    constraints = request.get("constraints")
    if constraints is not None and (
        not isinstance(constraints, Mapping) or bool(constraints)
    ):
        raise SemanticCapabilityError("SEMANTIC_CONSTRAINTS_UNSUPPORTED")
    bounded_context = str(request.get("bounded_context") or "").strip().upper()
    if bounded_context != "RH":
        raise SemanticCapabilityError("SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED")
    return {
        "actions": [],
        "checks": [
            {
                "type": "repository_contract_audit",
                "request": {
                    **_RH_OFFBOARDING_AUDIT_REQUEST,
                    "paths": list(_RH_OFFBOARDING_AUDIT_REQUEST["paths"]),
                    "search_terms": list(_RH_OFFBOARDING_AUDIT_REQUEST["search_terms"]),
                },
            },
        ],
        "scheduling": {
            "project_id": "EDARSAHUB",
            "bounded_context": bounded_context,
            "priority_class": "NORMAL",
            "fairness_weight": 1,
            "max_parallelism": 1,
            "resource_claims": [],
            "conflict_domains": [bounded_context],
        },
    }


register_capability(
    SemanticCapability(
        code="REPOSITORY_CONTRACT_AUDIT",
        modes=("READ_ONLY",),
        builder=_repository_contract_audit_builder,
    )
)


# G3 - Additional bounded semantic READ_ONLY capabilities.
import re as _g3_re

_G3_JOB_ID = _g3_re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")
_G3_TERM = _g3_re.compile(r"^[A-Za-z0-9_.-]{2,64}$")
_G3_PATH = _g3_re.compile(r"^[A-Za-z0-9_./-]+$")
_G3_ROOTS = (
    "backend/modules/",
    "backend/tests/",
    "frontend/src/",
    "tools/mirror_sync/",
)

# READ_ONLY repository audits may inspect Core contracts, while mutation
# capabilities intentionally remain restricted to _G3_ROOTS.
_G3_AUDIT_ROOTS = _G3_ROOTS + ("backend/core/",)
_G3_AUDIT_CONTEXT_PATHS: dict[str, frozenset[str]] = {
    "BOS.V1.QUALITY": frozenset({
        "backend/server.py",
        "backend/tests_guardrails/test_no_hardcode_unidades.py",
    }),
    "COMUNICACIONES_CFDI": frozenset({
        "backend/routes/portal_proveedores.py",
        "backend/routes/portal_proveedores_repository_sql.py",
    }),
    "CONEXIONES_COMUNICACIONES": frozenset({
        "backend/core/server_registry.py",
        "backend/server.py",
    }),
}
_G3_DENIED = {
    ".git", ".env", ".venv", "venv",
    "node_modules", "__pycache__", "dist", "build",
}
_G3_SENSITIVE = (
    "secret", "credential", "password", "token",
    "private_key", "api_key",
)

def _g3_context(request):
    context = str(request.get("bounded_context") or "").strip().upper()
    if not _g3_re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{1,119}", context):
        raise SemanticCapabilityError("SEMANTIC_CONTEXT_INVALID")
    return context

def _g3_constraints(request, allowed):
    value = request.get("constraints")
    if not isinstance(value, Mapping):
        raise SemanticCapabilityError("SEMANTIC_CONSTRAINTS_INVALID")
    if set(value) - set(allowed):
        raise SemanticCapabilityError("SEMANTIC_CONSTRAINTS_UNSUPPORTED")
    return dict(value)

def _g3_scheduling(context):
    return {
        "project_id": "EDARSAHUB",
        "bounded_context": context,
        "priority_class": "NORMAL",
        "fairness_weight": 1,
        "max_parallelism": 1,
        "resource_claims": [],
        "conflict_domains": [context],
    }

def _g3_repository_builder(request):
    context = _g3_context(request)
    c = _g3_constraints(
        request, {"paths", "search_terms", "max_results"}
    )
    paths = c.get("paths")
    terms = c.get("search_terms")
    limit = c.get("max_results", 100)

    if not isinstance(paths, list) or not 1 <= len(paths) <= 20:
        raise SemanticCapabilityError("SEMANTIC_PATHS_INVALID")
    if not isinstance(terms, list) or not 1 <= len(terms) <= 20:
        raise SemanticCapabilityError("SEMANTIC_TERMS_INVALID")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise SemanticCapabilityError("SEMANTIC_LIMIT_INVALID")

    for value in paths:
        if not isinstance(value, str) or not _G3_PATH.fullmatch(value):
            raise SemanticCapabilityError("SEMANTIC_PATH_INVALID")

        # Directory paths ending in / are valid.
        parts = value.rstrip("/").split("/")

        if (
            (not value.startswith(_G3_AUDIT_ROOTS)
             and value not in _G3_AUDIT_CONTEXT_PATHS.get(context, frozenset()))
            or any(p in ("", ".", "..") for p in parts)
            or any(p in _G3_DENIED for p in parts)
            or any(
                marker in p.lower()
                for p in parts
                for marker in _G3_SENSITIVE
            )
        ):
            raise SemanticCapabilityError("SEMANTIC_PATH_FORBIDDEN")

    if any(
        not isinstance(t, str) or not _G3_TERM.fullmatch(t)
        for t in terms
    ):
        raise SemanticCapabilityError("SEMANTIC_TERMS_INVALID")

    return {
        "actions": [],
        "checks": [{
            "type": "repository_contract_audit",
            "request": {
                "paths": paths,
                "search_terms": terms,
                "max_results": limit,
            },
        }],
        "scheduling": _g3_scheduling(context),
    }

def _g3_result_builder(request):
    context = _g3_context(request)
    c = _g3_constraints(request, {"source_job_id"})
    job_id = c.get("source_job_id")

    if not isinstance(job_id, str) or not _G3_JOB_ID.fullmatch(job_id):
        raise SemanticCapabilityError("SEMANTIC_SOURCE_JOB_INVALID")

    return {
        "actions": [],
        "checks": [{
            "type": "worker_result_semantic_extract",
            "request": {
                "source_result": {
                    "job_id": job_id,
                    "branch": "worker/results",
                    "path": (
                        "worker_queue/results/"
                        + job_id + ".json"
                    ),
                },
            },
        }],
        "scheduling": _g3_scheduling(context),
    }

register_capability(
    SemanticCapability(
        code="REPOSITORY_CONTRACT_AUDIT_BOUNDED",
        modes=("READ_ONLY",),
        builder=_g3_repository_builder,
    )
)

register_capability(
    SemanticCapability(
        code="WORKER_RESULT_SEMANTIC_EXTRACT",
        modes=("READ_ONLY",),
        builder=_g3_result_builder,
    )
)


# D2.2 - Bounded Worker Repair semantic mutation boundary.
# The caller never provides Worker actions/checks/paths. The declared
# Maintenance incident and registered Repair capability own the mutation scope.
_WORKER_REPAIR_CONTEXT = "WORKER_RUNTIME_CONVERGENCE"
_WORKER_REPAIR_CODE = _g3_re.compile(r"^[A-Z0-9][A-Z0-9._-]{2,120}$")


def _worker_repair_bounded_submitter(
    request: Mapping[str, Any],
    requester: Mapping[str, Any],
) -> dict[str, Any]:
    context = _g3_context(request)
    if context != _WORKER_REPAIR_CONTEXT:
        raise SemanticCapabilityError("SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED")

    c = _g3_constraints(
        request,
        {"incident_id", "capability_code"},
    )
    incident_id = c.get("incident_id")
    capability_code = c.get("capability_code")

    if (
        not isinstance(incident_id, str)
        or not _G3_JOB_ID.fullmatch(incident_id)
    ):
        raise SemanticCapabilityError("SEMANTIC_INCIDENT_ID_INVALID")
    if (
        not isinstance(capability_code, str)
        or not _WORKER_REPAIR_CODE.fullmatch(capability_code.upper())
    ):
        raise SemanticCapabilityError("SEMANTIC_REPAIR_CAPABILITY_INVALID")

    clean_cap_code = capability_code.upper()
    if clean_cap_code == "RUNTIME_CONVERGENCE_RECOVERY":
        from tools.mirror_sync import worker_control_plane
        from tools.mirror_sync import worker_maintenance_runtime as _maint
        from tools.mirror_sync.worker_requester_rbac import authorize_requester

        auth_res = authorize_requester(dict(requester))
        if not isinstance(auth_res, dict) or auth_res.get("allowed") is not True:
            reason = str((auth_res or {}).get("reason") or "DENIED") if isinstance(auth_res, dict) else "DENIED"
            raise SemanticCapabilityError(f"REPAIR_RBAC_DENIED:{reason}")
        try:
            _maint.declare_runtime_incident(
                incident_id,
                ["tools/mirror_sync/worker_control_plane.py"],
                problem_signature="RUNTIME_CONVERGENCE_RECOVERY",
                capability_code="RUNTIME_CONVERGENCE_RECOVERY",
                requester=dict(requester),
            )
        except ValueError:
            pass
        try:
            result = worker_control_plane.execute_bounded_runtime_convergence_recovery(
                incident_id=incident_id,
                requester_email=str(requester.get("email") or ""),
            )
        except ValueError as exc:
            raise SemanticCapabilityError(str(exc)) from exc
        if not isinstance(result, dict) or result.get("production_touched") is not False:
            raise SemanticCapabilityError("SEMANTIC_REPAIR_PRODUCTION_POLICY_VIOLATION")
        return result

    from tools.mirror_sync import worker_repair_planner

    try:
        worker_repair_planner.declare_registered_incident(
            incident_id,
            capability_code=clean_cap_code,
            requester=dict(requester),
        )
        result = worker_repair_planner.publish_planned_repair(
            incident_id,
            capability_code=clean_cap_code,
            requester=dict(requester),
        )
    except ValueError as exc:
        raise SemanticCapabilityError(str(exc)) from exc

    if not isinstance(result, dict):
        raise SemanticCapabilityError("SEMANTIC_REPAIR_INVALID_RESPONSE")
    if result.get("production_touched") is not False:
        raise SemanticCapabilityError("SEMANTIC_REPAIR_PRODUCTION_POLICY_VIOLATION")
    return result


register_capability(
    SemanticCapability(
        code="WORKER_REPAIR_BOUNDED",
        modes=("MUTATION",),
        submitter=_worker_repair_bounded_submitter,
    )
)


# Knowledge Loop - bounded local Worker failure evidence.
# The semantic caller supplies only a canonical source_job_id.
def _worker_result_detail_builder(request):
    context = _g3_context(request)

    c = _g3_constraints(
        request,
        {"source_job_id"},
    )

    job_id = c.get("source_job_id")

    if (
        not isinstance(job_id, str)
        or not _G3_JOB_ID.fullmatch(job_id)
    ):
        raise SemanticCapabilityError(
            "SEMANTIC_SOURCE_JOB_INVALID"
        )

    return {
        "actions": [],
        "checks": [
            {
                "type": "worker_result_detail_read",
                "request": {
                    "job_id": job_id,
                },
            },
        ],
        "scheduling": _g3_scheduling(
            context
        ),
    }


register_capability(
    SemanticCapability(
        code="WORKER_RESULT_DETAIL_READ",
        modes=("READ_ONLY",),
        builder=_worker_result_detail_builder,
    )
)

# G4 Maintenance history: expose only the already-registered, bounded,
# sanitizing Worker check. The optional selector is a canonical source_job_id;
# callers still cannot supply paths, actions, commands or arbitrary checks.
def _maintenance_history_readonly_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = str(request.get("bounded_context") or "").strip().upper()
    if context != "WORKER_REPAIR_KNOWLEDGE_LOOP":
        raise SemanticCapabilityError("SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED")

    constraints = _g3_constraints(request, {"source_job_id"})
    source_job_id = constraints.get("source_job_id")
    check: dict[str, Any] = {
        "type": "worker_maintenance_history_readonly",
    }

    if source_job_id is not None:
        if (
            not isinstance(source_job_id, str)
            or not _G3_JOB_ID.fullmatch(source_job_id.strip())
        ):
            raise SemanticCapabilityError("SEMANTIC_SOURCE_JOB_INVALID")
        check["request"] = {
            "source_job_id": source_job_id.strip(),
        }

    return {
        "actions": [],
        "checks": [check],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="WORKER_MAINTENANCE_HISTORY_READONLY",
        modes=("READ_ONLY",),
        builder=_maintenance_history_readonly_builder,
    )
)


# Extensible declarative READ_ONLY pytest certification registry, owned by the
# single canonical capability WORKER_PYTEST_CERTIFICATION_READONLY.
# Callers can never supply paths, commands, checks, actions, or arbitrary tests.
_WORKER_PYTEST_CONTEXT = "WORKER_REPAIR_KNOWLEDGE_LOOP"
_WORKER_PYTEST_TARGET = (
    "backend/tests/"
    "test_worker_repair_planner_canonical_ingress_capability.py"
)
_PYTEST_SUITE_ALLOWED_ROOTS: tuple[str, ...] = ("backend/tests/", "tools/tests/")
_PYTEST_SUITE_FORBIDDEN_TOKENS: tuple[str, ...] = (
    "uat",
    "e2e",
    "canary",
    "live_db",
    "real_db",
    "production",
    "destructive",
    "sql_write",
    "seed_exec",
)
_PYTEST_SUITE_ISOLATION_PROFILES = frozenset({"HERMETIC_READONLY", "STANDARD_READONLY"})
_PYTEST_SUITE_CONTEXT_RE = _g3_re.compile(r"^[A-Z0-9][A-Z0-9._-]{1,119}$")


@dataclass(frozen=True)
class PytestCertificationSuite:
    bounded_context: str
    paths: tuple[str, ...]
    tier: str = "UNIT_CONTRACT_READONLY"
    isolation: str = "HERMETIC_READONLY"
    requires_sql: bool = False
    requires_network: bool = False
    allows_server_import: bool = False


_PYTEST_CERTIFICATION_SUITES: dict[str, PytestCertificationSuite] = {}
_WORKER_PYTEST_FIXED_SUITES: dict[str, tuple[str, ...]] = {}


def _validate_pytest_suite_path(raw_path: Any) -> str:
    value = str(raw_path or "").strip()
    if (
        not value
        or ".." in value
        or value.startswith("/")
        or chr(92) in value
        or not value.endswith(".py")
        or not any(value.startswith(root) for root in _PYTEST_SUITE_ALLOWED_ROOTS)
    ):
        raise SemanticCapabilityError(f"PYTEST_SUITE_PATH_FORBIDDEN:{value}")
    lower = value.lower()
    for token in _PYTEST_SUITE_FORBIDDEN_TOKENS:
        if token in lower:
            raise SemanticCapabilityError(f"PYTEST_SUITE_PATH_UNSAFE:{token}")
    return value


def register_pytest_certification_suite(suite: PytestCertificationSuite) -> PytestCertificationSuite:
    """Register one immutable, audited, fail-closed READ_ONLY pytest suite for a domain."""
    if not isinstance(suite, PytestCertificationSuite):
        raise SemanticCapabilityError("PYTEST_SUITE_INVALID")
    context = str(suite.bounded_context or "").strip().upper()
    if not context or not _PYTEST_SUITE_CONTEXT_RE.fullmatch(context):
        raise SemanticCapabilityError("PYTEST_SUITE_CONTEXT_INVALID")
    if context in _PYTEST_CERTIFICATION_SUITES:
        raise SemanticCapabilityError(f"PYTEST_SUITE_DUPLICATE_DOMAIN:{context}")
    if suite.requires_sql is not False:
        raise SemanticCapabilityError("PYTEST_SUITE_SQL_FORBIDDEN")
    if suite.requires_network is not False:
        raise SemanticCapabilityError("PYTEST_SUITE_NETWORK_FORBIDDEN")
    if suite.allows_server_import is not False:
        raise SemanticCapabilityError("PYTEST_SUITE_SERVER_IMPORT_FORBIDDEN")
    isolation = str(suite.isolation or "").strip().upper()
    if isolation not in _PYTEST_SUITE_ISOLATION_PROFILES:
        raise SemanticCapabilityError(f"PYTEST_SUITE_ISOLATION_INVALID:{isolation}")
    if not isinstance(suite.paths, (tuple, list)) or not suite.paths:
        raise SemanticCapabilityError("PYTEST_SUITE_EMPTY")
    normalized_paths = tuple(_validate_pytest_suite_path(p) for p in suite.paths)
    if len(set(normalized_paths)) != len(normalized_paths):
        raise SemanticCapabilityError("PYTEST_SUITE_DUPLICATE_PATHS")
    normalized = PytestCertificationSuite(
        bounded_context=context,
        paths=normalized_paths,
        tier=str(suite.tier or "UNIT_CONTRACT_READONLY").strip().upper(),
        isolation=isolation,
        requires_sql=False,
        requires_network=False,
        allows_server_import=False,
    )
    _PYTEST_CERTIFICATION_SUITES[context] = normalized
    _WORKER_PYTEST_FIXED_SUITES[context] = normalized_paths
    return normalized


def pytest_certification_suites() -> dict[str, PytestCertificationSuite]:
    return dict(_PYTEST_CERTIFICATION_SUITES)


register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context=_WORKER_PYTEST_CONTEXT,
        paths=(_WORKER_PYTEST_TARGET,),
        isolation="STANDARD_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="IA_ASSISTANT",
        paths=(
            "backend/tests/test_ia_global_rbac_data_scope_r14.py",
            "backend/tests/test_ia_global_authorized_contract.py",
            "backend/tests/test_ia_contextual_comercial_contract.py",
            "backend/tests/test_comercial_analytics_tickets.py",
        ),
        isolation="STANDARD_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="BOS_EXECUTIVE",
        paths=(
            "backend/tests/test_bos_executive_e3a.py",
            "backend/tests/test_bos_executive_e3b.py",
            "backend/tests/test_bos_executive_e3c.py",
            "backend/tests/test_bos_executive_e3d.py",
        ),
        isolation="STANDARD_READONLY",
    )
)

# WK60 R2-B: Hermetically isolated audited domain suites (CAVA_SOCIOS & CAVAS_CORPORATIVAS).
# Strictly excludes gate12n_uat_controlled, gate13b_e2e_controlled, gate12m_canary,
# and server-coupled tests (test_cava_socios.py, test_cava_socios_persona_link.py).
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="CAVA_SOCIOS",
        paths=(
            "backend/tests/test_cava_socios_domain.py",
            "backend/tests/test_cava_socios_adapter_sdk.py",
            "backend/tests/test_cava_socios_blind_audit.py",
            "backend/tests/test_cava_socios_blind_audit_operational_service.py",
            "backend/tests/test_cava_socios_cienfuegos_legacy_adapter.py",
            "backend/tests/test_cava_socios_cienfuegos_legacy_dryrun.py",
            "backend/tests/test_cava_socios_evidence_chain.py",
            "backend/tests/test_cava_socios_migration_engine.py",
            "backend/tests/test_cavas_gate12e_bos_persona_link_contract.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="UNIVERSAL_AI_INTEGRATION",
        paths=(
            "backend/tests/test_ai_gateway_policy_adapter.py",
            "backend/tests/test_ai_inference_authority_p1c_p5.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)

register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="FIN_MARGENES",
        paths=(
            "backend/tests/test_comercial_pricing_guardrails.py",
            "backend/tests/test_costos_margenes_gate1_security_export_prices.py",
            "backend/tests/test_costos_margenes_gate2_cloudflare_perf_ux.py",
            "backend/tests/test_costos_margenes_listado_margen_atomico.py",
            "backend/tests/test_costos_margenes_p0_stale_sync_macrolote_b.py",
            "backend/tests/test_costos_margenes_resumen_canonico.py",
            "backend/tests/test_scheduler_sync_recetas_p0_macrolote_c1.py",
            "backend/tests/test_costos_margenes_gate3b_alertas_impacto_k.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)

register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="FINANZAS_CXP",
        paths=(
            "backend/tests/test_finanzas_cxp_conciliacion_integral_m4.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)

register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="PORTAL_PROVEEDORES",
        paths=(
            "backend/tests/test_portal_ppd_complements_m4.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)

register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="CAVAS_CORPORATIVAS",
        paths=(
            "backend/tests/test_cavas_corporativas_domain.py",
            "backend/tests/test_cavas_corporativas_repository.py",
            "backend/tests/test_cavas_corporativas_routes.py",
            "backend/tests/test_cavas_corporativas_service.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="JARVIS",
        paths=(
            "backend/tests/test_p0_jarvis_worker_autonomous_continuity.py",
            "backend/tests/test_jarvis_conciliacion_comercial.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="WORKER_SELF_HEALING",
        paths=(
            "backend/tests/test_worker_autonomous_self_healing_master.py",
            "backend/tests/test_worker_knowledge_loop_taxonomy_gate_d.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="WORKER_CONSOLE",
        paths=(
            "backend/tests/test_worker_console_contract.py",
            "backend/tests/test_worker_gate_m2_console_rbac_sql.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="WORKER_INGRESS",
        paths=(
            "backend/tests/test_worker_mcp_dev_ingress_gate_b.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="CENTRO_CONTROL_SECURITY",
        paths=(
            "backend/tests/test_centro_control_websocket_auth_rbac_p1.py",
            "backend/tests/test_centro_control_p2b_sql_persistence_contract.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="SEC_RBAC",
        paths=(
            "backend/tests/test_bos_usuarios_rbac_implementation_r1.py",
            "backend/tests/test_catalogos_workflow_privileged_routes_rbac.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)



register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="ARQ_COMMITS",
        paths=(
            "backend/tests/test_git_divergence_guard_r1.py",
            "backend/tests/test_git_divergence_guard_cli_and_finalize_parity.py",
            "backend/tests/test_universal_worker_scope_concurrency_policy.py",
            "backend/tests/test_universal_worker_deterministic_replay_concurrency.py",
            "backend/tests/test_worker_orphan_index_lock_selfheal.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)


register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="COMERCIAL_ANALYTICS",
        paths=(
            "backend/tests/test_comercial_temporal_selection.py",
            "backend/tests/test_comercial_v2_ventas_dia_fecha_operativa.py",
            "backend/tests/test_comercial_v2_periodos.py",
            "backend/tests/test_comercial_analytics_tickets.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)


register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="BOS.V1.QUALITY",
        paths=(
            "backend/tests/test_bos_v1_commercial_fallback_integrity.py",
            "backend/tests/test_bos_v1_unit_guardrail.py",
            "backend/tests/test_bos_v1_unit_guardrail_full.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)


def _worker_pytest_certification_readonly_builder(request):
    context = str(request.get("bounded_context") or "").strip().upper()
    suite = _PYTEST_CERTIFICATION_SUITES.get(context)
    if suite is None:
        raise SemanticCapabilityError(
            "SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED"
        )
    _g3_constraints(request, set())
    check: dict[str, Any] = {"type": "pytest", "paths": list(suite.paths)}
    if suite.isolation == "HERMETIC_READONLY":
        check["isolation"] = "HERMETIC_READONLY"
    return {
        "actions": [],
        "checks": [check],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="WORKER_PYTEST_CERTIFICATION_READONLY",
        modes=("READ_ONLY",),
        builder=_worker_pytest_certification_readonly_builder,
    )
)


# Gate B - Authorized declarative Development mutation semantic capability.
# Distinct from WORKER_REPAIR_BOUNDED (which stays scoped strictly to Worker runtime repairs).
# No shell commands, arbitrary SQL, delete_file, secrets, or Production paths are accepted.
import hashlib as _gate_b_hashlib
from pathlib import Path as _gate_b_Path

_DEV_REPO_ROOT = _gate_b_Path(__file__).resolve().parents[3]
_DEV_ALLOWED_OPERATIONS = frozenset(
    {"replace_text", "insert_before", "insert_after", "append_once", "write_file"}
)
_DEV_FORBIDDEN_PATH_TOKENS = (
    "production",
    "supervisor",
    "nginx",
    "credential",
    "secret",
    "password",
    "token",
    "private_key",
    "api_key",
    ".env",
)
_DEV_TEST_ROOTS = ("backend/tests/", "tools/tests/")
_DEV_VERIFICATION_TEST_EXTRA_ROOTS = ("backend/tests_guardrails/",)
_DEV_VERIFICATION_TEST_EXACT_PATHS = frozenset({
    "tools/mirror_sync/tests/test_universal_worker_runtime.py",
})
_DEV_VERIFICATION_TEST_FORBIDDEN_TOKENS = (
    ".env",
    "private_key",
    "credentials.json",
)

# Reviewed bounded-context ownership for legacy/non-module files.
# Default mutation scope remains _G3_ROOTS; contexts may only add exact paths.
_DEV_CONTEXT_PATH_OWNERSHIP: dict[str, frozenset[str]] = {
    "SCHEDULER": frozenset({
        "backend/core/scheduler/job_logger.py",
        "backend/core/scheduler/routes.py",
        "backend/core/scheduler/jobs/sync_comercial_v2_job.py",
        "backend/core/scheduler/jobs/sync_comercial_abiertas_v2_job.py",
        "backend/scripts/sync_comercial_v2_header_worker.py",
    }),
    "COMERCIAL_ANALYTICS": frozenset({
        "backend/core/kpis_canonicos/service.py",
        "backend/database/migrations/20261130_001_comercial_kpi_catalog_v1.sql",
        "backend/database/migrations/20261130_001_comercial_kpi_catalog_v1_rollback.sql",
        "backend/database/migrations/20261219_002_comercial_runtime_intradia.sql",
        "backend/database/migrations/20261219_002_comercial_runtime_intradia_rollback.sql",
    }),
    "BOS.V1.QUALITY": frozenset({
        "backend/server.py",
        "backend/tests_guardrails/test_no_hardcode_unidades.py",
    }),
    "AUTH_RBAC": frozenset({
        "backend/core/auth/sql_user_identity.py",
    }),
    "SQL_CONNECTIONS_8OF10": frozenset({
        "backend/core/pool.py",
        "backend/tools/edarsahub_sql_runner.py",
    }),
    "COMUNICACIONES_CFDI": frozenset({
        "backend/routes/portal_proveedores.py",
        "backend/routes/portal_proveedores_repository_sql.py",
    }),
    "WORKER_MCP": frozenset({
        "tools/tests/test_worker_mcp_gate2b.py",
    }),
    "COMERCIAL_POS": frozenset({
        "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia.sql",
        "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia_rollback.sql",
    }),
    "FINANZAS_CXP": frozenset({
        "backend/database/migrations/20261027_001_finanzas_cxp_payment_idempotency_guard.sql",
        "backend/database/migrations/20261027_001_finanzas_cxp_payment_idempotency_guard_rollback.sql",
        "backend/core/scheduler/jobs/cxp_sync_job.py",
    }),
    "CAVA_SOCIOS": frozenset({
        "backend/database/migrations/20261129_001_cava_socios_physical_discrepancy_cases.sql",
        "backend/database/migrations/20261129_001_cava_socios_physical_discrepancy_cases_rollback.sql",
    }),
    "LOGISTICS": frozenset({
        "backend/database/migrations/20260930_001_logistica_multimodal_foundation.sql",
        "backend/database/migrations/20260930_001_logistica_multimodal_foundation_rollback.sql",
    }),
    "CONEXIONES_COMUNICACIONES": frozenset({
        "backend/core/server_registry.py",
        "backend/database/migrations/20260909_002_communications_queue_rbac.sql",
        "backend/database/migrations/20260909_002_communications_queue_rbac_rollback.sql",
        "backend/server.py",
    }),
    "RH": frozenset({
        "backend/database/migrations/20261128_002_rh_integridad_case_access.sql",
        "backend/database/migrations/20261128_002_rh_integridad_case_access_rollback.sql",
    }),
    "SEC_RBAC": frozenset({
        "backend/database/migrations/20261201_001_sec_rbac_remote_access_catalog.sql",
        "backend/database/migrations/20261201_001_sec_rbac_remote_access_catalog_rollback.sql",
        "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos.sql",
        "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos_rollback.sql",
        "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a.sql",
        "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a_rollback.sql",
        "backend/core/auth/sql_user_identity.py",
        "backend/core/corporate_filters/request_resolver.py",
        "backend/core/rbac/middleware.py",
        "backend/core/rbac/routes.py",
        "backend/core/rbac/service.py",
        "backend/core/rbac_helper.py",
        "backend/core/rbac_helper_sql.py",
        "backend/core/rbac_sql/service.py",
        "backend/core/security.py",
        "backend/core/user_access_context.py",
    }),
    "FIN_DOCUMENT_EDITION": frozenset({
        "backend/database/migrations/20261204_002_fin_document_edition_g3b_persistence.sql",
        "backend/database/migrations/20261204_002_fin_document_edition_g3b_persistence_rollback.sql",
    }),
    "INVENTARIOS": frozenset({
        "backend/database/migrations/20261205_001_inventarios_tablajeria_transformacion_tipos.sql",
        "backend/database/migrations/20261205_001_inventarios_tablajeria_transformacion_tipos_rollback.sql",
    }),
    "INVENTARIOS_FISICOS": frozenset({
        "backend/core/scheduler/jobs/inventarios_detector_job.py",
        "backend/core/inventory_analysis_core.py",
    }),
    "HOSPITALITY": frozenset({
        "docs/hospitality/architecture/EHAB_00_INDICE_MAESTRO.md",
        "docs/hospitality/BLUEPRINT_EDARSAHUB_HOSPITALITY_V1.md",
    }),
    "CATALOGO_AMPLIADO_NOTIFICATIONS": frozenset({
        "backend/database/migrations/20261210_002_catalogo_ampliado_nestor_enterprise_menu.sql",
        "backend/database/migrations/20261210_002_catalogo_ampliado_nestor_enterprise_menu_rollback.sql",
        "backend/database/validation/20261210_002_catalogo_ampliado_nestor_enterprise_menu_validation.sql",
        "backend/database/rollback/20261210_002_catalogo_ampliado_nestor_enterprise_menu_rollback.sql",
    }),
    "FIN_MARGENES": frozenset({
        "backend/core/scheduler/config.py",
        "backend/core/scheduler/scheduler_manager.py",
        "backend/tools/run_soft_insumos_github_owner.py",
        ".github/workflows/softrestaurant-insumos-catalog-clock.yml",
    }),
}

_DEV_SHA256_RE = _g3_re.compile(r"^[0-9a-f]{64}$")
_DEV_AUTH_REF_RE = _g3_re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{2,120}$")
_DEV_MAX_CHANGES = 15
_DEV_MAX_TESTS = 15
_DEV_MAX_TEXT_BYTES = 120_000


def _dev_context_owned_paths(context: str) -> frozenset[str]:
    return _DEV_CONTEXT_PATH_OWNERSHIP.get(
        str(context or "").strip().upper(),
        frozenset(),
    )


def _dev_validate_path(
    raw_path: Any,
    *,
    allowed_roots: tuple[str, ...] = _G3_ROOTS,
    context: str | None = None,
) -> str:
    if not isinstance(raw_path, str) or not _G3_PATH.fullmatch(raw_path):
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_INVALID")
    if raw_path.endswith("/"):
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_INVALID")
    parts = raw_path.split("/")
    root_allowed = raw_path.startswith(allowed_roots)
    exact_context_owned = bool(
        allowed_roots == _G3_ROOTS
        and raw_path in _dev_context_owned_paths(context or "")
    )
    if (
        (not root_allowed and not exact_context_owned)
        or any(p in ("", ".", "..") for p in parts)
        or any(p in _G3_DENIED for p in parts)
        or any(
            marker in p.lower()
            for p in parts
            for marker in _DEV_FORBIDDEN_PATH_TOKENS
        )
    ):
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_FORBIDDEN")
    return raw_path


def _dev_validate_verification_test_path(
    raw_path: Any,
    *,
    context: str | None = None,
) -> str:
    """Fail-closed validator exclusively for READ-ONLY pytest verification test paths.

    Resolves PC01 `AUTHORIZATION_TEST_PATH_FORBIDDEN` for legitimate committed `test_*.py`
    regression suites whose names reference security/production contracts (e.g.
    `test_scheduler_production_wake_contract.py`, `test_audit_relay_canonical_credentials_contract.py`)
    or reside in canonical guardrail/runtime test paths (`backend/tests_guardrails/test_*.py`,
    `tools/mirror_sync/tests/test_universal_worker_runtime.py`), WITHOUT expanding any write
    permissions or mutation roots (`_G3_ROOTS` / `_DEV_CONTEXT_PATH_OWNERSHIP`).
    """
    del context
    if not isinstance(raw_path, str) or not _G3_PATH.fullmatch(raw_path):
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_INVALID")
    if raw_path.endswith("/") or not raw_path.endswith(".py"):
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_INVALID")
    parts = raw_path.split("/")
    filename = parts[-1]
    if not filename.startswith("test_"):
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_FORBIDDEN")
    if (
        any(p in ("", ".", "..") for p in parts)
        or any(p in _G3_DENIED for p in parts)
        or any(
            marker in p.lower()
            for p in parts
            for marker in _DEV_VERIFICATION_TEST_FORBIDDEN_TOKENS
        )
    ):
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_FORBIDDEN")
    allowed_read_test_roots = _DEV_TEST_ROOTS + _DEV_VERIFICATION_TEST_EXTRA_ROOTS
    if not raw_path.startswith(allowed_read_test_roots) and raw_path not in _DEV_VERIFICATION_TEST_EXACT_PATHS:
        raise SemanticCapabilityError("SEMANTIC_DEV_PATH_FORBIDDEN")
    return raw_path


def _dev_apply_virtual_change(current_text: str, action: dict[str, Any]) -> str:
    op = action["type"]
    if op == "replace_text":
        old = action["old_text"]
        rep = action["replacement"]
        expected = int(action.get("expected_occurrences", 1))
        if current_text.count(old) != expected:
            raise SemanticCapabilityError("SEMANTIC_DEV_OLD_TEXT_OCCURRENCE_MISMATCH")
        return current_text.replace(old, rep)
    if op == "insert_before":
        anchor = action["anchor"]
        if current_text.count(anchor) != 1:
            raise SemanticCapabilityError("SEMANTIC_DEV_ANCHOR_MISMATCH")
        return current_text.replace(anchor, action["replacement"] + anchor, 1)
    if op == "insert_after":
        anchor = action["anchor"]
        if current_text.count(anchor) != 1:
            raise SemanticCapabilityError("SEMANTIC_DEV_ANCHOR_MISMATCH")
        return current_text.replace(anchor, anchor + action["replacement"], 1)
    if op == "append_once":
        rep = action["replacement"]
        if rep in current_text:
            return current_text
        return current_text + rep
    if op == "write_file":
        return action["content"]
    raise SemanticCapabilityError("SEMANTIC_DEV_OPERATION_FORBIDDEN")


def _dev_read_git_head_blob(rel_path: str) -> tuple[bool, bytes | None]:
    """Read committed HEAD blob bytes for rel_path without modifying the shared worktree."""
    import subprocess as _subprocess

    if not (_DEV_REPO_ROOT / ".git").exists():
        return False, None
    try:
        blob = _subprocess.run(
            ["git", "-C", str(_DEV_REPO_ROOT), "cat-file", "blob", f"HEAD:{rel_path}"],
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, _subprocess.SubprocessError):
        return False, None
    if blob.returncode != 0:
        return False, None
    return True, blob.stdout


def _development_mutation_bounded_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = _g3_context(request)
    c = _g3_constraints(
        request,
        {"change_spec", "verification_tests", "authorization_ref", "job_id_override"},
    )

    change_spec = c.get("change_spec")
    if not isinstance(change_spec, list) or not 1 <= len(change_spec) <= _DEV_MAX_CHANGES:
        raise SemanticCapabilityError("SEMANTIC_DEV_CHANGE_SPEC_INVALID")

    auth_ref = c.get("authorization_ref")
    if auth_ref is not None and (
        not isinstance(auth_ref, str) or not _DEV_AUTH_REF_RE.fullmatch(auth_ref.strip())
    ):
        raise SemanticCapabilityError("SEMANTIC_DEV_AUTHORIZATION_REF_INVALID")

    job_id_override = c.get("job_id_override")
    if job_id_override is not None and (
        not isinstance(job_id_override, str) or not _G3_JOB_ID.fullmatch(job_id_override.strip())
    ):
        raise SemanticCapabilityError("SEMANTIC_DEV_JOB_ID_OVERRIDE_INVALID")

    raw_tests = c.get("verification_tests", [])
    if not isinstance(raw_tests, list) or len(raw_tests) > _DEV_MAX_TESTS:
        raise SemanticCapabilityError("SEMANTIC_DEV_VERIFICATION_TESTS_INVALID")
    verified_tests: list[str] = []
    for test_path in raw_tests:
        clean_test = _dev_validate_verification_test_path(test_path, context=context)
        if not clean_test.endswith(".py"):
            raise SemanticCapabilityError("SEMANTIC_DEV_VERIFICATION_TESTS_INVALID")
        if clean_test not in verified_tests:
            verified_tests.append(clean_test)

    # Track virtual file state to support chained deterministic edits to the same file
    virtual_files: dict[str, str] = {}
    staged_reconciled_disk_bytes: dict[str, bytes] = {}
    built_actions: list[dict[str, Any]] = []
    initial_source_shas: dict[str, str] = {}
    touched_py_paths: list[str] = []

    for item in change_spec:
        if not isinstance(item, Mapping):
            raise SemanticCapabilityError("SEMANTIC_DEV_CHANGE_ITEM_INVALID")
        allowed_item_keys = {
            "operation",
            "path",
            "source_sha256",
            "expected_sha256",
            "old_text",
            "replacement",
            "anchor",
            "content",
            "expected_occurrences",
            "overwrite",
        }
        if set(item.keys()) - allowed_item_keys:
            raise SemanticCapabilityError("SEMANTIC_DEV_CHANGE_KEYS_UNSUPPORTED")

        op = str(item.get("operation") or "").strip()
        if op not in _DEV_ALLOWED_OPERATIONS:
            raise SemanticCapabilityError("SEMANTIC_DEV_OPERATION_FORBIDDEN")

        rel_path = _dev_validate_path(
            item.get("path"),
            context=context,
        )
        disk_path = _DEV_REPO_ROOT / rel_path
        from_disk_unvirtualized = rel_path not in virtual_files

        if not from_disk_unvirtualized:
            live_text = virtual_files[rel_path]
            disk_bytes: bytes | None = None
            file_exists = True
        elif disk_path.is_file():
            disk_bytes = disk_path.read_bytes()
            live_text = disk_bytes.decode("utf-8")
            file_exists = True
            initial_source_shas[rel_path] = _gate_b_hashlib.sha256(disk_bytes).hexdigest()
        else:
            disk_bytes = None
            live_text = ""
            file_exists = False

        raw_source_sha = item.get("source_sha256")
        raw_expected_sha = item.get("expected_sha256")
        if (
            isinstance(raw_source_sha, str)
            and isinstance(raw_expected_sha, str)
            and raw_source_sha.strip().lower() != raw_expected_sha.strip().lower()
        ):
            raise SemanticCapabilityError("SEMANTIC_SOURCE_SHA256_MISMATCH")
        supplied_sha = raw_source_sha if raw_source_sha is not None else raw_expected_sha
        if op == "write_file":
            content = item.get("content")
            if not isinstance(content, str) or not content:
                raise SemanticCapabilityError("SEMANTIC_DEV_CONTENT_REQUIRED")
            content_bytes = content.encode("utf-8")
            new_size = len(content_bytes)
            if new_size > _DEV_MAX_TEXT_BYTES:
                raise SemanticCapabilityError("SEMANTIC_DEV_CONTENT_TOO_LARGE")
            overwrite = bool(item.get("overwrite", False))
            actual_sha: str | None = None
            if file_exists and not overwrite:
                # Fail-closed staged new-file reconciliation: allow ONLY if file is absent in
                # committed HEAD and the untracked local file on disk is byte-for-byte identical
                # to the exact submitted content. Any other local file fails closed.
                in_head, _ = _dev_read_git_head_blob(rel_path) if from_disk_unvirtualized else (True, None)
                if (
                    from_disk_unvirtualized
                    and (_DEV_REPO_ROOT / ".git").exists()
                    and not in_head
                    and disk_bytes is not None
                    and disk_bytes == content_bytes
                ):
                    file_exists = False
                else:
                    raise SemanticCapabilityError("SEMANTIC_DEV_FILE_ALREADY_EXISTS")
            if file_exists:
                if not isinstance(supplied_sha, str) or not _DEV_SHA256_RE.fullmatch(supplied_sha.strip().lower()):
                    raise SemanticCapabilityError("SEMANTIC_SOURCE_SHA256_REQUIRED")
                supplied_low = supplied_sha.strip().lower()
                live_bytes = live_text.encode("utf-8")
                actual_sha = _gate_b_hashlib.sha256(live_bytes).hexdigest()
                if supplied_low != actual_sha and not (
                    not from_disk_unvirtualized
                    and rel_path in initial_source_shas
                    and supplied_low == initial_source_shas[rel_path]
                ):
                    # Fail-closed staged-target reconciliation: allow ONLY when committed HEAD:<rel>
                    # STILL matches supplied source_sha256 AND the final virtual state after all
                    # chained operations on rel_path matches local disk bytes exactly.
                    reconciled_head_bytes: bytes | None = None
                    if from_disk_unvirtualized and disk_bytes is not None:
                        in_head, head_bytes = _dev_read_git_head_blob(rel_path)
                        if (
                            in_head
                            and head_bytes is not None
                            and _gate_b_hashlib.sha256(head_bytes).hexdigest() == supplied_low
                        ):
                            reconciled_head_bytes = head_bytes
                    if reconciled_head_bytes is None:
                        raise SemanticCapabilityError("SEMANTIC_SOURCE_SHA256_MISMATCH")
                    live_bytes = reconciled_head_bytes
                    live_text = reconciled_head_bytes.decode("utf-8")
                    actual_sha = supplied_low
                    initial_source_shas[rel_path] = supplied_low
                    staged_reconciled_disk_bytes[rel_path] = disk_bytes
                if len(live_bytes) >= 4096 and new_size < int(len(live_bytes) * 0.75):
                    raise SemanticCapabilityError("SEMANTIC_DEV_WRITE_LARGE_SHRINK_BLOCKED")
            action: dict[str, Any] = {
                "type": "write_file",
                "path": rel_path,
                "content": content,
            }
            if file_exists and actual_sha is not None:
                action["source_sha256"] = actual_sha
                action["expected_sha256"] = actual_sha
            virtual_files[rel_path] = content
        else:
            if not file_exists:
                raise SemanticCapabilityError("SEMANTIC_SOURCE_FILE_MISSING")
            if not isinstance(supplied_sha, str) or not _DEV_SHA256_RE.fullmatch(supplied_sha.strip().lower()):
                raise SemanticCapabilityError("SEMANTIC_SOURCE_SHA256_REQUIRED")
            supplied_low = supplied_sha.strip().lower()
            actual_sha = _gate_b_hashlib.sha256(live_text.encode("utf-8")).hexdigest()
            staged_target_reconciled = False
            if supplied_low != actual_sha and not (
                not from_disk_unvirtualized
                and rel_path in initial_source_shas
                and supplied_low == initial_source_shas[rel_path]
            ):
                if from_disk_unvirtualized and disk_bytes is not None:
                    in_head, head_bytes = _dev_read_git_head_blob(rel_path)
                    if (
                        in_head
                        and head_bytes is not None
                        and _gate_b_hashlib.sha256(head_bytes).hexdigest() == supplied_low
                    ):
                        live_text = head_bytes.decode("utf-8")
                        actual_sha = supplied_low
                        initial_source_shas[rel_path] = supplied_low
                        staged_target_reconciled = True
                        staged_reconciled_disk_bytes[rel_path] = disk_bytes
                if not staged_target_reconciled:
                    raise SemanticCapabilityError("SEMANTIC_SOURCE_SHA256_MISMATCH")

            action = {
                "type": op,
                "path": rel_path,
                "source_sha256": actual_sha,
            }
            if op == "replace_text":
                old_text = item.get("old_text")
                replacement = item.get("replacement")
                expected_occ = item.get("expected_occurrences", 1)
                if not isinstance(old_text, str) or not old_text or not isinstance(replacement, str):
                    raise SemanticCapabilityError("SEMANTIC_DEV_REPLACE_FIELDS_INVALID")
                if type(expected_occ) is not int or not 1 <= expected_occ <= 20:
                    raise SemanticCapabilityError("SEMANTIC_DEV_EXPECTED_OCCURRENCES_INVALID")
                if len(replacement.encode("utf-8")) > _DEV_MAX_TEXT_BYTES:
                    raise SemanticCapabilityError("SEMANTIC_DEV_CONTENT_TOO_LARGE")
                action["old_text"] = old_text
                action["replacement"] = replacement
                action["expected_occurrences"] = expected_occ
            elif op in {"insert_before", "insert_after"}:
                anchor = item.get("anchor")
                replacement = item.get("replacement")
                if not isinstance(anchor, str) or not anchor or not isinstance(replacement, str):
                    raise SemanticCapabilityError("SEMANTIC_DEV_INSERT_FIELDS_INVALID")
                if len(replacement.encode("utf-8")) > _DEV_MAX_TEXT_BYTES:
                    raise SemanticCapabilityError("SEMANTIC_DEV_CONTENT_TOO_LARGE")
                action["anchor"] = anchor
                action["replacement"] = replacement
            elif op == "append_once":
                replacement = item.get("replacement")
                if not isinstance(replacement, str) or not replacement:
                    raise SemanticCapabilityError("SEMANTIC_DEV_APPEND_FIELDS_INVALID")
                if len(replacement.encode("utf-8")) > _DEV_MAX_TEXT_BYTES:
                    raise SemanticCapabilityError("SEMANTIC_DEV_CONTENT_TOO_LARGE")
                action["replacement"] = replacement
                action["expected_occurrences"] = 1

            after_text = _dev_apply_virtual_change(live_text, action)
            virtual_files[rel_path] = after_text

        built_actions.append(action)
        if rel_path.endswith(".py") and rel_path not in touched_py_paths:
            touched_py_paths.append(rel_path)

    # Fail-closed final target verification for staged shared-checkout reconciliation
    # across both single-op and chained multi-op edits on the same file.
    for rel_path, expected_disk_bytes in staged_reconciled_disk_bytes.items():
        final_text = virtual_files.get(rel_path)
        if final_text is None or final_text.encode("utf-8") != expected_disk_bytes:
            raise SemanticCapabilityError("SEMANTIC_SOURCE_SHA256_MISMATCH")

    checks: list[dict[str, Any]] = []
    if touched_py_paths:
        checks.append({"type": "py_compile", "paths": touched_py_paths})
    if verified_tests:
        checks.append({"type": "pytest", "paths": verified_tests})
    checks.append({"type": "git_diff_check"})

    scheduling = {
        "project_id": "EDARSAHUB",
        "bounded_context": context,
        "priority_class": "NORMAL",
        "fairness_weight": 1,
        "max_parallelism": 1,
        "resource_claims": [],
        "conflict_domains": ["GLOBAL_GIT_WRITER", context],
    }
    expansion: dict[str, Any] = {
        "actions": built_actions,
        "checks": checks,
        "scheduling": scheduling,
    }
    if auth_ref:
        expansion["authorization_ref"] = auth_ref.strip()
    if job_id_override:
        expansion["job_id_override"] = job_id_override.strip()
    return expansion


register_capability(
    SemanticCapability(
        code="DEVELOPMENT_MUTATION_BOUNDED",
        modes=("MUTATION",),
        builder=_development_mutation_bounded_builder,
    )
)


# The semantic surface retains MUTATION so the existing ingress RBAC applies.
# Only the service may translate this capability to the native SQL mode, after
# verifying a separate, exact SQL authorization. This builder never runs SQL.
_SQL_MIGRATION_CAPABILITY = "SQL_MIGRATION_DEVELOPMENT"
_SQL_MIGRATION_CONSTRAINTS = (
    "authorization_ref", "migration_path", "migration_sha256",
    "preflight_audit_profile", "post_audit_profile",
)


def _sql_migration_development_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    from tools.mirror_sync.readonly_audit_profiles import is_allowed_readonly_audit_profile

    if str(request.get("mode") or "").strip().upper() != "MUTATION":
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_MODE_MISMATCH")
    if set(request) - {
        "objective", "bounded_context", "capability", "mode", "request_key", "constraints",
    }:
        raise SemanticCapabilityError("SEMANTIC_SQL_MIGRATION_RAW_FIELDS_FORBIDDEN")
    context = _g3_context(request)
    constraints = _g3_constraints(request, _SQL_MIGRATION_CONSTRAINTS)
    if set(constraints) != set(_SQL_MIGRATION_CONSTRAINTS):
        raise SemanticCapabilityError("SEMANTIC_SQL_MIGRATION_CONSTRAINTS_REQUIRED")
    for key, value in constraints.items():
        if not isinstance(value, str) or not value or value != value.strip():
            raise SemanticCapabilityError(f"SEMANTIC_SQL_MIGRATION_CONSTRAINT_INVALID:{key}")
    if not _DEV_AUTH_REF_RE.fullmatch(constraints["authorization_ref"]):
        raise SemanticCapabilityError("SEMANTIC_SQL_MIGRATION_AUTHORIZATION_REF_INVALID")
    path = _dev_validate_path(
        constraints["migration_path"], allowed_roots=("backend/database/migrations/",),
    )
    if not path.endswith(".sql"):
        raise SemanticCapabilityError("SEMANTIC_SQL_MIGRATION_PATH_INVALID")
    if not _DEV_SHA256_RE.fullmatch(constraints["migration_sha256"]):
        raise SemanticCapabilityError("SEMANTIC_SQL_MIGRATION_SHA256_INVALID")
    for key in ("preflight_audit_profile", "post_audit_profile"):
        if not is_allowed_readonly_audit_profile(constraints[key]):
            raise SemanticCapabilityError(f"SEMANTIC_SQL_MIGRATION_PROFILE_FORBIDDEN:{key}")
    scheduling = _g3_scheduling(context)
    scheduling["conflict_domains"] = ["GLOBAL_GIT_WRITER", context]
    return {
        **constraints,
        "actions": [], "checks": [], "scheduling": scheduling,
    }


register_capability(
    SemanticCapability(
        code=_SQL_MIGRATION_CAPABILITY,
        modes=("MUTATION",),
        builder=_sql_migration_development_builder,
    )
)


# SQL connections 8/10 - fixed non-secret repository contract audit.
_SQL_CONNECTIONS_BOOTSTRAP_CONTEXT = "SQL_CONNECTIONS_8OF10"
_SQL_CONNECTIONS_BOOTSTRAP_REQUEST = {
    "paths": [
        "backend/core/centro_control/routes.py",
        "backend/core/config/edarsahub_config.py",
        "backend/core/sql_first/connection_factory.py",
        "backend/core/sql_first/db.py",
        "backend/core/connections/hrlectura_connection_factory.py",
        "backend/server.py",
    ],
    "search_terms": [
        "get_edarsahub_pymssql_connection",
        "EDARSAHUB_SQL_HOST",
        "EDARSAHUB_SQL_PORT",
        "EDARSAHUB_SQL_DATABASE",
        "EDARSAHUB_SQL_USER",
        "EDARSAHUB_SQL_PASSWORD",
        "_cc_sql_connection",
        "_cc_sql_env",
        "pymssql",
        "get_sql_connection",
    ],
    "max_results": 200,
}


def _sql_connections_bootstrap_readonly_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = _g3_context(request)
    if context != _SQL_CONNECTIONS_BOOTSTRAP_CONTEXT:
        raise SemanticCapabilityError("SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED")
    constraints = request.get("constraints")
    if constraints is not None and (
        not isinstance(constraints, Mapping) or bool(constraints)
    ):
        raise SemanticCapabilityError("SEMANTIC_CONSTRAINTS_UNSUPPORTED")
    return {
        "actions": [],
        "checks": [{
            "type": "repository_contract_audit",
            "request": {
                **_SQL_CONNECTIONS_BOOTSTRAP_REQUEST,
                "paths": list(_SQL_CONNECTIONS_BOOTSTRAP_REQUEST["paths"]),
                "search_terms": list(_SQL_CONNECTIONS_BOOTSTRAP_REQUEST["search_terms"]),
            },
        }],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="SQL_CONNECTIONS_BOOTSTRAP_READONLY",
        modes=("READ_ONLY",),
        builder=_sql_connections_bootstrap_readonly_builder,
    )
)


RAW_WORKER_FIELDS_FORBIDDEN: tuple[str, ...] = (
    "actions",
    "checks",
    "production_allowed",
    "requester",
    "target_repo",
    "target_branch",
)

_CAPABILITY_METADATA: dict[str, dict[str, Any]] = {
    "READ_ONLY_CANARY": {
        "bounded_context_rule": "ANY_VALID_TOKEN",
        "allowed_constraints": (),
        "allowed_path_roots": (),
    },
    "REPOSITORY_CONTRACT_AUDIT": {
        "bounded_context_rule": "RH",
        "allowed_constraints": (),
        "allowed_path_roots": ("backend/modules", "frontend/src", "tools/mirror_sync"),
    },
    "REPOSITORY_CONTRACT_AUDIT_BOUNDED": {
        "bounded_context_rule": "ANY_VALID_TOKEN",
        "allowed_constraints": ("max_results", "paths", "search_terms"),
        "allowed_path_roots": _G3_AUDIT_ROOTS,
        "bounded_context_path_ownership": _G3_AUDIT_CONTEXT_PATHS,
    },
    "WORKER_RESULT_SEMANTIC_EXTRACT": {
        "bounded_context_rule": "ANY_VALID_TOKEN",
        "allowed_constraints": ("source_job_id",),
        "allowed_path_roots": (),
    },
    "WORKER_RESULT_DETAIL_READ": {
        "bounded_context_rule": "ANY_VALID_TOKEN",
        "allowed_constraints": ("source_job_id",),
        "allowed_path_roots": (),
    },
    "WORKER_MAINTENANCE_HISTORY_READONLY": {
        "bounded_context_rule": "WORKER_REPAIR_KNOWLEDGE_LOOP",
        "allowed_constraints": ("source_job_id",),
        "allowed_path_roots": (),
    },
    "WORKER_PYTEST_CERTIFICATION_READONLY": {
        "bounded_context_rule": "|".join(sorted(_WORKER_PYTEST_FIXED_SUITES)),
        "allowed_constraints": (),
        "allowed_path_roots": (),
    },
    "WORKER_REPAIR_BOUNDED": {
        "bounded_context_rule": _WORKER_REPAIR_CONTEXT,
        "allowed_constraints": ("capability_code", "incident_id"),
        "allowed_path_roots": (),
    },
    "SQL_CONNECTIONS_BOOTSTRAP_READONLY": {
        "bounded_context_rule": _SQL_CONNECTIONS_BOOTSTRAP_CONTEXT,
        "allowed_constraints": (),
        "allowed_path_roots": ("backend/core", "backend/server.py"),
    },
    "DEVELOPMENT_MUTATION_BOUNDED": {
        "bounded_context_rule": "ANY_VALID_TOKEN",
        "allowed_constraints": (
            "authorization_ref",
            "change_spec",
            "job_id_override",
            "verification_tests",
        ),
        "allowed_path_roots": _G3_ROOTS,
        "bounded_context_path_ownership": _DEV_CONTEXT_PATH_OWNERSHIP,
    },
    _SQL_MIGRATION_CAPABILITY: {
        "bounded_context_rule": "ANY_VALID_TOKEN",
        "allowed_constraints": _SQL_MIGRATION_CONSTRAINTS,
        "allowed_path_roots": (),
    },
}


_BASE_REQUIRED_OBJECTIVE_FIELDS: tuple[str, ...] = (
    "objective",
    "bounded_context",
    "mode",
    "capability",
)


def _capability_contract_details(code: str, meta: Mapping[str, Any]) -> dict[str, Any]:
    """Derive dynamic contract metadata strictly from canonical validation rules."""
    ownership_map = {
        context: sorted(paths)
        for context, paths in (
            meta.get("bounded_context_path_ownership", {}) or {}
        ).items()
    }
    allowed_roots = list(meta.get("allowed_path_roots", ()))
    ownership: dict[str, Any] = {
        "allowed_path_roots": allowed_roots,
        "bounded_context_path_ownership": ownership_map,
    }

    if code == _SQL_MIGRATION_CAPABILITY:
        from tools.mirror_sync.readonly_audit_profiles import (
            _ALLOWED, SQL_RUNTIME_PRINCIPAL_PERMISSIONS_V1,
        )

        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": list(_SQL_MIGRATION_CONSTRAINTS),
            "allowed_operations": [_SQL_MIGRATION_CAPABILITY],
            "formats": {
                "authorization_ref": _DEV_AUTH_REF_RE.pattern,
                "migration_sha256": _DEV_SHA256_RE.pattern,
                "migration_path": "backend/database/migrations/*.sql",
            },
            "limits": {
                "native_mode": _SQL_MIGRATION_CAPABILITY,
                "registered_native_audit_profiles": sorted(_ALLOWED),
                "separate_sql_authorization_required": True,
                "one_job_per_sql_authorization": True,
                "forward_and_rollback_hashes_bound_to_consent": True,
                "dedicated_migration_writer_required": True,
                "canonical_writer_fallback_allowed": False,
                "inline_sql_allowed": False,
                "production_allowed": False,
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Ejecutar exclusivamente la migracion y auditorias aprobadas para Desarrollo.",
                "bounded_context": "WORKER_CONTROL_PLANE",
                "mode": "MUTATION", "capability": code,
                "constraints": {
                    "authorization_ref": "GO-SQL-MIGRATION-REQUIRES-HUMAN-CONSENT",
                    "migration_path": "backend/database/migrations/reviewed_migration.sql",
                    "migration_sha256": "0" * 64,
                    "preflight_audit_profile": SQL_RUNTIME_PRINCIPAL_PERMISSIONS_V1,
                    "post_audit_profile": SQL_RUNTIME_PRINCIPAL_PERMISSIONS_V1,
                },
            },
        }

    if code == "DEVELOPMENT_MUTATION_BOUNDED":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["change_spec"],
            "allowed_operations": sorted(_DEV_ALLOWED_OPERATIONS),
            "formats": {
                "source_sha256": _DEV_SHA256_RE.pattern,
                "expected_sha256": _DEV_SHA256_RE.pattern,
                "authorization_ref": _DEV_AUTH_REF_RE.pattern,
                "job_id_override": _G3_JOB_ID.pattern,
                "path": _G3_PATH.pattern,
            },
            "limits": {
                "max_changes": _DEV_MAX_CHANGES,
                "max_verification_tests": _DEV_MAX_TESTS,
                "max_text_bytes": _DEV_MAX_TEXT_BYTES,
                "expected_occurrences_range": [1, 20],
                "verification_test_roots": list(_DEV_TEST_ROOTS),
                "write_file_large_shrink_min_ratio": 0.75,
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Aplicar cambio acotado y validado en Desarrollo.",
                "bounded_context": "WORKER_MCP",
                "mode": "MUTATION",
                "capability": "DEVELOPMENT_MUTATION_BOUNDED",
                "request_key": "example-dev-mutation-r1",
                "constraints": {
                    "authorization_ref": "GO-EXAMPLE-REF",
                    "change_spec": [
                        {
                            "operation": "replace_text",
                            "path": "backend/modules/worker_mcp/server.py",
                            "source_sha256": "0" * 64,
                            "old_text": "OLD",
                            "replacement": "NEW",
                            "expected_occurrences": 1,
                        }
                    ],
                    "verification_tests": ["backend/tests/test_worker_mcp_dev_ingress_gate_b.py"],
                },
            },
        }

    if code == "REPOSITORY_CONTRACT_AUDIT_BOUNDED":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["paths", "search_terms"],
            "allowed_operations": [],
            "formats": {
                "path": _G3_PATH.pattern,
                "search_term": _G3_TERM.pattern,
            },
            "limits": {
                "paths_count_range": [1, 20],
                "search_terms_count_range": [1, 20],
                "max_results_range": [1, 100],
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Auditar contratos en modo READ_ONLY.",
                "bounded_context": "WORKER_INGRESS",
                "mode": "READ_ONLY",
                "capability": "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
                "constraints": {
                    "paths": ["backend/modules/worker_ingress/routes.py"],
                    "search_terms": ["preflight_semantic_objective"],
                    "max_results": 20,
                },
            },
        }

    if code in {"WORKER_RESULT_SEMANTIC_EXTRACT", "WORKER_RESULT_DETAIL_READ"}:
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["source_job_id"],
            "allowed_operations": [],
            "formats": {"source_job_id": _G3_JOB_ID.pattern},
            "limits": {},
            "ownership": ownership,
            "safe_example": {
                "objective": "Leer evidencia terminal sanitizada de un job.",
                "bounded_context": "WORKER_REPAIR_KNOWLEDGE_LOOP",
                "mode": "READ_ONLY",
                "capability": code,
                "constraints": {"source_job_id": "SEM-REQUEST-EXAMPLE0001"},
            },
        }

    if code == "WORKER_MAINTENANCE_HISTORY_READONLY":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": [],
            "allowed_operations": [],
            "formats": {"source_job_id": _G3_JOB_ID.pattern},
            "limits": {},
            "ownership": ownership,
            "safe_example": {
                "objective": "Consultar Maintenance History pseudonimizado.",
                "bounded_context": "WORKER_REPAIR_KNOWLEDGE_LOOP",
                "mode": "READ_ONLY",
                "capability": code,
                "constraints": {"source_job_id": "SEM-REQUEST-EXAMPLE0001"},
            },
        }

    if code == "WORKER_PYTEST_CERTIFICATION_READONLY":
        ownership["fixed_suites"] = {
            ctx: list(paths) for ctx, paths in sorted(_WORKER_PYTEST_FIXED_SUITES.items())
        }
        ownership["registered_suite_domains"] = sorted(_PYTEST_CERTIFICATION_SUITES)
        ownership["suite_isolation_profiles"] = {
            ctx: suite.isolation for ctx, suite in sorted(_PYTEST_CERTIFICATION_SUITES.items())
        }
        ownership["suite_path_counts"] = {
            ctx: len(suite.paths) for ctx, suite in sorted(_PYTEST_CERTIFICATION_SUITES.items())
        }
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": [],
            "allowed_operations": [],
            "formats": {},
            "limits": {
                "fixed_suites_only": True,
                "hermetic_isolation_default": "HERMETIC_READONLY",
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Ejecutar suite pytest fija certificada READ_ONLY.",
                "bounded_context": _WORKER_PYTEST_CONTEXT,
                "mode": "READ_ONLY",
                "capability": code,
                "constraints": {},
            },
        }

    if code == "WORKER_REPAIR_BOUNDED":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["incident_id", "capability_code"],
            "allowed_operations": [],
            "formats": {
                "incident_id": _G3_JOB_ID.pattern,
                "capability_code": _WORKER_REPAIR_CODE.pattern,
            },
            "limits": {
                "convergence_recovery_capability": "RUNTIME_CONVERGENCE_RECOVERY",
                "arbitrary_shell_forbidden": True,
                "production_allowed": False,
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Ejecutar reparacion declarativa registrada.",
                "bounded_context": _WORKER_REPAIR_CONTEXT,
                "mode": "MUTATION",
                "capability": code,
                "constraints": {
                    "incident_id": "INCIDENT-EXAMPLE-R1",
                    "capability_code": "CAPABILITY_EXAMPLE",
                },
            },
        }

    if code == _COA_GATE6F_CAPABILITY:
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["authorization_ref"],
            "allowed_operations": [],
            "formats": {"authorization_ref": _DEV_AUTH_REF_RE.pattern},
            "limits": {},
            "ownership": ownership,
            "safe_example": {
                "objective": "Ejecutar seed fiscal COA autorizado en Desarrollo.",
                "bounded_context": _COA_GATE6F_CONTEXT,
                "mode": "MUTATION",
                "capability": code,
                "constraints": {"authorization_ref": _COA_GATE6F_AUTH_REF},
            },
        }

    if code == "SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": [],
            "allowed_operations": [],
            "formats": {},
            "limits": {
                "fixed_readonly_sql_queries": len(_SEC_RBAC_GATE1B_QUERIES),
                "covered_permissions": list(_SEC_RBAC_GATE1B_COVERED_PERMISSIONS),
                "scope_note": (
                    "Perfil fijo Gate 1B: solo consulta CARGOS_*, RESPONSABILIDAD_*, "
                    "NOTIFICACIONES_* y RBAC_ADMIN. NO acredita otros permisos como SERVIDORES_EJECUTAR."
                ),
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Auditar matriz RBAC SQL en modo READ_ONLY_SQL.",
                "bounded_context": "SEC_RBAC",
                "mode": "READ_ONLY_SQL",
                "capability": code,
                "constraints": {},
            },
        }

    if code == "SQL_READONLY_PROFILE_AUDIT":
        profiles_meta = {
            p_code: {
                "bounded_contexts": list(prof.bounded_contexts),
                "source": prof.source,
                "login_policy": prof.login_policy,
                "query_count": len(prof.queries),
                "description": prof.description,
            }
            for p_code, prof in sorted(_SQL_READONLY_PROFILES.items())
        }
        ownership["registered_sql_readonly_profiles"] = sorted(_SQL_READONLY_PROFILES)
        ownership["sql_readonly_profiles"] = profiles_meta
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["profile_code"],
            "allowed_operations": [],
            "formats": {"profile_code": _SQL_PROFILE_CODE_RE.pattern},
            "limits": {
                "arbitrary_sql_forbidden": True,
                "login_policy": "HRLectura",
                "source": "EDARSAHUB",
                "registered_profiles_count": len(_SQL_READONLY_PROFILES),
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Ejecutar perfil SQL READ_ONLY reutilizable certificado bajo HRLectura.",
                "bounded_context": "UNIDADES_NEGOCIO",
                "mode": "READ_ONLY_SQL",
                "capability": code,
                "constraints": {"profile_code": "UNIDADES_NEGOCIO_CANONICAL_CATALOG"},
            },
        }

    if code == "SQL_LAB_METADATA_PROFILE_AUDIT":
        lab_profiles_meta = {
            p_code: {
                "bounded_contexts": list(prof.bounded_contexts),
                "system_family": prof.system_family,
                "source": prof.source,
                "accreditation_status": (
                    "ACCREDITED_RUNTIME_BOUND" if prof.attestation is not None else "PENDING_DBA_ACCREDITATION"
                ),
                "accreditation_ready": prof.attestation is not None,
                "attestation_id": prof.attestation.attestation_id if prof.attestation else None,
                "authorization_ref": prof.attestation.authorization_ref if prof.attestation else None,
                "attestation_expires_at_utc": prof.attestation.expires_at_utc if prof.attestation else None,
                "login_policy": prof.login_policy,
                "metadata_only": prof.metadata_only,
                "non_production_only": prof.non_production_only,
                "query_count": len(prof.queries),
                "description": prof.description,
            }
            for p_code, prof in sorted(sql_lab_metadata_profiles().items())
        }
        ownership["registered_sql_lab_metadata_profiles"] = sorted(_SQL_LAB_METADATA_PROFILES)
        ownership["sql_lab_metadata_profiles"] = lab_profiles_meta
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["profile_code"],
            "allowed_operations": [],
            "formats": {"profile_code": _SQL_PROFILE_CODE_RE.pattern},
            "limits": {
                "arbitrary_sql_forbidden": True,
                "business_tables_forbidden": True,
                "metadata_only": True,
                "non_production_only": True,
                "runtime_identity_binding_required": True,
                "authenticated_revocable_dba_authority_required": True,
                "login_policy": "HRLectura",
                "source": "SERVER",
                "registered_profiles_count": len(_SQL_LAB_METADATA_PROFILES),
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Ejecutar perfil sellado metadata-only en laboratorio acreditado de SoftRestaurant o ManagementPro.",
                "bounded_context": "INTEGRACIONES",
                "mode": "READ_ONLY_SQL",
                "capability": code,
                "constraints": {"profile_code": "LAB_SOFTRESTAURANT_SCHEMA_METADATA_V1"},
            },
        }

    if code == "SQL_CONNECTIONS_BOOTSTRAP_READONLY":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": [],
            "allowed_operations": [],
            "formats": {},
            "limits": {"max_results": _SQL_CONNECTIONS_BOOTSTRAP_REQUEST["max_results"]},
            "ownership": ownership,
            "safe_example": {
                "objective": "Auditar bootstrap de conexiones SQL en modo READ_ONLY.",
                "bounded_context": _SQL_CONNECTIONS_BOOTSTRAP_CONTEXT,
                "mode": "READ_ONLY",
                "capability": code,
                "constraints": {},
            },
        }

    if code == "REPOSITORY_CONTRACT_AUDIT":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": [],
            "allowed_operations": [],
            "formats": {},
            "limits": {"max_results": _RH_OFFBOARDING_AUDIT_REQUEST["max_results"]},
            "ownership": ownership,
            "safe_example": {
                "objective": "Auditar contratos RH en modo READ_ONLY.",
                "bounded_context": "RH",
                "mode": "READ_ONLY",
                "capability": code,
                "constraints": {},
            },
        }

    if code == "CROSS_DOMAIN_HANDOFF_REGISTER":
        return {
            "required_fields": [*_BASE_REQUIRED_OBJECTIVE_FIELDS, "request_key"],
            "required_constraints": ["target_domain"],
            "allowed_operations": [],
            "sub_modes": {
                "REGISTER_NEW": {
                    "mode": ["READ_ONLY", "MUTATION"],
                    "required_constraints": ["target_domain"],
                    "optional_constraints": [
                        "source_job_id",
                        "incident_id",
                        "dependency_id",
                        "authorization_ref",
                        "acceptance_criteria",
                        "requested_capability",
                        "requested_constraints",
                        "delegation_chain",
                        "priority_class",
                        "auto_dispatch",
                        "resolution_job_id",
                        "successor_spec",
                    ],
                    "forbidden_constraints": ["existing_handoff_id", "assign_semantic_owner", "semantic_assessment"],
                },
                "CONTINUE_PENDING_BY_ID": {
                    "mode": ["READ_ONLY"],
                    "required_constraints": ["existing_handoff_id"],
                    "requires_at_least_one_of": [
                        "requested_capability",
                        "requested_constraints",
                        "auto_dispatch",
                        "resolution_job_id",
                        "authorization_ref",
                    ],
                    "allowed_constraints": [
                        "existing_handoff_id",
                        "target_domain",
                        "dependency_id",
                        "source_job_id",
                        "requested_capability",
                        "requested_constraints",
                        "auto_dispatch",
                        "resolution_job_id",
                        "authorization_ref",
                    ],
                    "forbidden_constraints": [
                        "acceptance_criteria",
                        "priority_class",
                        "incident_id",
                        "delegation_chain",
                        "assign_semantic_owner",
                        "semantic_assessment",
                        "successor_spec",
                    ],
                    "preconditions": "Handoff existente en estado actualizable (incluye UNASSIGNED_NO_EXECUTOR / HANDOFF_NO_EXECUTOR_STALLED / TECHNICAL_RESOLUTION_PLAN_REQUIRED); bounded_context debe ser source_domain o target_domain.",
                },
                "CLAIM_SEMANTIC_OWNER": {
                    "mode": ["READ_ONLY"],
                    "exact_required_constraints": [
                        "existing_handoff_id",
                        "dependency_id",
                        "target_domain",
                        "resolution_job_id",
                        "assign_semantic_owner",
                    ],
                    "preconditions": "Solo target_domain sobre handoff ESCALATED_HUMAN_REQUIRED con exception_code=HANDOFF_SEMANTIC_CRITERIA_UNMET y resolution_job_id certificado; NO usar en HANDOFF_NO_EXECUTOR_STALLED (usar CONTINUE_PENDING_BY_ID).",
                },
                "RECORD_SEMANTIC_ASSESSMENT_BY_ID": {
                    "mode": ["READ_ONLY"],
                    "required_constraints": ["existing_handoff_id", "semantic_assessment"],
                    "allowed_constraints": [
                        "existing_handoff_id",
                        "semantic_assessment",
                        "resolution_job_id",
                        "target_domain",
                        "dependency_id",
                    ],
                    "preconditions": "Documenta bloqueadores (satisfied=false) vinculados a un resolution_job_id certificado; nunca certifica cierre positivo sin verificador canónico.",
                },
                "REGISTER_SUCCESSOR_BY_ID": {
                    "mode": ["READ_ONLY"],
                    "required_constraints": ["existing_handoff_id", "successor_spec"],
                    "allowed_constraints": [
                        "existing_handoff_id",
                        "successor_spec",
                        "target_domain",
                        "dependency_id",
                    ],
                    "preconditions": "Solo source_domain cuando el handoff ya está en RETURNED_TO_SOURCE con dependency_satisfied=true.",
                },
            },
            "formats": {
                "target_domain": r"^[A-Z0-9][A-Z0-9._-]{1,119}$",
                "source_job_id": _G3_JOB_ID.pattern,
                "incident_id": _G3_JOB_ID.pattern,
                "resolution_job_id": _G3_JOB_ID.pattern,
                "authorization_ref": _DEV_AUTH_REF_RE.pattern,
            },
            "limits": {
                "max_delegation_depth": 3,
                "max_acceptance_criteria": 12,
                "grants_target_permissions": False,
                "production_allowed": False,
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Solicitar auditoria o recuperacion transversal certificada al dominio receptor.",
                "bounded_context": "COMERCIAL_POS",
                "mode": "READ_ONLY",
                "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
                "request_key": "handoff-comercial-pos-control-plane-r1",
                "constraints": {
                    "target_domain": "WORKER_CONTROL_PLANE",
                    "requested_capability": "READ_ONLY_CANARY",
                    "requested_constraints": {},
                    "acceptance_criteria": [
                        "terminal_certification_valid",
                        "tests_pass",
                        "quality_gate_pass",
                        "production_touched_false",
                    ],
                },
            },
        }

    if code == "PREPARED_CHANGE_LIFECYCLE":
        from tools.mirror_sync import worker_lifecycle_recovery as lifecycle_mod

        action_modes = {
            "INSPECT_RESERVATIONS": "READ_ONLY",
            "INSPECT_SOURCE_HASHES": "READ_ONLY",
            "GET": "READ_ONLY",
            "RESERVE": "MUTATION",
            "RELEASE_RESERVATION": "MUTATION",
            "PREPARE": "MUTATION",
            "SUBMIT": "MUTATION",
            "RELEASE_PREPARED": "MUTATION",
        }
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": [],
            "allowed_operations": sorted(_DEV_ALLOWED_OPERATIONS),
            "actions": sorted(action_modes),
            "action_modes": action_modes,
            "action_required_constraints": {
                "INSPECT_RESERVATIONS": [],
                "INSPECT_SOURCE_HASHES": ["paths"],
                "GET": ["prepared_id|handoff_id|request_key"],
                "RESERVE": ["request_key", "paths", "base_head_sha", "source_sha256"],
                "RELEASE_RESERVATION": ["reservation_id", "reason"],
                "PREPARE": ["request_key", "base_head_sha", "change_spec", "verification_tests", "rollback_plan"],
                "SUBMIT": ["prepared_id", "package_sha256", "authorization_ref"],
                "RELEASE_PREPARED": ["prepared_id", "reason"],
            },
            "formats": {
                "action": "|".join(sorted(action_modes)),
                "prepared_id": _G3_JOB_ID.pattern,
                "authorization_ref": _DEV_AUTH_REF_RE.pattern,
                "reservation_id": _G3_JOB_ID.pattern,
                "request_key": _G3_JOB_ID.pattern,
                "package_sha256": _DEV_SHA256_RE.pattern,
                "source_sha256": _DEV_SHA256_RE.pattern,
                "base_head_sha": r"^[0-9a-f]{40}$",
                "path": _G3_PATH.pattern,
            },
            "limits": {
                "max_changes": _DEV_MAX_CHANGES,
                "max_verification_tests": _DEV_MAX_TESTS,
                "max_text_bytes": _DEV_MAX_TEXT_BYTES,
                "prepared_ttl_minutes_range": [lifecycle_mod._PREPARED_MIN_TTL_MINUTES, lifecycle_mod._PREPARED_MAX_TTL_MINUTES],
                "reservation_ttl_minutes_range": [lifecycle_mod._PREPARED_MIN_TTL_MINUTES, lifecycle_mod._RESERVATION_MAX_TTL_MINUTES],
                "reserve_files_default": False,
                "prepared_package_executable": False,
                "auto_publish": False,
                "get_verifies_package_digest_and_live_source_sha": True,
                "get_supports_handoff_id_and_request_key_lookup": True,
                "submit_expands_to_development_mutation_bounded": True,
                "submit_requires_valid_authorization_ref": True,
                "submit_preserves_original_source_sha256_and_head": True,
                "release_owner_or_superadmin_only": True,
                "production_allowed": False,
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Inspeccionar reservas sin modificar archivos.",
                "bounded_context": "LOGISTICS",
                "mode": "READ_ONLY",
                "capability": code,
                "constraints": {"action": "INSPECT_RESERVATIONS"},
            },
            "submit_example": {
                "objective": "Ejecutar paquete preparado validado sin modificar el worktree compartido.",
                "bounded_context": "MASTER_DATA",
                "mode": "MUTATION",
                "capability": code,
                "constraints": {
                    "action": "SUBMIT",
                    "prepared_id": "PREP-MASTER_DATA-EXAMPLE00001",
                    "package_sha256": "0" * 64,
                    "authorization_ref": "GO-MASTER-DATA-EXAMPLE-R1",
                },
            },
        }

    if code == "GATE_AUTHORIZATION_LIFECYCLE":
        return {
            "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
            "required_constraints": ["action"],
            "action_required_constraints": {
                "PREFLIGHT": ["gate_id"],
                "INSPECT": ["gate_id|authorization_id"],
                "REQUEST_CONSENT": ["gate_id"],
                "CONSENT_STATUS": ["consent_request_id|gate_id"],
                "INVALIDATE_STALE": ["consent_request_id"],
                "MATERIALIZE": ["gate_id", "consent_evidence|consent_request_id"],
                "REVOKE": ["gate_id|authorization_id", "revocation_reason"],
                "ADVANCE_PACKAGE": ["authorization_id|gate_id"],
            },
            "allowed_operations": ["replace_text", "insert_before", "insert_after", "append_once", "write_file"],
            "administrative_operations": ["CROSS_DOMAIN_HANDOFF_SUPERSEDE", "LAB_QA_DBA_ACCREDITATION", "PREVIEW_OPERATIONAL_VALIDATION"],
            "sql_migration_operations": [_SQL_MIGRATION_CAPABILITY],
            "formats": {
                "action": "PREFLIGHT|INSPECT|REQUEST_CONSENT|CONSENT_STATUS|INVALIDATE_STALE|MATERIALIZE|REVOKE|ADVANCE_PACKAGE",
                "gate_id": _G3_JOB_ID.pattern,
                "authorization_id": _DEV_AUTH_REF_RE.pattern,
                "base_head_sha": r"^[0-9a-f]{40}$",
                "authorization_class": "DEVELOPMENT_MUTATION|ADMINISTRATIVE_MUTATION|SQL_MIGRATION_DEVELOPMENT",
            },
            "limits": {
                "max_paths": 30,
                "ttl_hours_range": [1, 168],
                "administrative_ttl_hours_range": [1, 24],
                "administrative_scope_exact_match_required": True,
                "administrative_code_permissions": False,
                "sql_migration_scope_exact_match_required": True,
                "sql_migration_code_permissions": False,
                "consent_ttl_minutes_range": [5, 120],
                "verifiable_consent_required": True,
                "interactive_human_consent_bridge": True,
                "signed_package_sequential_execution": True,
                "self_authorization_forbidden": True,
                "wildcard_permissions_forbidden": True,
                "production_allowed": False,
            },
            "ownership": ownership,
            "safe_example": {
                "objective": "Materializar o consultar autorizacion acotada y verificable de Gate en Desarrollo.",
                "bounded_context": "COMERCIAL_POS",
                "mode": "READ_ONLY",
                "capability": "GATE_AUTHORIZATION_LIFECYCLE",
                "constraints": {
                    "action": "INSPECT",
                    "gate_id": "CAJAS-V1-GATE12",
                },
            },
        }

    return {
        "required_fields": list(_BASE_REQUIRED_OBJECTIVE_FIELDS),
        "required_constraints": list(meta.get("required_constraints", ())),
        "allowed_operations": [],
        "formats": {},
        "limits": {},
        "ownership": ownership,
        "safe_example": {
            "objective": "Verificar salud de ingreso semantico READ_ONLY.",
            "bounded_context": "WORKER_INGRESS",
            "mode": "READ_ONLY",
            "capability": code,
            "constraints": {},
        },
    }


def capability_catalog() -> list[dict[str, Any]]:
    """Return read-only declarative metadata for all registered semantic capabilities."""
    items: list[dict[str, Any]] = []
    for code in registered_capabilities():
        cap = _CAPABILITIES[code]
        meta = _CAPABILITY_METADATA.get(code, {})
        details = _capability_contract_details(cap.code, meta)
        rule = (
            "|".join(sorted(_PYTEST_CERTIFICATION_SUITES))
            if cap.code == "WORKER_PYTEST_CERTIFICATION_READONLY"
            else meta.get("bounded_context_rule", "CAPABILITY_OWNED")
        )
        items.append(
            {
                "code": cap.code,
                "modes": list(cap.modes),
                "bounded_context_rule": rule,
                "allowed_constraints": list(
                    meta.get("allowed_constraints", ())
                ),
                "allowed_path_roots": list(
                    meta.get("allowed_path_roots", ())
                ),
                "bounded_context_path_ownership": {
                    context: sorted(paths)
                    for context, paths in (
                        meta.get("bounded_context_path_ownership", {}) or {}
                    ).items()
                },
                "raw_worker_fields_forbidden": True,
                **details,
            }
        )
    return items


# COA Gate 6F - fixed Development SQL seed channel.
# This capability does not accept SQL, paths, scripts, or generic changes from
# the caller. It owns one certified COA seed and reuses the existing COA
# Development migration workflow.
_COA_GATE6F_CAPABILITY = "COA_FISCAL_STATUS_SEED_DEVELOPMENT"
_COA_GATE6F_CONTEXT = "COA"
_COA_GATE6F_AUTH_REF = "coa-gate6e-fiscal-status-seed-preflight-readonly-v1-20261027"
_COA_GATE6F_WORKFLOW = ".github/workflows/coa-core-development-migration.yml"
_COA_GATE6F_TRIGGER = "ops/migrations/requests/COA-FISCAL-STATUS-SEED-20261026.execute"
_COA_GATE6F_SEED = "backend/database/migrations/20261026_coa_fiscal_documentos_emitidos_estatus_seed.sql"
_COA_GATE6F_ROLLBACK = "backend/database/migrations/20261026_coa_fiscal_documentos_emitidos_estatus_seed_rollback.sql"
_COA_GATE6F_SEED_SHA256 = "2c6658231f88d1de675d5e5855dd1d79b8c233da7e53f42d6573857cad6b141e"
_COA_GATE6F_ROLLBACK_SHA256 = "4e795b35935b734e440da54c74a3a29bb343b401e0d09bd82272f13269a49489"


def _coa_gate6f_status_seed_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = _g3_context(request)
    if context != _COA_GATE6F_CONTEXT:
        raise SemanticCapabilityError("SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED")

    c = _g3_constraints(request, {"authorization_ref"})
    if c.get("authorization_ref") != _COA_GATE6F_AUTH_REF:
        raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_AUTHORIZATION_REQUIRED")

    seed_path = _DEV_REPO_ROOT / _COA_GATE6F_SEED
    rollback_path = _DEV_REPO_ROOT / _COA_GATE6F_ROLLBACK
    workflow_path = _DEV_REPO_ROOT / _COA_GATE6F_WORKFLOW
    trigger_path = _DEV_REPO_ROOT / _COA_GATE6F_TRIGGER

    for path, expected_sha, error in (
        (seed_path, _COA_GATE6F_SEED_SHA256, "SEMANTIC_COA_GATE6F_SEED_DRIFT"),
        (rollback_path, _COA_GATE6F_ROLLBACK_SHA256, "SEMANTIC_COA_GATE6F_ROLLBACK_DRIFT"),
    ):
        if not path.is_file():
            raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_SCRIPT_MISSING")
        actual = _gate_b_hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected_sha:
            raise SemanticCapabilityError(error)

    if not workflow_path.is_file():
        raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_WORKFLOW_MISSING")
    if trigger_path.exists():
        raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_ALREADY_TRIGGERED")

    workflow = workflow_path.read_text(encoding="utf-8")
    current_sha = _gate_b_hashlib.sha256(workflow.encode("utf-8")).hexdigest()

    path_anchor = "      - ops/migrations/requests/COA-CFDI-EMITIDOS-20260910.execute\n"
    if workflow.count(path_anchor) != 1:
        raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_WORKFLOW_PATH_ANCHOR_DRIFT")
    workflow = workflow.replace(
        path_anchor,
        path_anchor + "      - ops/migrations/requests/COA-FISCAL-STATUS-SEED-20261026.execute\n",
        1,
    )

    resolver_anchor = (
        "          if echo \"${CHANGED}\" | grep -qx "
        "'ops/migrations/requests/COA-CFDI-EMITIDOS-20260910.execute'; then\n"
    )
    if workflow.count(resolver_anchor) != 1:
        raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_RESOLVER_ANCHOR_DRIFT")
    workflow = workflow.replace(
        resolver_anchor,
        (
            "          if echo \"${CHANGED}\" | grep -qx "
            "'ops/migrations/requests/COA-FISCAL-STATUS-SEED-20261026.execute'; then\n"
            "            echo 'MIGRATION_KIND=CFDI_STATUS_SEED' >> \"$GITHUB_ENV\"\n"
            "            echo 'MIGRATION_SCRIPT=backend/database/migrations/20261026_coa_fiscal_documentos_emitidos_estatus_seed.sql' >> \"$GITHUB_ENV\"\n"
            "            echo 'ROLLBACK_SCRIPT=backend/database/migrations/20261026_coa_fiscal_documentos_emitidos_estatus_seed_rollback.sql' >> \"$GITHUB_ENV\"\n"
            "          elif echo \"${CHANGED}\" | grep -qx "
            "'ops/migrations/requests/COA-CFDI-EMITIDOS-20260910.execute'; then\n"
        ),
        1,
    )

    preflight_anchor = (
        "          elif kind=='CFDI_EMITIDOS':\n"
        "              cur.execute(\"SELECT COUNT(*) AS n FROM sys.tables WHERE name IN ('Fiscal_DocumentosEmitidosEstatus','Fiscal_DocumentosEmitidos')\")\n"
    )
    if workflow.count(preflight_anchor) != 1:
        raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_PREFLIGHT_ANCHOR_DRIFT")
    preflight_block = (
        "          elif kind=='CFDI_STATUS_SEED':\n"
        "              cur.execute(\"SELECT COUNT(*) AS n FROM sys.tables WHERE name IN ('Fiscal_DocumentosEmitidosEstatus','Fiscal_DocumentosEmitidos')\")\n"
        "              if int(cur.fetchone()['n'])!=2: raise SystemExit('COA_STATUS_SEED_TARGET_MISSING')\n"
        "              cur.execute(\"SELECT EstatusDocumentoFiscalEmitidoID,Codigo,Nombre,Descripcion,EsFinal,Activo FROM dbo.Fiscal_DocumentosEmitidosEstatus WHERE EstatusDocumentoFiscalEmitidoID IN (1,2,3,4,5,6) OR Codigo IN ('BORRADOR','PENDIENTE_TIMBRADO','TIMBRADO','ERROR_TIMBRADO','CANCELACION_SOLICITADA','CANCELADO') ORDER BY EstatusDocumentoFiscalEmitidoID\")\n"
        "              rows=cur.fetchall(); print({'existing_status_rows':rows})\n"
        "              expected={1:'BORRADOR',2:'PENDIENTE_TIMBRADO',3:'TIMBRADO',4:'ERROR_TIMBRADO',5:'CANCELACION_SOLICITADA',6:'CANCELADO'}\n"
        "              for row in rows:\n"
        "                  rid=int(row['EstatusDocumentoFiscalEmitidoID']); code=row['Codigo']\n"
        "                  if rid not in expected or expected[rid]!=code: raise SystemExit('COA_STATUS_SEED_COLLISION')\n"
        "              cur.execute(\"SELECT COUNT(*) AS n FROM dbo.Fiscal_DocumentosEmitidos WHERE EstatusDocumentoFiscalEmitidoID IN (1,2,3,4,5,6)\")\n"
        "              if int(cur.fetchone()['n'])!=0: raise SystemExit('COA_STATUS_SEED_REFERENCES_PRESENT')\n"
        "              cur.execute(\"SELECT COALESCE(HAS_PERMS_BY_NAME('dbo.Fiscal_DocumentosEmitidosEstatus','OBJECT','INSERT'),0) can_insert,COALESCE(HAS_PERMS_BY_NAME('dbo.Fiscal_DocumentosEmitidosEstatus','OBJECT','DELETE'),0) can_delete\")\n"
        "              perms=cur.fetchone(); print({'seed_permissions':perms})\n"
        "              if int(perms['can_insert'])!=1 or int(perms['can_delete'])!=1: raise SystemExit('COA_STATUS_SEED_PERMISSION_NOT_CONFIRMED')\n"
        "              refs=[]\n"
    )
    workflow = workflow.replace(preflight_anchor, preflight_block + preflight_anchor, 1)

    postcheck_anchor = (
        "          elif kind=='CFDI_EMITIDOS':\n"
        "              cur.execute(\"SELECT COUNT(*) n FROM sys.tables WHERE name IN ('Fiscal_DocumentosEmitidosEstatus','Fiscal_DocumentosEmitidos')\"); tables=int(cur.fetchone()['n'])\n"
    )
    if workflow.count(postcheck_anchor) != 1:
        raise SemanticCapabilityError("SEMANTIC_COA_GATE6F_POSTCHECK_ANCHOR_DRIFT")
    postcheck_block = (
        "          elif kind=='CFDI_STATUS_SEED':\n"
        "              cur.execute(\"SELECT EstatusDocumentoFiscalEmitidoID,Codigo,Nombre,EsFinal,Activo FROM dbo.Fiscal_DocumentosEmitidosEstatus ORDER BY EstatusDocumentoFiscalEmitidoID\")\n"
        "              rows=cur.fetchall(); print({'status_rows':rows})\n"
        "              expected=[(1,'BORRADOR','Borrador',0,1),(2,'PENDIENTE_TIMBRADO','Pendiente de timbrado',0,1),(3,'TIMBRADO','Timbrado',0,1),(4,'ERROR_TIMBRADO','Error de timbrado',0,1),(5,'CANCELACION_SOLICITADA','Cancelacion solicitada',0,1),(6,'CANCELADO','Cancelado',1,1)]\n"
        "              actual=[(int(r['EstatusDocumentoFiscalEmitidoID']),r['Codigo'],r['Nombre'],int(r['EsFinal']),int(r['Activo'])) for r in rows]\n"
        "              if actual!=expected: raise SystemExit('COA_STATUS_SEED_POSTCHECK_ROWS_MISMATCH')\n"
        "              cur.execute(\"SELECT COUNT(*) n FROM sys.foreign_keys WHERE parent_object_id=OBJECT_ID('dbo.Fiscal_DocumentosEmitidos') AND referenced_object_id=OBJECT_ID('dbo.Fiscal_DocumentosEmitidosEstatus') AND is_disabled=0 AND is_not_trusted=0\")\n"
        "              if int(cur.fetchone()['n'])!=1: raise SystemExit('COA_STATUS_SEED_FK_NOT_TRUSTED')\n"
    )
    workflow = workflow.replace(postcheck_anchor, postcheck_block + postcheck_anchor, 1)

    trigger_content = (
        "GATE=6F\n"
        "MIGRATION=COA_FISCAL_STATUS_SEED\n"
        "SOURCE_GATE6D=823b425cff31f283b053854eb0db4b2b11b68ac2\n"
        "PREFLIGHT=coa-gate6e-fiscal-status-seed-preflight-readonly-v1-20261027\n"
        "PRODUCTION_ALLOWED=false\n"
    )

    return {
        "actions": [
            {
                "type": "write_file",
                "path": _COA_GATE6F_WORKFLOW,
                "content": workflow,
                "source_sha256": current_sha,
                "expected_sha256": current_sha,
            },
            {
                "type": "write_file",
                "path": _COA_GATE6F_TRIGGER,
                "content": trigger_content,
            },
        ],
        "checks": [{"type": "git_diff_check"}],
        "scheduling": {
            **_g3_scheduling(context),
            "conflict_domains": ["GLOBAL_GIT_WRITER", context],
        },
    }


register_capability(
    SemanticCapability(
        code=_COA_GATE6F_CAPABILITY,
        modes=("MUTATION",),
        builder=_coa_gate6f_status_seed_builder,
    )
)

_CAPABILITY_METADATA[_COA_GATE6F_CAPABILITY] = {
    "bounded_context_rule": _COA_GATE6F_CONTEXT,
    "allowed_constraints": ("authorization_ref",),
    "allowed_path_roots": (),
}


# SEC_RBAC Gate 1B: sealed audit of effective role permissions and JWT identity
# cardinality. No externally selected SQL, paths, users or write actions.
_SEC_RBAC_GATE1B_COVERED_PERMISSIONS: tuple[str, ...] = (
    "CARGOS_CREAR",
    "CARGOS_AUTORIZAR",
    "CARGOS_APLICAR",
    "CARGOS_RECHAZAR",
    "CARGOS_REVERTIR",
    "CARGOS_CANCELAR",
    "RESPONSABILIDAD_CALCULAR",
    "RESPONSABILIDAD_PROPONER",
    "RESPONSABILIDAD_APROBAR",
    "RESPONSABILIDAD_GESTIONAR",
    "NOTIFICACIONES_ENVIAR",
    "NOTIFICACIONES_CONFIGURAR",
    "RBAC_ADMIN",
)
_EXPLICIT_RBAC_PERMISSION_TOKEN_RE = _g3_re.compile(
    r"\b([A-Z]{3,}(?:_[A-Z0-9]{2,})*_(?:VER|CREAR|EDITAR|ELIMINAR|EJECUTAR|AUTORIZAR|APROBAR|APLICAR|RECHAZAR|REVERTIR|CANCELAR|CALCULAR|PROPONER|CONFIGURAR|GESTIONAR|VALIDAR|EXPORTAR|ENVIAR|ADMIN))\b"
)


def evaluate_fixed_sql_profile_objective_scope(
    *,
    capability_code: str,
    objective: str,
    profile_code: str | None = None,
) -> dict[str, Any] | None:
    """Detect early when a fixed SEC_RBAC Gate 1B audit does not cover an explicit permission requested in objective."""
    cap = str(capability_code or "").strip().upper()
    prof = str(profile_code or "").strip().upper()
    if cap != "SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY" and not (
        cap == "SQL_READONLY_PROFILE_AUDIT" and prof == "SEC_RBAC_PERMISSION_MATRIX"
    ):
        return None
    mentioned = sorted({
        m.group(1).upper()
        for m in _EXPLICIT_RBAC_PERMISSION_TOKEN_RE.finditer(str(objective or ""))
    })
    if not mentioned:
        return None
    covered = set(_SEC_RBAC_GATE1B_COVERED_PERMISSIONS)
    uncovered = [tok for tok in mentioned if tok not in covered]
    if not uncovered:
        return {
            "scope_coverage": "COVERED_BY_FIXED_PROFILE",
            "covered_permissions": list(_SEC_RBAC_GATE1B_COVERED_PERMISSIONS),
            "uncovered_permissions": [],
            "warning": None,
        }
    return {
        "scope_coverage": "UNCOVERED_PERMISSION_IN_FIXED_PROFILE",
        "covered_permissions": list(_SEC_RBAC_GATE1B_COVERED_PERMISSIONS),
        "uncovered_permissions": uncovered,
        "warning": (
            f"El perfil fijo SEC_RBAC_PERMISSION_MATRIX NO consulta {', '.join(uncovered)}; "
            "ejecutarlo devolvería CERTIFIED_READ_ONLY sin demostrar ese permiso. "
            "Reutilice auditorías certificadas existentes o solicite propuesta/autorización de perfil sellado específico."
        ),
    }


_SEC_RBAC_GATE1B_QUERIES = (
    {
        "name": "sensitive_role_permissions",
        "sql": (
            "SELECT r.CodigoRol, "
            "UPPER(CONCAT(m.CodigoModulo,'_',a.CodigoAccion)) AS PermissionCode, "
            "MAX(CASE WHEN ISNULL(r.Activo,1)=1 "
            "AND ISNULL(prm.Activo,1)=1 AND ISNULL(prm.Permitido,0)=1 "
            "AND ISNULL(m.Activo,1)=1 AND ISNULL(a.Activo,1)=1 "
            "THEN 1 ELSE 0 END) AS PermisoActivo "
            "FROM dbo.Usuario_Roles AS r "
            "INNER JOIN dbo.Usuario_PermisosRolModulo AS prm ON prm.RolID=r.RolID "
            "INNER JOIN dbo.Usuario_Modulos AS m ON m.ModuloID=prm.ModuloID "
            "INNER JOIN dbo.Usuario_Acciones AS a ON a.AccionID=prm.AccionID "
            "WHERE UPPER(r.CodigoRol) IN "
            "('SUPERADMIN','SUPERADMINISTRADOR','ADMIN','DIRECCION',"
            "'GERENTE_OPS','SUPERVISOR','OPERADOR') "
            "AND UPPER(CONCAT(m.CodigoModulo,'_',a.CodigoAccion)) IN "
            "('CARGOS_CREAR','CARGOS_AUTORIZAR','CARGOS_APLICAR',"
            "'CARGOS_RECHAZAR','CARGOS_REVERTIR','CARGOS_CANCELAR',"
            "'RESPONSABILIDAD_CALCULAR','RESPONSABILIDAD_PROPONER',"
            "'RESPONSABILIDAD_APROBAR','RESPONSABILIDAD_GESTIONAR',"
            "'NOTIFICACIONES_ENVIAR','NOTIFICACIONES_CONFIGURAR','RBAC_ADMIN') "
            "GROUP BY r.CodigoRol, "
            "UPPER(CONCAT(m.CodigoModulo,'_',a.CodigoAccion)) "
            "ORDER BY r.CodigoRol, PermissionCode"
        ),
    },
    {
        "name": "role_hierarchy_and_assignments",
        "sql": (
            "SELECT r.CodigoRol, r.NivelJerarquia, "
            "COUNT_BIG(DISTINCT CASE WHEN ISNULL(ura.Activo,1)=1 "
            "AND ISNULL(u.Activo,1)=1 THEN u.UsuarioID "
            "ELSE NULL END) AS UsuariosAsignadosActivos "
            "FROM dbo.Usuario_Roles AS r "
            "LEFT JOIN dbo.Usuario_RolesAsignacion AS ura ON ura.RolID=r.RolID "
            "LEFT JOIN dbo.Usuario_Catalogo AS u ON u.UsuarioID=ura.UsuarioID "
            "WHERE UPPER(r.CodigoRol) IN "
            "('SUPERADMIN','SUPERADMINISTRADOR','ADMIN','DIRECCION',"
            "'GERENTE_OPS','SUPERVISOR','OPERADOR') "
            "GROUP BY r.CodigoRol,r.NivelJerarquia "
            "ORDER BY r.NivelJerarquia DESC,r.CodigoRol"
        ),
    },
    {
        "name": "active_user_public_identity_aggregates",
        "sql": (
            "SELECT COUNT_BIG(*) AS UsuariosActivos, "
            "COALESCE(SUM(CASE WHEN PublicUUID IS NULL "
            "THEN 1 ELSE 0 END),0) AS SinPublicUUID, "
            "COUNT_BIG(DISTINCT PublicUUID) AS PublicUUIDUnicos "
            "FROM dbo.Usuario_Catalogo WHERE Activo=1"
        ),
    },
)


def _sec_rbac_gate1b_sql_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = _g3_context(request)
    if context != "SEC_RBAC":
        raise SemanticCapabilityError("SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED")
    _g3_constraints(request, set())
    return {
        "actions": [],
        "checks": [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "queries": [dict(q) for q in _SEC_RBAC_GATE1B_QUERIES],
        }],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY",
        modes=("READ_ONLY_SQL",),
        builder=_sec_rbac_gate1b_sql_builder,
    )
)
_CAPABILITY_METADATA["SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY"] = {
    "bounded_context_rule": "SEC_RBAC",
    "allowed_constraints": (),
    "allowed_path_roots": (),
}


# Extensible declarative reusable READ_ONLY SQL profile registry (HRLectura / EDARSAHUB only).
# Callers can NEVER supply arbitrary SQL; they may only select an audited profile_code.
_SQL_PROFILE_CODE_RE = _g3_re.compile(r"^[A-Z0-9][A-Z0-9_]{2,79}$")
_SQL_QUERY_NAME_RE = _g3_re.compile(r"^[a-z0-9][a-z0-9_]{1,79}$")
_SQL_FORBIDDEN_DML_DDL_RE = _g3_re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXEC|EXECUTE|"
    r"GRANT|REVOKE|DENY|INTO|DBCC|SHUTDOWN|BACKUP|RESTORE|OPENROWSET|"
    r"OPENDATASOURCE|BULK|XP_[A-Z0-9_]+|SP_[A-Z0-9_]+)\b",
    _g3_re.IGNORECASE,
)


@dataclass(frozen=True)
class SqlReadonlyProfile:
    profile_code: str
    description: str
    bounded_contexts: tuple[str, ...]
    queries: tuple[dict[str, str], ...]
    source: str = "EDARSAHUB"
    login_policy: str = "HRLectura"
    read_only: bool = True


_SQL_READONLY_PROFILES: dict[str, SqlReadonlyProfile] = {}


def _validate_readonly_sql_query(raw_query: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(raw_query, Mapping):
        raise SemanticCapabilityError("SQL_PROFILE_QUERY_INVALID")
    name = str(raw_query.get("name") or "").strip().lower()
    sql = " ".join(str(raw_query.get("sql") or "").strip().split())
    if not _SQL_QUERY_NAME_RE.fullmatch(name):
        raise SemanticCapabilityError(f"SQL_PROFILE_QUERY_NAME_INVALID:{name}")
    if not sql or len(sql) > 4000:
        raise SemanticCapabilityError("SQL_PROFILE_QUERY_TEXT_INVALID")
    if ";" in sql or "--" in sql or "/*" in sql or "*/" in sql:
        raise SemanticCapabilityError("SQL_PROFILE_MULTI_OR_COMMENT_FORBIDDEN")
    upper_sql = sql.upper()
    if not (upper_sql.startswith("SELECT ") or upper_sql.startswith("WITH ")):
        raise SemanticCapabilityError("SQL_PROFILE_MUST_BE_SELECT_ONLY")
    if _SQL_FORBIDDEN_DML_DDL_RE.search(sql):
        raise SemanticCapabilityError("SQL_PROFILE_NON_READONLY_KEYWORD_FORBIDDEN")
    if _g3_re.fullmatch(r"SELECT\s+(?:TOP\s+\d+\s+)?1\b.*", upper_sql) and " AS " not in upper_sql:
        raise SemanticCapabilityError("SQL_PROFILE_UNNAMED_COLUMN_FORBIDDEN")
    return {"name": name, "sql": sql}


def register_sql_readonly_profile(profile: SqlReadonlyProfile) -> SqlReadonlyProfile:
    """Register one immutable, audited, fail-closed READ_ONLY_SQL profile under HRLectura."""
    if not isinstance(profile, SqlReadonlyProfile):
        raise SemanticCapabilityError("SQL_PROFILE_INVALID")
    code = str(profile.profile_code or "").strip().upper()
    if not _SQL_PROFILE_CODE_RE.fullmatch(code):
        raise SemanticCapabilityError(f"SQL_PROFILE_CODE_INVALID:{code}")
    if code in _SQL_READONLY_PROFILES:
        raise SemanticCapabilityError(f"SQL_PROFILE_DUPLICATE:{code}")
    if profile.read_only is not True:
        raise SemanticCapabilityError("SQL_PROFILE_MUST_BE_READ_ONLY")
    if str(profile.source or "").strip().upper() != "EDARSAHUB":
        raise SemanticCapabilityError("SQL_PROFILE_SOURCE_MUST_BE_EDARSAHUB")
    if str(profile.login_policy or "").strip() != "HRLectura":
        raise SemanticCapabilityError("SQL_PROFILE_LOGIN_MUST_BE_HRLECTURA")
    if not profile.bounded_contexts:
        raise SemanticCapabilityError("SQL_PROFILE_BOUNDED_CONTEXTS_REQUIRED")
    clean_contexts = tuple(
        sorted({str(c).strip().upper() for c in profile.bounded_contexts if str(c).strip()})
    )
    if not clean_contexts:
        raise SemanticCapabilityError("SQL_PROFILE_BOUNDED_CONTEXTS_REQUIRED")
    if not profile.queries or len(profile.queries) > 10:
        raise SemanticCapabilityError("SQL_PROFILE_QUERIES_INVALID")
    normalized_queries = tuple(_validate_readonly_sql_query(q) for q in profile.queries)
    normalized = SqlReadonlyProfile(
        profile_code=code,
        description=str(profile.description or "").strip()[:240],
        bounded_contexts=clean_contexts,
        queries=normalized_queries,
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
    )
    _SQL_READONLY_PROFILES[code] = normalized
    return normalized


def sql_readonly_profiles() -> dict[str, SqlReadonlyProfile]:
    return dict(_SQL_READONLY_PROFILES)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="SERVER_REGISTRY_EDARSAHUB_QA_V1",
        description="Ficha técnica única de EDARSAHUB_QA desde catálogo aislado de Desarrollo. Sin conexión al destino.",
        bounded_contexts=("SERVER_REGISTRY", "SQL_CONNECTIONS_8OF10", "DBA_INFRA", "WORKER_CONTROL_PLANE"),
        queries=({"name": "registry_edarsahub_qa_v1", "sql": """
            WITH candidates AS (
                SELECT s.id, s.host, s.port, s.database_name, s.activo, s.visible_en_operaciones,
                       CASE WHEN s.username = 'HRLectura' THEN 1 ELSE 0 END AS reader_ok,
                       COUNT_BIG(1) OVER () AS matches_total
                FROM dbo.Servidores_Conexiones AS s
                WHERE s.database_name = 'EDARSAHUB_QA'
                  AND s.tipo_conexion = 'DATA_SOURCE'
                  AND s.port NOT IN (8017, 8018)
                  AND DB_NAME() = 'EDARSAHUB'
                  AND SUSER_SNAME() = 'HRLectura' AND USER_NAME() = 'HRLectura'
            )
            SELECT CONVERT(varchar(36), c.id) AS server_id, c.host AS private_host,
                   c.port AS sql_port, c.database_name AS database_name,
                   c.activo AS active, c.visible_en_operaciones AS visible_in_operations,
                   c.reader_ok AS reader_ok
            FROM candidates AS c
            WHERE c.matches_total = 1 AND c.activo = 0 AND c.visible_en_operaciones = 0
              AND c.reader_ok = 1
              AND NOT EXISTS (SELECT 1 FROM dbo.Unidades_Negocio AS u
                              WHERE TRY_CONVERT(uniqueidentifier, u.server_id) = c.id)
              AND NOT EXISTS (SELECT 1 FROM dbo.Sistema_EmpresasServidores AS es
                              WHERE es.ServidorID = c.id AND es.Activo = 1)
              AND NOT EXISTS (SELECT 1 FROM dbo.Sistema_SucursalServidorMapeo AS m
                              WHERE m.ServidorID = c.id AND m.Activo = 1)
        """},),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="SERVIDORES_HEALTH_FRESHNESS_CONFIG_METADATA",
        description="Metadatos SQL de configuracion y evidencia health de conexiones sin filas ni secretos.",
        bounded_contexts=("CONEXIONES_COMUNICACIONES", "WORKER_CONTROL_PLANE"),
        queries=(
            {
                "name": "servidores_health_metadata_identity",
                "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user",
            },
            {
                "name": "servidores_health_metadata_tables",
                "sql": (
                    "SELECT s.name AS schema_name, t.name AS table_name "
                    "FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
                    "WHERE s.name='dbo' AND t.name IN ("
                    "'Servidores_Conexiones','Servidores_ConexionEstado',"
                    "'Sistema_ServidoresConexionEstado','Sistema_ConfiguracionOperativa'"
                    ") ORDER BY t.name"
                ),
            },
            {
                "name": "servidores_health_metadata_columns",
                "sql": (
                    "SELECT t.name AS table_name, c.column_id, c.name AS column_name, "
                    "ty.name AS type_name, c.max_length, c.is_nullable "
                    "FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
                    "JOIN sys.columns c ON c.object_id=t.object_id "
                    "JOIN sys.types ty ON ty.user_type_id=c.user_type_id "
                    "WHERE s.name='dbo' AND t.name IN ("
                    "'Servidores_Conexiones','Servidores_ConexionEstado',"
                    "'Sistema_ServidoresConexionEstado','Sistema_ConfiguracionOperativa'"
                    ") ORDER BY t.name,c.column_id"
                ),
            },
        ),
    )
)


# Candidate remote-access permissions; not a proof of global absence.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="SEC_RBAC_REMOTE_ACCESS_CATALOG",
        description="Catalogo RBAC de acceso remoto: candidatos y permisos por rol sin identidades de usuarios.",
        bounded_contexts=("SEC_RBAC",),
        queries=(
            {
                "name": "remote_candidate_modules",
                "sql": (
                    "SELECT m.CodigoModulo, m.Activo AS ModuloActivo "
                    "FROM dbo.Usuario_Modulos AS m "
                    "WHERE UPPER(m.CodigoModulo) LIKE '%REMOT%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%RDP%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%SERVIDOR%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%CONEX%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%CONNECT%' "
                    "ORDER BY m.CodigoModulo"
                ),
            },
            {
                "name": "remote_candidate_actions",
                "sql": (
                    "SELECT a.CodigoAccion, a.Activo AS AccionActiva "
                    "FROM dbo.Usuario_Acciones AS a ORDER BY a.CodigoAccion"
                ),
            },
            {
                "name": "remote_candidate_role_permissions",
                "sql": (
                    "SELECT m.CodigoModulo, a.CodigoAccion, r.CodigoRol, "
                    "m.Activo AS ModuloActivo, a.Activo AS AccionActiva, "
                    "r.Activo AS RolActivo, prm.Activo AS PermisoActivo, "
                    "prm.Permitido, prm.RestriccionSucursal "
                    "FROM dbo.Usuario_PermisosRolModulo AS prm "
                    "JOIN dbo.Usuario_Modulos AS m ON m.ModuloID=prm.ModuloID "
                    "JOIN dbo.Usuario_Acciones AS a ON a.AccionID=prm.AccionID "
                    "JOIN dbo.Usuario_Roles AS r ON r.RolID=prm.RolID "
                    "WHERE UPPER(m.CodigoModulo) LIKE '%REMOT%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%RDP%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%SERVIDOR%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%CONEX%' "
                    "OR UPPER(m.CodigoModulo) LIKE '%CONNECT%' "
                    "OR UPPER(a.CodigoAccion) LIKE '%REMOT%' "
                    "OR UPPER(a.CodigoAccion) LIKE '%RDP%' "
                    "ORDER BY m.CodigoModulo,a.CodigoAccion,r.CodigoRol"
                ),
            },
        ),
    )
)
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="RH_ASISTENCIA_GERENCIA_RBAC_EXACT",
        description="Perfil SQL sellado de solo lectura: existencia de recursos_humanos.VALIDAR y asignaciones agregadas por rol, sin PII.",
        bounded_contexts=("SEC_RBAC",),
        queries=(
            {"name": "rh_asistencia_modulo_accion", "sql": "SELECT (SELECT COUNT_BIG(*) FROM dbo.Usuario_Modulos WHERE LOWER(CodigoModulo) = 'recursos_humanos' AND Activo = 1) AS ModulosActivos, (SELECT COUNT_BIG(*) FROM dbo.Usuario_Acciones WHERE UPPER(CodigoAccion) = 'VALIDAR' AND Activo = 1) AS AccionesActivas"},
            {"name": "rh_asistencia_roles_validar", "sql": "SELECT r.CodigoRol, r.NivelJerarquia, MAX(CASE WHEN ISNULL(m.Activo,0)=1 AND ISNULL(a.Activo,0)=1 AND ISNULL(prm.Activo,0)=1 AND ISNULL(prm.Permitido,0)=1 THEN 1 ELSE 0 END) AS PermisoDirectoConcedido, MAX(CASE WHEN ISNULL(m.Activo,0)=1 AND ISNULL(a.Activo,0)=1 AND ISNULL(prm.Activo,0)=1 AND ISNULL(prm.Permitido,1)=0 THEN 1 ELSE 0 END) AS DenegacionExplicita, COUNT_BIG(DISTINCT CASE WHEN ISNULL(ura.Activo,0)=1 AND ISNULL(u.Activo,0)=1 THEN u.UsuarioID ELSE NULL END) AS UsuariosAsignadosActivos FROM dbo.Usuario_Roles AS r LEFT JOIN dbo.Usuario_Modulos AS m ON LOWER(m.CodigoModulo)='recursos_humanos' LEFT JOIN dbo.Usuario_Acciones AS a ON UPPER(a.CodigoAccion)='VALIDAR' LEFT JOIN dbo.Usuario_PermisosRolModulo AS prm ON prm.RolID=r.RolID AND prm.ModuloID=m.ModuloID AND prm.AccionID=a.AccionID LEFT JOIN dbo.Usuario_RolesAsignacion AS ura ON ura.RolID=r.RolID LEFT JOIN dbo.Usuario_Catalogo AS u ON u.UsuarioID=ura.UsuarioID WHERE r.Activo=1 GROUP BY r.CodigoRol,r.NivelJerarquia ORDER BY r.NivelJerarquia DESC,r.CodigoRol"},
        ),
    )
)
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="SEC_RBAC_PERMISSION_MATRIX",
        description="Auditoria sellada de permisos efectivos RBAC, jerarquia de roles e identidad publica activa.",
        bounded_contexts=("SEC_RBAC", "AUTH_RBAC", "SEGURIDAD"),
        queries=_SEC_RBAC_GATE1B_QUERIES,
    )
)
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="UNIDADES_NEGOCIO_CANONICAL_CATALOG",
        description="Catalogo canonico READ_ONLY de dbo.Unidades_Negocio y distribucion por sistema.",
        bounded_contexts=("*",),
        queries=(
            {
                "name": "unidades_negocio_activas_resumen",
                "sql": (
                    "SELECT COUNT_BIG(*) AS total_unidades, "
                    "COALESCE(SUM(CASE WHEN ISNULL(activo, 1) = 1 THEN 1 ELSE 0 END), 0) AS unidades_activas, "
                    "COALESCE(SUM(CASE WHEN ISNULL(activo, 1) = 0 THEN 1 ELSE 0 END), 0) AS unidades_inactivas "
                    "FROM dbo.Unidades_Negocio"
                ),
            },
            {
                "name": "unidades_negocio_por_sistema",
                "sql": (
                    "SELECT ISNULL(system_type, 'NO_DEFINIDO') AS system_type, "
                    "COUNT_BIG(*) AS total_activas "
                    "FROM dbo.Unidades_Negocio "
                    "WHERE ISNULL(activo, 1) = 1 "
                    "GROUP BY ISNULL(system_type, 'NO_DEFINIDO') "
                    "ORDER BY system_type"
                ),
            },
        ),
    )
)
# Exact sealed audit scope; expected names and ports are verification criteria, not routing configuration.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="DOGHAUS_CONNECTION_CATALOG_READONLY",
        description="Auditoria acotada del catalogo DOGHAUS: unicidad, estado, puerto esperado y presencia de configuracion; sin valores de secretos ni acceso a origen.",
        bounded_contexts=("DOGHAUS",),
        queries=({"name": "doghaus_catalog_connection_state", "sql": "WITH requested AS (SELECT CAST('DOGHAUS' AS nvarchar(120)) AS target_name, 8017 AS expected_port UNION ALL SELECT 'DOGHAUS BACKOFFICE',8018), matched AS (SELECT r.target_name,s.id AS connection_id FROM requested r JOIN dbo.Servidores_Conexiones s ON UPPER(LTRIM(RTRIM(s.nombre)))=r.target_name UNION SELECT r.target_name,s.id FROM requested r JOIN dbo.Unidades_Negocio u ON UPPER(LTRIM(RTRIM(u.nombre)))=r.target_name JOIN dbo.Servidores_Conexiones s ON TRY_CONVERT(uniqueidentifier,u.server_id)=s.id), catalog AS (SELECT r.target_name,r.expected_port,s.id AS connection_id,s.activo,s.database_name,CASE WHEN DATALENGTH(s.api_key_encrypted)>0 THEN 1 ELSE 0 END AS access_configured,t.transport,CASE WHEN a.authority NOT LIKE '%@%' AND RIGHT(a.authority,LEN(CONVERT(varchar(5),r.expected_port))+1)=':'+CONVERT(varchar(5),r.expected_port) THEN 1 ELSE 0 END AS port_matches FROM requested r LEFT JOIN matched m ON m.target_name=r.target_name LEFT JOIN dbo.Servidores_Conexiones s ON s.id=m.connection_id CROSS APPLY (SELECT LTRIM(RTRIM(COALESCE(s.api_url,''))) AS url_text) p CROSS APPLY (SELECT CASE WHEN LOWER(LEFT(p.url_text,8))='https://' THEN 'HTTPS' WHEN LOWER(LEFT(p.url_text,7))='http://' THEN 'HTTP' ELSE 'UNKNOWN' END AS transport,CASE WHEN LOWER(LEFT(p.url_text,8))='https://' THEN SUBSTRING(p.url_text,9,8000) WHEN LOWER(LEFT(p.url_text,7))='http://' THEN SUBSTRING(p.url_text,8,8000) ELSE '' END AS authority_tail) t CROSS APPLY (SELECT LEFT(t.authority_tail,PATINDEX('%[/?#]%',t.authority_tail+'/')-1) AS authority) a WHERE DB_NAME()='EDARSAHUB' AND SUSER_SNAME()='HRLectura' AND USER_NAME()='HRLectura') SELECT target_name,expected_port,COUNT_BIG(connection_id) AS matched_connections,CASE WHEN COUNT_BIG(connection_id)=1 THEN MAX(CONVERT(int,activo)) END AS connection_active,CASE WHEN COUNT_BIG(connection_id)=1 THEN MAX(database_name) END AS configured_database,CASE WHEN COUNT_BIG(connection_id)=1 THEN MAX(access_configured) END AS access_configured,CASE WHEN COUNT_BIG(connection_id)=1 THEN MAX(port_matches) END AS port_matches,CASE WHEN COUNT_BIG(connection_id)=1 THEN MAX(transport) END AS transport FROM catalog GROUP BY target_name,expected_port ORDER BY expected_port"},),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="DOGHAUS_8017_CATALOG_READONLY_V1",
        description="Auditoria exclusiva DOGHAUS puerto 8017 (excluye 8018 y BACKOFFICE): conexion, empresa, sucursal, mapeo y unidades de negocio via HRLectura sin secretos ni URLs.",
        bounded_contexts=("DOGHAUS", "SERVER_REGISTRY", "CONEXIONES_COMUNICACIONES", "WORKER_CONTROL_PLANE"),
        queries=(
            {
                "name": "doghaus_8017_connection_and_relations",
                "sql": (
                    "SELECT CONVERT(varchar(36), s.id) AS server_id, s.nombre, s.system_type, s.tipo_conexion, "
                    "CONVERT(int, s.activo) AS connection_active, CONVERT(int, s.visible_en_operaciones) AS visible_in_ops, "
                    "CASE WHEN DATALENGTH(s.api_key_encrypted) > 0 THEN 1 ELSE 0 END AS access_configured, "
                    "CASE WHEN COALESCE(s.api_url, '') LIKE '%:8017%' THEN 1 ELSE 0 END AS port_8017_matched, "
                    "(SELECT COUNT_BIG(1) FROM dbo.Sistema_EmpresasServidores es WHERE es.ServidorID = s.id AND es.Activo = 1) AS active_company_assignments, "
                    "(SELECT MAX(es.EmpresaID) FROM dbo.Sistema_EmpresasServidores es WHERE es.ServidorID = s.id AND es.Activo = 1) AS assigned_empresa_id, "
                    "(SELECT COUNT_BIG(1) FROM dbo.Sistema_SucursalServidorMapeo m WHERE m.ServidorID = s.id AND m.Activo = 1) AS active_branch_mappings, "
                    "(SELECT COUNT_BIG(1) FROM dbo.Unidades_Negocio u WHERE LOWER(CONVERT(nvarchar(100), u.server_id)) = LOWER(CONVERT(nvarchar(36), s.id)) AND u.activo = 1) AS linked_active_business_units "
                    "FROM dbo.Servidores_Conexiones s "
                    "WHERE DB_NAME() = 'EDARSAHUB' AND SUSER_SNAME() = 'HRLectura' AND USER_NAME() = 'HRLectura' "
                    "AND s.tipo_conexion = 'API_LOCAL' "
                    "AND UPPER(LTRIM(RTRIM(s.nombre))) = 'DOGHAUS' "
                    "AND COALESCE(s.api_url, '') LIKE '%:8017%' "
                    "AND COALESCE(s.api_url, '') NOT LIKE '%:8018%' "
                    "AND COALESCE(s.port, 0) <> 8018 "
                    "AND UPPER(COALESCE(s.nombre, '')) NOT LIKE '%BACKOFFICE%'"
                ),
            },
            {
                "name": "doghaus_8017_company_and_branch_catalog",
                "sql": (
                    "SELECT e.EmpresaID, e.CodigoEmpresa, e.NombreComercial, CONVERT(int, e.Activo) AS empresa_active, "
                    "(SELECT COUNT_BIG(1) FROM dbo.Sistema_Sucursales su WHERE su.EmpresaID = e.EmpresaID AND su.Activo = 1) AS active_branches_for_company, "
                    "(SELECT COUNT_BIG(1) FROM dbo.Unidades_Negocio u WHERE UPPER(COALESCE(u.nombre, '')) LIKE '%DOGHAUS%' OR UPPER(COALESCE(u.codigo, '')) LIKE '%DOGHAUS%') AS doghaus_named_units_in_catalog "
                    "FROM dbo.Sistema_Empresas e "
                    "WHERE DB_NAME() = 'EDARSAHUB' AND SUSER_SNAME() = 'HRLectura' AND USER_NAME() = 'HRLectura' "
                    "AND e.EmpresaID = 6"
                ),
            },
        ),
    )
)
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="WORKER_INCIDENT_RECONCILIATION_V1",
        description="Huellas de incidentes para cruce con mantenimiento. Rechazar muestras incompletas o ambiguas.",
        bounded_contexts=("WORKER_CONSOLE",),
        queries=(
            {
                "name": "worker_incident_fingerprints",
                # Match the maintenance UTF-8 digest only for ASCII job tokens.
                # NULL marks an absent or unrepresentable key, never a match.
                "sql": (
                    "SELECT TOP (200) COUNT_BIG(*) OVER () AS scoped_total, IncidentState, "
                    "CASE WHEN LEN(CONCAT(IncidentID, N'#')) BETWEEN 2 AND 129 AND IncidentID COLLATE Latin1_General_100_BIN2 "
                    "NOT LIKE N'%[^A-Za-z0-9._-]%' THEN LOWER(LEFT(CONVERT(char(64), "
                    "HASHBYTES('SHA2_256', CONVERT(varchar(128), IncidentID)), 2), 20)) END "
                    "AS incident_fingerprint, "
                    "CASE WHEN LEN(CONCAT(SourceJobID, N'#')) BETWEEN 2 AND 129 AND SourceJobID COLLATE Latin1_General_100_BIN2 "
                    "NOT LIKE N'%[^A-Za-z0-9._-]%' THEN LOWER(LEFT(CONVERT(char(64), "
                    "HASHBYTES('SHA2_256', CONVERT(varchar(128), SourceJobID)), 2), 20)) END "
                    "AS source_job_fingerprint, "
                    "CASE WHEN LEN(CONCAT(RepairJobID, N'#')) BETWEEN 2 AND 129 AND RepairJobID COLLATE Latin1_General_100_BIN2 "
                    "NOT LIKE N'%[^A-Za-z0-9._-]%' THEN LOWER(LEFT(CONVERT(char(64), "
                    "HASHBYTES('SHA2_256', CONVERT(varchar(128), RepairJobID)), 2), 20)) END "
                    "AS repair_job_fingerprint "
                    "FROM dbo.Sys_Worker_Incidents "
                    "WHERE ProjectID IN (N'EDARSAHUB',N'EDARSAHUB-BOS') "
                    "ORDER BY IncidentID"
                ),
            },
        ),
    )
)
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="WORKER_OPERATIONS_STATE_SUMMARY",
        description="Resumen canonico READ_ONLY de dbo.Sys_Worker_Jobs, Sys_Worker_Incidents y Sys_Worker_Capabilities.",
        bounded_contexts=("WORKER_OPERATIONS", "WORKER_CONSOLE", "WORKER_SELF_HEALING", "CENTRO_CONTROL"),
        queries=(
            {
                "name": "worker_jobs_by_stage",
                "sql": (
                    "SELECT LifecycleStage, CertificationStatus, COUNT_BIG(*) AS total_jobs "
                    "FROM dbo.Sys_Worker_Jobs "
                    "GROUP BY LifecycleStage, CertificationStatus "
                    "ORDER BY LifecycleStage, CertificationStatus"
                ),
            },
            {
                "name": "worker_incidents_by_state",
                "sql": (
                    "SELECT IncidentState, Severity, COUNT_BIG(*) AS total_incidents "
                    "FROM dbo.Sys_Worker_Incidents "
                    "GROUP BY IncidentState, Severity "
                    "ORDER BY IncidentState, Severity"
                ),
            },
            {
                "name": "worker_capabilities_summary",
                "sql": (
                    "SELECT CapabilityKind, CertificationStatus, COUNT_BIG(*) AS total_capabilities "
                    "FROM dbo.Sys_Worker_Capabilities "
                    "GROUP BY CapabilityKind, CertificationStatus "
                    "ORDER BY CapabilityKind, CertificationStatus"
                ),
            },
        ),
    )
)
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="CENTRO_CONTROL_ALERTS_SUMMARY",
        description="Resumen READ_ONLY de alertas activas e historicas en dbo.Alertas_Sistema.",
        bounded_contexts=("CENTRO_CONTROL", "WORKER_OPERATIONS", "WORKER_CONSOLE"),
        queries=(
            {
                "name": "alertas_sistema_por_severidad",
                "sql": (
                    "SELECT ISNULL(Severidad, 'info') AS severidad, "
                    "ISNULL(Modulo, 'sistema') AS modulo, "
                    "COUNT_BIG(*) AS total_alertas, "
                    "COALESCE(SUM(CASE WHEN ISNULL(Acknowledged, 0) = 0 THEN 1 ELSE 0 END), 0) AS activas "
                    "FROM dbo.Alertas_Sistema "
                    "GROUP BY ISNULL(Severidad, 'info'), ISNULL(Modulo, 'sistema') "
                    "ORDER BY severidad, modulo"
                ),
            },
        ),
    )
)
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="AUTH_ACTIVE_SESSIONS_SUMMARY",
        description="Agregados READ_ONLY de sesiones activas/revocadas en dbo.Sesiones sin exponer PII ni tokens.",
        bounded_contexts=("SEC_RBAC", "AUTH_RBAC", "SEGURIDAD", "CENTRO_CONTROL"),
        queries=(
            {
                "name": "sesiones_agregado_por_tipo",
                "sql": (
                    "SELECT ISNULL(TipoUsuario, 'desconocido') AS tipo_usuario, "
                    "COUNT_BIG(*) AS total_sesiones, "
                    "COALESCE(SUM(CASE WHEN EstaActiva = 1 AND FechaRevocacion IS NULL "
                    "AND FechaExpiracion > GETUTCDATE() THEN 1 ELSE 0 END), 0) AS sesiones_activas, "
                    "COALESCE(SUM(CASE WHEN FechaRevocacion IS NOT NULL THEN 1 ELSE 0 END), 0) AS sesiones_revocadas "
                    "FROM dbo.Sesiones "
                    "GROUP BY ISNULL(TipoUsuario, 'desconocido') "
                    "ORDER BY tipo_usuario"
                ),
            },
        ),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="CAJAS_INCIDENCIAS_SCHEMA_METADATA",
        description="Metadatos SQL de caja e incidencias; descubrimiento de expedientes sin filas de negocio.",
        bounded_contexts=("COMERCIAL_POS",),
        queries=(
            {"name": "cajas_identity", "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user"},
            {"name":"cajas_expedientes_tables","sql":"SELECT s.name AS schema_name,t.name AS table_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name = 'dbo' AND (t.name LIKE '%Caja%' OR t.name LIKE '%Incidenc%' OR t.name LIKE '%Expedient%') ORDER BY t.name"},
            {"name":"cajas_expedientes_columns","sql":"SELECT t.name AS table_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id WHERE s.name = 'dbo' AND (t.name LIKE '%Caja%' OR t.name LIKE '%Incidenc%' OR t.name LIKE '%Expedient%') ORDER BY t.name,c.column_id"},
            {"name":"cajas_expedientes_indexes","sql":"SELECT t.name AS table_name,i.name AS index_name,i.is_unique,i.is_primary_key,ic.key_ordinal,c.name AS column_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.indexes i ON i.object_id=t.object_id JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE s.name = 'dbo' AND (t.name LIKE '%Caja%' OR t.name LIKE '%Incidenc%' OR t.name LIKE '%Expedient%') ORDER BY t.name,i.index_id,ic.key_ordinal"},
            {"name":"cajas_expedientes_relationships","sql":"SELECT t.name AS table_name,fk.name AS foreign_key_name,c.name AS column_name,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=fc.parent_column_id JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fc.referenced_column_id WHERE s.name = 'dbo' AND (t.name LIKE '%Caja%' OR t.name LIKE '%Incidenc%' OR t.name LIKE '%Expedient%') ORDER BY t.name,fk.name,fc.constraint_column_id"},
            {"name": "cajas_columns", "sql": "SELECT t.name AS table_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,c.is_computed FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id WHERE s.name = 'dbo' AND t.name IN ('Finanzas_CortesCaja','Finanzas_CuadresZ','Usuario_Autorizaciones','Sistema_Tareas','Operativo_Notificaciones_Queue') ORDER BY t.name,c.column_id"},
            {"name": "cajas_indexes", "sql": "SELECT t.name AS table_name,i.name AS index_name,i.type_desc,i.is_unique,i.is_primary_key,i.is_unique_constraint,ic.key_ordinal,ic.is_included_column,c.name AS column_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.indexes i ON i.object_id=t.object_id JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE s.name = 'dbo' AND t.name IN ('Finanzas_CortesCaja','Finanzas_CuadresZ','Usuario_Autorizaciones','Sistema_Tareas','Operativo_Notificaciones_Queue') ORDER BY t.name,i.index_id,ic.index_column_id"},
            {"name": "cajas_relationships", "sql": "SELECT t.name AS table_name,fk.name AS foreign_key_name,c.name AS column_name,rs.name AS referenced_schema,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=fc.parent_column_id JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id JOIN sys.schemas rs ON rs.schema_id=rt.schema_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fc.referenced_column_id WHERE s.name = 'dbo' AND t.name IN ('Finanzas_CortesCaja','Finanzas_CuadresZ','Usuario_Autorizaciones','Sistema_Tareas','Operativo_Notificaciones_Queue') ORDER BY t.name,fk.name,fc.constraint_column_id"},
            {"name": "cajas_dependencies", "sql": "SELECT t.name AS table_name,OBJECT_SCHEMA_NAME(d.referencing_id) AS referencing_schema,OBJECT_NAME(d.referencing_id) AS referencing_object,o.type_desc FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.sql_expression_dependencies d ON d.referenced_id=t.object_id JOIN sys.objects o ON o.object_id=d.referencing_id WHERE s.name = 'dbo' AND t.name IN ('Finanzas_CortesCaja','Finanzas_CuadresZ','Usuario_Autorizaciones','Sistema_Tareas','Operativo_Notificaciones_Queue') ORDER BY t.name,referencing_schema,referencing_object"},
        ),
    )
)


# Cajas V1: discovery only; historical tickets are not an active motives catalogue.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="CAJAS_MOTIVOS_CATALOGO_METADATA",
        description="Descubrimiento de tablas y vistas candidatas para motivos de descuentos y bonificaciones sincronizados; metadatos solamente, sin filas de negocio.",
        bounded_contexts=("COMERCIAL_POS",),
        queries=(
            {"name":"cajas_catalog_candidate_objects","sql":"SELECT s.name AS schema_name,o.name AS object_name,o.type AS object_type FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE s.name='dbo' AND o.type IN ('U','V') AND (o.name IN ('Tipo_Descuento','tipodescuento','Comercial_Inteligencia_VentasDetalleProducto') OR ((o.name LIKE 'Comercial%' OR o.name LIKE 'Finanzas%' OR o.name LIKE 'Catalogo%' OR o.name LIKE 'Sistema_Catalogo%') AND (o.name LIKE '%Descuent%' OR o.name LIKE '%Bonific%' OR o.name LIKE '%Motivo%'))) ORDER BY o.name"},
            {"name":"cajas_catalog_candidate_columns","sql":"SELECT o.name AS object_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id JOIN sys.columns c ON c.object_id=o.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id WHERE s.name='dbo' AND o.type IN ('U','V') AND (o.name IN ('Tipo_Descuento','tipodescuento','Comercial_Inteligencia_VentasDetalleProducto') OR ((o.name LIKE 'Comercial%' OR o.name LIKE 'Finanzas%' OR o.name LIKE 'Catalogo%' OR o.name LIKE 'Sistema_Catalogo%') AND (o.name LIKE '%Descuent%' OR o.name LIKE '%Bonific%' OR o.name LIKE '%Motivo%'))) ORDER BY o.name,c.column_id"},
            {"name":"cajas_catalog_candidate_relationships","sql":"SELECT o.name AS object_name,fk.name AS foreign_key_name,c.name AS column_name,rt.name AS referenced_table,rc.name AS referenced_column FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id JOIN sys.foreign_keys fk ON fk.parent_object_id=o.object_id JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id JOIN sys.columns c ON c.object_id=o.object_id AND c.column_id=fc.parent_column_id JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fc.referenced_column_id WHERE s.name='dbo' AND o.type IN ('U','V') AND (o.name IN ('Tipo_Descuento','tipodescuento','Comercial_Inteligencia_VentasDetalleProducto') OR ((o.name LIKE 'Comercial%' OR o.name LIKE 'Finanzas%' OR o.name LIKE 'Catalogo%' OR o.name LIKE 'Sistema_Catalogo%') AND (o.name LIKE '%Descuent%' OR o.name LIKE '%Bonific%' OR o.name LIKE '%Motivo%'))) ORDER BY o.name,fk.name,fc.constraint_column_id"},
        ),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="RH_INTEGRIDAD_DENUNCIAS_SCHEMA_METADATA",
        description="Metadatos de estructuras canónicas para integridad laboral; sin datos personales ni filas de negocio.",
        bounded_contexts=("RH",),
        queries=(
            {"name": "rh_integridad_tables", "sql": "SELECT s.name AS schema_name,t.name AS table_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name='dbo' AND (t.name IN ('RH_Incidencias_Nomina','RH_Cat_Tipos_Incidencias','Usuario_Catalogo','Unidades_Negocio','Sistema_Empresas','Sistema_Sucursales','Sistema_Tareas','Operativo_Notificaciones_Queue') OR t.name LIKE '%Denuncia%' OR t.name LIKE '%Queja%' OR t.name LIKE '%Expedient%' OR t.name LIKE '%Investig%' OR t.name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria')) ORDER BY t.name"},
            {"name": "rh_integridad_columns", "sql": "SELECT t.name AS table_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.is_nullable FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id WHERE s.name='dbo' AND (t.name IN ('RH_Incidencias_Nomina','RH_Cat_Tipos_Incidencias','Usuario_Catalogo','Unidades_Negocio','Sistema_Empresas','Sistema_Sucursales','Sistema_Tareas','Operativo_Notificaciones_Queue') OR t.name LIKE '%Denuncia%' OR t.name LIKE '%Queja%' OR t.name LIKE '%Expedient%' OR t.name LIKE '%Investig%' OR t.name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria')) ORDER BY t.name,c.column_id"},
            {"name": "rh_integridad_relationships", "sql": "SELECT t.name AS table_name,fk.name AS foreign_key_name,c.name AS column_name,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=fc.parent_column_id JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fc.referenced_column_id WHERE s.name='dbo' AND (t.name IN ('RH_Incidencias_Nomina','RH_Cat_Tipos_Incidencias','Usuario_Catalogo','Unidades_Negocio','Sistema_Empresas','Sistema_Sucursales','Sistema_Tareas','Operativo_Notificaciones_Queue') OR t.name LIKE '%Denuncia%' OR t.name LIKE '%Queja%' OR t.name LIKE '%Expedient%' OR t.name LIKE '%Investig%' OR t.name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria')) ORDER BY t.name,fk.name,fc.constraint_column_id"},

            {"name": "rh_integridad_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user"},
            {"name": "rh_integridad_key_constraints", "sql": "SELECT t.name AS table_name,k.name AS constraint_name,k.type_desc,k.is_system_named FROM sys.key_constraints k JOIN sys.tables t ON t.object_id=k.parent_object_id JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name='dbo' AND t.name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria') ORDER BY t.name,k.name"},
            {"name": "rh_integridad_indexes", "sql": "SELECT t.name AS table_name,i.name AS index_name,i.is_unique,i.is_primary_key,i.is_disabled FROM sys.indexes i JOIN sys.tables t ON t.object_id=i.object_id JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name='dbo' AND t.name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria') AND i.index_id>0 ORDER BY t.name,i.name"},
        ),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="RLS_PHYSICAL_SECURITY_METADATA",
        description="Metadatos fisicos READ_ONLY de politicas, predicados, tablas, esquemas y funciones RLS en EDARSAHUB bajo HRLectura; sin filas de negocio ni datos personales.",
        bounded_contexts=("RLS_GATE0",),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=(
            {
                "name": "rls_identity",
                "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user",
            },
            {
                "name": "rls_security_policies",
                "sql": "SELECT s.name AS schema_name, sp.name AS policy_name, sp.object_id AS policy_object_id, sp.is_enabled, sp.is_schema_bound, sp.is_not_for_replication, sp.create_date, sp.modify_date FROM sys.security_policies sp JOIN sys.schemas s ON s.schema_id = sp.schema_id ORDER BY s.name, sp.name",
            },
            {
                "name": "rls_security_predicates",
                "sql": "SELECT ps.name AS policy_schema, sp.name AS policy_name, sp.is_enabled, pr.security_predicate_id, pr.predicate_type_desc, pr.operation_desc, ts.name AS target_schema, to_obj.name AS target_object_name, to_obj.type_desc AS target_object_type, pr.predicate_definition FROM sys.security_predicates pr JOIN sys.security_policies sp ON sp.object_id = pr.object_id JOIN sys.schemas ps ON ps.schema_id = sp.schema_id JOIN sys.objects to_obj ON to_obj.object_id = pr.target_object_id JOIN sys.schemas ts ON ts.schema_id = to_obj.schema_id ORDER BY ps.name, sp.name, ts.name, to_obj.name, pr.security_predicate_id",
            },
            {
                "name": "rls_protected_tables_and_schemas",
                "sql": "SELECT ts.name AS schema_name, t.name AS table_name, t.object_id AS table_object_id, COUNT(pr.security_predicate_id) AS predicate_count, SUM(CASE WHEN sp.is_enabled = 1 THEN 1 ELSE 0 END) AS enabled_policy_count FROM sys.tables t JOIN sys.schemas ts ON ts.schema_id = t.schema_id LEFT JOIN sys.security_predicates pr ON pr.target_object_id = t.object_id LEFT JOIN sys.security_policies sp ON sp.object_id = pr.object_id WHERE pr.security_predicate_id IS NOT NULL OR LOWER(ts.name) IN ('security', 'sec', 'rls') OR t.name LIKE '%RLS%' OR t.name LIKE '%Security%' GROUP BY ts.name, t.name, t.object_id ORDER BY ts.name, t.name",
            },
            {
                "name": "rls_schemas",
                "sql": "SELECT s.schema_id, s.name AS schema_name, USER_NAME(s.principal_id) AS schema_owner FROM sys.schemas s WHERE LOWER(s.name) IN ('dbo', 'security', 'sec', 'rls') OR EXISTS (SELECT 1 FROM sys.security_policies sp WHERE sp.schema_id = s.schema_id) ORDER BY s.name",
            },
            {
                "name": "rls_predicate_functions",
                "sql": "SELECT s.name AS schema_name, o.name AS function_name, o.object_id AS function_object_id, o.type AS object_type, o.type_desc, COALESCE(sm.is_schema_bound, OBJECTPROPERTY(o.object_id, 'IsSchemaBound')) AS is_schema_bound, CASE WHEN sm.definition IS NULL THEN 0 ELSE 1 END AS definition_visible, CASE WHEN sm.definition IS NULL THEN NULL WHEN CHARINDEX('SESSION_CONTEXT', UPPER(sm.definition)) > 0 THEN 1 ELSE 0 END AS references_session_context, LEN(sm.definition) AS definition_length, o.create_date, o.modify_date FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id LEFT JOIN sys.sql_modules sm ON sm.object_id = o.object_id WHERE o.type IN ('IF', 'TF', 'FN') AND (EXISTS (SELECT 1 FROM sys.sql_expression_dependencies d JOIN sys.security_policies sp ON sp.object_id = d.referencing_id WHERE d.referenced_id = o.object_id) OR LOWER(s.name) IN ('security', 'sec', 'rls') OR LOWER(o.name) LIKE '%rls%' OR LOWER(o.name) LIKE '%predicat%' OR LOWER(o.name) LIKE '%security_policy%') ORDER BY s.name, o.name",
            },
            {
                "name": "rls_function_parameters",
                "sql": "SELECT s.name AS schema_name, o.name AS function_name, p.parameter_id, p.name AS parameter_name, ty.name AS type_name, p.max_length, p.is_nullable FROM sys.parameters p JOIN sys.objects o ON o.object_id = p.object_id JOIN sys.schemas s ON s.schema_id = o.schema_id JOIN sys.types ty ON ty.user_type_id = p.user_type_id WHERE o.type IN ('IF', 'TF', 'FN') AND (EXISTS (SELECT 1 FROM sys.sql_expression_dependencies d JOIN sys.security_policies sp ON sp.object_id = d.referencing_id WHERE d.referenced_id = o.object_id) OR LOWER(s.name) IN ('security', 'sec', 'rls') OR LOWER(o.name) LIKE '%rls%' OR LOWER(o.name) LIKE '%predicat%' OR LOWER(o.name) LIKE '%security_policy%') ORDER BY s.name, o.name, p.parameter_id",
            },
        ),
    )
)


# H2 schema precondition: fixed metadata scope, never recipient/configuration rows.
# A non-visible object is not proof of absence. Keep all ten expected objects in
# the visibility query and preserve NULL permission results as unknown.
_CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL = (
    "WITH target_tables AS ("
    "SELECT expected.table_name, t.object_id "
    "FROM (VALUES "
    "('Operativo_Notificaciones_Queue'),"
    "('Operativo_Notificaciones_Log'),"
    "('Sistema_NotificacionesConfig'),"
    "('Gobierno_AlertaEvento'),"
    "('Gobierno_AlertaRegla'),"
    "('Gobierno_DocumentoVersion'),"
    "('Gobierno_Documento'),"
    "('Gobierno_PersonaEmpresaRol'),"
    "('Usuario_Catalogo'),"
    "('Usuario_PortalConfiguracion')"
    ") AS expected(table_name) "
    "LEFT JOIN sys.schemas s ON s.name='dbo' "
    "LEFT JOIN sys.tables t ON t.schema_id=s.schema_id "
    "AND t.name=expected.table_name) "
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="CATALOGO_NOTIFICATION_SCHEMA_METADATA",
        description=(
            "Metadatos sellados de 10 tablas origen de notificaciones y alcance empresarial "
            "y de sus relaciones: "
            "identidad, visibilidad, columnas, claves y restricciones; "
            "sin filas de negocio ni definiciones SQL."
        ),
        bounded_contexts=("CATALOGO_AMPLIADO_NOTIFICATIONS",),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=(
            {
                "name": "catalogo_notification_identity",
                "sql": (
                    "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, "
                    "USER_NAME() AS database_user, "
                    "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') "
                    "AS can_view_database_metadata"
                ),
            },
            {
                "name": "catalogo_notification_object_visibility",
                "sql": _CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL + (
                    "SELECT 'dbo' AS schema_name, table_name, object_id, "
                    "CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' "
                    "ELSE 'VISIBLE' END AS metadata_status, "
                    "HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),"
                    "'OBJECT','VIEW DEFINITION') AS can_view_object_metadata, "
                    "HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),"
                    "'OBJECT','SELECT') AS can_select_object, "
                    "COUNT(*) OVER() AS total_rows "
                    "FROM target_tables ORDER BY table_name"
                ),
            },
            {
                "name": "catalogo_notification_columns",
                "sql": _CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL + (
                    "SELECT t.table_name, c.column_id, c.name AS column_name, "
                    "ty.name AS type_name, c.max_length, c.precision, c.scale, "
                    "c.is_nullable, c.is_identity, c.is_computed, "
                    "c.default_object_id, COUNT(*) OVER() AS total_rows "
                    "FROM target_tables t "
                    "JOIN sys.columns c ON c.object_id=t.object_id "
                    "JOIN sys.types ty ON ty.user_type_id=c.user_type_id "
                    "ORDER BY t.table_name,c.column_id"
                ),
            },
            {
                "name": "catalogo_notification_indexes",
                "sql": _CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL + (
                    "SELECT t.table_name, i.index_id, i.name AS index_name, "
                    "i.type_desc, i.is_unique, i.is_primary_key, "
                    "i.is_unique_constraint, i.is_disabled, i.is_hypothetical, "
                    "i.has_filter, ic.index_column_id, ic.key_ordinal, "
                    "ic.is_included_column, ic.is_descending_key, "
                    "c.name AS column_name, COUNT(*) OVER() AS total_rows "
                    "FROM target_tables t "
                    "JOIN sys.indexes i ON i.object_id=t.object_id "
                    "LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id "
                    "AND ic.index_id=i.index_id "
                    "LEFT JOIN sys.columns c ON c.object_id=ic.object_id "
                    "AND c.column_id=ic.column_id "
                    "ORDER BY t.table_name,i.index_id,ic.index_column_id"
                ),
            },
            {
                "name": "catalogo_notification_foreign_keys",
                "sql": _CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL + (
                    "SELECT t.table_name, fk.name AS foreign_key_name, "
                    "fc.constraint_column_id, c.name AS column_name, "
                    "rs.name AS referenced_schema, rt.name AS referenced_table, "
                    "rc.name AS referenced_column, fk.is_disabled, "
                    "fk.is_not_trusted, fk.is_not_for_replication, "
                    "fk.delete_referential_action_desc, "
                    "fk.update_referential_action_desc, "
                    "COUNT(*) OVER() AS total_rows "
                    "FROM target_tables t "
                    "JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id "
                    "JOIN sys.foreign_key_columns fc "
                    "ON fc.constraint_object_id=fk.object_id "
                    "JOIN sys.columns c ON c.object_id=t.object_id "
                    "AND c.column_id=fc.parent_column_id "
                    "LEFT JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id "
                    "LEFT JOIN sys.schemas rs ON rs.schema_id=rt.schema_id "
                    "LEFT JOIN sys.columns rc ON rc.object_id=fc.referenced_object_id "
                    "AND rc.column_id=fc.referenced_column_id "
                    "ORDER BY t.table_name,fk.name,fc.constraint_column_id"
                ),
            },
            {
                "name": "catalogo_notification_check_constraints",
                "sql": _CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL + (
                    "SELECT t.table_name, cc.name AS constraint_name, "
                    "cc.parent_column_id, c.name AS column_name, "
                    "cc.is_disabled, cc.is_not_trusted, cc.is_not_for_replication, "
                    "cc.is_system_named, COUNT(*) OVER() AS total_rows "
                    "FROM target_tables t "
                    "JOIN sys.check_constraints cc ON cc.parent_object_id=t.object_id "
                    "LEFT JOIN sys.columns c ON c.object_id=t.object_id "
                    "AND c.column_id=cc.parent_column_id "
                    "ORDER BY t.table_name,cc.name"
                ),
            },
            {
                "name": "catalogo_notification_default_constraints",
                "sql": _CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL + (
                    "SELECT t.table_name, dc.name AS constraint_name, "
                    "dc.parent_column_id, c.name AS column_name, "
                    "dc.is_system_named, COUNT(*) OVER() AS total_rows "
                    "FROM target_tables t "
                    "JOIN sys.default_constraints dc ON dc.parent_object_id=t.object_id "
                    "JOIN sys.columns c ON c.object_id=t.object_id "
                    "AND c.column_id=dc.parent_column_id "
                    "ORDER BY t.table_name,dc.name"
                ),
            },
            {
                "name": "catalogo_notification_triggers",
                "sql": _CATALOGO_NOTIFICATION_METADATA_SCOPE_SQL + (
                    "SELECT t.table_name, tr.name AS trigger_name, tr.type_desc, "
                    "tr.is_disabled, tr.is_instead_of_trigger, "
                    "tr.is_not_for_replication, tr.is_ms_shipped, "
                    "COUNT(*) OVER() AS total_rows "
                    "FROM target_tables t "
                    "JOIN sys.triggers tr ON tr.parent_id=t.object_id "
                    "AND tr.parent_class=1 "
                    "ORDER BY t.table_name,tr.name"
                ),
            },
        ),
    )
)


_CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL = "WITH target_names AS (SELECT v.table_name FROM (VALUES ('CavaSocios_Socios'),('CavaSocios_Botellas'),('CavaSocios_Movimientos'),('CavaSocios_Cargos'),('CavaSocios_Configuracion'),('CavaSocios_AuditoriaCiega'),('CavaSocios_InvestigacionVinculos'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Sistema_Tareas'),('Operativo_Notificaciones_Queue'),('Usuario_Catalogo'),('Unidades_Negocio'),('Sistema_Empresas'),('Sistema_Sucursales')) AS v(table_name) UNION SELECT t.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name='dbo' AND (t.name LIKE 'CavaSocios[_]%' OR t.name LIKE 'CavasCorporativas[_]%' OR t.name LIKE 'Cavas[_]%' OR t.name LIKE 'Cava[_]%')), target_tables AS (SELECT n.table_name,t.object_id FROM target_names n LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=n.table_name) "

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="CAVA_SOCIOS_INVESTIGACION_SCHEMA_METADATA",
        description="Metadatos de expedientes patrimoniales, Cavas y autorizaciones canonicas; sin filas de negocio, PII ni definiciones SQL.",
        bounded_contexts=("CAVA_SOCIOS",),
        queries=(
            {"name": "cava_investigacion_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata"},
            {"name": "cava_investigacion_object_visibility", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT 'dbo' AS schema_name,table_name,object_id,CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status,HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','VIEW DEFINITION') AS can_view_object_metadata,HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','SELECT') AS can_select_object,CASE WHEN table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END AS focus_group,COUNT(*) OVER(PARTITION BY CASE WHEN table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END) AS focus_group_total_rows,COUNT(*) OVER() AS total_rows FROM target_tables ORDER BY CASE WHEN table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END,table_name"},
            {"name": "cava_investigacion_columns", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT t.table_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,c.is_computed,c.default_object_id,CASE WHEN t.table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END AS focus_group,COUNT(*) OVER(PARTITION BY CASE WHEN t.table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END) AS focus_group_total_rows,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id ORDER BY CASE WHEN t.table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END,t.table_name,c.column_id"},
            {"name": "cava_investigacion_indexes", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT t.table_name,i.index_id,i.name AS index_name,i.type_desc,i.is_unique,i.is_primary_key,i.is_unique_constraint,i.is_disabled,i.is_hypothetical,i.has_filter,ic.index_column_id,ic.key_ordinal,ic.is_included_column,c.name AS column_name,CASE WHEN t.table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END AS focus_group,COUNT(*) OVER(PARTITION BY CASE WHEN t.table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END) AS focus_group_total_rows,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.indexes i ON i.object_id=t.object_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id ORDER BY CASE WHEN t.table_name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos') THEN 0 ELSE 1 END,t.table_name,i.index_id,ic.index_column_id"},
            {"name": "cava_investigacion_foreign_keys", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT ps.name AS parent_schema,pt.name AS parent_table,pc.name AS parent_column,fk.name AS foreign_key_name,fc.constraint_column_id,rs.name AS referenced_schema,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled,fk.is_not_trusted,fk.delete_referential_action_desc,fk.update_referential_action_desc,CASE WHEN ((ps.name='dbo' AND pt.name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos')) OR (rs.name='dbo' AND rt.name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos'))) THEN 0 ELSE 1 END AS focus_group,COUNT(*) OVER(PARTITION BY CASE WHEN ((ps.name='dbo' AND pt.name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos')) OR (rs.name='dbo' AND rt.name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos'))) THEN 0 ELSE 1 END) AS focus_group_total_rows,COUNT(*) OVER() AS total_rows FROM sys.foreign_keys fk JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id JOIN sys.tables pt ON pt.object_id=fc.parent_object_id JOIN sys.schemas ps ON ps.schema_id=pt.schema_id JOIN sys.columns pc ON pc.object_id=fc.parent_object_id AND pc.column_id=fc.parent_column_id JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id JOIN sys.schemas rs ON rs.schema_id=rt.schema_id JOIN sys.columns rc ON rc.object_id=fc.referenced_object_id AND rc.column_id=fc.referenced_column_id WHERE EXISTS (SELECT 1 FROM target_tables t WHERE t.object_id=fk.parent_object_id OR t.object_id=fk.referenced_object_id) ORDER BY CASE WHEN ((ps.name='dbo' AND pt.name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos')) OR (rs.name='dbo' AND rt.name IN ('CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos'))) THEN 0 ELSE 1 END,parent_schema,parent_table,foreign_key_name,fc.constraint_column_id"},
            {"name": "cava_investigacion_check_constraints", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT t.table_name,cc.name AS constraint_name,cc.parent_column_id,cc.is_disabled,cc.is_not_trusted,cc.is_not_for_replication,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.check_constraints cc ON cc.parent_object_id=t.object_id ORDER BY t.table_name,cc.name"},
            {"name": "cava_investigacion_default_constraints", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT t.table_name,dc.name AS constraint_name,dc.parent_column_id,dc.is_system_named,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.default_constraints dc ON dc.parent_object_id=t.object_id ORDER BY t.table_name,dc.name"},
            {"name": "cava_investigacion_triggers", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT t.table_name,tr.name AS trigger_name,tr.type_desc,tr.is_disabled,tr.is_instead_of_trigger,tr.is_not_for_replication,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.triggers tr ON tr.parent_id=t.object_id AND tr.parent_class=1 ORDER BY t.table_name,tr.name"},
            {"name": "cava_investigacion_dependencies", "sql": _CAVA_SOCIOS_INVESTIGACION_SCOPE_SQL + "SELECT t.table_name,OBJECT_SCHEMA_NAME(d.referencing_id) AS referencing_schema,OBJECT_NAME(d.referencing_id) AS referencing_object,o.type_desc,d.referencing_minor_id,d.referenced_minor_id,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.sql_expression_dependencies d ON d.referenced_id=t.object_id JOIN sys.objects o ON o.object_id=d.referencing_id ORDER BY t.table_name,d.referencing_id,d.referencing_minor_id,d.referenced_minor_id"},
        ),
    )
)


# Inventarios Fisicos: bounded metadata and isolated contract tests.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="INVENTARIOS_FISICOS_CARGOS_SCHEMA_METADATA",
        description="Metadatos sellados de cargos, bitacora, responsabilidad, tareas y workflow; sin filas de negocio.",
        bounded_contexts=("INVENTARIOS_FISICOS",),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=(
            {"name":"inventarios_cargos_identity","sql":"SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata"},
            {"name":"inventarios_cargos_visibility","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT 'dbo' AS schema_name,table_name,object_id,CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status,HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','VIEW DEFINITION') AS can_view_object_metadata,HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','SELECT') AS can_select_object,COUNT(*) OVER() AS total_rows FROM target_tables ORDER BY table_name"},
            {"name":"inventarios_cargos_columns","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,c.is_computed,c.default_object_id,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id ORDER BY t.table_name,c.column_id"},
            {"name":"inventarios_cargos_indexes","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,i.name AS index_name,i.index_id,i.type_desc,i.is_unique,i.is_primary_key,i.is_unique_constraint,i.is_disabled,i.is_hypothetical,i.ignore_dup_key,i.has_filter,ic.key_ordinal,ic.is_included_column,c.name AS column_name,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.indexes i ON i.object_id=t.object_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id ORDER BY t.table_name,i.index_id,ic.key_ordinal,ic.column_id"},
            {"name":"inventarios_cargos_foreign_keys","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,fk.name AS foreign_key_name,fc.constraint_column_id,c.name AS column_name,rs.name AS referenced_schema,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled,fk.is_not_trusted,fk.delete_referential_action_desc,fk.update_referential_action_desc,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id JOIN sys.columns c ON c.object_id=fc.parent_object_id AND c.column_id=fc.parent_column_id JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id JOIN sys.schemas rs ON rs.schema_id=rt.schema_id JOIN sys.columns rc ON rc.object_id=fc.referenced_object_id AND rc.column_id=fc.referenced_column_id ORDER BY t.table_name,fk.name,fc.constraint_column_id"},
            {"name":"inventarios_cargos_constraints","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,o.name AS constraint_name,o.type_desc,o.parent_object_id,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.objects o ON o.parent_object_id=t.object_id WHERE o.type IN ('C','D','PK','UQ','F') ORDER BY t.table_name,o.name"},
            {"name":"inventarios_cargos_checks","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,c.name AS constraint_name,c.is_disabled,c.is_not_trusted,c.parent_column_id,CASE WHEN c.definition IS NULL THEN 0 ELSE 1 END AS definition_visible,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.check_constraints c ON c.parent_object_id=t.object_id ORDER BY t.table_name,c.name"},
            {"name":"inventarios_cargos_triggers","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,tr.name AS trigger_name,tr.is_disabled,tr.is_instead_of_trigger,tr.is_not_for_replication,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.triggers tr ON tr.parent_id=t.object_id WHERE tr.parent_class=1 ORDER BY t.table_name,tr.name"},
            {"name":"inventarios_cargos_rls","sql":"WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Workflow_Inventarios'),('Operativo_CargosResponsabilidad'),('Operativo_HistorialCargos'),('Operativo_ResponsabilidadEconomica'),('Tareas_Inventario')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,p.name AS policy_name,p.is_enabled,pr.predicate_type_desc,pr.operation_desc,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.security_predicates pr ON pr.target_object_id=t.object_id JOIN sys.security_policies p ON p.object_id=pr.object_id ORDER BY t.table_name,p.name,pr.security_predicate_id"},
        ),
    )
)

register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="INVENTARIOS_FISICOS",
        paths=(
            "backend/tests/test_responsabilidad_calculo_actor_contract.py",
            "backend/tests/test_inventarios_fisicos_sql_filter_failclosed.py",
            "backend/tests/test_inventarios_fisicos_workflow_atomic_cycle.py",
            "backend/tests/test_inventarios_fisicos_metadata_profile_contract.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="FINANZAS_CXP_PAYMENT_SCHEMA_METADATA",
        description="Metadatos sellados CxP: identidad, visibilidad, columnas, indices, guardas, FK, restricciones y triggers; sin filas de negocio ni definiciones de modulos.",
        bounded_contexts=("FINANZAS_CXP",),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=(
            {"name": "cxp_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata"},
            {"name": "cxp_visibility", "sql": "WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Finanzas_CxP_PagosOrigenQueue'),('Finanzas_CxP_DecisionesPago'),('Finanzas_CxP_Sync'),('Finanzas_Pagos'),('Finanzas_CuentasPorPagar'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Usuario_TiposAutorizacion'),('Unidades_Negocio')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT 'dbo' AS schema_name,table_name,object_id,CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status,HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','VIEW DEFINITION') AS can_view_object_metadata,HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','SELECT') AS can_select_object,COUNT(*) OVER() AS total_rows FROM target_tables ORDER BY table_name"},
            {"name": "cxp_columns", "sql": "WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Finanzas_CxP_PagosOrigenQueue'),('Finanzas_CxP_DecisionesPago'),('Finanzas_CxP_Sync'),('Finanzas_Pagos'),('Finanzas_CuentasPorPagar'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Usuario_TiposAutorizacion'),('Unidades_Negocio')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,c.is_computed,c.default_object_id,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id ORDER BY t.table_name,c.column_id"},
            {"name": "cxp_indexes", "sql": "WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Finanzas_CxP_PagosOrigenQueue'),('Finanzas_CxP_DecisionesPago'),('Finanzas_CxP_Sync'),('Finanzas_Pagos'),('Finanzas_CuentasPorPagar'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Usuario_TiposAutorizacion'),('Unidades_Negocio')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,i.name AS index_name,i.index_id,i.type_desc,i.is_unique,i.is_primary_key,i.is_unique_constraint,i.is_disabled,i.is_hypothetical,i.ignore_dup_key,i.has_filter,CASE WHEN i.has_filter=1 AND i.filter_definition IS NOT NULL THEN 1 ELSE 0 END AS filter_visible,CASE WHEN t.table_name='Finanzas_CxP_PagosOrigenQueue' AND i.name='UX_Finanzas_CxP_Queue_Decision_Activo' AND i.filter_definition IS NOT NULL THEN CASE WHEN UPPER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(i.filter_definition,'[',''),']',''),'(',''),')',''),' ',''))='ACTIVO=1' THEN 1 ELSE 0 END WHEN t.table_name='Finanzas_Pagos' AND i.name='UX_Finanzas_Pagos_PagoOrigenQueueID' AND i.filter_definition IS NOT NULL THEN CASE WHEN UPPER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(i.filter_definition,'[',''),']',''),'(',''),')',''),' ',''))='PAGOORIGENQUEUEIDISNOTNULL' THEN 1 ELSE 0 END ELSE NULL END AS expected_guard_filter_matches,ic.key_ordinal,ic.is_included_column,c.name AS column_name,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.indexes i ON i.object_id=t.object_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id ORDER BY t.table_name,i.index_id,ic.index_column_id"},
            {"name": "cxp_foreign_keys", "sql": "WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Finanzas_CxP_PagosOrigenQueue'),('Finanzas_CxP_DecisionesPago'),('Finanzas_CxP_Sync'),('Finanzas_Pagos'),('Finanzas_CuentasPorPagar'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Usuario_TiposAutorizacion'),('Unidades_Negocio')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,fk.name AS foreign_key_name,fc.constraint_column_id,c.name AS column_name,rs.name AS referenced_schema,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled,fk.is_not_trusted,fk.is_not_for_replication,fk.delete_referential_action_desc,fk.update_referential_action_desc,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id JOIN sys.columns c ON c.object_id=fc.parent_object_id AND c.column_id=fc.parent_column_id JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id JOIN sys.schemas rs ON rs.schema_id=rt.schema_id JOIN sys.columns rc ON rc.object_id=fc.referenced_object_id AND rc.column_id=fc.referenced_column_id ORDER BY t.table_name,fk.name,fc.constraint_column_id"},
            {"name": "cxp_constraints", "sql": "WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Finanzas_CxP_PagosOrigenQueue'),('Finanzas_CxP_DecisionesPago'),('Finanzas_CxP_Sync'),('Finanzas_Pagos'),('Finanzas_CuentasPorPagar'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Usuario_TiposAutorizacion'),('Unidades_Negocio')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,o.name AS constraint_name,o.type_desc,o.parent_object_id,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.objects o ON o.parent_object_id=t.object_id WHERE o.type IN ('C','D','PK','UQ','F') ORDER BY t.table_name,o.name"},
            {"name": "cxp_check_constraints", "sql": "WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Finanzas_CxP_PagosOrigenQueue'),('Finanzas_CxP_DecisionesPago'),('Finanzas_CxP_Sync'),('Finanzas_Pagos'),('Finanzas_CuentasPorPagar'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Usuario_TiposAutorizacion'),('Unidades_Negocio')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,c.name AS constraint_name,c.is_disabled,c.is_not_trusted,c.is_not_for_replication,c.parent_column_id,CASE WHEN c.definition IS NULL THEN 0 ELSE 1 END AS definition_visible,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.check_constraints c ON c.parent_object_id=t.object_id ORDER BY t.table_name,c.name"},
            {"name": "cxp_triggers", "sql": "WITH target_tables AS (SELECT v.table_name,t.object_id FROM (VALUES ('Finanzas_CxP_PagosOrigenQueue'),('Finanzas_CxP_DecisionesPago'),('Finanzas_CxP_Sync'),('Finanzas_Pagos'),('Finanzas_CuentasPorPagar'),('Usuario_Autorizaciones'),('Usuario_AutorizacionesDetalle'),('Usuario_TiposAutorizacion'),('Unidades_Negocio')) AS v(table_name) LEFT JOIN sys.tables t ON t.name=v.table_name AND t.schema_id=SCHEMA_ID('dbo')) SELECT t.table_name,tr.name AS trigger_name,tr.is_disabled,tr.is_instead_of_trigger,tr.is_not_for_replication,COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.triggers tr ON tr.parent_id=t.object_id WHERE tr.parent_class=1 ORDER BY t.table_name,tr.name"},
        ),
    )
)


# Reservations: sealed metadata discovery, not evidence of absence.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="RESERVATIONS_SCHEMA_METADATA",
        description="Metadatos visibles de reservas, citas y recursos; sin filas de negocio ni definiciones SQL.",
        bounded_contexts=("ATENCION_OMNICANAL",),
        queries=(
            {"name": "reservations_metadata_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS database_metadata_visibility"},
            {"name": "reservations_metadata_objects", "sql": "WITH target_objects AS (SELECT o.object_id,s.name AS schema_name,o.name AS object_name,o.type AS object_type FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND (o.name = 'Sistema_TurnosOperativosUnidad' OR LOWER(o.name) LIKE '%reserv%' OR LOWER(o.name) LIKE '%booking%' OR LOWER(o.name) LIKE '%appointment%' OR LOWER(o.name) LIKE '%cita%' OR LOWER(o.name) LIKE '%disponibilidad%' OR LOWER(o.name) LIKE '%availability%' OR LOWER(o.name) LIKE '%calendar%' OR LOWER(o.name) LIKE '%agenda%' OR LOWER(o.name) LIKE '%recurso%' OR LOWER(o.name) LIKE '%resource%' OR LOWER(o.name) LIKE '%capacidad%' OR LOWER(o.name) LIKE 'services[_]%' OR LOWER(o.name) LIKE '%turno%' OR LOWER(o.name) LIKE '%shift%' OR LOWER(o.name) LIKE '%prestador%' OR LOWER(o.name) LIKE '%provider%' OR LOWER(o.name) LIKE '%servicio%' OR LOWER(o.name) LIKE '%service%' OR LOWER(o.name) LIKE '%activo%' OR LOWER(o.name) LIKE '%asset%' OR LOWER(o.name) LIKE '%equipo%' OR LOWER(o.name) LIKE '%equipment%' OR LOWER(o.name) LIKE '%mesa%' OR LOWER(o.name) LIKE '%room%' OR LOWER(o.name) LIKE '%habitacion%' OR LOWER(o.name) LIKE '%cancha%' OR LOWER(o.name) LIKE '%evento%' OR LOWER(o.name) LIKE '%event%' OR LOWER(o.name) LIKE '%mantenimiento%' OR LOWER(o.name) LIKE '%operativo%')) SELECT schema_name,object_name,object_type,COUNT_BIG(*) OVER() AS total_rows FROM target_objects ORDER BY schema_name,object_name"},
            {"name": "reservations_metadata_columns", "sql": "WITH target_objects AS (SELECT o.object_id,s.name AS schema_name,o.name AS object_name,o.type AS object_type FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND (o.name = 'Sistema_TurnosOperativosUnidad' OR LOWER(o.name) LIKE '%reserv%' OR LOWER(o.name) LIKE '%booking%' OR LOWER(o.name) LIKE '%appointment%' OR LOWER(o.name) LIKE '%cita%' OR LOWER(o.name) LIKE '%disponibilidad%' OR LOWER(o.name) LIKE '%availability%' OR LOWER(o.name) LIKE '%calendar%' OR LOWER(o.name) LIKE '%agenda%' OR LOWER(o.name) LIKE '%recurso%' OR LOWER(o.name) LIKE '%resource%' OR LOWER(o.name) LIKE '%capacidad%' OR LOWER(o.name) LIKE 'services[_]%' OR LOWER(o.name) LIKE '%turno%' OR LOWER(o.name) LIKE '%shift%' OR LOWER(o.name) LIKE '%prestador%' OR LOWER(o.name) LIKE '%provider%' OR LOWER(o.name) LIKE '%servicio%' OR LOWER(o.name) LIKE '%service%' OR LOWER(o.name) LIKE '%activo%' OR LOWER(o.name) LIKE '%asset%' OR LOWER(o.name) LIKE '%equipo%' OR LOWER(o.name) LIKE '%equipment%' OR LOWER(o.name) LIKE '%mesa%' OR LOWER(o.name) LIKE '%room%' OR LOWER(o.name) LIKE '%habitacion%' OR LOWER(o.name) LIKE '%cancha%' OR LOWER(o.name) LIKE '%evento%' OR LOWER(o.name) LIKE '%event%' OR LOWER(o.name) LIKE '%mantenimiento%' OR LOWER(o.name) LIKE '%operativo%')) SELECT o.schema_name,o.object_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,COUNT_BIG(*) OVER() AS total_rows FROM target_objects o JOIN sys.columns c ON c.object_id=o.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id ORDER BY o.schema_name,o.object_name,c.column_id"},
            {"name": "reservations_metadata_indexes", "sql": "WITH target_objects AS (SELECT o.object_id,s.name AS schema_name,o.name AS object_name,o.type AS object_type FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND (o.name = 'Sistema_TurnosOperativosUnidad' OR LOWER(o.name) LIKE '%reserv%' OR LOWER(o.name) LIKE '%booking%' OR LOWER(o.name) LIKE '%appointment%' OR LOWER(o.name) LIKE '%cita%' OR LOWER(o.name) LIKE '%disponibilidad%' OR LOWER(o.name) LIKE '%availability%' OR LOWER(o.name) LIKE '%calendar%' OR LOWER(o.name) LIKE '%agenda%' OR LOWER(o.name) LIKE '%recurso%' OR LOWER(o.name) LIKE '%resource%' OR LOWER(o.name) LIKE '%capacidad%' OR LOWER(o.name) LIKE 'services[_]%' OR LOWER(o.name) LIKE '%turno%' OR LOWER(o.name) LIKE '%shift%' OR LOWER(o.name) LIKE '%prestador%' OR LOWER(o.name) LIKE '%provider%' OR LOWER(o.name) LIKE '%servicio%' OR LOWER(o.name) LIKE '%service%' OR LOWER(o.name) LIKE '%activo%' OR LOWER(o.name) LIKE '%asset%' OR LOWER(o.name) LIKE '%equipo%' OR LOWER(o.name) LIKE '%equipment%' OR LOWER(o.name) LIKE '%mesa%' OR LOWER(o.name) LIKE '%room%' OR LOWER(o.name) LIKE '%habitacion%' OR LOWER(o.name) LIKE '%cancha%' OR LOWER(o.name) LIKE '%evento%' OR LOWER(o.name) LIKE '%event%' OR LOWER(o.name) LIKE '%mantenimiento%' OR LOWER(o.name) LIKE '%operativo%')) SELECT o.schema_name,o.object_name,i.name AS index_name,i.is_unique,i.is_primary_key,i.is_unique_constraint,i.is_disabled,ic.key_ordinal,ic.index_column_id,ic.is_included_column,c.name AS column_name,COUNT_BIG(*) OVER() AS total_rows FROM target_objects o JOIN sys.indexes i ON i.object_id=o.object_id JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id ORDER BY o.schema_name,o.object_name,i.index_id,ic.index_column_id"},
            {"name": "reservations_metadata_relationships", "sql": "WITH target_objects AS (SELECT o.object_id,s.name AS schema_name,o.name AS object_name,o.type AS object_type FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND (o.name = 'Sistema_TurnosOperativosUnidad' OR LOWER(o.name) LIKE '%reserv%' OR LOWER(o.name) LIKE '%booking%' OR LOWER(o.name) LIKE '%appointment%' OR LOWER(o.name) LIKE '%cita%' OR LOWER(o.name) LIKE '%disponibilidad%' OR LOWER(o.name) LIKE '%availability%' OR LOWER(o.name) LIKE '%calendar%' OR LOWER(o.name) LIKE '%agenda%' OR LOWER(o.name) LIKE '%recurso%' OR LOWER(o.name) LIKE '%resource%' OR LOWER(o.name) LIKE '%capacidad%' OR LOWER(o.name) LIKE 'services[_]%' OR LOWER(o.name) LIKE '%turno%' OR LOWER(o.name) LIKE '%shift%' OR LOWER(o.name) LIKE '%prestador%' OR LOWER(o.name) LIKE '%provider%' OR LOWER(o.name) LIKE '%servicio%' OR LOWER(o.name) LIKE '%service%' OR LOWER(o.name) LIKE '%activo%' OR LOWER(o.name) LIKE '%asset%' OR LOWER(o.name) LIKE '%equipo%' OR LOWER(o.name) LIKE '%equipment%' OR LOWER(o.name) LIKE '%mesa%' OR LOWER(o.name) LIKE '%room%' OR LOWER(o.name) LIKE '%habitacion%' OR LOWER(o.name) LIKE '%cancha%' OR LOWER(o.name) LIKE '%evento%' OR LOWER(o.name) LIKE '%event%' OR LOWER(o.name) LIKE '%mantenimiento%' OR LOWER(o.name) LIKE '%operativo%')) SELECT o.schema_name,o.object_name,fk.name AS fk_name,fk.is_disabled,fk.is_not_trusted,fkc.constraint_column_id,pc.name AS column_name,rs.name AS referenced_schema,ro.name AS referenced_object,rc.name AS referenced_column,COUNT_BIG(*) OVER() AS total_rows FROM target_objects o JOIN sys.foreign_keys fk ON fk.parent_object_id=o.object_id JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id JOIN sys.columns pc ON pc.object_id=o.object_id AND pc.column_id=fkc.parent_column_id JOIN sys.objects ro ON ro.object_id=fkc.referenced_object_id JOIN sys.schemas rs ON rs.schema_id=ro.schema_id JOIN sys.columns rc ON rc.object_id=ro.object_id AND rc.column_id=fkc.referenced_column_id ORDER BY o.schema_name,o.object_name,fk.name,fkc.constraint_column_id"},
            {"name": "reservations_metadata_checks", "sql": "WITH target_objects AS (SELECT o.object_id,s.name AS schema_name,o.name AS object_name,o.type AS object_type FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND (o.name = 'Sistema_TurnosOperativosUnidad' OR LOWER(o.name) LIKE '%reserv%' OR LOWER(o.name) LIKE '%booking%' OR LOWER(o.name) LIKE '%appointment%' OR LOWER(o.name) LIKE '%cita%' OR LOWER(o.name) LIKE '%disponibilidad%' OR LOWER(o.name) LIKE '%availability%' OR LOWER(o.name) LIKE '%calendar%' OR LOWER(o.name) LIKE '%agenda%' OR LOWER(o.name) LIKE '%recurso%' OR LOWER(o.name) LIKE '%resource%' OR LOWER(o.name) LIKE '%capacidad%' OR LOWER(o.name) LIKE 'services[_]%' OR LOWER(o.name) LIKE '%turno%' OR LOWER(o.name) LIKE '%shift%' OR LOWER(o.name) LIKE '%prestador%' OR LOWER(o.name) LIKE '%provider%' OR LOWER(o.name) LIKE '%servicio%' OR LOWER(o.name) LIKE '%service%' OR LOWER(o.name) LIKE '%activo%' OR LOWER(o.name) LIKE '%asset%' OR LOWER(o.name) LIKE '%equipo%' OR LOWER(o.name) LIKE '%equipment%' OR LOWER(o.name) LIKE '%mesa%' OR LOWER(o.name) LIKE '%room%' OR LOWER(o.name) LIKE '%habitacion%' OR LOWER(o.name) LIKE '%cancha%' OR LOWER(o.name) LIKE '%evento%' OR LOWER(o.name) LIKE '%event%' OR LOWER(o.name) LIKE '%mantenimiento%' OR LOWER(o.name) LIKE '%operativo%')) SELECT o.schema_name,o.object_name,c.name AS constraint_name,c.is_disabled,c.is_not_trusted,c.parent_column_id,COUNT_BIG(*) OVER() AS total_rows FROM target_objects o JOIN sys.check_constraints c ON c.parent_object_id=o.object_id ORDER BY o.schema_name,o.object_name,c.name"},
            {"name": "reservations_metadata_defaults", "sql": "WITH target_objects AS (SELECT o.object_id,s.name AS schema_name,o.name AS object_name,o.type AS object_type FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND (o.name = 'Sistema_TurnosOperativosUnidad' OR LOWER(o.name) LIKE '%reserv%' OR LOWER(o.name) LIKE '%booking%' OR LOWER(o.name) LIKE '%appointment%' OR LOWER(o.name) LIKE '%cita%' OR LOWER(o.name) LIKE '%disponibilidad%' OR LOWER(o.name) LIKE '%availability%' OR LOWER(o.name) LIKE '%calendar%' OR LOWER(o.name) LIKE '%agenda%' OR LOWER(o.name) LIKE '%recurso%' OR LOWER(o.name) LIKE '%resource%' OR LOWER(o.name) LIKE '%capacidad%' OR LOWER(o.name) LIKE 'services[_]%' OR LOWER(o.name) LIKE '%turno%' OR LOWER(o.name) LIKE '%shift%' OR LOWER(o.name) LIKE '%prestador%' OR LOWER(o.name) LIKE '%provider%' OR LOWER(o.name) LIKE '%servicio%' OR LOWER(o.name) LIKE '%service%' OR LOWER(o.name) LIKE '%activo%' OR LOWER(o.name) LIKE '%asset%' OR LOWER(o.name) LIKE '%equipo%' OR LOWER(o.name) LIKE '%equipment%' OR LOWER(o.name) LIKE '%mesa%' OR LOWER(o.name) LIKE '%room%' OR LOWER(o.name) LIKE '%habitacion%' OR LOWER(o.name) LIKE '%cancha%' OR LOWER(o.name) LIKE '%evento%' OR LOWER(o.name) LIKE '%event%' OR LOWER(o.name) LIKE '%mantenimiento%' OR LOWER(o.name) LIKE '%operativo%')) SELECT o.schema_name,o.object_name,d.name AS constraint_name,d.parent_column_id,COUNT_BIG(*) OVER() AS total_rows FROM target_objects o JOIN sys.default_constraints d ON d.parent_object_id=o.object_id ORDER BY o.schema_name,o.object_id,d.name"},
        ),
    )
)


# IA Assistant: metadata discovery only, never a model catalog or data reader.
_IA_INFERENCE_METADATA_SCOPE_SQL = (
    "WITH target_objects AS ("
    "SELECT o.object_id, s.name AS schema_name, o.name AS object_name, "
    "o.type AS object_type FROM sys.objects o "
    "JOIN sys.schemas s ON s.schema_id=o.schema_id "
    "WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND ("
    "LOWER(s.name) IN ('ia','ai','llm','ai_gateway','agent_harness','jarvis') "
    "OR LOWER(o.name) LIKE 'ia[_]%' OR LOWER(o.name) LIKE 'ai[_]%' "
    "OR LOWER(o.name) LIKE 'llm[_]%' OR LOWER(o.name) LIKE 'jarvis[_]%' "
    "OR LOWER(o.name) LIKE '%[_]ia[_]%' OR LOWER(o.name) LIKE '%[_]ai[_]%' "
    "OR LOWER(o.name) LIKE '%[_]ia' OR LOWER(o.name) LIKE '%[_]ai' "
    "OR LOWER(o.name) LIKE '%inferencia%' OR LOWER(o.name) LIKE '%inference%' "
    "OR LOWER(o.name) LIKE '%aigateway%' OR LOWER(o.name) LIKE '%ai[_]gateway%' "
    "OR LOWER(o.name) LIKE '%llm%' OR LOWER(o.name) LIKE '%agent[_]harness%'"
    ")) "
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="IA_INFERENCE_SCHEMA_METADATA",
        description="Metadatos visibles de objetos IA/inferencia; sin filas de negocio ni secretos.",
        bounded_contexts=("IA_ASSISTANT", "WORKER_CONTROL_PLANE"),
        queries=(
            {
                "name": "ia_inference_metadata_identity",
                "sql": (
                    "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, "
                    "USER_NAME() AS database_user, "
                    "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') "
                    "AS database_metadata_visibility"
                ),
            },
            {
                "name": "ia_inference_metadata_objects",
                "sql": _IA_INFERENCE_METADATA_SCOPE_SQL + (
                    "SELECT schema_name, object_name, object_type, "
                    "COUNT_BIG(*) OVER() AS total_rows FROM target_objects "
                    "ORDER BY schema_name,object_name"
                ),
            },
            {
                "name": "ia_inference_metadata_columns",
                "sql": _IA_INFERENCE_METADATA_SCOPE_SQL + (
                    "SELECT o.schema_name,o.object_name,c.column_id,c.name AS column_name, "
                    "ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable, "
                    "COUNT_BIG(*) OVER() AS total_rows FROM target_objects o "
                    "JOIN sys.columns c ON c.object_id=o.object_id "
                    "JOIN sys.types ty ON ty.user_type_id=c.user_type_id "
                    "ORDER BY o.schema_name,o.object_name,c.column_id"
                ),
            },
            {
                "name": "ia_inference_metadata_relationships",
                "sql": _IA_INFERENCE_METADATA_SCOPE_SQL + (
                    "SELECT o.schema_name,o.object_name,pc.name AS column_name, "
                    "rs.name AS referenced_schema,ro.name AS referenced_object, "
                    "rc.name AS referenced_column,COUNT_BIG(*) OVER() AS total_rows "
                    "FROM target_objects o "
                    "JOIN sys.foreign_key_columns fkc ON fkc.parent_object_id=o.object_id "
                    "JOIN sys.columns pc ON pc.object_id=o.object_id "
                    "AND pc.column_id=fkc.parent_column_id "
                    "JOIN sys.objects ro ON ro.object_id=fkc.referenced_object_id "
                    "JOIN sys.schemas rs ON rs.schema_id=ro.schema_id "
                    "JOIN sys.columns rc ON rc.object_id=ro.object_id "
                    "AND rc.column_id=fkc.referenced_column_id "
                    "ORDER BY o.schema_name,o.object_name,pc.name,rs.name,ro.name,rc.name"
                ),
            },
        ),
    )
)


# Complementary metadata discovery: reuse the existing IA scope as an exclusion.
# A matching name/column is only a candidate, never proof of an inference catalog.
_IA_INFERENCE_CATALOG_SCOPE_SQL = _IA_INFERENCE_METADATA_SCOPE_SQL.rstrip() + (
    ", candidate_objects AS ("
    "SELECT o.object_id, s.name AS schema_name, o.name AS object_name, "
    "o.type AS object_type FROM sys.objects o "
    "JOIN sys.schemas s ON s.schema_id=o.schema_id "
    "WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') "
    "AND NOT EXISTS (SELECT 1 FROM target_objects p WHERE p.object_id=o.object_id) "
    "AND NOT (s.name='dbo' AND o.name IN ("
    "'Servidores_Conexiones','Servidores_ConexionEstado',"
    "'Sistema_ServidoresConexionEstado','Sistema_ConfiguracionOperativa')) "
    "AND (LOWER(s.name)='finops' OR LOWER(o.name) LIKE '%finops%' "
    "OR LOWER(o.name) LIKE 'sistema[_]config%' "
    "OR LOWER(o.name) LIKE 'global[_]config%' "
    "OR ((LOWER(o.name) LIKE '%model%' OR LOWER(o.name) LIKE '%proveedor%' "
    "OR LOWER(o.name) LIKE '%provider%') "
    "AND (LOWER(o.name) LIKE '%tarif%' OR LOWER(o.name) LIKE '%cost%' "
    "OR LOWER(o.name) LIKE '%price%' OR LOWER(o.name) LIKE '%consum%' "
    "OR LOWER(o.name) LIKE '%budget%' OR LOWER(o.name) LIKE '%presupuest%' "
    "OR LOWER(o.name) LIKE '%politic%' OR LOWER(o.name) LIKE '%policy%' "
    "OR LOWER(o.name) LIKE '%catalog%' OR LOWER(o.name) LIKE '%token%' "
    "OR LOWER(o.name) LIKE '%limit%')) "
    "OR (EXISTS (SELECT 1 FROM sys.columns m WHERE m.object_id=o.object_id "
    "AND (LOWER(m.name) LIKE '%model%' OR LOWER(m.name) LIKE '%proveedor%' "
    "OR LOWER(m.name) LIKE '%provider%')) "
    "AND EXISTS (SELECT 1 FROM sys.columns b WHERE b.object_id=o.object_id "
    "AND (LOWER(b.name) LIKE '%token%' OR LOWER(b.name) LIKE '%cost%' "
    "OR LOWER(b.name) LIKE '%tarif%' OR LOWER(b.name) LIKE '%budget%' "
    "OR LOWER(b.name) LIKE '%presupuest%' OR LOWER(b.name) LIKE '%limit%')))"
    ")) "
)


# Complementary authority-domain metadata scope for JARVIS IMP01C-P1B R3 (<=4000 chars per query).
_IA_AUTHORITY_P1B_EXCL_SQL = (
    "WITH excl AS (SELECT o.object_id FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id "
    "WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') AND ("
    "(s.name='dbo' AND o.name IN ('Servidores_Conexiones','Servidores_ConexionEstado',"
    "'Sistema_ServidoresConexionEstado','Sistema_ConfiguracionOperativa')) "
    "OR LOWER(o.name) LIKE '%ia[_]%' OR LOWER(o.name) LIKE '%ai[_]%' OR LOWER(o.name) LIKE '%jarvis%')), "
)


def _ia_p1b_scope(pred: str) -> str:
    return (
        _IA_AUTHORITY_P1B_EXCL_SQL
        + "cand AS (SELECT o.object_id,s.name AS schema_name,o.name AS object_name,o.type AS object_type "
        "FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id "
        "WHERE o.is_ms_shipped=0 AND o.type IN ('U','V') "
        "AND NOT EXISTS (SELECT 1 FROM excl e WHERE e.object_id=o.object_id) "
        f"AND ({pred})) "
    )


_IA_P1B_CURRENCY_SCOPE = _ia_p1b_scope(
    "LOWER(o.name) LIKE '%moned%' OR LOWER(o.name) LIKE '%currenc%' OR LOWER(o.name) LIKE '%divis%' "
    "OR LOWER(o.name) LIKE '%tipo[_]cambi%' OR LOWER(o.name) LIKE '%exchange%'"
)
_IA_P1B_BUDGET_SCOPE = _ia_p1b_scope(
    "LOWER(o.name) LIKE '%presupuest%' OR LOWER(o.name) LIKE '%budget%' OR LOWER(o.name) LIKE '%tarif%' "
    "OR LOWER(o.name) LIKE '%cuot%' OR LOWER(o.name) LIKE '%ledger%' OR LOWER(o.name) LIKE '%poliz%'"
)
_IA_P1B_USAGE_RBAC_SCOPE = _ia_p1b_scope(
    "LOWER(o.name) LIKE '%consum%' OR LOWER(o.name) LIKE '%uso[_]%' OR LOWER(o.name) LIKE '%usage%' "
    "OR LOWER(o.name) LIKE '%usuario[_]%' OR LOWER(o.name) LIKE '%rbac%' OR LOWER(o.name) LIKE '%permis%'"
)

_IA_P1B_COLS_SELECT = (
    "SELECT o.schema_name,o.object_name,c.column_id,c.name AS column_name,"
    "ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,"
    "COUNT_BIG(*) OVER() AS total_rows FROM cand o "
    "JOIN sys.columns c ON c.object_id=o.object_id "
    "JOIN sys.types ty ON ty.user_type_id=c.user_type_id "
    "ORDER BY o.schema_name,o.object_name,c.column_id"
)
_IA_P1B_RELS_SELECT = (
    "SELECT o.schema_name,o.object_name,pc.name AS column_name,"
    "rs.name AS referenced_schema,ro.name AS referenced_object,"
    "rc.name AS referenced_column,COUNT_BIG(*) OVER() AS total_rows FROM cand o "
    "JOIN sys.foreign_key_columns fkc ON fkc.parent_object_id=o.object_id "
    "JOIN sys.columns pc ON pc.object_id=o.object_id AND pc.column_id=fkc.parent_column_id "
    "JOIN sys.objects ro ON ro.object_id=fkc.referenced_object_id "
    "JOIN sys.schemas rs ON rs.schema_id=ro.schema_id "
    "JOIN sys.columns rc ON rc.object_id=ro.object_id AND rc.column_id=fkc.referenced_column_id "
    "ORDER BY o.schema_name,o.object_name,pc.name,rs.name,ro.name,rc.name"
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="IA_INFERENCE_CATALOG_METADATA",
        description="Metadatos candidatos de catalogos transversales de inferencia y FinOps, sin filas ni secretos.",
        bounded_contexts=("IA_ASSISTANT", "WORKER_CONTROL_PLANE"),
        queries=(
            {
                "name": "ia_catalog_metadata_identity",
                "sql": (
                    "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, "
                    "USER_NAME() AS database_user, "
                    "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') "
                    "AS database_metadata_visibility"
                ),
            },
            {
                "name": "ia_catalog_metadata_objects",
                "sql": _IA_INFERENCE_CATALOG_SCOPE_SQL + (
                    "SELECT schema_name,object_name,object_type, "
                    "COUNT_BIG(*) OVER() AS total_rows FROM candidate_objects "
                    "ORDER BY schema_name,object_name"
                ),
            },
            {
                "name": "ia_catalog_metadata_columns",
                "sql": _IA_INFERENCE_CATALOG_SCOPE_SQL + (
                    "SELECT o.schema_name,o.object_name,c.column_id,c.name AS column_name, "
                    "ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable, "
                    "COUNT_BIG(*) OVER() AS total_rows FROM candidate_objects o "
                    "JOIN sys.columns c ON c.object_id=o.object_id "
                    "JOIN sys.types ty ON ty.user_type_id=c.user_type_id "
                    "ORDER BY o.schema_name,o.object_name,c.column_id"
                ),
            },
            {
                "name": "ia_catalog_metadata_relationships",
                "sql": _IA_INFERENCE_CATALOG_SCOPE_SQL + (
                    "SELECT o.schema_name,o.object_name,pc.name AS column_name, "
                    "rs.name AS referenced_schema,ro.name AS referenced_object, "
                    "rc.name AS referenced_column,COUNT_BIG(*) OVER() AS total_rows "
                    "FROM candidate_objects o "
                    "JOIN sys.foreign_key_columns fkc ON fkc.parent_object_id=o.object_id "
                    "JOIN sys.columns pc ON pc.object_id=o.object_id "
                    "AND pc.column_id=fkc.parent_column_id "
                    "JOIN sys.objects ro ON ro.object_id=fkc.referenced_object_id "
                    "JOIN sys.schemas rs ON rs.schema_id=ro.schema_id "
                    "JOIN sys.columns rc ON rc.object_id=ro.object_id "
                    "AND rc.column_id=fkc.referenced_column_id "
                    "ORDER BY o.schema_name,o.object_name,pc.name,rs.name,ro.name,rc.name"
                ),
            },
            {"name": "ia_authority_currency_columns", "sql": _IA_P1B_CURRENCY_SCOPE + _IA_P1B_COLS_SELECT},
            {"name": "ia_authority_currency_relationships", "sql": _IA_P1B_CURRENCY_SCOPE + _IA_P1B_RELS_SELECT},
            {"name": "ia_authority_budget_tariff_columns", "sql": _IA_P1B_BUDGET_SCOPE + _IA_P1B_COLS_SELECT},
            {"name": "ia_authority_budget_tariff_relationships", "sql": _IA_P1B_BUDGET_SCOPE + _IA_P1B_RELS_SELECT},
            {"name": "ia_authority_usage_rbac_columns", "sql": _IA_P1B_USAGE_RBAC_SCOPE + _IA_P1B_COLS_SELECT},
            {"name": "ia_authority_usage_rbac_relationships", "sql": _IA_P1B_USAGE_RBAC_SCOPE + _IA_P1B_RELS_SELECT},
        ),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="SCHEDULER_LOCK_PERMISSIONS_METADATA",
        description="Identidad SQL, visibilidad y permisos efectivos sobre Scheduler_DistributedLocks; sin filas operativas.",
        bounded_contexts=("SCHEDULER", "WORKER_CONTROL_PLANE"),
        queries=(
            {
                "name": "scheduler_lock_identity",
                "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user",
            },
            {
                "name": "scheduler_lock_visibility",
                "sql": "SELECT OBJECT_ID('dbo.Scheduler_DistributedLocks', 'U') AS object_id",
            },
            {
                "name": "scheduler_lock_effective_permissions",
                "sql": (
                    "SELECT permission_name, subentity_name "
                    "FROM sys.fn_my_permissions('dbo.Scheduler_DistributedLocks', 'OBJECT') "
                    "ORDER BY permission_name, subentity_name"
                ),
            },
        ),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="COMERCIAL_KPI_CLOSED_SAMPLE_PARITY",
        description="Muestra agregada por unidad y ultima fecha base anterior al dia operativo observado; compara tabla cerrada y vista Runtime, definiciones y visibilidad. No acredita paridad de endpoints ni cobertura total.",
        bounded_contexts=("COMERCIAL_ANALYTICS",),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=(
            {"name":"comercial_kpi_identity","sql":"SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata"},
            {"name":"comercial_kpi_visibility","sql":"WITH targets AS (SELECT v.object_name,o.object_id,o.type_desc FROM (VALUES ('Comercial_KPIs_Diarios_v2'),('vw_Comercial_KPIs_Diarios_v2_Runtime'),('Comercial_Ventas_Dia_Abiertas_v2'),('Comercial_Metricas_Canonicas'),('Comercial_Metricas_Sinonimos')) AS v(object_name) LEFT JOIN sys.objects o ON o.name=v.object_name AND o.schema_id=SCHEMA_ID('dbo') AND o.type IN ('U','V')) SELECT 'dbo' AS schema_name,object_name,object_id,type_desc,CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status,HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(object_name),'OBJECT','SELECT') AS can_select_object,COUNT(*) OVER() AS total_rows FROM targets ORDER BY object_name"},
            {"name":"comercial_kpi_metric_definitions","sql":"SELECT codigo,operacion,campo_base,numerador,denominador,version,COUNT(*) OVER() AS total_rows FROM dbo.Comercial_Metricas_Canonicas WHERE activo=1 ORDER BY codigo"},
            {"name":"comercial_kpi_metric_aliases","sql":"SELECT metrica_codigo,sinonimo,COUNT(*) OVER() AS total_rows FROM dbo.Comercial_Metricas_Sinonimos WHERE activo=1 ORDER BY metrica_codigo,sinonimo"},
            {"name":"comercial_kpi_closed_sample","sql":"WITH vigente AS (SELECT unidad_negocio_id,MAX(CAST(fecha_operacion AS date)) AS fecha_vigente FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 WHERE unidad_negocio_id IS NOT NULL AND fecha_operacion IS NOT NULL GROUP BY unidad_negocio_id), muestras AS (SELECT k.unidad_negocio_pk,v.unidad_negocio_id,v.fecha_vigente,MAX(CAST(k.fecha_operacion AS date)) AS fecha_operacion FROM vigente v LEFT JOIN dbo.Comercial_KPIs_Diarios_v2 k ON k.unidad_negocio_id=v.unidad_negocio_id AND k.unidad_negocio_pk IS NOT NULL AND k.fecha_operacion<v.fecha_vigente AND ISNULL(k.activo,1)=1 AND ISNULL(k.es_demo,0)=0 GROUP BY k.unidad_negocio_pk,v.unidad_negocio_id,v.fecha_vigente), base_agg AS (SELECT m.unidad_negocio_pk,m.unidad_negocio_id,m.fecha_operacion,COUNT_BIG(*) AS registros,SUM(k.ventas_total) AS ventas,SUM(k.propinas_total) AS propinas,SUM(k.tickets_total) AS tickets,SUM(k.pax_total) AS pax,COUNT_BIG(CASE WHEN k.ventas_total IS NULL OR k.propinas_total IS NULL OR k.tickets_total IS NULL OR k.pax_total IS NULL THEN 1 END) AS filas_atomos_nulos FROM muestras m JOIN dbo.Comercial_KPIs_Diarios_v2 k ON k.unidad_negocio_pk=m.unidad_negocio_pk AND k.unidad_negocio_id=m.unidad_negocio_id AND k.fecha_operacion>=m.fecha_operacion AND k.fecha_operacion<DATEADD(day,1,m.fecha_operacion) AND ISNULL(k.activo,1)=1 AND ISNULL(k.es_demo,0)=0 GROUP BY m.unidad_negocio_pk,m.unidad_negocio_id,m.fecha_operacion), runtime_agg AS (SELECT m.unidad_negocio_pk,m.unidad_negocio_id,m.fecha_operacion,COUNT_BIG(*) AS registros,SUM(k.ventas_total) AS ventas,SUM(k.propinas_total) AS propinas,SUM(k.tickets_total) AS tickets,SUM(k.pax_total) AS pax,COUNT_BIG(CASE WHEN k.ventas_total IS NULL OR k.propinas_total IS NULL OR k.tickets_total IS NULL OR k.pax_total IS NULL THEN 1 END) AS filas_atomos_nulos FROM muestras m JOIN dbo.vw_Comercial_KPIs_Diarios_v2_Runtime k ON k.unidad_negocio_pk=m.unidad_negocio_pk AND k.unidad_negocio_id=m.unidad_negocio_id AND k.fecha_operacion>=m.fecha_operacion AND k.fecha_operacion<DATEADD(day,1,m.fecha_operacion) GROUP BY m.unidad_negocio_pk,m.unidad_negocio_id,m.fecha_operacion) SELECT CONVERT(varchar(36),m.unidad_negocio_pk) AS unidad_pk,m.unidad_negocio_id,m.fecha_vigente,m.fecha_operacion,b.registros AS base_registros,r.registros AS runtime_registros,b.ventas AS base_ventas,r.ventas AS runtime_ventas,b.propinas AS base_propinas,r.propinas AS runtime_propinas,b.tickets AS base_tickets,r.tickets AS runtime_tickets,b.pax AS base_pax,r.pax AS runtime_pax,b.filas_atomos_nulos AS base_filas_atomos_nulos,r.filas_atomos_nulos AS runtime_filas_atomos_nulos,COUNT(*) OVER() AS total_rows FROM muestras m LEFT JOIN base_agg b ON b.unidad_negocio_pk=m.unidad_negocio_pk AND b.unidad_negocio_id=m.unidad_negocio_id AND b.fecha_operacion=m.fecha_operacion LEFT JOIN runtime_agg r ON r.unidad_negocio_pk=m.unidad_negocio_pk AND r.unidad_negocio_id=m.unidad_negocio_id AND r.fecha_operacion=m.fecha_operacion ORDER BY m.unidad_negocio_id,m.unidad_negocio_pk"},
        ),
    )
)


# Sealed navigation catalog lookup for an existing Cajas route. This is
# metadata discovery only: the result cannot grant a permission or a menu.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="CAJAS_INCIDENCIAS_NAVIGATION_METADATA",
        description="Identidad y metadatos de menu SQL para la ruta exacta de incidencias de caja; sin datos de negocio, usuarios ni roles.",
        bounded_contexts=("ARQ_COMMITS", "COMERCIAL_POS"),
        queries=(
            {
                "name": "cajas_navigation_identity",
                "sql": (
                    "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, "
                    "USER_NAME() AS database_user, "
                    "HAS_PERMS_BY_NAME('dbo.Sistema_ModulosMenus','OBJECT','SELECT') AS menu_select_allowed, "
                    "HAS_PERMS_BY_NAME('dbo.Sistema_Modulos','OBJECT','SELECT') AS module_select_allowed"
                ),
            },
            {
                "name": "cajas_navigation_exact_route",
                "sql": (
                    "WITH target_menu AS ("
                    "SELECT m.Codigo AS menu_code, m.Ruta AS menu_path, "
                    "m.Activo AS menu_active, mo.Codigo AS module_code, "
                    "mo.Activo AS module_active "
                    "FROM dbo.Sistema_ModulosMenus m "
                    "LEFT JOIN dbo.Sistema_Modulos mo ON mo.ModuloID=m.ModuloID "
                    "WHERE m.Ruta='/comercial/cajas/incidencias') "
                    "SELECT n.total_rows, t.menu_code,t.menu_path,t.menu_active,"
                    "t.module_code,t.module_active "
                    "FROM (SELECT COUNT_BIG(*) AS total_rows FROM target_menu) n "
                    "LEFT JOIN target_menu t ON 1=1 "
                    "ORDER BY t.menu_code"
                ),
            },
        ),
    )
)


# Reuse the certified native SELECT profile without duplicating SQL.
from tools.mirror_sync.readonly_audit_profiles import (
    CATALOGO_AMPLIADO_NESTOR_MENU_V1,
    COMERCIAL_KPI_CATALOG_STATE_V1,
    COMERCIAL_SR_TICKET_TRACE_V1,
    COMERCIAL_SR_OPEN_TRACE_V1,
    COMERCIAL_KPI_INTRADAY_PARITY_V1,
    COMERCIAL_KPI_COMPARATIVOS_V1,
    build_readonly_audit_checks,
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code=COMERCIAL_KPI_CATALOG_STATE_V1.upper(),
        description="Catalogo KPI completo, aliases, columnas, claves y huella Runtime; no acredita aislamiento del destino de escritura.",
        bounded_contexts=("COMERCIAL_ANALYTICS",),
        queries=tuple(build_readonly_audit_checks(COMERCIAL_KPI_CATALOG_STATE_V1)[0]["queries"]),
    )
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code=COMERCIAL_KPI_COMPARATIVOS_V1,
        description="Comparativo provisional del corte intradia contra cierres del dia anterior y aniversario calendario, con indicadores de precedencia Runtime.",
        bounded_contexts=("COMERCIAL_ANALYTICS",),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=tuple(build_readonly_audit_checks(COMERCIAL_KPI_COMPARATIVOS_V1)[0]["queries"]),
    )
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code=COMERCIAL_SR_TICKET_TRACE_V1,
        description="SoftRestaurant por folio en siete jornadas con ventas cerradas. Las marcas del detalle no acreditan comanda ni corte.",
        bounded_contexts=("COMERCIAL_ANALYTICS",),
        source="EDARSAHUB", login_policy="HRLectura", read_only=True,
        queries=tuple(build_readonly_audit_checks(COMERCIAL_SR_TICKET_TRACE_V1)[0]["queries"]),
    )
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code=COMERCIAL_SR_OPEN_TRACE_V1,
        description="Aperturas de SoftRestaurant en las siete jornadas sincronizadas más recientes. Cruce agregado con detalle de D-1 a D+2. No certifica corte por folio.",
        bounded_contexts=("COMERCIAL_ANALYTICS",),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=tuple(build_readonly_audit_checks(COMERCIAL_SR_OPEN_TRACE_V1)[0]["queries"]),
    )
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code=COMERCIAL_KPI_INTRADAY_PARITY_V1,
        description="Reconciliacion comercial READ_ONLY del dia operativo por unidad: abiertas/cerradas sin duplicidad, turnos, frescura, proyecciones y promedios en EDARSAHUB bajo HRLectura.",
        bounded_contexts=("COMERCIAL_ANALYTICS", "WORKER_CONTROL_PLANE"),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=tuple(build_readonly_audit_checks(COMERCIAL_KPI_INTRADAY_PARITY_V1)[0]["queries"]),
    )
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code=CATALOGO_AMPLIADO_NESTOR_MENU_V1.upper(),
        description="Estado HRLectura pre/post del menu canonico gobierno.catalogo_ampliado (/catalogo-ampliado) bajo dbo.Sistema_ModulosMenus.",
        bounded_contexts=("CATALOGO_AMPLIADO_NOTIFICATIONS", "WORKER_CONTROL_PLANE"),
        queries=tuple(build_readonly_audit_checks(CATALOGO_AMPLIADO_NESTOR_MENU_V1)[0]["queries"]),
    )
)


register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="DBA_INFRA_QA_PRIVATE_ROUTE_V1",
        description="Ruta efímera privada al registro QA en Desarrollo. Solo DBA Infra, sin conexión al destino.",
        bounded_contexts=("DBA_INFRA",),
        queries=tuple(dict(q, name="dba_infra_qa_private_route_v1")
                      for q in sql_readonly_profiles()["SERVER_REGISTRY_EDARSAHUB_QA_V1"].queries),
    )
)


def _sql_readonly_profile_audit_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = _g3_context(request)
    c = _g3_constraints(request, {"profile_code"})
    raw_code = c.get("profile_code")
    if not isinstance(raw_code, str) or not _SQL_PROFILE_CODE_RE.fullmatch(raw_code.strip().upper()):
        raise SemanticCapabilityError("SEMANTIC_SQL_PROFILE_INVALID")
    code = raw_code.strip().upper()
    profile = _SQL_READONLY_PROFILES.get(code)
    if profile is None:
        raise SemanticCapabilityError("SEMANTIC_SQL_PROFILE_UNKNOWN")
    if "*" not in profile.bounded_contexts and context not in profile.bounded_contexts:
        raise SemanticCapabilityError("SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN")
    return {
        "actions": [],
        "checks": [{
            "type": "sql_readonly_audit",
            "source": profile.source,
            "profile_code": profile.profile_code,
            "queries": [dict(q) for q in profile.queries],
        }],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="SQL_READONLY_PROFILE_AUDIT",
        modes=("READ_ONLY_SQL",),
        builder=_sql_readonly_profile_audit_builder,
    )
)
_CAPABILITY_METADATA["SQL_READONLY_PROFILE_AUDIT"] = {
    "bounded_context_rule": "ANY_VALID_TOKEN",
    "allowed_constraints": ("profile_code",),
    "allowed_path_roots": (),
}


# Universal Multichat Coordination & Autonomous Cross-Domain Handoff capability.
# Declarative extension of the existing Capability Registry (no parallel MCP server/tool).
# A handoff request NEVER grants permissions to target_domain.
_CROSS_DOMAIN_HANDOFF_ALLOWED_CONSTRAINTS: tuple[str, ...] = (
    "existing_handoff_id",
    "assign_semantic_owner",
    "acceptance_criteria",
    "authorization_ref",
    "auto_dispatch",
    "delegation_chain",
    "dependency_id",
    "incident_id",
    "priority_class",
    "requested_capability",
    "requested_constraints",
    "resolution_job_id",
    "semantic_assessment",
    "source_job_id",
    "successor_spec",
    "target_domain",
)


def _cross_domain_handoff_register_submitter(
    request: Mapping[str, Any],
    requester: Mapping[str, Any],
) -> dict[str, Any]:
    from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
    from . import service as ingress_service

    current_user = request.get("_current_user") if isinstance(request.get("_current_user"), Mapping) else None
    clean_req = {k: v for k, v in request.items() if not str(k).startswith("_")}
    try:
        return handoff_mod.register_cross_domain_handoff(
            clean_req,
            current_user=current_user,
            requester=dict(requester),
            state_root=ingress_service.STATE_ROOT,
            repo_root=ingress_service.REPO_ROOT,
            submit_fn=ingress_service._submit_through_canonical_publisher,
        )
    except handoff_mod.HandoffError as exc:
        raise SemanticCapabilityError(str(exc)) from exc


register_capability(
    SemanticCapability(
        code="CROSS_DOMAIN_HANDOFF_REGISTER",
        modes=("READ_ONLY", "MUTATION"),
        submitter=_cross_domain_handoff_register_submitter,
    )
)
_CAPABILITY_METADATA["CROSS_DOMAIN_HANDOFF_REGISTER"] = {
    "bounded_context_rule": "ANY_VALID_TOKEN",
    "allowed_constraints": _CROSS_DOMAIN_HANDOFF_ALLOWED_CONSTRAINTS,
    "allowed_path_roots": (),
}


# Administrative supersession remains distinct from terminal certification.
_SUPERSEDE_CONSTRAINTS = (
    "handoff_id", "superseded_by_job_id", "expected_source_job_id",
    "authorization_ref", "reason", "notification_only",
    "expected_notice_request_key", "expected_notice_gate_id",
    "certified_job_authorization_ref",
)


def _handoff_supersede_submitter(
    request: Mapping[str, Any], requester: Mapping[str, Any],
) -> dict[str, Any]:
    from tools.mirror_sync import worker_cross_domain_handoff as hm
    from . import service as ingress
    user = request.get("_current_user") if isinstance(request.get("_current_user"), Mapping) else None
    clean = {k: v for k, v in request.items() if not str(k).startswith("_")}
    try:
        return hm.supersede_cross_domain_handoff(
            clean, current_user=user, requester=dict(requester), state_root=ingress.STATE_ROOT,
        )
    except hm.HandoffError as exc:
        raise SemanticCapabilityError(str(exc)) from exc


register_capability(
    SemanticCapability(
        code="CROSS_DOMAIN_HANDOFF_SUPERSEDE",
        modes=("MUTATION",),
        submitter=_handoff_supersede_submitter,
    )
)
_CAPABILITY_METADATA["CROSS_DOMAIN_HANDOFF_SUPERSEDE"] = {
    "bounded_context_rule": "ANY_VALID_TOKEN",
    "required_constraints": _SUPERSEDE_CONSTRAINTS,
    "allowed_constraints": _SUPERSEDE_CONSTRAINTS,
    "allowed_path_roots": (),
}


# P2A: Autonomous Gate Authorization Lifecycle capability (preserves the 6 authorized MCP tools).
# Fail-closed: requires verifiable consent attestation bound to SQL identity & exact scope digest.
_GATE_AUTH_LIFECYCLE_ALLOWED_CONSTRAINTS: tuple[str, ...] = (
    "action",
    "authorization_class",
    "administrative_scope",
    "sql_migration_scope",
    "allowed_paths",
    "authorization_id",
    "authorized_operations",
    "base_head_sha",
    "consent_evidence",
    "consent_request_id",
    "consent_ttl_minutes",
    "enable_package_execution",
    "gate_id",
    "gate_package",
    "handoff_id",
    "package_digest",
    "revocation_reason",
    "rollback_plan",
    "source_sha256",
    "ttl_hours",
    "verification_tests",
)


def _gate_authorization_lifecycle_submitter(
    request: Mapping[str, Any],
    requester: Mapping[str, Any],
) -> dict[str, Any]:
    from tools.mirror_sync import worker_lifecycle_recovery as lifecycle_mod
    from . import service as ingress_service

    del requester
    current_user = request.get("_current_user") if isinstance(request.get("_current_user"), Mapping) else None
    clean_req = {k: v for k, v in request.items() if not str(k).startswith("_")}
    constraints = clean_req.get("constraints") if isinstance(clean_req.get("constraints"), Mapping) else {}
    action = str(constraints.get("action") or "PREFLIGHT").strip().upper()
    requested_mode = str(clean_req.get("mode") or "READ_ONLY").strip().upper()

    if action in {"MATERIALIZE", "REVOKE", "ADVANCE_PACKAGE"} and requested_mode != "MUTATION":
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_MODE_MISMATCH")
    if action in {"PREFLIGHT", "INSPECT", "REQUEST_CONSENT", "CONSENT_STATUS", "INVALIDATE_STALE"} and requested_mode not in {"READ_ONLY", "MUTATION"}:
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_MODE_MISMATCH")

    try:
        if action == "INVALIDATE_STALE":
            return lifecycle_mod.invalidate_stale_consent_request(
                str(constraints.get("consent_request_id") or ""),
                current_user=current_user,
                domain=str(clean_req.get("bounded_context") or ""),
                reason=str(constraints.get("revocation_reason") or "BASE_HEAD_OR_SHA_DIVERGED"),
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "REQUEST_CONSENT":
            return lifecycle_mod.create_human_consent_request(
                clean_req,
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "CONSENT_STATUS":
            return lifecycle_mod.inspect_human_consent_request(
                str(constraints.get("consent_request_id") or constraints.get("gate_id") or ""),
                current_user=current_user,
                domain=str(clean_req.get("bounded_context") or ""),
                state_root=ingress_service.STATE_ROOT,
            )
        if action == "INSPECT":
            lifecycle_mod.preflight_gate_authorization_lifecycle(
                clean_req,
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
            return lifecycle_mod.inspect_gate_authorization(
                str(constraints.get("gate_id") or constraints.get("authorization_id") or ""),
                domain=str(clean_req.get("bounded_context") or ""),
                state_root=ingress_service.STATE_ROOT,
            )
        if action == "PREFLIGHT":
            return lifecycle_mod.preflight_gate_authorization_lifecycle(
                clean_req,
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "MATERIALIZE":
            return lifecycle_mod.materialize_gate_authorization_authorized(
                clean_req,
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "REVOKE":
            return lifecycle_mod.revoke_gate_authorization(
                str(constraints.get("gate_id") or constraints.get("authorization_id") or ""),
                domain=str(clean_req.get("bounded_context") or ""),
                revocation_reason=str(constraints.get("revocation_reason") or ""),
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
            )
        if action == "ADVANCE_PACKAGE":
            lifecycle_mod._validate_authorized_actor_identity(current_user)
            auth_lookup = str(constraints.get("authorization_id") or constraints.get("gate_id") or "").strip()
            if not auth_lookup:
                raise lifecycle_mod.GateAuthorizationError("GATE_AUTHORIZATION_ID_REQUIRED")
            adv = lifecycle_mod.advance_signed_gate_package(
                auth_lookup,
                domain=str(clean_req.get("bounded_context") or ""),
                repo_root=ingress_service.REPO_ROOT,
                state_root=ingress_service.STATE_ROOT,
                publish_enabled=True,
            )
            if adv.get("action") == "STOP":
                raise lifecycle_mod.GateAuthorizationError(str(adv.get("reason") or "PACKAGE_ADVANCE_DENIED"))
            return adv
        raise SemanticCapabilityError(f"AUTHORIZATION_ACTION_UNSUPPORTED:{action}")
    except lifecycle_mod.GateAuthorizationError as exc:
        raise SemanticCapabilityError(str(exc)) from exc


register_capability(
    SemanticCapability(
        code="GATE_AUTHORIZATION_LIFECYCLE",
        modes=("READ_ONLY", "MUTATION"),
        submitter=_gate_authorization_lifecycle_submitter,
    )
)
_CAPABILITY_METADATA["GATE_AUTHORIZATION_LIFECYCLE"] = {
    "bounded_context_rule": "ANY_VALID_TOKEN",
    "allowed_constraints": _GATE_AUTH_LIFECYCLE_ALLOWED_CONSTRAINTS,
    "allowed_path_roots": (),
}


# AAP-07A/07B: Preventive file reservations and non-executable PREPARED change exchange.
# Preserves the 6 authorized MCP tools; NEVER writes to drafts/ or auto-publishes mutations.
_PREPARED_CHANGE_ALLOWED_CONSTRAINTS: tuple[str, ...] = (
    "action",
    "authorization_ref",
    "package_sha256",
    "base_head_sha",
    "change_spec",
    "handoff_id",
    "paths",
    "prepared_id",
    "reason",
    "release_reservation",
    "request_key",
    "reservation_id",
    "reserve_files",
    "rollback_plan",
    "source_sha256",
    "ttl_minutes",
    "verification_tests",
)


def _prepared_change_lifecycle_submitter(
    request: Mapping[str, Any],
    requester: Mapping[str, Any],
) -> dict[str, Any]:
    from tools.mirror_sync import worker_lifecycle_recovery as lifecycle_mod
    from . import service as ingress_service

    del requester
    current_user = request.get("_current_user") if isinstance(request.get("_current_user"), Mapping) else None
    clean_req = {k: v for k, v in request.items() if not str(k).startswith("_")}
    constraints = clean_req.get("constraints") if isinstance(clean_req.get("constraints"), Mapping) else {}
    action = str(constraints.get("action") or "INSPECT_RESERVATIONS").strip().upper()
    requested_mode = str(clean_req.get("mode") or "READ_ONLY").strip().upper()

    if action in {"RESERVE", "RELEASE_RESERVATION", "PREPARE", "RELEASE_PREPARED"} and requested_mode != "MUTATION":
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_MODE_MISMATCH")
    if action in {"INSPECT_RESERVATIONS", "INSPECT_SOURCE_HASHES", "GET"} and requested_mode not in {"READ_ONLY", "MUTATION"}:
        raise SemanticCapabilityError("SEMANTIC_CAPABILITY_MODE_MISMATCH")

    try:
        if action == "INSPECT_RESERVATIONS":
            lifecycle_mod._validate_authorized_actor_identity(current_user)
            return lifecycle_mod.inspect_file_reservations(
                domain=str(clean_req.get("bounded_context") or "") or None,
                paths=constraints.get("paths") or (),
                reservation_id=constraints.get("reservation_id"),
                state_root=ingress_service.STATE_ROOT,
            )
        if action == "INSPECT_SOURCE_HASHES":
            return lifecycle_mod.inspect_prepared_source_hashes(
                domain=str(clean_req.get("bounded_context") or ""),
                paths=constraints.get("paths") or (),
                supplied_source_sha256=constraints.get("source_sha256") if isinstance(constraints.get("source_sha256"), Mapping) else None,
                base_head_sha=str(constraints.get("base_head_sha") or "") or None,
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "GET":
            return lifecycle_mod.get_prepared_change_package(
                str(constraints.get("prepared_id") or ""),
                current_user=current_user,
                domain=str(clean_req.get("bounded_context") or "") or None,
                handoff_id=str(constraints.get("handoff_id") or "") or None,
                request_key=str(constraints.get("request_key") or clean_req.get("request_key") or "") or None,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "RESERVE":
            return lifecycle_mod.reserve_files_preventively(
                clean_req,
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "RELEASE_RESERVATION":
            return lifecycle_mod.release_file_reservation(
                str(constraints.get("reservation_id") or ""),
                domain=str(clean_req.get("bounded_context") or ""),
                reason=str(constraints.get("reason") or ""),
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
            )
        if action == "PREPARE":
            return lifecycle_mod.register_prepared_change_package(
                clean_req,
                current_user=current_user,
                state_root=ingress_service.STATE_ROOT,
                repo_root=ingress_service.REPO_ROOT,
            )
        if action == "RELEASE_PREPARED":
            return lifecycle_mod.release_prepared_change_package(
                str(constraints.get("prepared_id") or ""),
                domain=str(clean_req.get("bounded_context") or ""),
                reason=str(constraints.get("reason") or ""),
                current_user=current_user,
                release_reservation=bool(constraints.get("release_reservation", True)),
                state_root=ingress_service.STATE_ROOT,
            )
        raise SemanticCapabilityError(f"PREPARED_ACTION_UNSUPPORTED:{action}")
    except lifecycle_mod.GateAuthorizationError as exc:
        raise SemanticCapabilityError(str(exc)) from exc


register_capability(
    SemanticCapability(
        code="PREPARED_CHANGE_LIFECYCLE",
        modes=("READ_ONLY", "MUTATION"),
        submitter=_prepared_change_lifecycle_submitter,
    )
)
_CAPABILITY_METADATA["PREPARED_CHANGE_LIFECYCLE"] = {
    "bounded_context_rule": "ANY_VALID_TOKEN",
    "allowed_constraints": _PREPARED_CHANGE_ALLOWED_CONSTRAINTS,
    "allowed_path_roots": (),
}



# Comandero POS3 G4A.2b - sealed physical metadata discovery only.
# No operational business rows; SQL read-only under the existing HRLectura profile runner.
_POS_COMANDA_METADATA_NAMES = (
    "t.name LIKE '%Comand%' OR t.name LIKE '%Pedid%' OR "
    "t.name LIKE '%Orden%' OR t.name LIKE '%Mesa%' OR "
    "t.name LIKE '%Ticket%' OR t.name LIKE '%POS%' OR t.name LIKE '%Venta%'"
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="COMERCIAL_POS_COMANDA_SCHEMA_METADATA",
        description="Metadatos fisicos de candidatos de comandas POS en EDARSAHUB, sin filas de negocio ni escritura.",
        bounded_contexts=("COMERCIAL_POS", "WORKER_CONTROL_PLANE"),
        queries=(
            {
                "name": "pos_comanda_identity",
                "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, "
                       "USER_NAME() AS database_user, "
                       "HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION') AS can_view_metadata",
            },
            {
                "name": "pos_comanda_tables",
                "sql": "SELECT TOP (150) s.name AS schema_name, t.name AS table_name, t.object_id "
                       "FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
                       "WHERE s.name='dbo' AND (" + _POS_COMANDA_METADATA_NAMES + ") ORDER BY t.name",
            },
            {
                "name": "pos_comanda_columns",
                "sql": "SELECT TOP (500) t.name AS table_name, c.column_id, c.name AS column_name, "
                       "ty.name AS type_name, c.max_length, c.is_nullable, c.is_identity "
                       "FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
                       "JOIN sys.columns c ON c.object_id=t.object_id "
                       "JOIN sys.types ty ON ty.user_type_id=c.user_type_id "
                       "WHERE s.name='dbo' AND (" + _POS_COMANDA_METADATA_NAMES + ") "
                       "ORDER BY t.name, c.column_id",
            },
            {
                "name": "pos_comanda_indexes",
                "sql": "SELECT TOP (500) t.name AS table_name, i.name AS index_name, "
                       "i.is_unique, i.is_primary_key, ic.key_ordinal, c.name AS column_name "
                       "FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
                       "JOIN sys.indexes i ON i.object_id=t.object_id "
                       "JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id "
                       "JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=ic.column_id "
                       "WHERE s.name='dbo' AND (" + _POS_COMANDA_METADATA_NAMES + ") "
                       "ORDER BY t.name, i.index_id, ic.key_ordinal",
            },
            {
                "name": "pos_comanda_foreign_keys",
                "sql": "SELECT TOP (350) t.name AS table_name, fk.name AS foreign_key_name, "
                       "c.name AS column_name, rt.name AS referenced_table, "
                       "rc.name AS referenced_column, fk.is_disabled "
                       "FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
                       "JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id "
                       "JOIN sys.foreign_key_columns fc ON fc.constraint_object_id=fk.object_id "
                       "JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=fc.parent_column_id "
                       "JOIN sys.tables rt ON rt.object_id=fc.referenced_object_id "
                       "JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fc.referenced_column_id "
                       "WHERE s.name='dbo' AND (" + _POS_COMANDA_METADATA_NAMES + ") "
                       "ORDER BY t.name, fk.name, fc.constraint_column_id",
            },
        ),
    )
)



# BOS G3: sealed canonical navigation catalog, no business or user records.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="BOS_MODULE_NAVIGATION_CATALOG_V1",
        description="Inventario nominal de modulos y menus canonicos SQL y conteos de integridad. Sin usuarios, roles, secretos, datos de negocio ni escritura.",
        bounded_contexts=("BOS_ARCHITECTURE", "ARQUITECTURA", "BOS_CERTIFICATION", "WORKER_CONTROL_PLANE"),
        queries=(
            {"name": "bos_catalog_identity", "sql": "SELECT DB_NAME() AS database_name"},
            {"name": "bos_modules", "sql": "SELECT ModuloID AS module_id, Codigo AS module_code, Nombre AS module_name, Activo AS is_active, Orden AS display_order, COUNT_BIG(*) OVER() AS total_rows FROM dbo.Sistema_Modulos ORDER BY ModuloID"},
            {"name": "bos_module_menus", "sql": "SELECT MenuID AS menu_id, ModuloID AS module_id, MenuPadreID AS parent_menu_id, Codigo AS menu_code, Nombre AS menu_name, Ruta AS route, Activo AS is_active, Orden AS display_order, COUNT_BIG(*) OVER() AS total_rows FROM dbo.Sistema_ModulosMenus ORDER BY ModuloID, MenuID"},
            {"name": "bos_catalog_totals", "sql": "SELECT (SELECT COUNT_BIG(*) FROM dbo.Sistema_Modulos) AS module_total, (SELECT COUNT_BIG(*) FROM dbo.Sistema_Modulos WHERE Activo=1) AS active_module_total, (SELECT COUNT_BIG(*) FROM dbo.Sistema_ModulosMenus) AS menu_total, (SELECT COUNT_BIG(*) FROM dbo.Sistema_ModulosMenus WHERE Activo=1) AS active_menu_total, (SELECT COUNT_BIG(*) FROM dbo.Sistema_ModulosMenus m LEFT JOIN dbo.Sistema_Modulos s ON s.ModuloID=m.ModuloID WHERE s.ModuloID IS NULL) AS orphan_menu_total"},
        ),
    )
)

# Gate7C: globally scoped provenance aggregates require an authenticated SQL
# SUPERADMIN. An explicit console-view permission alone is insufficient until
# tenant/domain scope can be carried through the canonical semantic boundary.
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="TOAST_SALES_SCHEMA_METADATA",
        description="Metadatos sellados de ventas, KPI, unidades, identificadores externos y conexiones; sin filas comerciales ni secretos.",
        bounded_contexts=("INTEGRATIONS_TOAST", "COMERCIAL_ANALYTICS", "WORKER_CONTROL_PLANE"),
        queries=(
            {"name": "toast_sales_metadata_identity", "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user, HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION') AS can_view_database_metadata"},
            {"name": "toast_sales_metadata_visibility", "sql": "WITH targets AS (SELECT v.object_name FROM (VALUES ('Sync_Sales'), ('Comercial_KPIs_Diarios_v2'), ('Unidades_Negocio'), ('Sistema_IdentificadoresExternos'), ('Servidores_Conexiones')) AS v(object_name)) SELECT 'dbo' AS schema_name, t.object_name, o.object_id, o.type_desc, CASE WHEN o.object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status, HAS_PERMS_BY_NAME('dbo.' + QUOTENAME(t.object_name), 'OBJECT', 'SELECT') AS can_select_object, COUNT(*) OVER() AS total_rows FROM targets t LEFT JOIN sys.objects o ON o.name = t.object_name AND o.schema_id = SCHEMA_ID('dbo') AND o.type IN ('U', 'V') ORDER BY t.object_name"},
            {"name": "toast_sales_metadata_columns", "sql": "SELECT TOP (500) t.name AS table_name, c.column_id, c.name AS column_name, ty.name AS type_name, c.max_length, c.precision, c.scale, c.is_nullable, c.is_identity, c.is_computed, COUNT(*) OVER(PARTITION BY t.name) AS table_column_count FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id JOIN sys.columns c ON c.object_id = t.object_id JOIN sys.types ty ON ty.user_type_id = c.user_type_id WHERE s.name = 'dbo' AND t.name IN ('Sync_Sales', 'Comercial_KPIs_Diarios_v2', 'Unidades_Negocio', 'Sistema_IdentificadoresExternos', 'Servidores_Conexiones') ORDER BY t.name, c.column_id"},
            {"name": "toast_sales_metadata_indexes", "sql": "SELECT TOP (500) t.name AS table_name, i.name AS index_name, i.is_unique, i.is_primary_key, i.is_unique_constraint, ic.key_ordinal, ic.is_included_column, c.name AS column_name, COUNT(*) OVER(PARTITION BY t.name) AS table_index_column_count FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id JOIN sys.indexes i ON i.object_id = t.object_id JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id WHERE s.name = 'dbo' AND t.name IN ('Sync_Sales', 'Comercial_KPIs_Diarios_v2', 'Unidades_Negocio', 'Sistema_IdentificadoresExternos', 'Servidores_Conexiones') AND i.is_hypothetical = 0 ORDER BY t.name, i.index_id, ic.key_ordinal, ic.index_column_id"},
            {"name": "toast_sales_metadata_relationships", "sql": "SELECT TOP (500) t.name AS table_name, fk.name AS foreign_key_name, c.name AS column_name, rs.name AS referenced_schema, rt.name AS referenced_table, rc.name AS referenced_column, fk.is_disabled, fk.is_not_trusted, COUNT(*) OVER(PARTITION BY t.name) AS table_relationship_count FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id JOIN sys.foreign_keys fk ON fk.parent_object_id = t.object_id JOIN sys.foreign_key_columns fc ON fc.constraint_object_id = fk.object_id JOIN sys.columns c ON c.object_id = t.object_id AND c.column_id = fc.parent_column_id JOIN sys.tables rt ON rt.object_id = fc.referenced_object_id JOIN sys.schemas rs ON rs.schema_id = rt.schema_id JOIN sys.columns rc ON rc.object_id = rt.object_id AND rc.column_id = fc.referenced_column_id WHERE s.name = 'dbo' AND t.name IN ('Sync_Sales', 'Comercial_KPIs_Diarios_v2', 'Unidades_Negocio', 'Sistema_IdentificadoresExternos', 'Servidores_Conexiones') ORDER BY t.name, fk.name, fc.constraint_column_id"},
        ),
    )
)


def _worker_incident_provenance_readonly_submitter(
    request: Mapping[str, Any],
    requester: Mapping[str, Any],
) -> dict[str, Any]:
    context = _g3_context(request)
    if context != "WORKER_CONSOLE":
        raise SemanticCapabilityError("WORKER_PROVENANCE_DOMAIN_FORBIDDEN")
    c = _g3_constraints(
        request,
        {"source_job_id", "repair_job_id", "capability_code", "problem_signature"},
    )
    from modules.worker_console import contract as console_contract
    from modules.worker_console import routes as console_routes
    from . import service as ingress_service

    email = str(requester.get("email") or "").strip().lower()
    if not email or "@" not in email:
        raise SemanticCapabilityError("WORKER_PROVENANCE_IDENTITY_REQUIRED")
    authority = console_routes._check_sql_worker_console_authority(email)
    if not isinstance(authority, dict) or not authority.get("authorized") or not authority.get("is_superadmin"):
        raise SemanticCapabilityError("WORKER_PROVENANCE_SQL_SUPERADMIN_REQUIRED")

    try:
        queries = console_contract.build_worker_incident_provenance_readonly_queries(
            source_job_id=c.get("source_job_id"),
            repair_job_id=c.get("repair_job_id"),
            capability_code=c.get("capability_code"),
            problem_signature=c.get("problem_signature"),
        )
    except ValueError as exc:
        raise SemanticCapabilityError(str(exc)) from exc

    job_id = ingress_service._semantic_job_id(request, requester_email=email)
    raw_job = {
        "job_id": job_id,
        "objective": str(request.get("objective") or ""),
        "mode": "READ_ONLY_SQL",
        "actions": [],
        "checks": [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "queries": queries,
        }],
        "scheduling": _g3_scheduling(context),
    }
    publication = ingress_service.submit_job(
        raw_job, current_user={"email": email},
    )
    state = str((publication.get("publication") or {}).get("status") or "").upper()
    published_job_id = str(publication.get("job_id") or "")
    if state not in {"PUBLISHED", "EXISTS"} or published_job_id != job_id:
        raise SemanticCapabilityError("WORKER_PROVENANCE_PUBLICATION_UNVERIFIED")
    return {
        "publication": {
            "publication_status": state,
            "repair_job_id": published_job_id,
        },
        "job_id": published_job_id,
        "production_touched": False,
    }


register_capability(
    SemanticCapability(
        code="WORKER_INCIDENT_PROVENANCE_READONLY",
        modes=("READ_ONLY_SQL",),
        submitter=_worker_incident_provenance_readonly_submitter,
    )
)
_CAPABILITY_METADATA["WORKER_INCIDENT_PROVENANCE_READONLY"] = {
    "bounded_context_rule": "WORKER_CONSOLE",
    "allowed_constraints": (
        "source_job_id", "repair_job_id", "capability_code", "problem_signature",
    ),
    "required_constraints": (
        "source_job_id", "repair_job_id", "capability_code", "problem_signature",
    ),
    "allowed_path_roots": (),
}

register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="FIN_MARGENES_RBAC",
        paths=(
            "backend/tests/test_fin_margenes_rbac_gate3.py",
            "backend/tests/test_costos_margenes_endpoint_config_usuario_rbac.py",
            "backend/tests/test_p2_rbac_sql_y_tablero_fallback.py",
            "backend/tests/test_costos_margenes_catalogo_server_scope.py",
            "backend/tests/test_costos_margenes_configuracion_repository.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)


# RH WhatsApp G1.3C2: sealed metadata-only OTP table inspection (Development).
register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="RH_WHATSAPP_OTP_SCHEMA_METADATA_V1",
        description="Metadatos de dbo.RH_WhatsApp_OTP_Challenges; sin filas OTP, códigos, hashes ni datos personales.",
        bounded_contexts=("RH", "WORKER_CONTROL_PLANE"),
        queries=(
            {"name": "rh_otp_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,OBJECT_ID('dbo.RH_WhatsApp_OTP_Challenges','U') AS otp_object_id"},
            {"name": "rh_otp_tables", "sql": "SELECT s.name AS schema_name,t.name AS table_name,t.object_id FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges'"},
            {"name": "rh_otp_columns", "sql": "SELECT c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,c.is_computed FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY c.column_id"},
            {"name": "rh_otp_indexes", "sql": "SELECT i.name AS index_name,i.is_unique,i.is_primary_key,i.is_unique_constraint,i.type_desc,ic.key_ordinal,ic.is_included_column,c.name AS column_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.indexes i ON i.object_id=t.object_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY i.index_id,ic.key_ordinal"},
            {"name": "rh_otp_fks", "sql": "SELECT fk.name AS foreign_key_name,pc.name AS parent_column,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled,fk.is_not_trusted FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id JOIN sys.columns pc ON pc.object_id=t.object_id AND pc.column_id=fkc.parent_column_id JOIN sys.tables rt ON rt.object_id=fkc.referenced_object_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fkc.referenced_column_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY fk.name,fkc.constraint_column_id"},
            {"name": "rh_otp_checks", "sql": "SELECT cc.name AS check_name,cc.is_disabled,cc.is_not_trusted,cc.parent_column_id FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.check_constraints cc ON cc.parent_object_id=t.object_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY cc.name"},
            {"name": "rh_otp_defaults", "sql": "SELECT dc.name AS default_name,c.name AS column_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.default_constraints dc ON dc.parent_object_id=t.object_id JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=dc.parent_column_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY dc.name"},
            {"name": "rh_otp_triggers", "sql": "SELECT tr.name AS trigger_name,tr.is_disabled,tr.is_instead_of_trigger FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.triggers tr ON tr.parent_id=t.object_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY tr.name"},
            {"name": "rh_otp_permissions", "sql": "SELECT USER_NAME() AS database_user,HAS_PERMS_BY_NAME('dbo.RH_WhatsApp_OTP_Challenges','OBJECT','SELECT') AS can_select,dp.permission_name,dp.state_desc FROM sys.database_permissions dp WHERE dp.major_id=OBJECT_ID('dbo.RH_WhatsApp_OTP_Challenges','U') AND dp.class_desc='OBJECT_OR_COLUMN'"},
        ),
    )
)


# M4 Gate 2 (WORKER-M4-COMPRAS-SQL-PROFILE-PYTEST-SUITE-R1): sealed COMPRAS metadata profile & fixed hermetic pytest suite.
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="COMPRAS",
        paths=(
            "backend/tests/test_compras_sql_profile_and_pytest_suite_contract.py",
            "backend/tests/test_compras_catalog_filter_matching.py",
            "backend/tests/test_compras_sync_writers_unidad_uuid.py",
            "backend/tests/test_operativo_compras_scope.py",
            "backend/tests/test_bos_transversal_agent_compras_inventarios.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)

register_sql_readonly_profile(
    SqlReadonlyProfile(
        profile_code="COMPRAS_CANONICAL_SCHEMA_METADATA",
        description="Metadatos sellados READ_ONLY de 22 tablas canonicas de compras, inventarios, proveedor, tablajeria/lonjas y unidades de negocio en EDARSAHUB bajo HRLectura; sin filas comerciales ni SQL arbitrario.",
        bounded_contexts=("COMPRAS", "WORKER_CONTROL_PLANE"),
        source="EDARSAHUB",
        login_policy="HRLectura",
        read_only=True,
        queries=tuple([
            {
                        "name": "compras_identity",
                        "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user, HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata"
            },
            {
                        "name": "compras_object_visibility",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT 'dbo' AS schema_name, table_name, object_id, CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status, HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','VIEW DEFINITION') AS can_view_object_metadata, HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','SELECT') AS can_select_object, COUNT(*) OVER() AS total_rows FROM target_tables ORDER BY table_name"
            },
            {
                        "name": "compras_columns",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, c.column_id, c.name AS column_name, ty.name AS type_name, c.max_length, c.precision, c.scale, c.is_nullable, c.is_identity, c.is_computed, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id ORDER BY t.table_name, c.column_id"
            },
            {
                        "name": "compras_key_constraints",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, kc.name AS constraint_name, kc.type_desc, kc.is_system_named, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.key_constraints kc ON kc.parent_object_id=t.object_id ORDER BY t.table_name, kc.name"
            },
            {
                        "name": "compras_foreign_keys",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, fk.name AS foreign_key_name, pc.name AS parent_column, rt.name AS referenced_table, rc.name AS referenced_column, fk.is_disabled, fk.is_not_trusted, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id JOIN sys.columns pc ON pc.object_id=t.object_id AND pc.column_id=fkc.parent_column_id JOIN sys.tables rt ON rt.object_id=fkc.referenced_object_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fkc.referenced_column_id ORDER BY t.table_name, fk.name, fkc.constraint_column_id"
            },
            {
                        "name": "compras_indexes",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, i.name AS index_name, i.type_desc, i.is_unique, i.is_primary_key, i.is_unique_constraint, i.is_disabled, ic.key_ordinal, ic.is_included_column, c.name AS column_name, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.indexes i ON i.object_id=t.object_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE i.index_id > 0 ORDER BY t.table_name, i.index_id, ic.key_ordinal"
            },
            {
                        "name": "compras_checks_and_defaults",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, 'CHECK' AS constraint_kind, cc.name AS constraint_name, cc.is_disabled, cc.is_not_trusted, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.check_constraints cc ON cc.parent_object_id=t.object_id UNION ALL SELECT t.table_name, 'DEFAULT' AS constraint_kind, dc.name AS constraint_name, CAST(0 AS bit) AS is_disabled, CAST(0 AS bit) AS is_not_trusted, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.default_constraints dc ON dc.parent_object_id=t.object_id ORDER BY table_name, constraint_kind, constraint_name"
            }
]),
    )
)


# BOS-QA-STRESS-G2-EXECUTOR-ENABLEMENT-R1: canonical isolated synthetic load executor governed by Universal Worker V4.
_QA_STRESS_ALLOWED_CONTEXTS = frozenset({"BOS_QA_STRESS", "QA_STRESS", "WORKER_CONTROL_PLANE"})
_QA_STRESS_ALLOWED_CONSTRAINTS = (
    "action",
    "target_env",
    "git_branch",
    "sql_target_mode",
    "sql_database_name",
    "external_integrations_mode",
    "synthetic_tenant_prefix",
    "synthetic_company_count",
    "units_per_company",
    "scenarios",
    "budgets",
    "handoff_id",
    "saturation_test_injection",
)


def _qa_stress_isolated_load_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    from modules.qa_stress.isolated_load_executor import (
        ALLOWED_ACTIONS as _QA_ACTIONS,
        IsolatedLoadError,
        _validate_budgets,
        _validate_scenarios,
        verify_production_isolation,
    )

    context = _g3_context(request)
    if context not in _QA_STRESS_ALLOWED_CONTEXTS:
        raise SemanticCapabilityError("SEMANTIC_BOUNDED_CONTEXT_UNSUPPORTED")

    c = _g3_constraints(request, set(_QA_STRESS_ALLOWED_CONSTRAINTS))
    action = str(c.get("action") or "VERIFY_ISOLATION").strip().upper()
    if action not in _QA_ACTIONS:
        raise SemanticCapabilityError("SEMANTIC_QA_STRESS_ACTION_INVALID")

    payload = {k: v for k, v in c.items() if k in _QA_STRESS_ALLOWED_CONSTRAINTS}
    payload["action"] = action
    payload.setdefault("target_env", "SYNTHETIC_IN_MEMORY_LAB")
    payload.setdefault("git_branch", "Edarsahub_Desarrollo")
    payload.setdefault("sql_target_mode", "SYNTHETIC_IN_MEMORY")
    payload.setdefault("sql_database_name", "SYNTHETIC_LAB_MEMORY")
    payload.setdefault("external_integrations_mode", "SYNTHETIC_MOCK_ONLY")
    payload.setdefault("synthetic_tenant_prefix", "SYNTH-CORP-")

    try:
        verify_production_isolation(payload)
        _validate_scenarios(payload.get("scenarios"))
        _validate_budgets(payload.get("budgets"))
    except IsolatedLoadError as exc:
        raise SemanticCapabilityError(str(exc)) from exc

    return {
        "actions": [],
        "checks": [
            {
                "type": "qa_stress_isolated_load",
                "request": payload,
            }
        ],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="QA_STRESS_ISOLATED_LOAD_EXECUTE",
        modes=("READ_ONLY",),
        builder=_qa_stress_isolated_load_builder,
    )
)
_CAPABILITY_METADATA["QA_STRESS_ISOLATED_LOAD_EXECUTE"] = {
    "bounded_context_rule": "EXACT_OR_WORKER_CONTROL_PLANE",
    "allowed_bounded_contexts": sorted(_QA_STRESS_ALLOWED_CONTEXTS),
    "allowed_constraints": _QA_STRESS_ALLOWED_CONSTRAINTS,
    "required_constraints": ("action",),
    "allowed_path_roots": (),
}

register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="BOS_QA_STRESS",
        paths=(
            "backend/tests/test_bos_qa_stress_g2_executor_enablement.py",
            "backend/tests/test_qa_stress_transactional_acid_m4.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)


# WORKER-M4-AUTONOMOUS-ENGINEERING-GOVERNANCE-R1: provider-agnostic self-diagnosis & M4 scorecard.
def _autonomous_engineering_self_diagnose_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = _g3_context(request)
    c = _g3_constraints(request, {"include_handoff_triage", "target_handoff_id", "target_paths"})
    req: dict[str, Any] = {}
    if "include_handoff_triage" in c:
        if type(c["include_handoff_triage"]) is not bool:
            raise SemanticCapabilityError("SEMANTIC_CONSTRAINTS_INVALID")
        req["include_handoff_triage"] = c["include_handoff_triage"]
    if "target_handoff_id" in c and c["target_handoff_id"] is not None:
        import re as _ae_re

        hid = str(c["target_handoff_id"]).strip().upper()
        if not _ae_re.fullmatch(r"HO-[A-Z0-9]+-[A-Z0-9]+-[A-F0-9]{16}", hid):
            raise SemanticCapabilityError("SEMANTIC_CONSTRAINTS_INVALID")
        req["target_handoff_id"] = hid
    if "target_paths" in c and c["target_paths"] is not None:
        raw_paths = c["target_paths"]
        if not isinstance(raw_paths, list) or not (1 <= len(raw_paths) <= 20):
            raise SemanticCapabilityError("SEMANTIC_PATHS_INVALID")
        req["target_paths"] = [_dev_validate_path(p, context=context) for p in raw_paths]
    return {
        "actions": [],
        "checks": [
            {
                "type": "autonomous_engineering_audit",
                "request": req,
            }
        ],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE",
        modes=("READ_ONLY",),
        builder=_autonomous_engineering_self_diagnose_builder,
    )
)
_CAPABILITY_METADATA["AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE"] = {
    "bounded_context_rule": "ANY_VALID_TOKEN",
    "allowed_constraints": ("include_handoff_triage", "target_handoff_id", "target_paths"),
    "required_constraints": (),
    "allowed_path_roots": (),
}


# ---------------------------------------------------------------------------
# Gate 1/2 R3 — Sealed Metadata-Only Lab Profiles (SoftRestaurant & ManagementPro)
# Reuses modules.agent_harness.sql_lab_metadata_policy as single source of truth;
# preserves SQL_PROFILE_SOURCE_MUST_BE_EDARSAHUB on SQL_READONLY_PROFILE_AUDIT.
# ---------------------------------------------------------------------------
from modules.agent_harness.sql_lab_metadata_policy import (
    ALLOWED_LAB_SYSTEM_FAMILIES as _SQL_LAB_SYSTEM_FAMILIES,
    LabIsolationAttestation,
    LabMetadataPolicyError,
    SEALED_LAB_CATALOG_QUERIES as _SEALED_LAB_CATALOG_QUERIES,
    SEALED_LAB_METADATA_POLICY_CODE as _SEALED_LAB_METADATA_POLICY_CODE,
    validate_lab_metadata_only_sql as _validate_lab_metadata_only_sql_text,
    verify_lab_isolation_attestation as _verify_lab_isolation_attestation,
)


@dataclass(frozen=True)
class SqlLabMetadataProfile:
    """Immutable, sealed, metadata-only SQL audit profile for accredited external labs."""

    profile_code: str
    description: str
    bounded_contexts: tuple[str, ...]
    system_family: str
    queries: tuple[dict[str, str], ...]
    attestation: LabIsolationAttestation | None = None
    source: str = "SERVER"
    include_inactive: bool = True
    login_policy: str = "HRLectura"
    metadata_only: bool = True
    non_production_only: bool = True
    read_only: bool = True


_SQL_LAB_METADATA_PROFILES: dict[str, SqlLabMetadataProfile] = {}


def _validate_lab_metadata_only_query(raw_query: Mapping[str, Any]) -> dict[str, str]:
    normalized = _validate_readonly_sql_query(raw_query)
    try:
        _validate_lab_metadata_only_sql_text(normalized["sql"])
    except LabMetadataPolicyError as exc:
        raise SemanticCapabilityError(str(exc)) from exc
    return normalized


def register_sql_lab_metadata_profile(
    profile: SqlLabMetadataProfile,
    *,
    state_root: _gate_b_Path | None = None,
) -> SqlLabMetadataProfile:
    """Register one immutable, metadata-only, non-production lab SQL profile under HRLectura."""
    if not isinstance(profile, SqlLabMetadataProfile):
        raise SemanticCapabilityError("SQL_LAB_PROFILE_INVALID")
    code = str(profile.profile_code or "").strip().upper()
    if not _SQL_PROFILE_CODE_RE.fullmatch(code):
        raise SemanticCapabilityError(f"SQL_LAB_PROFILE_CODE_INVALID:{code}")
    if code in _SQL_LAB_METADATA_PROFILES or code in _SQL_READONLY_PROFILES:
        raise SemanticCapabilityError(f"SQL_LAB_PROFILE_DUPLICATE:{code}")
    if profile.read_only is not True:
        raise SemanticCapabilityError("SQL_LAB_PROFILE_MUST_BE_READ_ONLY")
    if profile.metadata_only is not True:
        raise SemanticCapabilityError("SQL_LAB_PROFILE_MUST_BE_METADATA_ONLY")
    if profile.non_production_only is not True:
        raise SemanticCapabilityError("SQL_LAB_PROFILE_MUST_BE_NON_PRODUCTION")
    if profile.include_inactive is not True:
        raise SemanticCapabilityError("SQL_LAB_PROFILE_MUST_USE_INACTIVE_LAB_ENTRY")
    if str(profile.source or "").strip().upper() != "SERVER":
        raise SemanticCapabilityError("SQL_LAB_PROFILE_SOURCE_MUST_BE_SERVER")
    if str(profile.login_policy or "").strip() != "HRLectura":
        raise SemanticCapabilityError("SQL_LAB_PROFILE_LOGIN_MUST_BE_HRLECTURA")
    family = str(profile.system_family or "").strip().upper()
    if family not in _SQL_LAB_SYSTEM_FAMILIES:
        raise SemanticCapabilityError(f"SQL_LAB_PROFILE_SYSTEM_FAMILY_INVALID:{family}")
    if not profile.bounded_contexts:
        raise SemanticCapabilityError("SQL_LAB_PROFILE_BOUNDED_CONTEXTS_REQUIRED")
    clean_contexts = tuple(
        sorted({str(c).strip().upper() for c in profile.bounded_contexts if str(c).strip()})
    )
    if not clean_contexts:
        raise SemanticCapabilityError("SQL_LAB_PROFILE_BOUNDED_CONTEXTS_REQUIRED")
    if not profile.queries or len(profile.queries) > 12:
        raise SemanticCapabilityError("SQL_LAB_PROFILE_QUERIES_INVALID")

    verified_att: LabIsolationAttestation | None = None
    if profile.attestation is not None:
        try:
            verified_att = _verify_lab_isolation_attestation(
                profile.attestation,
                expected_system_family=family,
                state_root=state_root,
                verify_authority=True,
            )
        except LabMetadataPolicyError as exc:
            raise SemanticCapabilityError(str(exc)) from exc

    normalized_queries = tuple(_validate_lab_metadata_only_query(q) for q in profile.queries)
    normalized = SqlLabMetadataProfile(
        profile_code=code,
        description=str(profile.description or "").strip()[:240],
        bounded_contexts=clean_contexts,
        system_family=family,
        queries=normalized_queries,
        attestation=verified_att,
        source="SERVER",
        include_inactive=True,
        login_policy="HRLectura",
        metadata_only=True,
        non_production_only=True,
        read_only=True,
    )
    _SQL_LAB_METADATA_PROFILES[code] = normalized
    return normalized


def sql_lab_metadata_profiles() -> dict[str, SqlLabMetadataProfile]:
    from dataclasses import replace
    from modules.agent_harness import qa_dba_binding as qa
    profiles = dict(_SQL_LAB_METADATA_PROFILES)
    if qa.PROFILE in profiles:
        profiles[qa.PROFILE] = replace(profiles[qa.PROFILE], attestation=qa.resolve())
    return profiles


register_sql_lab_metadata_profile(
    SqlLabMetadataProfile(
        profile_code="LAB_SOFTRESTAURANT_SCHEMA_METADATA_V1",
        description=(
            "Perfil sellado metadata-only para laboratorio aislado SoftRestaurant; "
            "bloqueado fail-closed hasta acreditacion DBA autenticada, revocable y vinculada a identidad runtime."
        ),
        bounded_contexts=(
            "INTEGRACIONES",
            "FIN_DOCUMENT_EDITION",
            "SQL_CONNECTIONS_8OF10",
            "WORKER_CONTROL_PLANE",
        ),
        system_family="SOFTRESTAURANT",
        attestation=None,
        queries=_SEALED_LAB_CATALOG_QUERIES,
    )
)

register_sql_lab_metadata_profile(
    SqlLabMetadataProfile(
        profile_code="LAB_MANAGEMENTPRO_SCHEMA_METADATA_V1",
        description=(
            "Perfil sellado metadata-only para laboratorio aislado ManagementPro; "
            "bloqueado fail-closed hasta aprovisionamiento y acreditacion DBA autenticada y revocable."
        ),
        bounded_contexts=(
            "INTEGRACIONES",
            "SQL_CONNECTIONS_8OF10",
            "WORKER_CONTROL_PLANE",
        ),
        system_family="MANAGEMENTPRO",
        attestation=None,
        queries=_SEALED_LAB_CATALOG_QUERIES,
    )
)


register_sql_lab_metadata_profile(
    SqlLabMetadataProfile(
        profile_code="LAB_EDARSAHUB_QA_SCHEMA_METADATA_V1",
        description="Solo metadatos de EDARSAHUB_QA con acreditación DBA vigente y revocable.",
        bounded_contexts=("WORKER_CONTROL_PLANE", "SQL_CONNECTIONS_8OF10", "DBA_INFRA"),
        system_family="EDARSAHUB_QA",
        attestation=None,
        queries=_SEALED_LAB_CATALOG_QUERIES,
    )
)


def _sql_lab_metadata_profile_audit_builder(request: Mapping[str, Any]) -> dict[str, Any]:
    context = _g3_context(request)
    c = _g3_constraints(request, {"profile_code"})
    raw_code = c.get("profile_code")
    if not isinstance(raw_code, str) or not _SQL_PROFILE_CODE_RE.fullmatch(raw_code.strip().upper()):
        raise SemanticCapabilityError("SEMANTIC_SQL_LAB_PROFILE_INVALID")
    code = raw_code.strip().upper()
    profile = sql_lab_metadata_profiles().get(code)
    if profile is None:
        raise SemanticCapabilityError("SEMANTIC_SQL_LAB_PROFILE_UNKNOWN")
    if context not in profile.bounded_contexts:
        raise SemanticCapabilityError("SEMANTIC_SQL_LAB_PROFILE_DOMAIN_FORBIDDEN")
    try:
        att = _verify_lab_isolation_attestation(
            profile.attestation,
            expected_system_family=profile.system_family,
            verify_authority=True,
        )
    except LabMetadataPolicyError as exc:
        raise SemanticCapabilityError(str(exc)) from exc
    return {
        "actions": [],
        "checks": [{
            "type": "sql_readonly_audit",
            "source": "SERVER",
            "server_id": att.server_id,
            "include_inactive": True,
            "profile_code": profile.profile_code,
            "lab_metadata_policy": _SEALED_LAB_METADATA_POLICY_CODE,
            "lab_attestation": att.to_dict(),
            "queries": [
                {
                    "name": q["name"],
                    "sql": q["sql"],
                    "lab_profile_code": profile.profile_code,
                    "lab_attestation_binding_sha256": att.binding_sha256,
                }
                for q in profile.queries
            ],
        }],
        "scheduling": _g3_scheduling(context),
    }


register_capability(
    SemanticCapability(
        code="SQL_LAB_METADATA_PROFILE_AUDIT",
        modes=("READ_ONLY_SQL",),
        builder=_sql_lab_metadata_profile_audit_builder,
    )
)
_CAPABILITY_METADATA["SQL_LAB_METADATA_PROFILE_AUDIT"] = {
    "bounded_context_rule": "ANY_VALID_TOKEN",
    "allowed_constraints": ("profile_code",),
    "allowed_path_roots": (),
}


# CYC-SERVUNIV-E2E-RECOVERY-R1: Hermetic READ_ONLY pytest certification suite for CONEXIONES_COMUNICACIONES.
register_pytest_certification_suite(
    PytestCertificationSuite(
        bounded_context="CONEXIONES_COMUNICACIONES",
        paths=(
            "backend/tests/test_servidores_ejecutar_permission_discrepancy.py",
            "backend/tests/test_api_connections_alta_universal_p0.py",
            "backend/tests/test_api_connections_security_sql_first_p0.py",
            "backend/tests/test_integrations_center_gate5b.py",
        ),
        isolation="HERMETIC_READONLY",
    )
)
