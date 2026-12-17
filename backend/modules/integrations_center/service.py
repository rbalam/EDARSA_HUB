"""Servicio de composicion para Gate 5B.

La fachada reutiliza los contratos existentes:
- DATA_SOURCE: core.server_registry
- API_LOCAL: modules.api_connections
- CORE: api.admin_core_connections (solo SUPERADMIN)
- Health/catalogos: SQL canonico existente

No contiene writers ni resolucion de secretos.
"""

from __future__ import annotations

from collections import Counter
from typing import Dict, List, Optional

from api.admin_core_connections import (
    format_core_connection,
    get_core_connections_from_sql,
)
from core.rbac_helper_sql import es_superadmin
from core.server_registry import filter_servers_by_user_permissions, list_servers


def _is_verified_sql_superadmin(current_user: Optional[Dict]) -> bool:
    """Verifica rol SUPERADMIN activo en SQL RBAC canónico; nunca confía en etiquetas visuales."""
    if not isinstance(current_user, dict):
        return False
    try:
        from core.auth.sql_user_identity import resolve_sql_user_identity
        from core.rbac_sql.service import RBACSQLService

        identity = resolve_sql_user_identity(current_user)
        if not identity or not identity.get("activo", False) or identity.get("usuario_id") is None:
            return False
        return bool(RBACSQLService._has_superadmin_role(int(identity["usuario_id"])))
    except Exception:
        return False

from . import repository
from .homologation import empty_connection_homologation
from .homologation_repository import get_connection_homologation_map

_SECRET_KEYS = {
    "password",
    "password_encrypted",
    "password_decrypted",
    "api_key",
    "api_key_encrypted",
    "api_key_decrypted",
    "token",
    "secret",
}


def _id_key(value) -> str:
    return str(value or "").strip().lower()


def _bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    return bool(value)


def _scope_sucursales(raw: Dict) -> List:
    value = raw.get("sucursales")
    if not isinstance(value, list):
        value = raw.get("config")
    return value if isinstance(value, list) else []


def _normalize_connection(raw: Dict, source_contract: str) -> Dict:
    """Proyecta una conexion a contrato seguro y comun sin valores de secretos."""
    connection_type = (
        raw.get("tipo_conexion")
        or raw.get("connection_type")
        or ("API_LOCAL" if source_contract == "api_connections" else "DATA_SOURCE")
    )
    name = raw.get("name") or raw.get("nombre") or ""
    api_key_marker = raw.get("api_key")

    result = {
        "id": str(raw.get("id") or ""),
        "name": name,
        "connection_type": connection_type,
        "system_type": raw.get("system_type") or raw.get("tipo"),
        "system_type_normalized": raw.get("system_type_normalized"),
        "active": _bool(raw.get("activo", raw.get("active")), False),
        "visible_en_operaciones": _bool(raw.get("visible_en_operaciones"), False),
        "visible_en_listado": _bool(raw.get("visible_en_listado"), True),
        "visible": _bool(
            raw.get("visible_en_listado", raw.get("visible_en_operaciones")),
            True,
        ),
        "editable": _bool(raw.get("es_editable_ui"), connection_type != "CORE"),
        "deletable": _bool(raw.get("es_eliminable_ui"), connection_type != "CORE"),
        "host": raw.get("host") or raw.get("servidor_padre"),
        "port": raw.get("port"),
        "database_name": raw.get("database_name") or raw.get("database") or raw.get("sucursal_destino"),
        "username": raw.get("username"),
        # La fachada administrativa debe conservar la configuracion de
        # filtros SQL vigente. Son metadatos no secretos del Server Registry,
        # no una politica de negocio ni una lista inferida en el frontend.
        "tipos_movimiento": raw.get("tipos_movimiento") if isinstance(raw.get("tipos_movimiento"), list) else [],
        "categorias": raw.get("categorias") if isinstance(raw.get("categorias"), list) else [],
        "departamentos": raw.get("departamentos") if isinstance(raw.get("departamentos"), list) else [],
        "api_url": raw.get("api_url") or raw.get("url"),
        "sistema_version_id": raw.get("sistema_version_id"),
        "scope": {
            "empresa_id": raw.get("EmpresaID") or raw.get("empresa_id") or raw.get("servidor_padre_id"),
            "unidad_negocio_ids": [],
            "sucursales": _scope_sucursales(raw),
            "source": "dbo.Servidores_Conexiones",
            "unit_mapping_status": "NOT_EXPLICIT_IN_CONNECTION_CONTRACT",
        },
        "secret_metadata": {
            "password_configured": _bool(raw.get("password_configured"), False),
            "api_key_configured": _bool(raw.get("api_key_configured"), api_key_marker == "***CONFIGURED***"),
        },
        "config_origin": raw.get("config_origin") or "EDARSAHUB_SQL",
        "source_contract": source_contract,
        "health": {
            "status": "UNKNOWN",
            "has_evidence": False,
            "source": "dbo.Servidores_ConexionEstado",
        },
        "homologation": empty_connection_homologation(),
    }

    # Defensa adicional: la proyeccion nunca puede arrastrar un valor secreto.
    for key in list(result):
        if key.lower() in _SECRET_KEYS:
            result.pop(key, None)
    return result


