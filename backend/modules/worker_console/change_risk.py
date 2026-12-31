"""Clasificador de riesgo de cambios gobernados: apoya decisiones; nunca concede permisos ni rebaja requisitos."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping

ENVIRONMENTS = ("DEVELOPMENT", "QA_ISOLATED", "SHARED_PRODUCTION")
SENSITIVE = {"RBAC", "CREDENCIALES", "PERSONAL", "FINANCIERA", "CONTABLE", "AUDITORIA"}
LEVELS = ("BAJO", "MEDIO", "ALTO", "CRITICO")
TIMINGS = ("NO_REQUERIDA", "POSTERIOR", "PREVIA")
CONTROL_FIELDS = ("RequiereAutorizacion", "NivelAutorizacionRequerido", "RestriccionPropietario", "RestriccionSucursal")


def _priv(row: Mapping[str, Any]) -> bool:
    return bool(row.get("Activo")) and bool(row.get("Permitido"))


def _ctrl(row: Mapping[str, Any]) -> tuple:
    return tuple(int(row.get(f) or 0) for f in CONTROL_FIELDS)


def privilege_direction(before: Iterable[Mapping[str, Any]], after: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    before_by_id = {r["id"]: r for r in before}
    widen = reduce = controls_changed = False
    for a in after:
        b = before_by_id.get(a["id"], {})
        if _priv(a) and not _priv(b):
            widen = True
        if _priv(b) and not _priv(a):
            reduce = True
        cb, ca = _ctrl(b), _ctrl(a)
        if cb != ca:
            controls_changed = True
            if any(x < y for x, y in zip(ca, cb)):
                widen = True
            if any(x > y for x, y in zip(ca, cb)):
                reduce = True
    direction = "AMPLIA" if widen else ("REDUCE" if reduce else "NEUTRO")
    return {"direction": direction, "modifies_controls": controls_changed}


def _max_timing(a: str, b: str) -> str:
    return TIMINGS[max(TIMINGS.index(a), TIMINGS.index(b))]


def merge_requirements(floor: Mapping[str, Any], computed: Mapping[str, Any]) -> Dict[str, Any]:
    """Solo endurece: cada requisito queda en el máximo entre el mínimo vigente y lo calculado."""
    out = dict(computed)
    out["owner_approval"] = bool(floor.get("owner_approval", True)) or bool(computed.get("owner_approval"))
    out["independent_security_review"] = _max_timing(
        floor.get("independent_security_review", "NO_REQUERIDA"), computed.get("independent_security_review", "NO_REQUERIDA"))
    out["domain_technical_review"] = _max_timing(
        floor.get("domain_technical_review", "NO_REQUERIDA"), computed.get("domain_technical_review", "NO_REQUERIDA"))
    out["reviewer_executor_separation"] = bool(floor.get("reviewer_executor_separation")) or bool(computed.get("reviewer_executor_separation"))
    out["production_procedure"] = bool(floor.get("production_procedure")) or bool(computed.get("production_procedure"))
    return out


def classify(change: Mapping[str, Any], floor: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    env = str(change.get("environment") or "SHARED_PRODUCTION").upper()
    if env not in ENVIRONMENTS:
        env = "SHARED_PRODUCTION"
    priv = privilege_direction(change.get("before") or [], change.get("after") or [])
    sensitivity = str(change.get("data_sensitivity") or "").upper()
    domains: List[str] = list(change.get("domains") or [])
    rows = int(change.get("rows_affected") or 0)
    factors = {
        "entorno": env,
        "criticidad_proceso": str(change.get("process_criticality") or "ALTA").upper(),
        "impacto_operativo": {"filas": rows, "endpoints_que_usan": int(change.get("endpoints_using") or 0)},
        "privilegios": priv["direction"],
        "modifica_controles": priv["modifies_controls"],
        "sensibilidad": sensitivity or "NO_CLASIFICADA",
        "reversible": bool(change.get("reversible")),
        "dominios": domains,
    }
    score = {"SHARED_PRODUCTION": 3, "QA_ISOLATED": 0, "DEVELOPMENT": 0}[env]
    score += 2 if factors["criticidad_proceso"] == "ALTA" else (1 if factors["criticidad_proceso"] == "MEDIA" else 0)
    score += 3 if priv["direction"] == "AMPLIA" else 0
    score += 1 if priv["modifies_controls"] else 0
    score += 2 if sensitivity in SENSITIVE or not sensitivity else 0
    score += 0 if factors["reversible"] else 3
    score += 1 if len(domains) > 1 else 0
    score += 1 if rows > 50 or factors["impacto_operativo"]["endpoints_que_usan"] > 0 else 0
    level = "CRITICO" if score >= 8 else "ALTO" if score >= 5 else "MEDIO" if score >= 3 else "BAJO"
    sensitive = sensitivity in SENSITIVE or not sensitivity
    computed = {
        "owner_approval": True,
        "technical_validation": "AUTOMATICA",
        "independent_security_review": (
            "PREVIA" if priv["direction"] == "AMPLIA" or env == "SHARED_PRODUCTION" or level == "CRITICO"
            else "POSTERIOR" if sensitive or priv["modifies_controls"] else "NO_REQUERIDA"
        ),
        "domain_technical_review": "PREVIA" if level in ("ALTO", "CRITICO") else ("POSTERIOR" if domains else "NO_REQUERIDA"),
        "reviewer_executor_separation": level in ("ALTO", "CRITICO") or priv["direction"] == "AMPLIA",
        "production_procedure": env == "SHARED_PRODUCTION",
    }
    return {"factors": factors, "score": score, "level": level,
            "requirements": merge_requirements(floor or {}, computed), "advisory_only": True,
            "grants_permissions": False}
