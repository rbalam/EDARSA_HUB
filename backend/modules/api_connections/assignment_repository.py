from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID

from core.connections.edarsahub_writer_connection import (
    open_validated_writer_connection,
)
from core.sql_first.db import fetch_all_dict_readonly


def _uuid_text(value: str) -> str:
    return str(UUID(str(value)))


def list_api_units(api_id: str) -> List[Dict[str, Any]]:
    """Only units of this connection, including when the API itself is paused."""
    return fetch_all_dict_readonly(
        """
        SELECT CONVERT(varchar(36), u.id) AS id, u.codigo, u.nombre,
               NULLIF(LTRIM(RTRIM(u.sucursal_origen_id)), '') AS origen
        FROM dbo.Unidades_Negocio u
        JOIN dbo.Servidores_Conexiones sc ON sc.id = TRY_CONVERT(uniqueidentifier, u.server_id)
        WHERE sc.id = %s AND sc.tipo_conexion = 'API_LOCAL' AND u.activo = 1
          AND LOWER(CONVERT(nvarchar(100), u.server_id)) = LOWER(CONVERT(nvarchar(36), sc.id))
        ORDER BY u.nombre, u.id
        """, (_uuid_text(api_id),)
    )


def list_eligible_api_operational_targets(
    api_id: str,
    *,
    empresa_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Lista sucursales activas elegibles (Sistema_Sucursales) y su unidad operativa canónica.

    Rompe la dependencia circular del alta inicial: permite seleccionar una sucursal activa
    de una empresa autorizada aun cuando todavía no tenga registro previo en
    Sistema_SucursalServidorMapeo o Unidades_Negocio, usando únicamente llaves canónicas
    (EmpresaID, SucursalID, UnidadNegocioID, ServidorID) sin coincidencias aproximadas de texto.
    """
    connection_id = _uuid_text(api_id)
    if empresa_id is not None:
        company_predicate = "s.EmpresaID = %s"
        params: tuple[Any, ...] = (connection_id, connection_id, int(empresa_id))
    else:
        company_predicate = (
            "EXISTS ("
            "SELECT 1 FROM dbo.Sistema_EmpresasServidores es "
            "WHERE es.ServidorID = %s AND es.Activo = 1 AND es.EmpresaID = s.EmpresaID"
            ")"
        )
        params = (connection_id, connection_id, connection_id)

    rows = fetch_all_dict_readonly(
        f"""
        SELECT
            s.SucursalID AS sucursal_id,
            s.CodigoSucursal AS sucursal_codigo,
            s.NombreSucursal AS sucursal_nombre,
            s.EmpresaID AS empresa_id,
            e.CodigoEmpresa AS empresa_codigo,
            e.NombreComercial AS empresa_nombre,
            CONVERT(varchar(36), m_api.ServidorID) AS api_mapped_server_id,
            NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), COALESCE(m_api.SucursalOrigenID, m_any.SucursalOrigenID)))), '') AS sucursal_origen_id,
            CONVERT(varchar(36), COALESCE(u_api.id, u_any.id)) AS unidad_negocio_id,
            COALESCE(u_api.codigo, u_any.codigo) AS unidad_codigo,
            COALESCE(u_api.nombre, u_any.nombre) AS unidad_nombre,
            CONVERT(varchar(36), COALESCE(u_api.server_id, u_any.server_id)) AS unidad_server_id,
            CASE WHEN m_api.MapeoID IS NOT NULL THEN 1 ELSE 0 END AS mapped_to_this_api
        FROM dbo.Sistema_Sucursales s
        JOIN dbo.Sistema_Empresas e
          ON e.EmpresaID = s.EmpresaID
         AND e.Activo = 1
        LEFT JOIN dbo.Sistema_SucursalServidorMapeo m_api
          ON m_api.SucursalID = s.SucursalID
         AND m_api.ServidorID = %s
         AND ISNULL(m_api.Activo, 0) = 1
        LEFT JOIN dbo.Unidades_Negocio u_api
          ON LOWER(CONVERT(nvarchar(100), u_api.server_id)) = LOWER(CONVERT(nvarchar(100), m_api.ServidorID))
         AND ISNULL(u_api.activo, 1) = 1
         AND ISNULL(NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), u_api.sucursal_origen_id))), ''), '') =
             ISNULL(NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), m_api.SucursalOrigenID))), ''), '')
        OUTER APPLY (
            SELECT TOP (1) m2.ServidorID, m2.SucursalOrigenID
            FROM dbo.Sistema_SucursalServidorMapeo m2
            WHERE m2.SucursalID = s.SucursalID
              AND ISNULL(m2.Activo, 0) = 1
            ORDER BY CASE WHEN m2.ServidorID = %s THEN 0 ELSE 1 END, m2.MapeoID
        ) m_any
        OUTER APPLY (
            SELECT TOP (1) u2.id, u2.codigo, u2.nombre, u2.server_id
            FROM dbo.Unidades_Negocio u2
            WHERE m_any.ServidorID IS NOT NULL
              AND LOWER(CONVERT(nvarchar(100), u2.server_id)) = LOWER(CONVERT(nvarchar(100), m_any.ServidorID))
              AND ISNULL(u2.activo, 1) = 1
              AND ISNULL(NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), u2.sucursal_origen_id))), ''), '') =
                  ISNULL(NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), m_any.SucursalOrigenID))), ''), '')
            ORDER BY u2.orden, u2.id
        ) u_any
        WHERE ISNULL(s.Activo, 0) = 1
          AND {company_predicate}
        ORDER BY e.NombreComercial, s.NombreSucursal, s.SucursalID
        """,
        params,
    )

    out: List[Dict[str, Any]] = []
    seen: set[int] = set()
    for r in rows:
        sid = int(r["sucursal_id"])
        if sid in seen:
            continue
        seen.add(sid)
        mapped_this = bool(r.get("mapped_to_this_api"))
        uid = r.get("unidad_negocio_id")
        if mapped_this and uid:
            op_status = "LINKED_TO_API"
        elif uid:
            op_status = "UNIT_EXISTS_ON_PRIMARY_SERVER"
        else:
            op_status = "READY_TO_LINK_BRANCH"
        out.append({
            "sucursal_id": sid,
            "sucursal_codigo": r.get("sucursal_codigo"),
            "sucursal_nombre": r.get("sucursal_nombre"),
            "empresa_id": int(r["empresa_id"]),
            "empresa_codigo": r.get("empresa_codigo"),
            "empresa_nombre": r.get("empresa_nombre"),
            "unidad_negocio_id": str(uid) if uid else None,
            "unidad_codigo": r.get("unidad_codigo"),
            "unidad_nombre": r.get("unidad_nombre"),
            "unidad_server_id": str(r["unidad_server_id"]) if r.get("unidad_server_id") else None,
            "sucursal_origen_id": r.get("sucursal_origen_id"),
            "mapped_to_this_api": mapped_this,
            "operational_status": op_status,
        })
    return out


def list_api_operational_assignments(api_id: str) -> List[Dict[str, Any]]:
    """Lista relaciones activas de una API_LOCAL con empresas/unidades canónicas."""
    connection_id = _uuid_text(api_id)
    return fetch_all_dict_readonly(
        """
        SELECT
            es.EmpresaServidorID AS assignment_id,
            es.EmpresaID AS empresa_id,
            e.CodigoEmpresa AS empresa_codigo,
            e.NombreComercial AS empresa_nombre,
            CONVERT(varchar(36), es.ServidorID) AS servidor_id,
            es.RolConexion AS rol_conexion,
            es.NumeroSucursalSistema AS numero_sucursal_sistema,
            es.CodigoSucursalSistema AS codigo_sucursal_sistema,
            es.NombreSucursalSistema AS nombre_sucursal_sistema,
            es.Prioridad AS prioridad,
            es.EsPrincipal AS es_principal,
            es.Activo AS activo
        FROM dbo.Sistema_EmpresasServidores es
        JOIN dbo.Sistema_Empresas e
          ON e.EmpresaID = es.EmpresaID
        JOIN dbo.Servidores_Conexiones sc
          ON sc.id = es.ServidorID
        WHERE es.ServidorID = %s
          AND es.Activo = 1
          AND sc.tipo_conexion = 'API_LOCAL'
        ORDER BY e.NombreComercial, es.RolConexion, es.Prioridad
        """,
        (connection_id,),
    )


def list_inventory_assignments(api_ids: List[str]) -> List[Dict[str, Any]]:
    """Solo metadatos de relaciones vigentes. La API puede estar pausada."""
    ids = list(dict.fromkeys(_uuid_text(value) for value in api_ids))
    rows = []
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        placeholders = ",".join(["%s"] * len(batch))
        rows.extend(fetch_all_dict_readonly(
            f"""
            SELECT DISTINCT CONVERT(varchar(36), es.ServidorID) AS servidor_id,
                   es.EmpresaID AS empresa_id, e.NombreComercial AS empresa_nombre,
                   e.CodigoEmpresa AS empresa_codigo
            FROM dbo.Sistema_EmpresasServidores es
            JOIN dbo.Sistema_Empresas e ON e.EmpresaID = es.EmpresaID
            JOIN dbo.Servidores_Conexiones sc ON sc.id = es.ServidorID
            WHERE es.ServidorID IN ({placeholders})
              AND es.Activo = 1 AND sc.tipo_conexion = 'API_LOCAL'
            ORDER BY e.NombreComercial, es.EmpresaID
            """, tuple(batch)
        ))
    return rows


def upsert_api_operational_assignment(
    api_id: str,
    *,
    empresa_id: int,
    rol_conexion: str,
    numero_sucursal_sistema: Optional[int] = None,
    codigo_sucursal_sistema: Optional[str] = None,
    nombre_sucursal_sistema: Optional[str] = None,
    prioridad: int = 1,
    es_principal: bool = True,
    unidad_negocio_id: Optional[str] = None,
    sucursal_id: Optional[int] = None,
    sucursal_origen_id: Optional[str] = None,
    actor_email: Optional[str] = None,
) -> Dict[str, Any]:
    """Crea, completa o reactiva una relación canónica Empresa <-> Sucursal/Unidad <-> API_LOCAL."""
    connection_id = _uuid_text(api_id)
    role = str(rol_conexion or "").strip().upper()
    if not role:
        raise ValueError("ROL_CONEXION_REQUIRED")
    if int(prioridad) < 1:
        raise ValueError("PRIORIDAD_INVALID")
    if unidad_negocio_id is not None and sucursal_id is not None:
        raise ValueError("UNIT_MAPPING_CONFLICT")

    conn, _identity = open_validated_writer_connection()
    reconciled_unit_id: Optional[str] = None
    unit_reconciled = False
    mapping_reconciled = False
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute("SET XACT_ABORT ON")
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

        cur.execute(
            """
            SELECT TOP (1) id, system_type
            FROM dbo.Servidores_Conexiones WITH (UPDLOCK, HOLDLOCK)
            WHERE id = %s
              AND tipo_conexion = 'API_LOCAL'
            """,
            (connection_id,),
        )
        server_row = cur.fetchone()
        if not server_row:
            raise ValueError("API_LOCAL_NOT_FOUND")
        server_system_type = str(server_row.get("system_type") or "API_LOCAL").strip() or "API_LOCAL"

        cur.execute(
            """
            SELECT TOP (1) EmpresaID
            FROM dbo.Sistema_Empresas WITH (UPDLOCK, HOLDLOCK)
            WHERE EmpresaID = %s
              AND Activo = 1
            """,
            (int(empresa_id),),
        )
        if not cur.fetchone():
            raise ValueError("EMPRESA_NOT_FOUND")

        cur.execute(
            """
            SELECT TOP (1) EmpresaServidorID, Activo, NumeroSucursalSistema, CodigoSucursalSistema,
                   NombreSucursalSistema, Prioridad, EsPrincipal, COUNT(*) OVER() AS coincidencias
            FROM dbo.Sistema_EmpresasServidores WITH (UPDLOCK, HOLDLOCK)
            WHERE EmpresaID = %s
              AND ServidorID = %s
              AND RolConexion = %s
            ORDER BY EmpresaServidorID
            """,
            (int(empresa_id), connection_id, role),
        )
        existing = cur.fetchone()

        if sucursal_id is not None:
            if any(x is not None for x in (
                numero_sucursal_sistema, codigo_sucursal_sistema, nombre_sucursal_sistema
            )):
                raise ValueError("UNIT_MAPPING_CONFLICT")

            cur.execute(
                """
                SELECT TOP (1) SucursalID, CodigoSucursal, NombreSucursal, EmpresaID, Activo
                FROM dbo.Sistema_Sucursales WITH (UPDLOCK, HOLDLOCK)
                WHERE SucursalID = %s
                """,
                (int(sucursal_id),),
            )
            branch = cur.fetchone()
            if (
                not branch
                or not branch.get("Activo")
                or int(branch["EmpresaID"]) != int(empresa_id)
                or not str(branch.get("NombreSucursal") or "").strip()
            ):
                raise ValueError("UNIT_MAPPING_CONFLICT")

            branch_code = str(branch.get("CodigoSucursal") or "").strip()
            branch_name = str(branch.get("NombreSucursal") or "").strip()
            clean_origen = str(sucursal_origen_id).strip() if sucursal_origen_id is not None else None
            if clean_origen == "":
                clean_origen = None

            # 1. Reconciliar Sistema_SucursalServidorMapeo para (SucursalID, connection_id) de forma idempotente.
            cur.execute(
                """
                SELECT MapeoID, SucursalID, CONVERT(varchar(36), ServidorID) AS ServidorID,
                       NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), SucursalOrigenID))), '') AS SucursalOrigenID,
                       Activo
                FROM dbo.Sistema_SucursalServidorMapeo WITH (UPDLOCK, HOLDLOCK)
                WHERE SucursalID = %s
                ORDER BY MapeoID
                """,
                (int(sucursal_id),),
            )
            branch_mappings = cur.fetchall() or []
            api_mapping = next(
                (m for m in branch_mappings if str(m.get("ServidorID") or "").lower() == connection_id.lower()),
                None,
            )
            primary_active_mapping = next(
                (m for m in branch_mappings if m.get("Activo") and str(m.get("ServidorID") or "").lower() != connection_id.lower()),
                None,
            )
            effective_origen = (
                clean_origen
                or (api_mapping.get("SucursalOrigenID") if api_mapping else None)
                or (primary_active_mapping.get("SucursalOrigenID") if primary_active_mapping else None)
            )
            actor = str(actor_email or "api_connections").strip()[:100]

            if api_mapping is None:
                cur.execute(
                    """
                    INSERT INTO dbo.Sistema_SucursalServidorMapeo (
                        SucursalID,
                        ServidorID,
                        SucursalOrigenID,
                        FuenteMigracion,
                        Activo,
                        FechaCreacion,
                        CreatedBy,
                        Observaciones
                    )
                    VALUES (%s, %s, %s, 'API_OPERATIONAL_ASSIGNMENT', 1, SYSDATETIME(), %s, 'Vinculacion canonica desde Editor Conexion API')
                    """,
                    (int(sucursal_id), connection_id, effective_origen, actor),
                )
                mapping_reconciled = True
            elif not api_mapping.get("Activo"):
                cur.execute(
                    """
                    UPDATE dbo.Sistema_SucursalServidorMapeo
                    SET Activo = 1,
                        SucursalOrigenID = COALESCE(%s, SucursalOrigenID),
                        FechaModificacion = SYSDATETIME()
                    WHERE MapeoID = %s
                    """,
                    (effective_origen, api_mapping["MapeoID"]),
                )
                mapping_reconciled = True

            # 2. Resolver o reconciliar Unidades_Negocio idempotente sin duplicar ni secuestrar otra sucursal.
            existing_mapped_servers = {
                str(m["ServidorID"]).lower()
                for m in branch_mappings
                if m.get("Activo") and m.get("ServidorID")
            }

            cur.execute(
                """
                SELECT CONVERT(varchar(36), id) AS id, codigo, nombre,
                       LOWER(CONVERT(nvarchar(100), server_id)) AS server_id,
                       NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), sucursal_origen_id))), '') AS sucursal_origen_id,
                       activo
                FROM dbo.Unidades_Negocio WITH (UPDLOCK, HOLDLOCK)
                WHERE LOWER(CONVERT(nvarchar(100), server_id)) = LOWER(%s)
                   OR (NULLIF(LTRIM(RTRIM(codigo)), '') IS NOT NULL AND UPPER(LTRIM(RTRIM(codigo))) = UPPER(%s))
                ORDER BY orden, id
                """,
                (connection_id, branch_code),
            )
            candidate_units = cur.fetchall() or []

            # También buscar unidad ya existente en servidor primario (ej. ORIGEN/130QRO en ManagmentPro)
            if primary_active_mapping and primary_active_mapping.get("ServidorID"):
                cur.execute(
                    """
                    SELECT CONVERT(varchar(36), id) AS id, codigo, nombre,
                           LOWER(CONVERT(nvarchar(100), server_id)) AS server_id,
                           NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), sucursal_origen_id))), '') AS sucursal_origen_id,
                           activo
                    FROM dbo.Unidades_Negocio WITH (UPDLOCK, HOLDLOCK)
                    WHERE LOWER(CONVERT(nvarchar(100), server_id)) = LOWER(%s)
                      AND ISNULL(NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(50), sucursal_origen_id))), ''), '') =
                          ISNULL(%s, '')
                    ORDER BY orden, id
                    """,
                    (str(primary_active_mapping["ServidorID"]), effective_origen or ""),
                )
                for row_u in (cur.fetchall() or []):
                    if not any(u["id"] == row_u["id"] for u in candidate_units):
                        candidate_units.append(row_u)

            exact_unit = None
            for u in candidate_units:
                u_srv = str(u.get("server_id") or "").lower()
                u_ori = u.get("sucursal_origen_id") or None
                if u_srv in existing_mapped_servers and (u_ori == effective_origen):
                    exact_unit = u
                    break
            if exact_unit is None:
                for u in candidate_units:
                    if str(u.get("codigo") or "").strip().upper() == branch_code.upper():
                        exact_unit = u
                        break

            # Proteger contra colisión de otra sucursal distinta en el mismo (server_id, sucursal_origen_id)
            if exact_unit is None:
                slot_conflict = next(
                    (
                        u for u in candidate_units
                        if str(u.get("server_id") or "").lower() == connection_id.lower()
                        and (u.get("sucursal_origen_id") or None) == effective_origen
                    ),
                    None,
                )
                if slot_conflict is not None:
                    raise ValueError("UNIT_MAPPING_CONFLICT")

            if exact_unit is not None:
                if not exact_unit.get("activo"):
                    raise ValueError("UNIT_INACTIVE_CONFLICT")
                reconciled_unit_id = str(exact_unit["id"])
                resolved_unit_name = str(exact_unit.get("nombre") or branch_name).strip()
                resolved_origen = exact_unit.get("sucursal_origen_id") or effective_origen
            else:
                cur.execute(
                    """
                    INSERT INTO dbo.Unidades_Negocio (
                        nombre,
                        codigo,
                        server_id,
                        sucursal_origen_id,
                        system_type,
                        activo,
                        orden,
                        created_at,
                        updated_at
                    )
                    OUTPUT CONVERT(varchar(36), INSERTED.id) AS id
                    VALUES (
                        %s,
                        %s,
                        %s,
                        %s,
                        %s,
                        1,
                        (SELECT ISNULL(MAX(orden), 0) + 1 FROM dbo.Unidades_Negocio WITH (UPDLOCK, HOLDLOCK)),
                        GETDATE(),
                        GETDATE()
                    )
                    """,
                    (branch_name, branch_code or branch_name[:50], connection_id, effective_origen, server_system_type),
                )
                inserted_unit = cur.fetchone()
                reconciled_unit_id = str(inserted_unit["id"])
                resolved_unit_name = branch_name
                resolved_origen = effective_origen
                unit_reconciled = True

            # 3. Validar asignación existente: completar si vacía, idempotente si ya coincide, fail-closed si difiere.
            if existing:
                if role != "VENTAS_DIA_API_LOCAL" or existing.get("coincidencias") != 1:
                    raise ValueError("UNIT_MAPPING_CONFLICT")
                ex_num = existing.get("NumeroSucursalSistema")
                ex_cod = str(existing.get("CodigoSucursalSistema") or "").strip() or None
                ex_nom = str(existing.get("NombreSucursalSistema") or "").strip() or None
                is_empty_link = ex_num is None and ex_cod is None and ex_nom is None
                is_same_link = (
                    ex_nom is not None
                    and ex_nom.lower() == resolved_unit_name.lower()
                    and (ex_cod or None) == (resolved_origen or None)
                )
                if not is_empty_link and not is_same_link:
                    raise ValueError("UNIT_MAPPING_CONFLICT")
                prioridad = existing["Prioridad"]
                es_principal = existing["EsPrincipal"]
                numero_sucursal_sistema = ex_num

            codigo_sucursal_sistema = resolved_origen
            nombre_sucursal_sistema = resolved_unit_name

        if unidad_negocio_id is not None:
            # Resolve the origin inside this same transaction. Never move a unit or overwrite a mapping.
            if any(x is not None for x in (
                numero_sucursal_sistema, codigo_sucursal_sistema, nombre_sucursal_sistema
            )):
                raise ValueError("UNIT_MAPPING_CONFLICT")
            cur.execute("""
                SELECT u.nombre, NULLIF(LTRIM(RTRIM(u.sucursal_origen_id)), '') AS origen,
                       s.EmpresaID AS empresa
                FROM dbo.Unidades_Negocio u
                LEFT JOIN dbo.Sistema_SucursalServidorMapeo m
                  ON m.ServidorID = %s AND m.Activo = 1 AND
                     ISNULL(NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(100), m.SucursalOrigenID))), ''), '') =
                     ISNULL(NULLIF(LTRIM(RTRIM(u.sucursal_origen_id)), ''), '')
                LEFT JOIN dbo.Sistema_Sucursales s ON s.SucursalID = m.SucursalID AND s.Activo = 1
                WHERE u.id = %s AND LOWER(CONVERT(nvarchar(100), u.server_id)) = LOWER(%s)
                  AND u.activo = 1
            """, (connection_id, _uuid_text(unidad_negocio_id), connection_id))
            matches = cur.fetchall()
            if len(matches) != 1 or matches[0]["empresa"] != int(empresa_id):
                raise ValueError("UNIT_MAPPING_CONFLICT")
            resolved_origen = str(matches[0]["origen"] or "").strip() or None
            resolved_name = str(matches[0]["nombre"] or "").strip()
            if not resolved_name:
                raise ValueError("UNIT_MAPPING_CONFLICT")
            if existing:
                # Complete/reactivate a unique relation only if empty or identical to the
                # authorized, canonically resolved unit. Preserve role and ranking.
                if role != "VENTAS_DIA_API_LOCAL" or existing.get("coincidencias") != 1:
                    raise ValueError("UNIT_MAPPING_CONFLICT")
                ex_num = existing.get("NumeroSucursalSistema")
                ex_cod = str(existing.get("CodigoSucursalSistema") or "").strip() or None
                ex_nom = str(existing.get("NombreSucursalSistema") or "").strip() or None
                is_empty_link = ex_num is None and ex_cod is None and ex_nom is None
                is_same_link = (
                    ex_nom is not None
                    and ex_nom.casefold() == resolved_name.casefold()
                    and ex_cod == resolved_origen
                )
                if not is_empty_link and not is_same_link:
                    raise ValueError("UNIT_MAPPING_CONFLICT")
                prioridad = existing["Prioridad"]
                es_principal = existing["EsPrincipal"]
                numero_sucursal_sistema = ex_num
            codigo_sucursal_sistema = resolved_origen
            nombre_sucursal_sistema = resolved_name
            reconciled_unit_id = _uuid_text(unidad_negocio_id)

        values = (
            numero_sucursal_sistema,
            (str(codigo_sucursal_sistema).strip() if codigo_sucursal_sistema else None),
            (str(nombre_sucursal_sistema).strip() if nombre_sucursal_sistema else None),
            int(prioridad),
            1 if es_principal else 0,
        )

        if existing:
            cur.execute(
                """
                UPDATE dbo.Sistema_EmpresasServidores
                SET NumeroSucursalSistema = %s,
                    CodigoSucursalSistema = %s,
                    NombreSucursalSistema = %s,
                    Prioridad = %s,
                    EsPrincipal = %s,
                    Activo = 1
                WHERE EmpresaServidorID = %s
                """,
                values + (existing["EmpresaServidorID"],),
            )
            assignment_id = existing["EmpresaServidorID"]
        else:
            cur.execute(
                """
                INSERT INTO dbo.Sistema_EmpresasServidores (
                    EmpresaID,
                    ServidorID,
                    RolConexion,
                    NumeroSucursalSistema,
                    CodigoSucursalSistema,
                    NombreSucursalSistema,
                    Prioridad,
                    EsPrincipal,
                    Activo
                )
                OUTPUT INSERTED.EmpresaServidorID
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1)
                """,
                (
                    int(empresa_id),
                    connection_id,
                    role,
                    numero_sucursal_sistema,
                    (str(codigo_sucursal_sistema).strip() if codigo_sucursal_sistema else None),
                    (str(nombre_sucursal_sistema).strip() if nombre_sucursal_sistema else None),
                    int(prioridad),
                    1 if es_principal else 0,
                ),
            )
            assignment_id = cur.fetchone()["EmpresaServidorID"]

        conn.commit()
        if unit_reconciled:
            try:
                from core.unidades_service import UnidadesService
                UnidadesService.clear_cache()
            except Exception:
                pass
        result_payload: Dict[str, Any] = {
            "assignment_id": assignment_id,
            "empresa_id": int(empresa_id),
            "servidor_id": connection_id,
            "rol_conexion": role,
            "activo": True,
        }
        if sucursal_id is not None:
            result_payload.update({
                "sucursal_id": int(sucursal_id),
                "unidad_negocio_id": reconciled_unit_id,
                "unidad_reconciled": unit_reconciled,
                "mapping_reconciled": mapping_reconciled,
                "codigo_sucursal_sistema": values[1],
                "nombre_sucursal_sistema": values[2],
            })
        elif reconciled_unit_id is not None:
            result_payload.update({
                "unidad_negocio_id": reconciled_unit_id,
                "codigo_sucursal_sistema": values[1],
                "nombre_sucursal_sistema": values[2],
            })
        return result_payload
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def deactivate_api_operational_assignment(
    api_id: str,
    *,
    empresa_id: int,
    rol_conexion: str,
) -> bool:
    """Desasigna sin borrar historia: Activo=0."""
    connection_id = _uuid_text(api_id)
    role = str(rol_conexion or "").strip().upper()
    if not role:
        raise ValueError("ROL_CONEXION_REQUIRED")

    conn, _identity = open_validated_writer_connection()
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute("SET XACT_ABORT ON")
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        cur.execute(
            """
            SELECT TOP (1) id
            FROM dbo.Servidores_Conexiones WITH (UPDLOCK, HOLDLOCK)
            WHERE id = %s
              AND tipo_conexion = 'API_LOCAL'
            """,
            (connection_id,),
        )
        if not cur.fetchone():
            raise ValueError("API_LOCAL_NOT_FOUND")
        cur.execute(
            """
            UPDATE dbo.Sistema_EmpresasServidores
            SET Activo = 0
            WHERE EmpresaID = %s
              AND ServidorID = %s
              AND RolConexion = %s
              AND Activo = 1
              AND EXISTS (
                  SELECT 1
                  FROM dbo.Servidores_Conexiones sc
                  WHERE sc.id = dbo.Sistema_EmpresasServidores.ServidorID
                    AND sc.tipo_conexion = 'API_LOCAL'
              )
            """,
            (int(empresa_id), connection_id, role),
        )
        changed = int(cur.rowcount or 0) > 0
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