def _attach_health(connection: Dict, health: Optional[Dict]) -> None:
    if not health:
        return
    connection["health"] = {
        "status": health.get("EstadoConexion") or "UNKNOWN",
        "has_evidence": True,
        "last_check": health.get("UltimoCheck"),
        "last_test_utc": health.get("UltimaPruebaUTC"),
        "last_success_utc": health.get("UltimoExitoUTC"),
        "last_error_utc": health.get("UltimoErrorUTC"),
        "last_error_code": health.get("UltimoErrorCodigo"),
        "last_error_message": health.get("UltimoErrorMensaje"),
        "latency_ms": health.get("LatenciaMs"),
        "last_sync_utc": health.get("UltimoSyncUTC"),
        "last_successful_sync_utc": health.get("UltimoSyncExitosoUTC"),
        "updated_at_utc": health.get("FechaActualizacionUTC"),
        "source": "dbo.Servidores_ConexionEstado",
    }


def _attach_api_assignments(items, current_user, verified_admin):
    """Proyectar solo empresas permitidas sobre APIs ya autorizadas."""
    targets = {_id_key(item["id"]): item["scope"] for item in items
               if item["connection_type"] == "API_LOCAL"}
    if not targets:
        return
    try:
        from modules.api_connections.assignment_repository import list_inventory_assignments
        allowed = None
        if not verified_admin:
            from core.auth.sql_user_identity import resolve_sql_user_identity
            from core.rbac_sql.service import RBACSQLService
            identity = resolve_sql_user_identity(current_user)
            if not identity or not identity.get("activo") or not identity.get("usuario_id"):
                return
            allowed = {str(row["EmpresaID"]).strip() for row in
                       (RBACSQLService.get_empresas(int(identity["usuario_id"])) or [])
                       if row.get("EmpresaID") is not None}
            if not allowed:
                return
        links = {key: {} for key in targets}
        for row in list_inventory_assignments(list(targets)):
            key = _id_key(row.get("servidor_id"))
            company = row.get("empresa_id")
            if key not in links or company is None:
                continue
            if allowed is not None and str(company).strip() not in allowed:
                continue
            links[key][company] = row.get("empresa_nombre") or row.get("empresa_codigo") or str(company)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("Asignaciones API no disponibles")
        return
    for key, scope in targets.items():
        if allowed is not None and not links[key]:
            continue
        scope["operational_company_names"] = list(links[key].values())
        scope["empresa_ids"] = list(dict.fromkeys([*scope.get("empresa_ids", []), *links[key]]))


