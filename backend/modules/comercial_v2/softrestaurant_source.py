"""Lectura de ventas para el sincronizador Comercial V2, sin persistencia."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID



def resolve_sales_source(unit_id, candidates):
    """Una decisión por unidad y rol. Nunca sustituye la identidad de la unidad."""
    uid = UUID(str(unit_id))
    matches = []
    for row in candidates:
        if row.get("rol_conexion") != "VENTAS_DIA_API_LOCAL":
            continue
        if UUID(str(row["unidad_negocio_id"])) != uid:
            continue
        if row.get("activo") and row.get("visible_en_operaciones"):
            matches.append(row)
    if len(matches) != 1:
        raise ValueError("POS_SOURCE_MISSING_OR_AMBIGUOUS")
    source = matches[0]
    system = str(source["system_type"]).strip().upper()
    if (system not in {"SOFTRESTAURANT", "SOFTRESTAURANT_PRO"}
            or source["tipo_conexion"] != "API_LOCAL"):
        raise ValueError("POS_SOURCE_INCOMPATIBLE")
    return UUID(str(source["servidor_id"]))


def resolve_api_sales_server(unit_id):
    """Resolver con llaves de catálogo, sin buscar por nombres ni por puertos."""
    from core.sql_first.db import fetch_all_dict_readonly

    rows = fetch_all_dict_readonly("""
        SELECT CONVERT(varchar(36), u.id) AS unidad_negocio_id,
               CONVERT(varchar(36), sc.id) AS servidor_id,
               es.RolConexion AS rol_conexion, sc.activo,
               sc.visible_en_operaciones, sc.system_type, sc.tipo_conexion
        FROM dbo.Unidades_Negocio u
        JOIN dbo.Sistema_SucursalServidorMapeo m ON m.Activo = 1
          AND m.ServidorID = TRY_CONVERT(uniqueidentifier, u.server_id)
          AND ISNULL(LTRIM(RTRIM(CONVERT(nvarchar(100), m.SucursalOrigenID))), '') =
              ISNULL(LTRIM(RTRIM(CONVERT(nvarchar(100), u.sucursal_origen_id))), '')
        JOIN dbo.Sistema_Sucursales s ON s.SucursalID = m.SucursalID AND s.Activo = 1
        JOIN dbo.Sistema_Empresas e ON e.EmpresaID = s.EmpresaID AND e.Activo = 1
        JOIN dbo.Sistema_SucursalServidorMapeo pos ON pos.SucursalID = s.SucursalID
          AND pos.Activo = 1
        JOIN dbo.Sistema_EmpresasServidores es ON es.EmpresaID = e.EmpresaID
          AND es.ServidorID = pos.ServidorID AND es.Activo = 1
          AND es.RolConexion = 'VENTAS_DIA_API_LOCAL'
        JOIN dbo.Servidores_Conexiones sc ON sc.id = es.ServidorID
        WHERE u.id = %s AND u.activo = 1
          AND 1 = (SELECT COUNT(*) FROM dbo.Sistema_SucursalServidorMapeo x
                   WHERE x.ServidorID = sc.id AND x.Activo = 1)
          AND 1 = (SELECT COUNT(DISTINCT u2.id)
                   FROM dbo.Sistema_SucursalServidorMapeo m2
                   JOIN dbo.Unidades_Negocio u2
                     ON TRY_CONVERT(uniqueidentifier, u2.server_id) = m2.ServidorID
                    AND ISNULL(LTRIM(RTRIM(CONVERT(nvarchar(100), m2.SucursalOrigenID))), '') =
                        ISNULL(LTRIM(RTRIM(CONVERT(nvarchar(100), u2.sucursal_origen_id))), '')
                   WHERE m2.SucursalID = s.SucursalID AND m2.Activo = 1 AND u2.activo = 1)
    """, (str(UUID(str(unit_id))),))
    return resolve_sales_source(unit_id, rows)


def validate_intraday(rows, day):
    """Validar ambos agregados del mismo origen antes de entregar al mapper."""
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("SR_INTRADAY_INCOMPLETE")
    row = dict(rows[0])
    if str(row.get("fecha")) != day.isoformat():
        raise ValueError("SR_CUTOFF_MISMATCH")
    for key in ("ventas_abiertas", "propinas_abiertas", "tickets_abiertos", "pax_abiertos",
                "ventas_cerradas_dia", "propinas_cerradas_dia", "tickets_cerrados_dia", "pax_cerrados_dia"):
        try:
            value = Decimal(str(row.get(key)))
        except InvalidOperation:
            raise ValueError("SR_MISSING_METRIC") from None
        if not value.is_finite():
            raise ValueError("SR_INVALID_METRIC")
        if key.startswith(("tickets_", "pax_")):
            if not 0 <= value <= 2147483647 or value != value.to_integral_value():
                raise ValueError("SR_INVALID_COUNT")
            value = int(value)
        row[key] = value
    return row


def _validated_day(rows, day):
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("SR_INCOMPLETE_DAY")
    row = dict(rows[0])
    if date.fromisoformat(str(row.get("fecha_operacion"))) != day or datetime.fromisoformat(str(row.get("fecha_hora"))).date() != day:
        raise ValueError("SR_CUTOFF_MISMATCH")
    metrics = ("num_cheques", "num_personas", "ventas_total", "alimentos", "bebidas",
               "otros", "cortesias", "descuentos", "subtotal", "iva", "propinas", "total_con_propina")
    if row.get("num_cheques") in (0, "0") and all(
            name in row and row[name] is None for name in metrics[1:]):
        return None  # Agregado SQL vacío. No publicar un cero ni borrar el último valor.
    for name in metrics:
        try:
            value = Decimal(str(row.get(name)))
        except InvalidOperation:
            raise ValueError("SR_MISSING_METRIC") from None
        if not value.is_finite():
            raise ValueError("SR_INVALID_METRIC")
        if name in ("num_cheques", "num_personas") and (value < 0 or value > 2147483647 or value != value.to_integral_value()):
            raise ValueError("SR_INVALID_COUNT")
        row[name] = int(value) if name.startswith("num_") else value
    if not row["num_cheques"]:
        raise ValueError("SR_NO_CONFIRMED_ACTIVITY")
    return row


async def read_closed_days(unit_id, server_id, start, end):
    """Solo para sincronización. Un fallo invalida el lote de esta unidad."""
    import asyncio
    from core.server_registry import get_server_by_id
    from modules.integrations_runtime.api_local_sync import (
        execute_api_local_readonly,
    )
    from . import sync_comercial_edarsahub as sync

    if end < start:
        raise ValueError("SR_INVALID_INTERVAL")
    server = await get_server_by_id(str(server_id), prefer_sql=True,
                                    allow_mongo_fallback=False, mask_secrets=True)
    if (not server or not server.get("active") or not server.get("visible_en_operaciones")
            or UUID(str(server.get("id"))) != UUID(str(server_id))
            or str(server.get("system_type")).strip().upper() not in
            {"SOFTRESTAURANT", "SOFTRESTAURANT_PRO"}):
        raise ValueError("SR_SOURCE_NOT_ELIGIBLE")
    transport = str(server.get("tipo_conexion")).strip().upper()
    if transport == "DATA_SOURCE":
        config = await asyncio.to_thread(sync.get_server_connection_config, server_id, unit_id)
        if not config:
            raise ValueError("SR_SQL_CONFIG_REQUIRED")
        query = sync.build_softrestaurant_ventas_cerradas_query(config, start, end)
        rows, status = await asyncio.to_thread(sync.execute_query_on_server, config, query)
        if status != sync.ConnectionStatus.ONLINE or not rows:
            raise ValueError("SR_SQL_RESULT_UNAVAILABLE")
        return rows
    if transport != "API_LOCAL":
        raise ValueError("SR_TRANSPORT_UNSUPPORTED")
    api = await _sales_api(unit_id, server_id, server)
    result = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        query = sync.build_softrestaurant_ventas_cerradas_query({}, day, day)
        rows = await asyncio.to_thread(execute_api_local_readonly, api, query)
        validated = _validated_day(rows, day)
        if validated is not None:
            result.append(validated)
    if not result:
        raise ValueError("SR_NO_CONFIRMED_ACTIVITY")
    return result


async def _sales_api(unit_id, server_id, server):
    import asyncio
    from modules.integrations_runtime.api_local_sync import resolve_api_local_sync_config
    if not server or not server.get("active") or not server.get("visible_en_operaciones"):
        raise ValueError("SR_SOURCE_NOT_ELIGIBLE")
    if await asyncio.to_thread(resolve_api_sales_server, unit_id) != UUID(str(server_id)):
        raise ValueError("POS_SOURCE_MISMATCH")
    sid = str(server_id)
    api = await resolve_api_local_sync_config(sid)
    if (UUID(str(api.server_id)) != UUID(sid)
            or api.system_type.strip().upper() != server["system_type"].strip().upper()):
        raise ValueError("SR_SOURCE_CHANGED")
    return api


async def read_intraday(unit_id, day):
    """Un único SELECT para el POS, sin sumar ni consultar el backoffice."""
    import asyncio
    from core.server_registry import get_server_by_id
    from core.scheduler.jobs.sync_comercial_abiertas_v2_job import (
        QUERY_SOFTRESTAURANT_VENTAS_ABIERTAS, QUERY_SOFTRESTAURANT_CERRADAS_HOY,
    )
    from modules.integrations_runtime.api_local_sync import execute_api_local_readonly
    if type(day) is not date:
        raise ValueError("SR_OPERATING_DATE_REQUIRED")
    sid = str(await asyncio.to_thread(resolve_api_sales_server, unit_id))
    server = await get_server_by_id(sid, prefer_sql=True, allow_mongo_fallback=False, mask_secrets=True)
    api = await _sales_api(unit_id, sid, server)
    opened = QUERY_SOFTRESTAURANT_VENTAS_ABIERTAS.format(fecha_operacion=day.isoformat())
    closed = QUERY_SOFTRESTAURANT_CERRADAS_HOY.format(fecha_operacion=day.isoformat())
    query = f"SELECT a.*, c.* FROM ({opened}) AS a CROSS JOIN ({closed}) AS c"
    rows = await asyncio.to_thread(execute_api_local_readonly, api, query)
    return validate_intraday(rows, day)
