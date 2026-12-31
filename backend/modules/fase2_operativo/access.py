"""RBAC y alcance canonico para Fase 2 Operativo."""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any, Iterable, List, Mapping, Optional, Sequence, Tuple

from fastapi import HTTPException, status

from core.auth.sql_user_identity import resolve_sql_usuario_id
from core.corporate_filters.service import CorporateFilterService
from core.rbac_sql.service import RBACSQLService
from core.unidades_service import UnidadesService


logger = logging.getLogger(__name__)

AUDITORIA_VER = "AUDITORIA_VER"
AUTOMATIZACIONES_VER = "AUTOMATIZACIONES_VER"
AUDITORIAS_PROGRAMAR = "AUDITORIAS_PROGRAMAR"
AUDITORIAS_GESTIONAR = "AUDITORIAS_GESTIONAR"

AUDITORIA_READ_PERMISSIONS = (AUDITORIA_VER, AUTOMATIZACIONES_VER)


def _normalize(value: Any) -> str:
    return str(value or "").strip()


def _normalize_key(value: Any) -> str:
    return _normalize(value).casefold()


def _context_values(rows: Iterable[Mapping[str, Any]], *keys: str) -> set[str]:
    values: set[str] = set()
    for row in rows or []:
        for key in keys:
            value = row.get(key)
            if value not in (None, ""):
                values.add(_normalize_key(value))
    return values


def _branch_pairs(rows: Iterable[Mapping[str, Any]]) -> set[Tuple[str, str]]:
    pairs: set[Tuple[str, str]] = set()
    for row in rows or []:
        server_id = _normalize_key(row.get("ServidorID") or row.get("server_id"))
        branch = _normalize_key(
            row.get("SucursalCodigo")
            or row.get("sucursal_codigo")
            or row.get("sucursal_origen_id")
        )
        if server_id and branch:
            pairs.add((server_id, branch))
    return pairs


def resolve_unidad_pk(valor: Any) -> Optional[str]:
    """Resuelve PK canonica desde PK, codigo, nombre, sucursal o server legacy."""
    resolved = CorporateFilterService.resolver_unidad(valor).get("pk")
    if resolved:
        return str(resolved)

    needle = _normalize_key(valor)
    if not needle:
        return None

    for unit in UnidadesService.get_all():
        candidates = (
            unit.get("unidad_negocio_pk"),
            unit.get("id"),
            unit.get("codigo"),
            unit.get("unidad_negocio_codigo"),
            unit.get("nombre"),
            unit.get("unidad_negocio_nombre"),
            unit.get("sucursal_origen_id"),
            unit.get("server_id"),
        )
        if needle in {_normalize_key(candidate) for candidate in candidates}:
            return _normalize(unit.get("unidad_negocio_pk") or unit.get("id"))

    return None


def get_unidad_metadata(unidad_ref: Any) -> Mapping[str, Any]:
    unidad_pk = resolve_unidad_pk(unidad_ref)
    if not unidad_pk:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unidad de negocio canonica invalida o no encontrada.",
        )

    unit = UnidadesService.get_by_pk(unidad_pk)
    if not unit:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unidad de negocio canonica invalida o no encontrada.",
        )

    return unit


def _resolve_permission_scopes(
    usuario_id: int,
    permission_codes: Sequence[str],
) -> List[Mapping[str, Any]]:
    scopes: list[Mapping[str, Any]] = []
    for code in permission_codes:
        normalized = _normalize(code).upper()
        if not normalized:
            continue
        try:
            scope = RBACSQLService.get_permission_scope_by_code(
                usuario_id,
                normalized,
            )
        except Exception as exc:
            logger.error("[OPERATIVO_RBAC] Error resolviendo permiso %s: %s", normalized, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "No fue posible resolver permisos operativos. "
                    "Acceso cerrado preventivamente."
                ),
            ) from exc

        if scope:
            scopes.append(scope)

    return scopes