async def list_connections(
    current_user: Dict,
    *,
    include_inactive: bool = True,
    connection_type: Optional[str] = None,
    system_type: Optional[str] = None,
    health_status: Optional[str] = None,
) -> List[Dict]:
    items: List[Dict] = []

    # DATA_SOURCE / SQL: resolver/registry canonico ya existente.
    servers = await list_servers(
        user=current_user,
        prefer_sql=True,
        filter_active=not include_inactive,
        filter_visible_listado=False,
        exclude_core=True,
        mask_secrets=True,
    )
    items.extend(_normalize_connection(server, "server_registry") for server in servers)

    # API_LOCAL: import lazy evita un ciclo de carga entre el paquete existente
    # api_connections y la fachada que se monta sobre su router raiz.
    from modules.api_connections.repository import list_api_connections

    api_rows = await list_api_connections(include_inactive=include_inactive)
    api_rows = filter_servers_by_user_permissions(api_rows, current_user)
    items.extend(_normalize_connection(row, "api_connections") for row in api_rows)

    # CORE conserva su regla existente: solo SUPERADMIN verificado en SQL RBAC canónico.
    verified_admin = False
    if _is_verified_sql_superadmin(current_user):
        verified_admin = True
        core_rows = get_core_connections_from_sql()
        items.extend(
            _normalize_connection(format_core_connection(row), "admin_core_connections")
            for row in core_rows
        )

    # Evitar duplicados si algun adapter legado retorna el mismo UUID con distinta caja.
    deduped: Dict[str, Dict] = {}
    for item in items:
        key = _id_key(item.get("id"))
        if key:
            deduped[key] = item
    items = list(deduped.values())

    ids = [item["id"] for item in items]
    health_map = repository.get_latest_health_map(ids)
    enrichment = repository.get_connection_enrichment(ids)
    homologation_map = get_connection_homologation_map(ids)

    # Scope canonico existente: no duplicamos SQL ni reglas de resolucion.
    from modules.sync_historicos.catalog_service import planner_inputs

    _, unit_contexts = planner_inputs()
    scope_by_connection: Dict[str, Dict] = {}
    for unit in unit_contexts:
        key = _id_key(unit.get("connection_id"))
        if not key:
            continue
        scope = scope_by_connection.setdefault(
            key,
            {
                "unidad_negocio_ids": [],
                "unidades_negocio": [],
                "sucursales": [],
                "empresa_ids": [],
            },
        )

        unit_id = unit.get("unit_id")
        if unit_id and unit_id not in scope["unidad_negocio_ids"]:
            scope["unidad_negocio_ids"].append(unit_id)
            scope["unidades_negocio"].append(
                {
                    "id": unit_id,
                    "codigo": unit.get("unit_code"),
                    "nombre": unit.get("unit_name"),
                    "sucursal_origen_id": unit.get("branch_origin_id"),
                }
            )

        branch_id = unit.get("branch_id")
        if branch_id is not None and all(
            branch.get("id") != branch_id
            for branch in scope["sucursales"]
        ):
            scope["sucursales"].append(
                {
                    "id": branch_id,
                    "codigo": unit.get("branch_code"),
                    "nombre": unit.get("branch_name"),
                    "sucursal_origen_id": unit.get("branch_origin_id"),
                    "empresa_id": unit.get("company_id"),
                }
            )

        company_id = unit.get("company_id")
        if company_id is not None and company_id not in scope["empresa_ids"]:
            scope["empresa_ids"].append(company_id)

    for item in items:
        lookup_key = _id_key(item.get("id"))
        extra = enrichment.get(lookup_key, {})
        if not item.get("sistema_version_id"):
            item["sistema_version_id"] = extra.get("sistema_version_id")
        item["scope"]["empresa_id"] = (
            extra.get("EmpresaID")
            or extra.get("empresa_id")
            or item["scope"].get("empresa_id")
        )

        canonical_scope = scope_by_connection.get(lookup_key)
        if canonical_scope:
            item["scope"]["unidad_negocio_ids"] = canonical_scope[
                "unidad_negocio_ids"
            ]
            item["scope"]["unidades_negocio"] = canonical_scope[
                "unidades_negocio"
            ]
            item["scope"]["sucursales"] = canonical_scope["sucursales"]
            item["scope"]["empresa_ids"] = canonical_scope["empresa_ids"]
            item["scope"]["unit_mapping_status"] = "MAPPED"
        else:
            item["scope"]["unidad_negocio_ids"] = []
            item["scope"]["unidades_negocio"] = []
            item["scope"]["empresa_ids"] = []
            item["scope"]["unit_mapping_status"] = "UNMAPPED"

        _attach_health(item, health_map.get(lookup_key))
        persisted_homologation = homologation_map.get(lookup_key)
        if persisted_homologation:
            item["homologation"] = persisted_homologation

    _attach_api_assignments(items, current_user, verified_admin)

    if connection_type:
        wanted = connection_type.strip().upper()
        items = [item for item in items if str(item.get("connection_type") or "").upper() == wanted]
    if system_type:
        wanted = system_type.strip().upper()
        items = [item for item in items if str(item.get("system_type") or "").upper() == wanted]
    if health_status:
        wanted = health_status.strip().upper()
        items = [item for item in items if str(item.get("health", {}).get("status") or "").upper() == wanted]

    return sorted(items, key=lambda item: (str(item.get("connection_type") or ""), str(item.get("name") or "")))


async def get_connection_detail(current_user: Dict, connection_id: str) -> Optional[Dict]:
    wanted = _id_key(connection_id)
    items = await list_connections(current_user, include_inactive=True)
    return next((item for item in items if _id_key(item.get("id")) == wanted), None)


def _connection_evidence_coverage(connections: List[Dict]) -> Dict[str, Dict[str, int]]:
    """Agrupa solo conexiones autorizadas, sin inferir salud a partir de actividad."""
    coverage: Dict[str, Dict[str, int]] = {}
    for item in connections:
        connection_type = str(item.get("connection_type") or "").strip().upper() or "UNKNOWN"
        totals = coverage.setdefault(
            connection_type,
            {"total": 0, "with_health_evidence": 0, "without_health_evidence": 0},
        )
        totals["total"] += 1
        health = item.get("health")
        if isinstance(health, dict) and health.get("has_evidence") is True:
            totals["with_health_evidence"] += 1
        else:
            totals["without_health_evidence"] += 1
    return coverage


async def get_overview(current_user: Dict) -> Dict:
    connections = await list_connections(current_user, include_inactive=True)
    type_counts = Counter(str(item.get("connection_type") or "UNKNOWN") for item in connections)
    health_counts = Counter(str(item.get("health", {}).get("status") or "UNKNOWN") for item in connections)

    return {
        "connections": {
            "total": len(connections),
            "active": sum(1 for item in connections if item.get("active")),
            "with_health_evidence": sum(1 for item in connections if item.get("health", {}).get("has_evidence") is True),
            "by_type": dict(type_counts),
            "by_health": dict(health_counts),
            "by_type_evidence": _connection_evidence_coverage(connections),
        },
        "sync": repository.get_sync_summary(),
        "universal_infrastructure": repository.get_universal_infra_summary(),
        "communications": {
            "detail_endpoint": "/api/integrations-center/communications",
            "rbac_permission": "NOTIFICACIONES_VER",
            "provider_runtime": "backend/core/communications",
        },
    }


def get_catalogs() -> Dict:
    return repository.get_catalogs()


def get_communications_summary() -> Dict:
    return repository.get_communications_summary()
