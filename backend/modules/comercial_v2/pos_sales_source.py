"""Origen POS de ventas por proceso y rol de conexión, para unidades multisistema."""
import logging
from collections.abc import Iterable
from typing import Any

from core.sql_first.db import fetch_all_dict_readonly

logger = logging.getLogger(__name__)

SALES_ROLES = {"VENTAS_DIA_API_LOCAL", "PRINCIPAL_SQL"}


def _flag(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true"}


def _pos_family(system_type: Any) -> str:
    value = str(system_type or "").strip().upper()
    if "SOFT" in value:
        return "SoftRestaurant"
    if "MPRO" in value or "MANAG" in value:
        return "MPRO"
    return ""


def select_pos_sales_source(unit_server_id: str, rows: Iterable[dict[str, Any]]) -> dict[str, str]:
    server_id = str(unit_server_id or "").strip().lower()
    rows = list(rows)
    empresas = {r.get("empresa_id") for r in rows if str(r.get("server_id") or "").lower() == server_id}
    if len(empresas) != 1:
        raise ValueError("POS_EMPRESA_AMBIGUA")
    candidates = [
        r for r in rows
        if r.get("empresa_id") in empresas
        and str(r.get("rol_conexion") or "").strip().upper() in SALES_ROLES
        and _flag(r.get("activo"))
        and _flag(r.get("visible_en_operaciones"))
        and _pos_family(r.get("system_type"))
    ]
    if len(candidates) != 1:
        raise ValueError("POS_ORIGEN_NO_UNICO")
    source = candidates[0]
    if str(source.get("server_id") or "").lower() != server_id:
        raise ValueError("POS_ORIGEN_DISTINTO_A_UNIDAD")
    family = _pos_family(source.get("system_type"))
    if family != "SoftRestaurant":
        raise ValueError("POS_SIN_ADAPTADOR_UNIVERSAL")
    transport = str(source.get("tipo_conexion") or "DATA_SOURCE").strip().upper()
    return {"server_id": server_id, "sistema": family, "transporte": transport}


def resolve_pos_sales_source(unit_server_id: str) -> dict[str, str]:
    rows = fetch_all_dict_readonly(
        """
        SELECT es.EmpresaID AS empresa_id,
               LOWER(CONVERT(varchar(36), sc.id)) AS server_id,
               sc.system_type, sc.tipo_conexion,
               es.RolConexion AS rol_conexion,
               CASE WHEN es.Activo = 1 AND sc.activo = 1 THEN 1 ELSE 0 END AS activo,
               sc.visible_en_operaciones
        FROM dbo.Sistema_EmpresasServidores es
        JOIN dbo.Servidores_Conexiones sc ON sc.id = es.ServidorID
        WHERE es.EmpresaID IN (
            SELECT EmpresaID FROM dbo.Sistema_EmpresasServidores
            WHERE ServidorID = TRY_CONVERT(uniqueidentifier, %s) AND Activo = 1
        )
        """,
        (str(unit_server_id),),
    )
    return select_pos_sales_source(unit_server_id, rows)


def list_api_local_pos_configs(unidades: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Configuración POS de sólo lectura para unidades cuyo origen de ventas es API_LOCAL SoftRestaurant."""
    from modules.comercial_v2.sync_comercial_edarsahub import (
        _resolve_api_local_pos_config,
    )

    wanted = {str(u).strip().upper() for u in (unidades or []) if str(u).strip()}
    rows = fetch_all_dict_readonly(
        """
        SELECT CONVERT(varchar(36), u.id) AS unidad_pk, u.codigo AS unidad_codigo, u.nombre AS unidad_nombre,
               LOWER(CONVERT(varchar(36), u.server_id)) AS server_id, u.sucursal_origen_id
        FROM dbo.Unidades_Negocio u
        JOIN dbo.Servidores_Conexiones s ON s.id = u.server_id
        WHERE ISNULL(u.activo, 1) = 1 AND ISNULL(s.activo, 1) = 1
          AND UPPER(LTRIM(RTRIM(ISNULL(s.tipo_conexion, '')))) = 'API_LOCAL'
        ORDER BY u.codigo
        """
    )
    configs = []
    for row in rows:
        ids = {str(row.get(k) or "").strip().upper() for k in ("unidad_pk", "unidad_codigo", "unidad_nombre")}
        if wanted and not wanted & ids:
            continue
        try:
            api = _resolve_api_local_pos_config(row["server_id"])
            if not api:
                continue
        except Exception as exc:
            if wanted:
                raise
            logger.warning("Unidad API_LOCAL %s omitida: %s", row.get("unidad_codigo"), exc)
            continue
        configs.append({
            "unidad": str(row["unidad_codigo"]).strip(),
            "unidad_pk": str(row["unidad_pk"]).strip(),
            "unidad_codigo": str(row["unidad_codigo"]).strip(),
            "unidad_nombre": str(row["unidad_nombre"]).strip(),
            "server_id": row["server_id"],
            "sucursal_origen_id": str(row.get("sucursal_origen_id") or "").strip(),
            "system_type": "SOFTRESTAURANT",
            "tipo_conexion": "API_LOCAL",
            "api_local": api["api_local"],
            "source": "dbo.Sistema_EmpresasServidores.RolConexion->API_LOCAL",
        })
    return configs