def get_allowed_unidad_pks(
    current_user: Mapping[str, Any],
    permission_codes: Sequence[str] = AUDITORIA_READ_PERMISSIONS,
) -> Optional[List[str]]:
    """
    Devuelve alcance efectivo por unidad.

    None = permiso global sin restriccion de sucursal.
    [] = permiso existe, pero no hay unidades alcanzables.
    """
    usuario_id = resolve_sql_usuario_id(dict(current_user or {}))
    if usuario_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No existe identidad SQL canonica para evaluar Operaciones.",
        )

    scopes = _resolve_permission_scopes(usuario_id, permission_codes)
    if not scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "El usuario no tiene permiso funcional para "
                "Automatizaciones."
            ),
        )

    if any(not bool(scope.get("restriccion_sucursal")) for scope in scopes):
        return None

    try:
        context = RBACSQLService.build_context(usuario_id)
        units = UnidadesService.get_all()
    except Exception as exc:
        logger.error("[OPERATIVO_RBAC] Error resolviendo alcance: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "No fue posible resolver el alcance operativo. "
                "Acceso cerrado preventivamente."
            ),
        ) from exc

    explicit_units = _context_values(
        context.get("unidades_negocio") or [],
        "UnidadNegocioID",
        "unidad_negocio_pk",
        "unidad_negocio_id",
    )
    server_ids = _context_values(
        context.get("servidores") or [],
        "ServidorID",
        "server_id",
    )
    branches = _branch_pairs(context.get("sucursales") or [])

    active_units_by_server = Counter(
        _normalize_key(unit.get("server_id"))
        for unit in units
        if _normalize_key(unit.get("server_id"))
    )

    allowed: list[str] = []
    for unit in units:
        unit_pk = _normalize(unit.get("unidad_negocio_pk") or unit.get("id"))
        if not unit_pk:
            continue

        server_id = _normalize_key(unit.get("server_id"))
        branch = _normalize_key(unit.get("sucursal_origen_id"))
        unit_key = _normalize_key(unit_pk)

        if unit_key in explicit_units:
            allowed.append(unit_pk)
            continue

        if server_id and branch and (server_id, branch) in branches:
            allowed.append(unit_pk)
            continue

        if (
            server_id
            and server_id in server_ids
            and active_units_by_server.get(server_id, 0) == 1
        ):
            allowed.append(unit_pk)

    return sorted(set(allowed))


def resolve_operativo_unit_filter(
    current_user: Mapping[str, Any],
    unidad_ref: Optional[str] = None,
    permission_codes: Sequence[str] = AUDITORIA_READ_PERMISSIONS,
) -> Tuple[Optional[str], Optional[List[str]]]:
    """Resuelve selector de cliente a PK canonica y alcance efectivo."""
    allowed_units = get_allowed_unidad_pks(current_user, permission_codes)

    selector = _normalize(unidad_ref)
    if not selector or selector.casefold() in {"todas", "todos", "all"}:
        return None, allowed_units

    unidad_pk = resolve_unidad_pk(selector)
    if not unidad_pk:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unidad de negocio canonica invalida o no encontrada.",
        )

    if allowed_units is not None and unidad_pk not in allowed_units:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tiene alcance para la unidad de negocio solicitada.",
        )

    return unidad_pk, None


def get_legacy_server_ids_for_unidad_scope(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
) -> Optional[List[str]]:
    """
    Convierte alcance canonico por unidad a ServerID legacy para tablas historicas.

    None = alcance global sin filtro legacy.
    [] = alcance restringido sin unidades con ServerID asociado.
    """
    if unidad_negocio_pk:
        unidad_scope = [_normalize(unidad_negocio_pk)]
    elif unidades_permitidas is None:
        return None
    else:
        unidad_scope = [_normalize(unit) for unit in unidades_permitidas if _normalize(unit)]

    if not unidad_scope:
        return []

    allowed = set(unidad_scope)
    server_ids = {
        _normalize(unit.get("server_id"))
        for unit in UnidadesService.get_all()
        if _normalize(unit.get("server_id"))
        and _normalize(unit.get("unidad_negocio_pk") or unit.get("id")) in allowed
    }
    return sorted(server_ids)


