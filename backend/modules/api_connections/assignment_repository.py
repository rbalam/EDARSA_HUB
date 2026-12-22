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
) -> Dict[str, Any]:
    """Crea o reactiva una relación canónica Empresa <-> API_LOCAL."""
    connection_id = _uuid_text(api_id)
    role = str(rol_conexion or "").strip().upper()
    if not role:
        raise ValueError("ROL_CONEXION_REQUIRED")
    if int(prioridad) < 1:
        raise ValueError("PRIORIDAD_INVALID")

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
            if existing:
                # Complete only an empty active link. Preserve the existing role and ranking.
                if (role != "VENTAS_DIA_API_LOCAL" or not existing.get("Activo")
                        or existing.get("coincidencias") != 1
                        or existing.get("NumeroSucursalSistema") is not None
                        or any(str(existing.get(k) or "").strip() for k in (
                            "CodigoSucursalSistema", "NombreSucursalSistema"))
                        or not str(matches[0]["nombre"] or "").strip()):
                    raise ValueError("UNIT_MAPPING_CONFLICT")
                prioridad = existing["Prioridad"]
                es_principal = existing["EsPrincipal"]
            codigo_sucursal_sistema = matches[0]["origen"]
            nombre_sucursal_sistema = matches[0]["nombre"]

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
        return {
            "assignment_id": assignment_id,
            "empresa_id": int(empresa_id),
            "servidor_id": connection_id,
            "rol_conexion": role,
            "activo": True,
        }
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
