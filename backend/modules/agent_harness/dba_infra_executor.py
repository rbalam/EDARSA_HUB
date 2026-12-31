"""Canonical DBA Infra Executor, Runtime Routing, and QA Isolation Readiness Evaluator.

Reuses existing Universal Worker V4, SQL environment isolation, QA registry reader,
and revocable DBA accreditation contracts without creating any parallel worker,
queue, publisher, or arbitrary SQL destination mechanism.

NEVER prints or returns secrets, passwords, tokens, IPs, hostnames, or connection strings.
"""
from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping


SCHEMA_DBA_INFRA_EXECUTOR_READINESS = "edarsahub.dba-infra-executor-readiness.v1"
SCHEMA_INFRA_BLOCKER_DIAGNOSTIC = "edarsahub.infrastructure-blocker-diagnostic.v1"
SCHEMA_QA_CONFIG_AUDIT = "edarsahub.qa-config-contract-audit.v1"

PRIVATE_IPV4_NETWORKS = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)
DBA_CANONICAL_MOUNT_PATH = "/run/secrets/edarsahub_dba_registry_host"
_FQDN_RE = re.compile(r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$")

QA_CONFIG_CONTRACT_KEYS: tuple[str, ...] = (
    "EDARSAHUB_ENV",
    "APP_ENV",
    "EDARSA_ENV",
    "ENVIRONMENT",
    "EDARSAHUB_SQL_HOST",
    "EDARSAHUB_DBA_REGISTRY_HOST",
    "EDARSAHUB_DBA_REGISTRY_HOST_FILE",
    "EDARSAHUB_DBA_REGISTRY_FQDN",
    "EDARSAHUB_DEV_REGISTRY_HOST",
    "EDARSAHUB_PRODUCTION_SQL_HOST",
)

QA_GATED_SQL_PROFILES: frozenset[str] = frozenset({
    "DBA_INFRA_QA_PRIVATE_ROUTE_V1",
    "SERVER_REGISTRY_EDARSAHUB_QA_V1",
    "LAB_EDARSAHUB_QA_SCHEMA_METADATA_V1",
})

PREVENTIVE_INFRASTRUCTURE_CODES: frozenset[str] = frozenset({
    "ENVIRONMENT_MISMATCH",
    "EXECUTOR_UNAVAILABLE",
    "PRIVATE_ROUTE_NOT_PROVISIONED",
    "QA_DATABASE_UNVERIFIED",
    "SQL_PERMISSION_MISSING",
    "INFRASTRUCTURE_OWNER_REQUIRED",
    "CAPABILITY_NOT_AVAILABLE",
})


def _load_effective_runtime_env(
    env: Mapping[str, str] | None = None,
    *,
    repo_root: Path | None = None,
) -> dict[str, str]:
    """Build effective process + backend/.env view without mutating os.environ or leaking values."""
    if env is not None:
        return {str(k): str(v) for k, v in env.items() if v is not None}
    merged = dict(os.environ)
    root = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    env_file = root / "backend" / ".env"
    if env_file.is_file():
        for raw_line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                continue
            if key in merged:
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            merged[key] = value
    return merged


def _is_private_ipv4(value: str) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return False
    try:
        addr = IPv4Address(raw)
    except ValueError:
        return False
    return any(addr in net for net in PRIVATE_IPV4_NETWORKS)


def _is_valid_ipv4(value: str) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return False
    try:
        IPv4Address(raw)
        return True
    except ValueError:
        return False


def _probe_canonical_dba_mount(path: str = DBA_CANONICAL_MOUNT_PATH) -> str:
    """Return ONLY status token (CONFIGURED/MISSING/INVALID/UNVERIFIED) without exposing content."""
    if path != DBA_CANONICAL_MOUNT_PATH:
        return "INVALID"
    try:
        meta = os.lstat(path)
    except FileNotFoundError:
        return "MISSING"
    except OSError:
        return "UNVERIFIED"
    if (
        not stat.S_ISREG(meta.st_mode)
        or meta.st_uid != 0
        or (meta.st_mode & 0o022)
        or not (1 <= meta.st_size <= 17)
    ):
        return "INVALID"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            data = os.read(fd, 18).decode("ascii").rstrip("\r\n")
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        return "UNVERIFIED"
    return "CONFIGURED" if _is_private_ipv4(data) else "INVALID"


def audit_qa_config_contract(
    env: Mapping[str, str] | None = None,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Audit the 10 canonical QA/environment contracts returning ONLY sanitized statuses."""
    effective = _load_effective_runtime_env(env, repo_root=repo_root)
    statuses: dict[str, str] = {}

    env_label_keys = ("EDARSAHUB_ENV", "APP_ENV", "EDARSA_ENV", "ENVIRONMENT")
    resolved_labels: set[str] = set()
    raw_present_labels: dict[str, str] = {}
    for key in env_label_keys:
        val = str(effective.get(key) or "").strip().lower()
        if not val:
            statuses[key] = "MISSING"
        else:
            norm = "development" if val == "dev" else val
            resolved_labels.add(norm)
            raw_present_labels[key] = norm

    env_conflict = len(resolved_labels) > 1
    runtime_environment = next(iter(resolved_labels), "MISSING") if not env_conflict else "CONFLICT"
    for key, norm in raw_present_labels.items():
        if env_conflict:
            statuses[key] = "CONFLICT"
        elif norm in {"development", "preview", "production"}:
            statuses[key] = "CONFIGURED"
        else:
            statuses[key] = "INVALID"

    sql_host = str(effective.get("EDARSAHUB_SQL_HOST") or "").strip()
    if not sql_host:
        statuses["EDARSAHUB_SQL_HOST"] = "MISSING"
    elif _is_private_ipv4(sql_host):
        statuses["EDARSAHUB_SQL_HOST"] = "CONFIGURED"
    else:
        statuses["EDARSAHUB_SQL_HOST"] = "INVALID"

    dba_host = str(effective.get("EDARSAHUB_DBA_REGISTRY_HOST") or "").strip()
    dba_file = str(effective.get("EDARSAHUB_DBA_REGISTRY_HOST_FILE") or "").strip()
    if dba_host and dba_file:
        statuses["EDARSAHUB_DBA_REGISTRY_HOST"] = "CONFLICT"
        statuses["EDARSAHUB_DBA_REGISTRY_HOST_FILE"] = "CONFLICT"
    else:
        if not dba_host:
            statuses["EDARSAHUB_DBA_REGISTRY_HOST"] = "MISSING"
        elif _is_private_ipv4(dba_host):
            statuses["EDARSAHUB_DBA_REGISTRY_HOST"] = "CONFIGURED"
        else:
            statuses["EDARSAHUB_DBA_REGISTRY_HOST"] = "INVALID"

        if not dba_file:
            statuses["EDARSAHUB_DBA_REGISTRY_HOST_FILE"] = "MISSING"
        else:
            statuses["EDARSAHUB_DBA_REGISTRY_HOST_FILE"] = _probe_canonical_dba_mount(dba_file)

    fqdn = str(effective.get("EDARSAHUB_DBA_REGISTRY_FQDN") or "").strip()
    if not fqdn:
        statuses["EDARSAHUB_DBA_REGISTRY_FQDN"] = "MISSING"
    elif len(fqdn) <= 253 and _FQDN_RE.fullmatch(fqdn):
        statuses["EDARSAHUB_DBA_REGISTRY_FQDN"] = "CONFIGURED"
    else:
        statuses["EDARSAHUB_DBA_REGISTRY_FQDN"] = "INVALID"

    dev_pin = str(effective.get("EDARSAHUB_DEV_REGISTRY_HOST") or "").strip()
    if not dev_pin:
        statuses["EDARSAHUB_DEV_REGISTRY_HOST"] = "MISSING"
    elif _is_private_ipv4(dev_pin):
        statuses["EDARSAHUB_DEV_REGISTRY_HOST"] = "CONFIGURED"
    else:
        statuses["EDARSAHUB_DEV_REGISTRY_HOST"] = "INVALID"

    prod_ref = str(effective.get("EDARSAHUB_PRODUCTION_SQL_HOST") or "").strip()
    if not prod_ref:
        statuses["EDARSAHUB_PRODUCTION_SQL_HOST"] = "MISSING"
    elif _is_valid_ipv4(prod_ref):
        if dev_pin and prod_ref == dev_pin:
            statuses["EDARSAHUB_PRODUCTION_SQL_HOST"] = "CONFLICT"
        elif sql_host and prod_ref == sql_host:
            statuses["EDARSAHUB_PRODUCTION_SQL_HOST"] = "CONFLICT"
        else:
            statuses["EDARSAHUB_PRODUCTION_SQL_HOST"] = "CONFIGURED"
    else:
        statuses["EDARSAHUB_PRODUCTION_SQL_HOST"] = "INVALID"

    auto_mount_status = _probe_canonical_dba_mount(DBA_CANONICAL_MOUNT_PATH)
    sql_user = str(effective.get("EDARSAHUB_SQL_USER") or "").strip()
    sql_db = str(effective.get("EDARSAHUB_SQL_DATABASE") or "").strip()
    shared_prod_risk = bool(
        statuses["EDARSAHUB_PRODUCTION_SQL_HOST"] in {"MISSING", "INVALID", "CONFLICT"}
        or (sql_db.upper() == "EDARSAHUB" and not _is_private_ipv4(sql_host))
    )

    return {
        "schema": SCHEMA_QA_CONFIG_AUDIT,
        "contracts": statuses,
        "runtime_environment": runtime_environment,
        "canonical_dba_mount": auto_mount_status,
        "sql_database_configured": sql_db or "MISSING",
        "sql_readonly_login_ok": sql_user == "HRLectura",
        "shared_production_risk": shared_prod_risk,
        "production_touched": False,
    }


def build_infrastructure_blocker_diagnostic(
    error_code: str,
    *,
    profile_code: str | None = None,
    bounded_context: str | None = None,
    runtime_environment: str | None = None,
    evidence_available: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Build a structured, secret-free diagnostic preventing futile code-repair loops."""
    raw = str(error_code or "").strip().upper()
    ev = list(evidence_available or [])
    if raw:
        ev.append(f"error_code={raw}")
    if profile_code:
        ev.append(f"profile_code={str(profile_code).strip().upper()}")
    if runtime_environment:
        ev.append(f"runtime_environment={runtime_environment}")

    if raw in {
        "ENVIRONMENT_MISMATCH",
        "QA_REGISTRY_PREVIEW_NOT_DEVELOPMENT",
        "QA_REGISTRY_ENVIRONMENT_CONFLICT",
        "QA_REGISTRY_ENVIRONMENT_MISSING",
        "QA_REGISTRY_SOURCE_ENVIRONMENT_INVALID",
    }:
        code = "ENVIRONMENT_MISMATCH"
        root_cause = (
            "El entorno de ejecución activo no corresponde al entorno autorizado para esta "
            "operación (Universal Worker V4 corre en Preview mientras la operación exige un "
            "ejecutor real de Desarrollo o señales de entorno sin conflicto)."
        )
        owner = "INFRASTRUCTURE_OWNER / DBA_INFRA"
        human_dependency = (
            "Aprovisionar o enrutar un ejecutor real de Desarrollo separado de Preview y "
            "Producción; nunca simular Desarrollo alterando etiquetas en Preview."
        )
        unblock_criteria = [
            "Ejecutor real de Desarrollo activo con EDARSAHUB_ENV=development sin conflictos.",
            "Separación física/lógica verificada respecto de Preview y Producción.",
            "Aislamiento SQL independiente acreditado con EDARSAHUB_DEV_REGISTRY_HOST y EDARSAHUB_PRODUCTION_SQL_HOST.",
        ]
        next_step = (
            "Registrar/habilitar el ejecutor real de Desarrollo para DBA_INFRA o ejecutar "
            "perfiles compatibles con la topología vigente sin modificar el lector SQL."
        )
    elif raw in {
        "EXECUTOR_UNAVAILABLE",
        "DBA_INFRA_DEV_EXECUTOR_UNAVAILABLE",
        "HANDOFF_NO_EXECUTOR_STALLED",
    }:
        code = "EXECUTOR_UNAVAILABLE"
        root_cause = (
            "No existe un ejecutor operativo compatible disponible para atender el dominio "
            "DBA_INFRA en el entorno destino solicitado."
        )
        owner = "INFRASTRUCTURE_OWNER / WORKER_CONTROL_PLANE"
        human_dependency = (
            "Habilitar un ejecutor compatible de Desarrollo/DBA_INFRA conectado a la cola "
            "canónica del Universal Worker V4."
        )
        unblock_criteria = [
            "Ejecutor DBA_INFRA compatible registrado, saludable y en el entorno destino autorizado.",
            "Verificación de identidad y disponibilidad en control_plane_status.json.",
        ]
        next_step = "Aprovisionar el ejecutor DBA_INFRA en Desarrollo y reconciliar los handoffs pendientes."
    elif raw in {
        "PRIVATE_ROUTE_NOT_PROVISIONED",
        "QA_REGISTRY_SOURCE_ADDRESS_NOT_PRIVATE",
        "QA_REGISTRY_SOURCE_ADDRESS_MISSING",
        "QA_REGISTRY_SOURCE_IPV4_LITERAL_REQUIRED",
        "QA_REGISTRY_DEV_PIN_ADDRESS_MISSING",
        "QA_REGISTRY_DEV_PIN_ADDRESS_NOT_PRIVATE",
        "QA_REGISTRY_DEV_PIN_IPV4_LITERAL_REQUIRED",
        "QA_REGISTRY_SOURCE_PIN_MISMATCH",
        "QA_REGISTRY_PRODUCTION_REFERENCE_INVALID",
        "QA_REGISTRY_DBA_SOURCE_REQUIRED",
        "QA_REGISTRY_MOUNT_UNAVAILABLE",
        "QA_REGISTRY_MOUNT_INVALID",
        "QA_REGISTRY_DBA_FQDN_INVALID",
        "QA_REGISTRY_DBA_DNS_FAILED",
        "QA_REGISTRY_DBA_DNS_NOT_UNIQUE",
        "QA_REGISTRY_AMBIGUOUS_SOURCE",
        "LAB_QA_PRIVATE_ROUTE_REQUIRED",
    }:
        code = "PRIVATE_ROUTE_NOT_PROVISIONED"
        root_cause = (
            "No está aprovisionada la ruta privada RFC1918 ni las referencias independientes "
            "de aislamiento (EDARSAHUB_DEV_REGISTRY_HOST, EDARSAHUB_PRODUCTION_SQL_HOST y "
            "origen privado DBA) requeridas para consultar el registro técnico QA."
        )
        owner = "DBA_INFRA / INFRASTRUCTURE_OWNER"
        human_dependency = (
            "Aprovisionar conectividad privada RFC1918, pin independiente de Desarrollo, "
            "referencia de Producción y montaje seguro /run/secrets/edarsahub_dba_registry_host."
        )
        unblock_criteria = [
            "Ruta privada IPv4 RFC1918 operativa hacia el catálogo SQL aislado de Desarrollo.",
            "EDARSAHUB_DEV_REGISTRY_HOST y EDARSAHUB_PRODUCTION_SQL_HOST configurados sin colisión.",
            "Origen privado DBA aprovisionado (mount root-only o FQDN/host privado coincidente).",
        ]
        next_step = (
            "No crear nuevas versiones del lector SQL; aprovisionar la ruta privada y variables "
            "de aislamiento en el ejecutor autorizado."
        )
    elif raw in {
        "QA_DATABASE_UNVERIFIED",
        "QA_REGISTRY_NO_UNIQUE_TECHNICAL_RECORD",
        "QA_REGISTRY_TARGET_REJECTED",
        "QA_REGISTRY_SHARED_SOURCE",
        "QA_REGISTRY_READ_FAILED",
        "LAB_ATTESTATION_MISSING",
        "LAB_QA_DBA_SCOPE_INVALID",
    }:
        code = "QA_DATABASE_UNVERIFIED"
        root_cause = (
            "La base aislada EDARSAHUB_QA no existe en la instancia alcanzada, carece de "
            "registro técnico único en dbo.Servidores_Conexiones o no cuenta con acreditación "
            "DBA vigente y revocable (GO-LAB-EDARSAHUB-QA-DBA)."
        )
        owner = "DBA_INFRA / INFRASTRUCTURE_OWNER"
        human_dependency = (
            "Aprovisionar o restaurar la base aislada EDARSAHUB_QA, registrar su ficha técnica "
            "única inactiva (DATA_SOURCE, activo=0, visible_en_operaciones=0, HRLectura) y "
            "emitir la acreditación DBA revocable."
        )
        unblock_criteria = [
            "Instancia/base aislada EDARSAHUB_QA ONLINE y verificable sin compartir Producción.",
            "Registro único en dbo.Servidores_Conexiones con database_name='EDARSAHUB_QA', activo=0, visible_en_operaciones=0, username='HRLectura'.",
            "Acreditación DBA vigente GO-LAB-EDARSAHUB-QA-DBA verificable por qa_dba_binding.resolve().",
        ]
        next_step = (
            "Aprovisionar EDARSAHUB_QA aislada, registrar la ficha canónica en Server Registry "
            "y emitir la acreditación DBA."
        )
    elif raw in {
        "SQL_PERMISSION_MISSING",
        "SQL_READONLY_REQUIRES_HRLECTURA_LOGIN",
        "QA_REGISTRY_SOURCE_NOT_VERIFIED",
        "HAS_DBACCESS_DENIED",
    }:
        code = "SQL_PERMISSION_MISSING"
        root_cause = (
            "El login canónico de solo lectura HRLectura no está configurado o carece de "
            "acceso/verificación válida sobre la base de destino autorizada."
        )
        owner = "DBA_INFRA"
        human_dependency = (
            "Validar/otorgar exclusivamente permisos de solo lectura (db_datareader / "
            "VIEW DEFINITION según perfil) a HRLectura en EDARSAHUB_QA aislada."
        )
        unblock_criteria = [
            "EDARSAHUB_SQL_USER=HRLectura verificado en origen y destino QA.",
            "DB_NAME(), SUSER_SNAME()='HRLectura' y USER_NAME()='HRLectura' confirmados en QA.",
        ]
        next_step = "Configurar acceso read-only de HRLectura sobre EDARSAHUB_QA aislada."
    elif raw in {
        "CAPABILITY_NOT_AVAILABLE",
        "NO_COMPATIBLE_CAPABILITY",
        "NO_COMPATIBLE_CAPABILITY_UNKNOWN",
        "NO_COMPATIBLE_CAPABILITY_CONTRACT_INVALID",
        "HANDOFF_CAPABILITY_INCOMPATIBLE",
    }:
        code = "CAPABILITY_NOT_AVAILABLE"
        root_cause = (
            "La capacidad o perfil solicitado no está disponible en el Capability Registry o "
            "es incompatible con el dominio/contrato solicitado."
        )
        owner = "WORKER_CONTROL_PLANE"
        human_dependency = (
            "Registrar o corregir el contrato de capacidad compatible en Capability Registry "
            "y verificar convergencia del runtime."
        )
        unblock_criteria = [
            "Capacidad/perfil registrado en semantic_capabilities.py y cargado en runtime convergente.",
            "Contrato de constraints y bounded_context válido en preflight.",
        ]
        next_step = "Verificar GET /api/internal/worker/capabilities y convergencia del Control Plane."
    else:
        code = "INFRASTRUCTURE_OWNER_REQUIRED"
        root_cause = (
            "Existe una dependencia administrativa o de infraestructura externa fuera del "
            "alcance automático del Universal Worker V4."
        )
        owner = "INFRASTRUCTURE_OWNER / DBA_INFRA"
        human_dependency = (
            "Intervención del responsable de infraestructura/DBA para aprovisionar el "
            "entorno QA aislado y su ruta privada autorizada."
        )
        unblock_criteria = [
            "Infraestructura QA aislada aprovisionada y acreditada de forma independiente.",
            "Variables y credenciales de entorno configuradas fuera de Producción.",
        ]
        next_step = "Escalar acción concreta al responsable de infraestructura sin repetir parches de código."

    return {
        "schema": SCHEMA_INFRA_BLOCKER_DIAGNOSTIC,
        "code": code,
        "raw_error_code": raw or code,
        "bounded_context": str(bounded_context or "").strip().upper() or None,
        "profile_code": str(profile_code or "").strip().upper() or None,
        "root_cause": root_cause,
        "owner": owner,
        "evidence_available": list(dict.fromkeys(ev)),
        "automatic_action_possible": False,
        "code_repair_forbidden": True,
        "human_dependency": human_dependency,
        "unblock_criteria": unblock_criteria,
        "next_executable_step": next_step,
        "production_touched": False,
    }


def evaluate_sql_profile_executor_compatibility(
    profile_code: str,
    *,
    bounded_context: str | None = None,
    env: Mapping[str, str] | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Pre-dispatch compatibility gate decoupling branch, runtime env, SQL source, and executor."""
    code = str(profile_code or "").strip().upper()
    if code not in QA_GATED_SQL_PROFILES:
        return {
            "compatible": True,
            "gated": False,
            "profile_code": code,
            "blocker_code": None,
            "diagnostic": None,
            "production_touched": False,
        }

    audit = audit_qa_config_contract(env, repo_root=repo_root)
    contracts = audit["contracts"]
    runtime_env = audit["runtime_environment"]
    evidence = [
        f"runtime_environment={runtime_env}",
        f"sql_host_status={contracts['EDARSAHUB_SQL_HOST']}",
        f"dev_pin_status={contracts['EDARSAHUB_DEV_REGISTRY_HOST']}",
        f"prod_ref_status={contracts['EDARSAHUB_PRODUCTION_SQL_HOST']}",
        f"dba_mount_status={audit['canonical_dba_mount']}",
        f"sql_readonly_login_ok={audit['sql_readonly_login_ok']}",
    ]

    if code == "DBA_INFRA_QA_PRIVATE_ROUTE_V1":
        if runtime_env in {"MISSING", "CONFLICT", "preview", "production"} or runtime_env != "development":
            raw = (
                "QA_REGISTRY_PREVIEW_NOT_DEVELOPMENT"
                if runtime_env == "preview"
                else "QA_REGISTRY_ENVIRONMENT_CONFLICT"
                if runtime_env == "CONFLICT"
                else "QA_REGISTRY_ENVIRONMENT_MISSING"
                if runtime_env == "MISSING"
                else "QA_REGISTRY_SOURCE_ENVIRONMENT_INVALID"
            )
            diag = build_infrastructure_blocker_diagnostic(
                raw,
                profile_code=code,
                bounded_context=bounded_context,
                runtime_environment=runtime_env,
                evidence_available=evidence,
            )
            return {
                "compatible": False,
                "gated": True,
                "profile_code": code,
                "runtime_environment": runtime_env,
                "required_environment": "development",
                "blocker_code": diag["code"],
                "raw_error_code": raw,
                "diagnostic": diag,
                "config_audit": audit,
                "production_touched": False,
            }

        has_dba_source = (
            contracts["EDARSAHUB_DBA_REGISTRY_HOST"] == "CONFIGURED"
            or contracts["EDARSAHUB_DBA_REGISTRY_HOST_FILE"] == "CONFIGURED"
            or contracts["EDARSAHUB_DBA_REGISTRY_FQDN"] == "CONFIGURED"
            or audit["canonical_dba_mount"] == "CONFIGURED"
        )
        if (
            not has_dba_source
            or contracts["EDARSAHUB_DEV_REGISTRY_HOST"] != "CONFIGURED"
            or contracts["EDARSAHUB_PRODUCTION_SQL_HOST"] != "CONFIGURED"
        ):
            raw = (
                "QA_REGISTRY_DEV_PIN_ADDRESS_MISSING"
                if contracts["EDARSAHUB_DEV_REGISTRY_HOST"] != "CONFIGURED"
                else "QA_REGISTRY_PRODUCTION_REFERENCE_INVALID"
                if contracts["EDARSAHUB_PRODUCTION_SQL_HOST"] != "CONFIGURED"
                else "QA_REGISTRY_DBA_SOURCE_REQUIRED"
            )
            diag = build_infrastructure_blocker_diagnostic(
                raw,
                profile_code=code,
                bounded_context=bounded_context,
                runtime_environment=runtime_env,
                evidence_available=evidence,
            )
            return {
                "compatible": False,
                "gated": True,
                "profile_code": code,
                "runtime_environment": runtime_env,
                "required_environment": "development",
                "blocker_code": diag["code"],
                "raw_error_code": raw,
                "diagnostic": diag,
                "config_audit": audit,
                "production_touched": False,
            }

        if not audit["sql_readonly_login_ok"]:
            diag = build_infrastructure_blocker_diagnostic(
                "SQL_READONLY_REQUIRES_HRLECTURA_LOGIN",
                profile_code=code,
                bounded_context=bounded_context,
                runtime_environment=runtime_env,
                evidence_available=evidence,
            )
            return {
                "compatible": False,
                "gated": True,
                "profile_code": code,
                "runtime_environment": runtime_env,
                "required_environment": "development",
                "blocker_code": diag["code"],
                "raw_error_code": "SQL_READONLY_REQUIRES_HRLECTURA_LOGIN",
                "diagnostic": diag,
                "config_audit": audit,
                "production_touched": False,
            }

        return {
            "compatible": True,
            "gated": True,
            "profile_code": code,
            "runtime_environment": runtime_env,
            "required_environment": "development",
            "blocker_code": None,
            "diagnostic": None,
            "config_audit": audit,
            "production_touched": False,
        }

    if code == "SERVER_REGISTRY_EDARSAHUB_QA_V1":
        if runtime_env not in {"development", "preview"}:
            raw = (
                "QA_REGISTRY_ENVIRONMENT_CONFLICT"
                if runtime_env == "CONFLICT"
                else "QA_REGISTRY_ENVIRONMENT_MISSING"
                if runtime_env == "MISSING"
                else "QA_REGISTRY_SOURCE_ENVIRONMENT_INVALID"
            )
            diag = build_infrastructure_blocker_diagnostic(
                raw,
                profile_code=code,
                bounded_context=bounded_context,
                runtime_environment=runtime_env,
                evidence_available=evidence,
            )
            return {
                "compatible": False,
                "gated": True,
                "profile_code": code,
                "runtime_environment": runtime_env,
                "required_environment": "development_or_isolated_preview",
                "blocker_code": diag["code"],
                "raw_error_code": raw,
                "diagnostic": diag,
                "config_audit": audit,
                "production_touched": False,
            }

        has_private_source = (
            contracts["EDARSAHUB_SQL_HOST"] == "CONFIGURED"
            or contracts["EDARSAHUB_DBA_REGISTRY_HOST"] == "CONFIGURED"
            or contracts["EDARSAHUB_DBA_REGISTRY_HOST_FILE"] == "CONFIGURED"
            or (runtime_env == "development" and audit["canonical_dba_mount"] == "CONFIGURED")
        )
        if (
            not has_private_source
            or contracts["EDARSAHUB_DEV_REGISTRY_HOST"] != "CONFIGURED"
            or contracts["EDARSAHUB_PRODUCTION_SQL_HOST"] != "CONFIGURED"
        ):
            raw = (
                "QA_REGISTRY_SOURCE_ADDRESS_NOT_PRIVATE"
                if not has_private_source
                else "QA_REGISTRY_DEV_PIN_ADDRESS_MISSING"
                if contracts["EDARSAHUB_DEV_REGISTRY_HOST"] != "CONFIGURED"
                else "QA_REGISTRY_PRODUCTION_REFERENCE_INVALID"
            )
            diag = build_infrastructure_blocker_diagnostic(
                raw,
                profile_code=code,
                bounded_context=bounded_context,
                runtime_environment=runtime_env,
                evidence_available=evidence,
            )
            return {
                "compatible": False,
                "gated": True,
                "profile_code": code,
                "runtime_environment": runtime_env,
                "required_environment": "development_or_isolated_preview",
                "blocker_code": diag["code"],
                "raw_error_code": raw,
                "diagnostic": diag,
                "config_audit": audit,
                "production_touched": False,
            }

        if not audit["sql_readonly_login_ok"]:
            diag = build_infrastructure_blocker_diagnostic(
                "SQL_READONLY_REQUIRES_HRLECTURA_LOGIN",
                profile_code=code,
                bounded_context=bounded_context,
                runtime_environment=runtime_env,
                evidence_available=evidence,
            )
            return {
                "compatible": False,
                "gated": True,
                "profile_code": code,
                "runtime_environment": runtime_env,
                "required_environment": "development_or_isolated_preview",
                "blocker_code": diag["code"],
                "raw_error_code": "SQL_READONLY_REQUIRES_HRLECTURA_LOGIN",
                "diagnostic": diag,
                "config_audit": audit,
                "production_touched": False,
            }

        return {
            "compatible": True,
            "gated": True,
            "profile_code": code,
            "runtime_environment": runtime_env,
            "required_environment": "development_or_isolated_preview",
            "blocker_code": None,
            "diagnostic": None,
            "config_audit": audit,
            "production_touched": False,
        }

    # LAB_EDARSAHUB_QA_SCHEMA_METADATA_V1: requires revocable DBA accreditation
    att = None
    try:
        from modules.agent_harness import qa_dba_binding
        att = qa_dba_binding.resolve(state_root=state_root)
    except Exception:
        att = None
    if att is None:
        diag = build_infrastructure_blocker_diagnostic(
            "LAB_ATTESTATION_MISSING",
            profile_code=code,
            bounded_context=bounded_context,
            runtime_environment=runtime_env,
            evidence_available=evidence + ["qa_dba_attestation=MISSING_OR_EXPIRED"],
        )
        return {
            "compatible": False,
            "gated": True,
            "profile_code": code,
            "runtime_environment": runtime_env,
            "required_environment": "isolated_qa_lab_attested",
            "blocker_code": diag["code"],
            "raw_error_code": "LAB_ATTESTATION_MISSING",
            "diagnostic": diag,
            "config_audit": audit,
            "production_touched": False,
        }

    return {
        "compatible": True,
        "gated": True,
        "profile_code": code,
        "runtime_environment": runtime_env,
        "required_environment": "isolated_qa_lab_attested",
        "blocker_code": None,
        "diagnostic": None,
        "config_audit": audit,
        "production_touched": False,
    }


def evaluate_dba_infra_runtime_readiness(
    env: Mapping[str, str] | None = None,
    *,
    state_root: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Sanitized Control Plane summary of DBA Infra executor, routing, and QA isolation posture."""
    audit = audit_qa_config_contract(env, repo_root=repo_root)
    profiles: dict[str, dict[str, Any]] = {}
    supported: list[str] = []
    blocked: dict[str, str] = {}

    for profile_code in sorted(QA_GATED_SQL_PROFILES):
        verdict = evaluate_sql_profile_executor_compatibility(
            profile_code,
            bounded_context="DBA_INFRA",
            env=env,
            state_root=state_root,
            repo_root=repo_root,
        )
        profiles[profile_code] = {
            "compatible": bool(verdict["compatible"]),
            "blocker_code": verdict.get("blocker_code"),
            "raw_error_code": verdict.get("raw_error_code"),
            "required_environment": verdict.get("required_environment"),
        }
        if verdict["compatible"]:
            supported.append(profile_code)
        else:
            blocked[profile_code] = str(verdict.get("blocker_code") or "INFRASTRUCTURE_OWNER_REQUIRED")

    runtime_env = audit["runtime_environment"]
    dev_executor_ready = bool(
        runtime_env == "development"
        and profiles["DBA_INFRA_QA_PRIVATE_ROUTE_V1"]["compatible"]
    )
    return {
        "schema": SCHEMA_DBA_INFRA_EXECUTOR_READINESS,
        "executor_id": f"universal-worker-v4:{runtime_env.lower()}:dba-infra",
        "runtime_environment": runtime_env,
        "development_executor_operational": dev_executor_ready,
        "shared_production_risk": audit["shared_production_risk"],
        "config_contracts": audit["contracts"],
        "canonical_dba_mount": audit["canonical_dba_mount"],
        "sql_readonly_login_ok": audit["sql_readonly_login_ok"],
        "supported_qa_profiles": supported,
        "blocked_qa_profiles": blocked,
        "profile_verdicts": profiles,
        "production_touched": False,
    }