async def require_cargo_workflow_scope(current_user, permission_code, workflow, record):
    """Autoriza un objeto por su workflow persistido, nunca por selector cliente."""
    from core.corporate_filters.request_resolver import resolve_authorized_unidad_scope

    denied = HTTPException(status_code=403, detail="No tiene alcance para este registro.")
    if not workflow or not record:
        raise denied
    server = _normalize_key(workflow.get("server_id") or workflow.get("servidor_id"))
    branch = _normalize_key(workflow.get("sucursal_id"))
    record_branch = _normalize_key(record.get("sucursal_id"))
    record_server = _normalize_key(record.get("server_id") or record.get("servidor_id"))
    if not server or not branch or not record_branch or (record_server and record_server != server):
        raise denied

    # Identidad SQL ligada al mismo email autenticado por el middleware explicito.
    email = _normalize(current_user.get("email"))
    if not email:
        raise denied
    usuario_id = resolve_sql_usuario_id({"email": email})
    if not usuario_id or usuario_id <= 0:
        raise denied

    units = UnidadesService.get_all(force_refresh=True)
    server_units = [u for u in units if _normalize_key(u.get("server_id")) == server]
    candidates = []
    for unit in server_units:
        labels = {_normalize_key(unit.get(k)) for k in ("codigo", "nombre", "unidad_negocio_codigo", "unidad_negocio_nombre")}
        labels.discard("")
        if branch in labels:
            candidates.append(unit)
    if len(candidates) != 1:
        raise denied
    pk = _normalize(candidates[0].get("unidad_negocio_pk"))
    if not pk:
        raise denied

    scope = await resolve_authorized_unidad_scope(
        {"_sql_usuario_id": usuario_id}, permission_code, pk
    )
    labels = {_normalize_key(scope.unidad_codigo), _normalize_key(scope.unidad_nombre)}
    labels.discard("")
    if (scope.access_denied or _normalize_key(scope.unidad_pk) != _normalize_key(pk)
            or _normalize_key(scope.server_id) != server
            or scope.active_units_on_server != len(server_units)
            or branch not in labels or record_branch not in labels):
        raise denied
    return scope


async def get_cargos_query_scope(current_user, permission_code):
    """Pares servidor/etiquetas autorizados; alcance vacio nunca es global."""
    from core.corporate_filters.request_resolver import resolve_authorized_unidad_scope

    email = _normalize(current_user.get("email"))
    usuario_id = resolve_sql_usuario_id({"email": email}) if email else None
    if not usuario_id or usuario_id <= 0:
        raise HTTPException(status_code=403, detail="Identidad SQL requerida.")
    units = UnidadesService.get_all(force_refresh=True)
    topology = Counter(_normalize_key(u.get("server_id")) for u in units)
    label_counts = Counter()
    candidates = []
    for unit in units:
        server = _normalize_key(unit.get("server_id"))
        pk = _normalize(unit.get("unidad_negocio_pk"))
        labels = {_normalize_key(unit.get(k)) for k in (
            "codigo", "nombre", "unidad_negocio_codigo", "unidad_negocio_nombre")}
        labels.discard("")
        for label in labels:
            label_counts[(server, label)] += 1
        candidates.append((server, pk, labels))
    allowed = []
    for server, pk, labels in candidates:
        if not server or not pk or not labels:
            continue
        scope = await resolve_authorized_unidad_scope(
            {"_sql_usuario_id": usuario_id}, permission_code, pk)
        canonical = {_normalize_key(scope.unidad_codigo), _normalize_key(scope.unidad_nombre)}
        canonical.discard("")
        if (scope.access_denied or _normalize_key(scope.unidad_pk) != _normalize_key(pk)
                or _normalize_key(scope.server_id) != server
                or scope.active_units_on_server != topology[server]
                or canonical != labels):
            continue
        unique = tuple(sorted(label for label in canonical if label_counts[(server, label)] == 1))
        if unique:
            allowed.append((server, unique))
    return allowed


