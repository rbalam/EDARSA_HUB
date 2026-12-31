"""R1: restauración de 7 controles de doble autorización de SUPERADMIN.

Dos contratos, elegidos por el entorno destino (nunca por el solicitante):
- VIGENTE_PRODUCCION (SQL compartido con Producción): 3 aprobaciones SUPERADMIN y ejecutor RBAC_ADMIN distinto.
- CAPAS (solo QA aislado atestado por DBA_INFRA): aprobación del propietario + validación técnica automática +
  revisiones de dominio y SEC_RBAC según el clasificador de riesgo, con revisión posterior con plazo.
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping

from core.rbac_helper_sql import es_superadmin
from core.sql_first.db import fetch_all_dict_readonly, fetch_one_dict_readonly, sql_connection
from tools.mirror_sync import worker_lifecycle_recovery as L

from . import change_risk
from .governance_review import REPO_ROOT, STATE_ROOT, GovernanceError

R1_SQL_FILE = REPO_ROOT / "memory" / "R1_RESTAURAR_7_CONTROLES_DOBLE_AUTORIZACION_20261223.sql"
R1_GATE_ID = "R1-RESTAURAR-7-CONTROLES-DOBLE-AUTORIZACION-20261223"
R1_LAYERED_GATE_ID = R1_GATE_ID + "-CAPAS"
R1_IDS = (101, 112, 123, 130, 138, 300, 325)
R1_DOMAINS = ("SEC_RBAC", "TABLAJERIA", "CAVA_SOCIOS")
INCIDENT_ID = "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223"
FULL_ACCESS_TAG = "P0-SUPERADMIN-FULL-ACCESS-20261223"
RESTORE_TAG = "P0-R1-RESTORE-DUAL-AUTH-20261223"
POST_REVIEW_DAYS = 7
MODEL_VIGENTE, MODEL_CAPAS = "VIGENTE_PRODUCCION", "CAPAS"
TARGET_ROW = {"Activo": 0, "Permitido": 0, "RequiereAutorizacion": 1, "NivelAutorizacionRequerido": 2,
              "RestriccionPropietario": 0, "RestriccionSucursal": 0}
LAYERED_ROLES = {
    "OWNER": {"label": "Propietario (SUPERADMIN)", "kind": "owner"},
    "TABLAJERIA": {"label": "Revisión técnica Tablajería", "kind": "domain", "modules": ("tablajeria",)},
    "CAVA_SOCIOS": {"label": "Revisión técnica Cava Socios", "kind": "domain", "modules": ("cava_socios",)},
    "SEC_RBAC": {"label": "Revisión independiente SEC_RBAC", "kind": "security", "permission": "RBAC_ADMIN"},
}
REVIEW_ACTIONS = ("EDITAR", "ADMINISTRAR")
_IDS_SQL = ",".join(str(i) for i in R1_IDS)


def _digest() -> str:
    try:
        return hashlib.sha256(R1_SQL_FILE.read_bytes()).hexdigest()
    except OSError as exc:
        raise GovernanceError("R1_SCRIPT_UNAVAILABLE", 503) from exc


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def target_environment() -> str:
    """QA_ISOLATED solo con atestación canónica DBA_INFRA; en cualquier otro caso, SQL compartido con Producción."""
    from modules.agent_harness.dba_infra_executor import evaluate_dba_infra_runtime_readiness

    try:
        r = evaluate_dba_infra_runtime_readiness(state_root=STATE_ROOT, repo_root=REPO_ROOT)
    except Exception:
        return "SHARED_PRODUCTION"
    if r.get("development_executor_operational") is True and r.get("shared_production_risk") is False:
        return "QA_ISOLATED"
    return "SHARED_PRODUCTION"


def _sql_user(current_user: Mapping[str, Any]) -> Dict[str, Any]:
    email = str(current_user.get("email") or "").strip().lower()
    row = fetch_one_dict_readonly(
        "SELECT UsuarioID FROM dbo.Usuario_Catalogo WHERE LOWER(Email) = %s AND Activo = 1", [email]
    )
    if not email or not row:
        raise GovernanceError("R1_SQL_USER_REQUIRED", 403)
    return {"usuario_id": int(row["UsuarioID"]), "email": email}


def _has_permission(email: str, *, code: str | None = None, modules: tuple = ()) -> bool:
    """Concesión explícita activa (misma base que RBACExplicitDependency); sin fallback por rol."""
    base = """SELECT TOP 1 1 FROM dbo.Usuario_Catalogo u
        JOIN dbo.Usuario_RolesAsignacion ura ON ura.UsuarioID = u.UsuarioID AND ura.Activo = 1
        JOIN dbo.Usuario_Roles r ON r.RolID = ura.RolID AND r.Activo = 1
        JOIN dbo.Usuario_PermisosRolModulo prm ON prm.RolID = r.RolID AND prm.Activo = 1 AND prm.Permitido = 1
        JOIN dbo.Usuario_Modulos m ON m.ModuloID = prm.ModuloID AND m.Activo = 1
        JOIN dbo.Usuario_Acciones a ON a.AccionID = prm.AccionID AND a.Activo = 1
        WHERE u.Activo = 1 AND LOWER(u.Email) = LOWER(%s) AND """
    if code:
        row = fetch_one_dict_readonly(base + "UPPER(CONCAT(m.CodigoModulo, '_', a.CodigoAccion)) = UPPER(%s)", [email, code])
        return bool(row)
    for module in modules:
        row = fetch_one_dict_readonly(
            base + "(m.CodigoModulo = %s OR m.CodigoModulo LIKE %s) AND a.CodigoAccion IN ('EDITAR', 'ADMINISTRAR')",
            [email, module, module + ".%"],
        )
        if row:
            return True
    return False


def _rows() -> List[Dict[str, Any]]:
    return fetch_all_dict_readonly(
        f"""SELECT prm.PermisoRolModuloID AS id, m.CodigoModulo AS modulo, prm.Activo, prm.Permitido,
                   prm.RequiereAutorizacion, prm.NivelAutorizacionRequerido, prm.RestriccionPropietario,
                   prm.RestriccionSucursal, prm.ModifiedBy
            FROM dbo.Usuario_PermisosRolModulo prm JOIN dbo.Usuario_Modulos m ON m.ModuloID = prm.ModuloID
            WHERE prm.PermisoRolModuloID IN ({_IDS_SQL}) AND prm.RolID = 6 ORDER BY prm.PermisoRolModuloID""",
        [],
    )


def _state(rows: List[Dict[str, Any]]) -> str:
    if len(rows) != len(R1_IDS):
        return "INCONSISTENTE"
    if all(r["Activo"] and r["Permitido"] and not r["RequiereAutorizacion"] and r["ModifiedBy"] == FULL_ACCESS_TAG for r in rows):
        return "PENDIENTE"
    if all(not r["Activo"] and not r["Permitido"] and r["RequiereAutorizacion"] and int(r["NivelAutorizacionRequerido"] or 0) == 2 for r in rows):
        return "RESTAURADO"
    return "INCONSISTENTE"


def risk(rows: List[Dict[str, Any]], env: str) -> Dict[str, Any]:
    return change_risk.classify({
        "environment": env, "process_criticality": "ALTA", "rows_affected": len(R1_IDS), "endpoints_using": 0,
        "before": rows, "after": [dict(r, **TARGET_ROW) for r in rows], "data_sensitivity": "RBAC",
        "reversible": True, "domains": ["TABLAJERIA", "CAVA_SOCIOS"],
    })


def _artifacts(digest: str, gate_id: str) -> List[Dict[str, Any]]:
    out = []
    for path in sorted((STATE_ROOT / "maintenance" / "approvals").glob("APPROVAL-R1-*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if doc.get("gate_id") == gate_id and doc.get("scope_digest") == digest and doc.get("revoked") is not True:
            out.append(doc)
    return out


def _approvals(digest: str, gate_id: str = R1_GATE_ID) -> Dict[str, Dict[str, Any]]:
    now = _iso(_now())
    found: Dict[str, Dict[str, Any]] = {}
    for doc in _artifacts(digest, gate_id):
        if doc.get("consumed") is not True and str(doc.get("expires_at_utc")) > now:
            found[doc["domain"]] = {k: doc.get(k) for k in ("approval_id", "domain", "email", "usuario_id", "approved_at_utc", "expires_at_utc")}
    return found


def post_reviews(digest: str) -> List[Dict[str, Any]]:
    docs = _artifacts(digest, R1_LAYERED_GATE_ID)
    done = {d["domain"]: d for d in docs if str(d.get("domain", "")).endswith("_POSTERIOR")}
    now = _iso(_now())
    out = []
    for owner in (d for d in docs if d.get("domain") == "OWNER" and d.get("consumed") is True):
        for role in owner.get("post_review_roles") or []:
            completed = done.get(f"{role}_POSTERIOR")
            due = owner.get("post_review_due_utc")
            out.append({"role": role, "label": LAYERED_ROLES[role]["label"], "responsible_domain": role,
                        "executed_at_utc": owner.get("consumed_at_utc"), "due_utc": due,
                        "status": "COMPLETADA" if completed else ("VENCIDA" if str(due) < now else "PENDIENTE"),
                        "reviewer": completed.get("email") if completed else None})
    return out


def _role_timing(role: str, req: Mapping[str, Any]) -> str:
    kind = LAYERED_ROLES[role]["kind"]
    if kind == "owner":
        return "PREVIA"
    return req["domain_technical_review"] if kind == "domain" else req["independent_security_review"]


def _eligible(role: str, current_user: Mapping[str, Any]) -> bool:
    spec, email = LAYERED_ROLES[role], str(current_user.get("email") or "")
    if spec["kind"] == "owner":
        return es_superadmin(current_user)
    if spec["kind"] == "security":
        return _has_permission(email, code=spec["permission"])
    return _has_permission(email, modules=spec["modules"])


def status(current_user: Mapping[str, Any]) -> Dict[str, Any]:
    digest, rows, env = _digest(), _rows(), target_environment()
    me, state = _sql_user(current_user), _state(rows)
    rk = risk(rows, env)
    model = MODEL_VIGENTE if env == "SHARED_PRODUCTION" else MODEL_CAPAS
    base = {"gate_id": R1_GATE_ID, "incident_id": INCIDENT_ID, "scope_digest": digest, "state": state, "rows": rows,
            "environment": env, "model": model, "risk": rk, "shared_with_production": env == "SHARED_PRODUCTION",
            "post_reviews": post_reviews(digest)}
    if model == MODEL_VIGENTE:
        approvals = _approvals(digest)
        approver_ids = {a["usuario_id"] for a in approvals.values()}
        sa = es_superadmin(current_user)
        roles = [{"role": d, "label": f"Aprobación SUPERADMIN · {d}", "timing": "PREVIA", "approval": approvals.get(d),
                  "can_approve": sa and state == "PENDIENTE" and d not in approvals} for d in R1_DOMAINS]
        return dict(base, roles=roles, approvals=approvals, domains=list(R1_DOMAINS),
                    executor_is_approver=me["usuario_id"] in approver_ids,
                    can_execute=state == "PENDIENTE" and len(approvals) == len(R1_DOMAINS) and me["usuario_id"] not in approver_ids)
    approvals = _approvals(digest, R1_LAYERED_GATE_ID)
    req = rk["requirements"]
    roles = []
    for role, spec in LAYERED_ROLES.items():
        timing = _role_timing(role, req)
        roles.append({"role": role, "label": spec["label"], "timing": timing, "approval": approvals.get(role),
                      "can_approve": timing == "PREVIA" and state == "PENDIENTE" and role not in approvals and _eligible(role, current_user)})
    previas = [r["role"] for r in roles if r["timing"] == "PREVIA"]
    reviewer_ids = {a["usuario_id"] for k, a in approvals.items() if k != "OWNER"}
    separated = not req["reviewer_executor_separation"] or me["usuario_id"] not in reviewer_ids
    return dict(base, roles=roles, approvals=approvals, domains=previas,
                executor_is_approver=not separated,
                can_execute=state == "PENDIENTE" and all(r in approvals for r in previas) and separated)


def _record(role: str, gate_id: str, digest: str, me: Dict[str, Any]) -> Dict[str, Any]:
    doc = L.record_human_approval_artifact(
        approval_id=f"APPROVAL-R1-{role}-{digest[:12].upper()}-{uuid.uuid4().hex[:6].upper()}",
        usuario_id=me["usuario_id"], email=me["email"], gate_id=gate_id, domain=role,
        scope_digest=digest, ttl_hours=72, state_root=STATE_ROOT,
    )
    return {k: doc.get(k) for k in ("approval_id", "domain", "email", "approved_at_utc", "expires_at_utc")}


def approve(role: str, current_user: Mapping[str, Any]) -> Dict[str, Any]:
    role = str(role or "").strip().upper()
    env = target_environment()
    rows = _rows()
    if _state(rows) != "PENDIENTE":
        raise GovernanceError("R1_NOT_PENDING", 409)
    digest = _digest()
    if env == "SHARED_PRODUCTION":
        if role not in R1_DOMAINS:
            raise GovernanceError("R1_DOMAIN_INVALID")
        if not es_superadmin(current_user):
            raise GovernanceError("R1_APPROVER_SUPERADMIN_REQUIRED", 403)
        gate_id = R1_GATE_ID
    else:
        if role not in LAYERED_ROLES:
            raise GovernanceError("R1_ROLE_INVALID")
        if _role_timing(role, risk(rows, env)["requirements"]) != "PREVIA":
            raise GovernanceError("R1_ROLE_NOT_REQUIRED_BEFORE_EXECUTION", 409)
        if not _eligible(role, current_user):
            raise GovernanceError("R1_REVIEWER_PERMISSION_REQUIRED", 403)
        gate_id = R1_LAYERED_GATE_ID
    existing = _approvals(digest, gate_id).get(role)
    if existing:
        return {"status": "ALREADY_APPROVED", "approval": existing}
    return {"status": "APPROVED", "approval": _record(role, gate_id, digest, _sql_user(current_user))}


def complete_post_review(role: str, current_user: Mapping[str, Any]) -> Dict[str, Any]:
    role = str(role or "").strip().upper()
    digest = _digest()
    pending = [p for p in post_reviews(digest) if p["role"] == role and p["status"] != "COMPLETADA"]
    if not pending:
        raise GovernanceError("R1_POST_REVIEW_NOT_PENDING", 409)
    if _state(_rows()) != "RESTAURADO":
        raise GovernanceError("R1_NOT_RESTORED", 409)
    if not _eligible(role, current_user):
        raise GovernanceError("R1_REVIEWER_PERMISSION_REQUIRED", 403)
    me = _sql_user(current_user)
    executors = {a.get("consumed_by_usuario_id") for a in _artifacts(digest, R1_LAYERED_GATE_ID) if a.get("consumed")}
    if me["usuario_id"] in executors:
        raise GovernanceError("R1_POST_REVIEWER_MUST_DIFFER_FROM_EXECUTOR", 403)
    return {"status": "COMPLETED", "review": _record(f"{role}_POSTERIOR", R1_LAYERED_GATE_ID, digest, me)}


def _consume(approvals: Dict[str, Dict[str, Any]], extra: Mapping[str, Any]) -> None:
    stamp = _iso(_now())
    for a in approvals.values():
        path = STATE_ROOT / "maintenance" / "approvals" / f"{a['approval_id']}.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc.update(consumed=True, consumed_at_utc=stamp, consumed_by_gate_id=R1_GATE_ID, **extra)
        if doc.get("domain") != "OWNER":
            doc.pop("post_review_roles", None)
            doc.pop("post_review_due_utc", None)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


def execute(current_user: Mapping[str, Any], client_ip: str | None) -> Dict[str, Any]:
    st = status(current_user)
    if st["state"] != "PENDIENTE":
        raise GovernanceError("R1_NOT_PENDING", 409)
    if len(st["approvals"]) < len(st["domains"]) or not all(d in st["approvals"] for d in st["domains"]):
        raise GovernanceError("R1_APPROVALS_INCOMPLETE", 409)
    if st["executor_is_approver"]:
        raise GovernanceError("R1_EXECUTOR_MUST_DIFFER_FROM_APPROVERS" if st["model"] == MODEL_VIGENTE
                              else "R1_EXECUTOR_MUST_DIFFER_FROM_REVIEWERS", 403)
    me = _sql_user(current_user)
    post_roles = [r["role"] for r in st["roles"] if r["timing"] == "POSTERIOR"]
    due = _iso(_now() + timedelta(days=POST_REVIEW_DAYS)) if post_roles else None
    details = {
        "incident_id": INCIDENT_ID, "gate_id": R1_GATE_ID, "scope_digest": st["scope_digest"], "ids": list(R1_IDS),
        "modelo": st["model"], "entorno": st["environment"], "riesgo": st["risk"]["level"],
        "antes": {"Activo": 1, "Permitido": 1, "RequiereAutorizacion": 0, "Nivel": None},
        "despues": {"Activo": 0, "Permitido": 0, "RequiereAutorizacion": 1, "Nivel": 2},
        "aprobaciones": [a["approval_id"] for a in st["approvals"].values()], "ejecutor": me["email"],
        "revisiones_posteriores": [{"rol": r, "vence_utc": due} for r in post_roles],
    }
    with sql_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"""SELECT COUNT(*) FROM dbo.Usuario_PermisosRolModulo WITH (UPDLOCK, HOLDLOCK)
                    WHERE PermisoRolModuloID IN ({_IDS_SQL}) AND RolID = 6 AND Activo = 1 AND Permitido = 1
                      AND RequiereAutorizacion = 0 AND ModifiedBy = %s""",
                (FULL_ACCESS_TAG,),
            )
            if int(cur.fetchone()[0]) != len(R1_IDS):
                raise GovernanceError("R1_PRECONDITION_FAILED", 409)
            cur.execute(
                f"""UPDATE dbo.Usuario_PermisosRolModulo
                    SET Activo = 0, Permitido = 0, RequiereAutorizacion = 1, NivelAutorizacionRequerido = 2,
                        RestriccionPropietario = 0, RestriccionSucursal = 0, ModifiedBy = %s, FechaModificacion = SYSDATETIME()
                    WHERE PermisoRolModuloID IN ({_IDS_SQL}) AND RolID = 6""",
                (RESTORE_TAG,),
            )
            if cur.rowcount != len(R1_IDS):
                raise GovernanceError("R1_UNEXPECTED_ROWCOUNT", 409)
            cur.execute(
                """INSERT INTO dbo.Usuario_RBAC_Bitacora
                   (EventoUUID, FechaEvento, Tipo, Accion, Resultado, Descripcion, Detalles, IP, AdministradorID, AdministradorEmail)
                   VALUES (%s, SYSDATETIME(), 'PERMISO', 'RESTAURAR_CONTROL_AUTORIZACION', 'exitoso', %s, %s, %s, %s, %s)""",
                (str(uuid.uuid4()), f"Restauración R1 de 7 controles de doble autorización ({INCIDENT_ID})",
                 json.dumps(details, ensure_ascii=False), client_ip, me["usuario_id"], me["email"]),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    extra = {"consumed_by_usuario_id": me["usuario_id"]}
    if post_roles:
        extra.update(post_review_roles=post_roles, post_review_due_utc=due)
    _consume(st["approvals"], extra)
    after = _rows()
    return {"status": "EXECUTED", "state": _state(after), "rows": after, "audit": details}