def get_authenticated_actor_id(current_user: Mapping[str, Any]) -> str:
    """Deriva identidad real desde JWT/RBAC; falla cerrado si falta."""
    actor_id = _normalize(
        (current_user or {}).get("id")
        or (current_user or {}).get("user_id")
        or (current_user or {}).get("sub")
        or (current_user or {}).get("email")
    )
    if not actor_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No fue posible resolver identidad RBAC del usuario autenticado.",
        )
    return actor_id


def _workflow_matches_allowed_units(
    workflow: Mapping[str, Any],
    allowed_unit_pks: Sequence[str],
    units: Sequence[Mapping[str, Any]],
) -> bool:
    """Verifica si un workflow pertenece a alguna unidad de negocio autorizada (desambiguando servidores compartidos)."""
    if not workflow or not allowed_unit_pks:
        return False
    allowed_set = {_normalize_key(pk) for pk in allowed_unit_pks if _normalize(pk)}
    wf_server = _normalize_key(workflow.get("server_id") or workflow.get("servidor_id"))
    wf_branch = _normalize_key(workflow.get("sucursal_id") or workflow.get("sucursal_nombre"))
    if not wf_server:
        return False

    server_units = [u for u in units if _normalize_key(u.get("server_id")) == wf_server]
    if not server_units:
        return False

    if len(server_units) == 1:
        pk = _normalize_key(server_units[0].get("unidad_negocio_pk") or server_units[0].get("id"))
        return bool(pk and pk in allowed_set)

    # Servidor compartido (ej. MPRO ORIGEN / 130QRO): exige coincidencia exacta por sucursal/unidad
    if not wf_branch:
        return False
    matched = []
    for unit in server_units:
        labels = {
            _normalize_key(unit.get(k))
            for k in ("codigo", "nombre", "unidad_negocio_codigo", "unidad_negocio_nombre", "sucursal_origen_id")
        }
        labels.discard("")
        if wf_branch in labels:
            matched.append(_normalize_key(unit.get("unidad_negocio_pk") or unit.get("id")))
    return len(matched) == 1 and bool(matched[0] and matched[0] in allowed_set)


async def require_workflow_object_scope(
    current_user: Mapping[str, Any],
    permission_code: str,
    workflow: Optional[Mapping[str, Any]],
) -> Optional[List[str]]:
    """Exige permiso y alcance por unidad sobre un workflow persistido (siempre fail-closed)."""
    denied = HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="No tiene alcance para este workflow o registro operativo.",
    )
    allowed_units = get_allowed_unidad_pks(current_user, (permission_code,))
    if not workflow:
        raise denied
    if allowed_units is None:
        return None
    if not allowed_units:
        raise denied
    units = UnidadesService.get_all()
    if not _workflow_matches_allowed_units(workflow, allowed_units, units):
        raise denied
    return allowed_units


def filter_records_by_workflow_scope(
    current_user: Mapping[str, Any],
    permission_code: str,
    records: Sequence[Mapping[str, Any]],
    *,
    workflows_by_id: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> List[dict]:
    """Filtra listas por alcance de unidades permitidas; alcance vacio retorna [] (nunca global)."""
    allowed_units = get_allowed_unidad_pks(current_user, (permission_code,))
    if allowed_units is None:
        return list(records or [])
    if not allowed_units:
        return []
    units = UnidadesService.get_all()
    wf_map = workflows_by_id or {}
    filtered = []
    for rec in records or []:
        if not isinstance(rec, Mapping):
            continue
        target = rec
        if not (rec.get("server_id") or rec.get("servidor_id")):
            wid = str(rec.get("workflow_id") or "").strip()
            target = wf_map.get(wid) if wid else None
        if target and _workflow_matches_allowed_units(target, allowed_units, units):
            filtered.append(dict(rec))
    return filtered
