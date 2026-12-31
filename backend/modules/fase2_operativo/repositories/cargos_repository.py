from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Repository para Cargos Económicos - VERSIÓN SQL EXPLÍCITO
CAB-003 | EDARSA HUB - Fase 2C.3

FASE B-P1-D: Migración completa a EDARSAHUB SQL Server
- CERO MongoDB productivo
- CERO conexiones LIVE
- SQL explícito contra tablas:
  - Operativo_CargosResponsabilidad
  - Operativo_HistorialCargos
"""
from typing import Optional, List, Dict
from datetime import datetime, timezone
from decimal import Decimal
import uuid
import logging

from .sql_base_repository import SQLBaseRepository

logger = logging.getLogger(__name__)


class CargosEconomicosRepository(SQLBaseRepository):
    """
    Repository para la tabla Operativo_CargosResponsabilidad.
    Reemplaza acceso MongoDB por SQL Server EDARSAHUB.
    """

    def __init__(self, db=None):
        """
        Inicializa el repository SQL.

        Args:
            db: IGNORADO - Solo para compatibilidad. Todo va a SQL.
        """
        super().__init__("cargos_economicos")
        logger.info(f"[CARGOS_REPO] Inicializado con SQL → {self.table_name}")

    def _ensure_indexes(self):
        """
        DEPRECATED: Índices manejados por DDL de SQL Server.
        Método vacío para compatibilidad.
        """
        pass

    async def crear_cargo(self, datos: Dict) -> str:
        """
        Crea un nuevo registro de cargo económico en SQL.

        Args:
            datos: Dict con los datos del cargo

        Returns:
            ID del cargo creado (CargoID)
        """
        now = datetime.now(timezone.utc)
        cargo_id = datos.get("id") or str(uuid.uuid4()).upper()

        # Mapeo de datos MongoDB → SQL
        sql_data = {
            "CargoID": cargo_id,
            "ResponsabilidadID": datos.get("responsabilidad_id", ""),
            "WorkflowID": datos.get("workflow_id", ""),
            "SucursalID": datos.get("sucursal_id", ""),
            "ResponsableID": datos.get("responsable_id", ""),
            "ResponsableNombre": datos.get("responsable_nombre", ""),
            "MontoPropuesto": datos.get("monto_responsabilidad", 0.0),
            "MontoFinal": datos.get("monto_aplicado", 0.0),
            "EstatusCargo": datos.get("estatus_cargo", "PENDIENTE"),
            "FechaPropuesta": datos.get("fecha_propuesta", now),
            "FechaAprobacion": datos.get("fecha_autorizacion"),
            "AprobadoPorID": datos.get("autorizado_por", ""),
            "Comentarios": datos.get("comentarios", ""),
        }

        # Construir INSERT
        columns = ", ".join(sql_data.keys())
        placeholders = ", ".join(["%s"] * len(sql_data))
        sql = f"INSERT INTO {self.table_name} ({columns}) VALUES ({placeholders})"

        conn = self._get_connection()
        cursor = None
        try:
            cursor = conn.cursor()
            cursor.execute(sql, list(sql_data.values()))
            if cursor.rowcount != 1:
                raise RuntimeError("CARGO_CREATE_UNEXPECTED_ROWCOUNT")
            conn.commit()
            logger.info(f"[CARGOS_REPO] Cargo creado: {cargo_id} para responsabilidad {datos.get('responsabilidad_id')}")
            return cargo_id
        except Exception as e:
            conn.rollback()
            logger.error(f"[CARGOS_REPO] Error crear_cargo: {e}")
            raise
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()

    async def crear_cargo_con_log(self, datos: Dict, *, log_repo, log_datos: Dict) -> Dict[str, str]:
        """Crea cargo y registra su bitacora inicial en una sola transaccion atomica."""
        if not isinstance(datos, dict):
            raise ValueError("CARGO_DATA_REQUIRED")
        responsabilidad_id = str(datos.get("responsabilidad_id") or "").strip()
        if not responsabilidad_id:
            raise ValueError("CARGO_RESPONSABILIDAD_ID_REQUIRED")
        if log_repo is None or not isinstance(log_datos, dict) or not log_datos.get("accion") or not log_datos.get("usuario_id"):
            raise ValueError("CARGO_AUDIT_REQUIRED")

        now = datetime.now(timezone.utc)
        cargo_id = str(datos.get("id") or uuid.uuid4()).upper()
        estatus_inicial = str(datos.get("estatus_cargo") or "PENDIENTE")
        sql_data = {
            "CargoID": cargo_id,
            "ResponsabilidadID": responsabilidad_id,
            "WorkflowID": datos.get("workflow_id", ""),
            "SucursalID": datos.get("sucursal_id", ""),
            "ResponsableID": datos.get("responsable_id", ""),
            "ResponsableNombre": datos.get("responsable_nombre", ""),
            "MontoPropuesto": datos.get("monto_responsabilidad", 0.0),
            "MontoFinal": datos.get("monto_aplicado", 0.0),
            "EstatusCargo": estatus_inicial,
            "FechaPropuesta": datos.get("fecha_propuesta", now),
            "FechaAprobacion": datos.get("fecha_autorizacion"),
            "AprobadoPorID": datos.get("autorizado_por", ""),
            "Comentarios": datos.get("comentarios", ""),
        }
        columns = ", ".join(sql_data.keys())
        placeholders = ", ".join(["%s"] * len(sql_data))
        insert_sql = f"INSERT INTO {self.table_name} ({columns}) VALUES ({placeholders})"
        dup_sql = (
            f"SELECT TOP 1 CargoID FROM {self.table_name} WITH (UPDLOCK, HOLDLOCK) "
            "WHERE ResponsabilidadID = %s AND EstatusCargo IN ('PENDIENTE', 'AUTORIZADO', 'APLICADO')"
        )

        conn = self._get_connection()
        cursor = None
        try:
            cursor = conn.cursor(as_dict=True)
            cursor.execute(dup_sql, (responsabilidad_id,))
            if cursor.fetchone() is not None:
                raise ValueError("CARGO_ACTIVE_ALREADY_EXISTS")
            cursor.execute(insert_sql, list(sql_data.values()))
            if cursor.rowcount != 1:
                raise RuntimeError("CARGO_CREATE_UNEXPECTED_ROWCOUNT")
            log_id = log_repo._insertar_log(
                cursor,
                cargo_id=cargo_id,
                estatus_anterior="N/A",
                estatus_nuevo=estatus_inicial,
                **log_datos,
            )
            if not log_id:
                raise RuntimeError("CARGO_AUDIT_ID_MISSING")
            conn.commit()
            logger.info(f"[CARGOS_REPO] Cargo+Log creados atomicamente: {cargo_id} (log={log_id})")
            return {"cargo_id": cargo_id, "log_id": log_id}
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()

    def _select_cargo_con_historial(self, *, top_one: bool = False) -> str:
        """Proyecta cada evento desde la bitacora sin atribuir historia ambigua."""
        from .sql_base_repository import COLLECTION_TO_TABLE_MAP
        historial = COLLECTION_TO_TABLE_MAP["cargos_economicos_log"]
        top = "TOP 1 " if top_one else ""
        return f"""
            SELECT {top}c.*,
                (
                    SELECT TOP 1 hc.UsuarioID
                    FROM {historial} hc
                    WHERE hc.CargoID = c.CargoID AND hc.Accion = 'CREAR'
                    ORDER BY hc.Fecha ASC
                ) AS CreadorHistorial,
                a.AutorizadorHistorial, a.FechaAutorizacionHistorial,
                p.AplicadorHistorial, p.FechaAplicacionHistorial
            FROM {self.table_name} c
            OUTER APPLY (
                SELECT
                    CASE WHEN COUNT(*) = 1 THEN MAX(UsuarioID) END AS AutorizadorHistorial,
                    CASE WHEN COUNT(*) = 1 THEN MAX(Fecha) END AS FechaAutorizacionHistorial
                FROM {historial} h
                WHERE h.CargoID = c.CargoID AND h.Accion = 'AUTORIZAR'
                  AND h.EstadoAnterior = 'PENDIENTE' AND h.EstadoNuevo = 'AUTORIZADO'
            ) a
            OUTER APPLY (
                SELECT
                    CASE WHEN COUNT(*) = 1 THEN MAX(UsuarioID) END AS AplicadorHistorial,
                    CASE WHEN COUNT(*) = 1 THEN MAX(Fecha) END AS FechaAplicacionHistorial
                FROM {historial} h
                WHERE h.CargoID = c.CargoID AND h.Accion = 'APLICAR'
                  AND h.EstadoAnterior = 'AUTORIZADO' AND h.EstadoNuevo = 'APLICADO'
            ) p
        """

    async def get_by_id(self, cargo_id: str) -> Optional[Dict]:
        """Obtiene un cargo por su CargoID."""
        sql = self._select_cargo_con_historial() + " WHERE c.CargoID = %s"

        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, (cargo_id,))
            row = cursor.fetchone()
            cursor.close()
            conn.close()

            return self._row_to_cargo_dict(row) if row else None

        except Exception as e:
            logger.error(f"[CARGOS_REPO] Error get_by_id: {e}")
            raise

    async def get_by_responsabilidad(self, responsabilidad_id: str) -> Optional[Dict]:
        """
        Obtiene el cargo asociado a una responsabilidad.
        Retorna el más reciente si hay varios.
        """
        sql = self._select_cargo_con_historial(top_one=True) + """
            WHERE c.ResponsabilidadID = %s
            ORDER BY c.FechaPropuesta DESC, c.CargoID DESC
        """

        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, (responsabilidad_id,))
            row = cursor.fetchone()
            cursor.close()
            conn.close()

            return self._row_to_cargo_dict(row) if row else None

        except Exception as e:
            logger.error(f"[CARGOS_REPO] Error get_by_responsabilidad: {e}")
            raise

    async def get_cargo_activo_por_responsabilidad(self, responsabilidad_id: str) -> Optional[Dict]:
        """
        Obtiene un cargo activo (no terminal) para una responsabilidad.
        Estados activos: PENDIENTE, AUTORIZADO, APLICADO
        """
        sql = self._select_cargo_con_historial(top_one=True) + """
            WHERE c.ResponsabilidadID = %s
              AND c.EstatusCargo IN ('PENDIENTE', 'AUTORIZADO', 'APLICADO')
            ORDER BY c.FechaPropuesta DESC, c.CargoID DESC
        """

        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, (responsabilidad_id,))
            row = cursor.fetchone()
            cursor.close()
            conn.close()

            return self._row_to_cargo_dict(row) if row else None

        except Exception as e:
            logger.error(f"[CARGOS_REPO] Error get_cargo_activo_por_responsabilidad: {e}")
            raise

    async def actualizar_cargo(
        self, cargo_id: str, datos: Dict, *, estado_esperado: str,
        montos_esperados: tuple, log_repo, log_datos: Dict
    ) -> Optional[Dict]:
        """Confirma estado y bitacora de cargo en una sola transaccion."""
        if not isinstance(cargo_id, str) or not cargo_id.strip():
            raise ValueError("CARGO_ID_REQUIRED")
        if not isinstance(estado_esperado, str) or not estado_esperado.strip():
            raise ValueError("CARGO_EXPECTED_STATE_REQUIRED")
        if not isinstance(datos, dict) or not datos.get("estatus_cargo"):
            raise ValueError("CARGO_NEW_STATE_REQUIRED")

        if not isinstance(log_datos, dict) or not log_datos.get("accion") or not log_datos.get("usuario_id"):
            raise ValueError("CARGO_AUDIT_REQUIRED")

        if not isinstance(montos_esperados, tuple) or len(montos_esperados) != 2:
            raise ValueError("CARGO_EXPECTED_AMOUNTS_REQUIRED")
        monto_propuesto, monto_final = montos_esperados
        for value in montos_esperados:
            if value is None and monto_final is None and monto_propuesto is not None:
                continue
            if (not isinstance(value, Decimal) or not value.is_finite()
                    or abs(value) > Decimal("9999999999999999.99")
                    or value != value.quantize(Decimal("0.01"))
                    or Decimal(str(float(value))) != value):
                raise ValueError("CARGO_EXPECTED_AMOUNT_INVALID_OR_LOSSY")
        if monto_propuesto is None:
            raise ValueError("CARGO_EXPECTED_AMOUNT_INVALID_OR_LOSSY")
        if "monto_responsabilidad" in datos:
            raise ValueError("CARGO_PROPOSED_AMOUNT_IMMUTABLE_IN_TRANSITION")
        if "monto_aplicado" in datos and (
                datos["estatus_cargo"] != "APLICADO" or datos["monto_aplicado"] != monto_propuesto):
            raise ValueError("CARGO_APPLICATION_AMOUNT_MISMATCH")

        sql_updates = []
        params = []
        field_mapping = {
            "estatus_cargo": "EstatusCargo",
            "monto_aplicado": "MontoFinal",
            "fecha_autorizacion": "FechaAprobacion",
            "autorizado_por": "AprobadoPorID",
            "fecha_reversa": "FechaRechazo",
            "revertido_por": "RechazadoPorID",
            "comentarios": "Comentarios",
            "motivo_rechazo": "MotivoRechazo",
            "fecha_rechazo": "FechaRechazo",
            "rechazado_por_id": "RechazadoPorID",
            "fecha_disputa": "FechaDisputa",
            "disputado_por_id": "DisputadoPorID",
            "motivo_disputa": "MotivoDisputa",
            "fecha_resolucion": "FechaResolucion",
            "resuelto_por_id": "ResueltoPorID",
        }

        if "fecha_aplicacion" in datos or "aplicado_por" in datos:
            raise ValueError("CARGO_APPLICATION_IDENTITY_IN_HISTORY_ONLY")

        for key, value in datos.items():
            if key in field_mapping:
                sql_updates.append(f"{field_mapping[key]} = %s")
                params.append(value)

        params.extend((cargo_id, estado_esperado, format(monto_propuesto, "f")))
        final_guard = "MontoFinal IS NULL"
        if monto_final is not None:
            final_guard = "MontoFinal = CONVERT(decimal(18,2), %s)"
            params.append(format(monto_final, "f"))
        sql = (
            f"UPDATE {self.table_name} SET {', '.join(sql_updates)} "
            "WHERE CargoID = %s AND EstatusCargo = %s "
            "AND MontoPropuesto = CONVERT(decimal(18,2), %s) "
            f"AND {final_guard}"
        )
        conn = self._get_connection()
        cursor = None
        try:
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, tuple(params))
            affected = cursor.rowcount
            if affected == 0:
                conn.rollback()
                return None
            if affected != 1:
                raise RuntimeError("CARGO_TRANSITION_UNEXPECTED_ROWCOUNT")
            cursor.execute(
                f"SELECT * FROM {self.table_name} WHERE CargoID = %s",
                (cargo_id,),
            )
            row = cursor.fetchone()
            if row is None or row.get("EstatusCargo") != datos["estatus_cargo"]:
                raise RuntimeError("CARGO_TRANSITION_UPDATED_ROW_MISSING_OR_INVALID")
            result = self._row_to_cargo_dict(row)
            if result is None:
                raise RuntimeError("CARGO_TRANSITION_RESULT_MISSING")
            log_id = log_repo._insertar_log(
                cursor, cargo_id=cargo_id,
                estatus_anterior=estado_esperado,
                estatus_nuevo=datos["estatus_cargo"],
                **log_datos,
            )
            if not log_id:
                raise RuntimeError("CARGO_AUDIT_ID_MISSING")
            result["log_id"] = log_id
            if datos["estatus_cargo"] == "APLICADO":
                result["workflow_cerrado"] = self._cerrar_workflow_por_aplicacion(cursor, row)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()

    def _cerrar_workflow_por_aplicacion(self, cursor, row: Dict) -> bool:
        """Cierre dentro de la transaccion del cargo, sin confirmar por separado."""
        workflow_id = row.get("WorkflowID")
        responsabilidad_id = row.get("ResponsabilidadID")
        if not workflow_id or not responsabilidad_id:
            raise RuntimeError("CARGO_WORKFLOW_REFERENCE_REQUIRED")
        # Reutilizar el catalogo canonico de tablas del repositorio SQL.
        from .sql_base_repository import COLLECTION_TO_TABLE_MAP
        workflows = COLLECTION_TO_TABLE_MAP["workflow_inventarios"]
        responsabilidades = COLLECTION_TO_TABLE_MAP["responsabilidad_economica"]
        cursor.execute(
            f"SELECT EstadoWorkflow FROM {workflows} WITH (UPDLOCK, HOLDLOCK) WHERE WorkflowID = %s",
            (workflow_id,),
        )
        workflow = cursor.fetchone()
        if not workflow or workflow.get("EstadoWorkflow") != "EN_REVISION_FINANCIERA":
            raise RuntimeError("CARGO_WORKFLOW_NOT_IN_FINANCIAL_REVIEW")

        cursor.execute(
            f"SELECT Estado FROM {responsabilidades} WITH (UPDLOCK, HOLDLOCK) "
            "WHERE ResponsabilidadID = %s AND WorkflowID = %s",
            (responsabilidad_id, workflow_id),
        )
        responsabilidad = cursor.fetchone()
        if not responsabilidad or responsabilidad.get("Estado") != "APROBADO":
            raise RuntimeError("CARGO_RESPONSIBILITY_NOT_APPROVED")

        # No cerrar si quedan otros cargos o responsabilidades sin resolver.
        cursor.execute(
            f"SELECT TOP 1 CargoID FROM {self.table_name} WITH (UPDLOCK, HOLDLOCK) "
            "WHERE WorkflowID = %s AND (EstatusCargo IS NULL OR "
            "EstatusCargo NOT IN (%s, %s, %s, %s))",
            (workflow_id, "APLICADO", "RECHAZADO", "REVERTIDO", "CANCELADO"),
        )
        if cursor.fetchone():
            return False
        cursor.execute(
            f"SELECT TOP 1 r.ResponsabilidadID FROM {responsabilidades} r WITH (UPDLOCK, HOLDLOCK) "
            "WHERE r.WorkflowID = %s AND (r.Estado IS NULL OR "
            "(r.Estado NOT IN (%s, %s) AND (r.Estado <> %s OR NOT EXISTS ("
            f"SELECT 1 FROM {self.table_name} c WITH (UPDLOCK, HOLDLOCK) "
            "WHERE c.WorkflowID = r.WorkflowID AND c.ResponsabilidadID = r.ResponsabilidadID "
            "AND c.EstatusCargo = %s))))",
            (workflow_id, "RECHAZADO", "EXONERADO", "APROBADO", "APLICADO"),
        )
        if cursor.fetchone():
            return False
        cursor.execute(
            f"UPDATE {workflows} SET EstadoWorkflow = %s, FechaUltimaActualizacion = %s "
            "WHERE WorkflowID = %s AND EstadoWorkflow = %s",
            ("CERRADO", self._get_timestamp(), workflow_id, "EN_REVISION_FINANCIERA"),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("CARGO_WORKFLOW_CLOSE_UNEXPECTED_ROWCOUNT")
        return True

    def _cargo_scope_predicate(self, scope: list):
        """Scope obligatorio, correlacion por workflow y etiquetas de la misma unidad."""
        from .sql_base_repository import COLLECTION_TO_TABLE_MAP
        if not isinstance(scope, list):
            raise ValueError("CARGO_QUERY_SCOPE_REQUIRED")
        if not scope:
            return "1=0", []
        workflow_table = COLLECTION_TO_TABLE_MAP["workflow_inventarios"]
        clauses, params = [], []
        for server, labels in scope:
            if not isinstance(server, str) or not server or not isinstance(labels, tuple) or not labels:
                raise ValueError("CARGO_QUERY_SCOPE_INVALID")
            if any(not isinstance(label, str) or not label for label in labels):
                raise ValueError("CARGO_QUERY_SCOPE_INVALID")
            slots = ", ".join(["%s"] * len(labels))
            clauses.append(
                f"(LOWER(LTRIM(RTRIM(w.ServerID))) COLLATE Latin1_General_100_BIN2 = %s "
                f"AND LOWER(LTRIM(RTRIM(w.SucursalID))) COLLATE Latin1_General_100_BIN2 IN ({slots}) "
                f"AND LOWER(LTRIM(RTRIM(c.SucursalID))) COLLATE Latin1_General_100_BIN2 IN ({slots}))"
            )
            params.extend([server, *labels, *labels])
        return (
            f"EXISTS (SELECT 1 FROM {workflow_table} w WHERE w.WorkflowID = c.WorkflowID AND ("
            + " OR ".join(clauses) + "))", params
        )

    async def listar_con_filtros(
        self,
        estatus: Optional[str] = None,
        sucursal_id: Optional[str] = None,
        responsable_id: Optional[str] = None,
        workflow_id: Optional[str] = None,
        fecha_desde: Optional[datetime] = None,
        fecha_hasta: Optional[datetime] = None,
        skip: int = 0,
        limit: int = 50,
        *, scope: list
    ) -> Dict:
        """Lista cargos con filtros opcionales."""
        predicate, params = self._cargo_scope_predicate(scope)
        conditions = [predicate]

        if estatus:
            conditions.append("c.EstatusCargo = %s")
            params.append(estatus)
        if sucursal_id:
            conditions.append("c.SucursalID = %s")
            params.append(sucursal_id)
        if responsable_id:
            conditions.append("c.ResponsableID = %s")
            params.append(responsable_id)
        if workflow_id:
            conditions.append("c.WorkflowID = %s")
            params.append(workflow_id)
        if fecha_desde:
            conditions.append("c.FechaPropuesta >= %s")
            params.append(fecha_desde)
        if fecha_hasta:
            conditions.append("c.FechaPropuesta <= %s")
            params.append(fecha_hasta)

        where_clause = " AND ".join(conditions) if conditions else "1=1"

        # Count query
        count_sql = f"""SELECT COUNT(*) as total,
            ISNULL(SUM(c.MontoPropuesto), 0) as monto_total_propuesto,
            ISNULL(SUM(c.MontoFinal), 0) as monto_total_aplicado
            FROM {self.table_name} c WHERE {where_clause}"""

        # Data query con paginación
        data_sql = self._select_cargo_con_historial() + f"""
            WHERE {where_clause}
            ORDER BY c.FechaPropuesta DESC, c.CargoID DESC
            OFFSET {skip} ROWS FETCH NEXT {limit} ROWS ONLY
        """

        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)

            # Obtener total
            cursor.execute(count_sql, params)
            totals = cursor.fetchone()

            # Obtener datos
            cursor.execute(data_sql, params)
            rows = cursor.fetchall()

            cursor.close()
            conn.close()

            items = [self._row_to_cargo_dict(row) for row in rows]
            return {"total": totals["total"], "items": items,
                    "monto_total_propuesto": float(totals["monto_total_propuesto"]),
                    "monto_total_aplicado": float(totals["monto_total_aplicado"])}

        except Exception as e:
            logger.error(f"[CARGOS_REPO] Error listar_con_filtros: {e}")
            raise

    async def contar_por_estatus(self, *, scope: list) -> Dict[str, int]:
        """Cuenta cargos agrupados por estatus."""
        predicate, params = self._cargo_scope_predicate(scope)
        sql = f"""
            SELECT EstatusCargo, COUNT(*) as count
            FROM {self.table_name} c
            WHERE c.EstatusCargo IS NOT NULL AND {predicate}
            GROUP BY EstatusCargo
        """

        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            cursor.close()
            conn.close()

            return {row["EstatusCargo"]: row["count"] for row in rows if row["EstatusCargo"]}

        except Exception as e:
            logger.error(f"[CARGOS_REPO] Error contar_por_estatus: {e}")
            raise

    async def obtener_metricas(self, *, scope: list) -> Dict:
        """Obtiene métricas agregadas de cargos."""
        predicate, params = self._cargo_scope_predicate(scope)
        sql = f"""
            SELECT
                COUNT(*) as total_cargos,
                ISNULL(SUM(MontoPropuesto), 0) as monto_total_propuesto,
                ISNULL(SUM(MontoFinal), 0) as monto_total_aplicado,
                ISNULL(SUM(CASE WHEN EstatusCargo = 'REVERTIDO' THEN MontoFinal ELSE 0 END), 0) as monto_total_revertido
            FROM {self.table_name} c
            WHERE {predicate}
        """

        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, params)
            row = cursor.fetchone()
            cursor.close()
            conn.close()

            if row:
                return {
                    "total_cargos": row["total_cargos"] or 0,
                    "monto_total_propuesto": float(row["monto_total_propuesto"] or 0),
                    "monto_total_aplicado": float(row["monto_total_aplicado"] or 0),
                    "monto_total_revertido": float(row["monto_total_revertido"] or 0),
                }
            return {
                "total_cargos": 0,
                "monto_total_propuesto": 0,
                "monto_total_aplicado": 0,
                "monto_total_revertido": 0,
            }

        except Exception as e:
            logger.error(f"[CARGOS_REPO] Error obtener_metricas: {e}")
            raise

    async def obtener_monto_autorizado_total(self, *, scope: list) -> float:
        """Suma de montos de cargos en estado AUTORIZADO."""
        predicate, params = self._cargo_scope_predicate(scope)
        sql = f"""
            SELECT ISNULL(SUM(MontoPropuesto), 0) as total
            FROM {self.table_name} c
            WHERE c.EstatusCargo = 'AUTORIZADO' AND {predicate}
        """

        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, params)
            row = cursor.fetchone()
            cursor.close()
            conn.close()

            return float(row["total"]) if row else 0.0

        except Exception as e:
            logger.error(f"[CARGOS_REPO] Error obtener_monto_autorizado_total: {e}")
            raise

    def _row_to_cargo_dict(self, row: Dict) -> Optional[Dict]:
        """
        Convierte una fila SQL a formato compatible con la API.
        Mapea campos SQL → formato MongoDB/API legacy.
        """
        if not row:
            return None

        return {
            "id": row.get("CargoID"),
            "responsabilidad_id": row.get("ResponsabilidadID"),
            "workflow_id": row.get("WorkflowID"),
            "sucursal_id": row.get("SucursalID"),
            "responsable_id": row.get("ResponsableID"),
            "responsable_nombre": row.get("ResponsableNombre"),
            "_monto_propuesto_sql": row.get("MontoPropuesto"),
            "_monto_final_sql": row.get("MontoFinal"),
            "monto_responsabilidad": float(row.get("MontoPropuesto") or 0),
            "monto_aplicado": float(row.get("MontoFinal") or 0),
            "monto_revertido": float(row.get("MontoFinal") or 0) if str(row.get("EstatusCargo") or "").upper() == "REVERTIDO" else 0.0,
            "estatus_cargo": row.get("EstatusCargo"),
            "origen": "RESPONSABILIDAD_ECONOMICA",
            "fecha_propuesta": row.get("FechaPropuesta").isoformat() if row.get("FechaPropuesta") else None,
            "fecha_autorizacion": row["FechaAutorizacionHistorial"].isoformat() if row.get("FechaAutorizacionHistorial") else None,
            "fecha_aplicacion": row["FechaAplicacionHistorial"].isoformat() if row.get("FechaAplicacionHistorial") else None,
            "fecha_reversa": row.get("FechaRechazo").isoformat() if row.get("FechaRechazo") else None,
            "propuesto_por": row.get("CreadorHistorial") or "",
            "autorizado_por": row.get("AutorizadorHistorial") or None,
            "aplicado_por": row.get("AplicadorHistorial") or None,
            "revertido_por": row.get("RechazadoPorID"),
            "comentarios": row.get("Comentarios"),
            "motivo_rechazo": row.get("MotivoRechazo"),
            "fecha_creacion": row.get("FechaPropuesta").isoformat() if row.get("FechaPropuesta") else None,
            "fecha_actualizacion": row.get("FechaPropuesta").isoformat() if row.get("FechaPropuesta") else None,
        }

    # Métodos de compatibilidad para código legacy
    def _serialize_id(self, doc: Optional[Dict]) -> Optional[Dict]:
        """Compatibilidad - No necesario en SQL."""
        return doc


class CargosLogRepository(SQLBaseRepository):
    """
    Repository para la tabla Operativo_HistorialCargos (auditoría).
    Reemplaza acceso MongoDB por SQL Server EDARSAHUB.
    """

    def __init__(self, db=None):
        """
        Inicializa el repository SQL.

        Args:
            db: IGNORADO - Solo para compatibilidad. Todo va a SQL.
        """
        super().__init__("cargos_economicos_log")
        logger.info(f"[CARGOS_LOG_REPO] Inicializado con SQL → {self.table_name}")

    def _ensure_indexes(self):
        """
        DEPRECATED: Índices manejados por DDL de SQL Server.
        Método vacío para compatibilidad.
        """
        pass

    def _insertar_log(
        self,
        cursor,
        cargo_id: str,
        accion: str,
        estatus_anterior: str,
        estatus_nuevo: str,
        usuario_id: str,
        comentario: str,
        monto_al_momento: float,
        usuario_rol: Optional[str] = None,
        motivo_codigo: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> str:
        """Inserta auditoria usando el cursor del llamador; no hace commit."""
        log_id = str(uuid.uuid4()).upper()
        now = datetime.now(timezone.utc)

        # Construir detalle JSON con info adicional
        detalle_info = {
            "monto_al_momento": monto_al_momento,
            "usuario_rol": usuario_rol,
            "motivo_codigo": motivo_codigo,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "comentario": comentario,
        }
        import json
        detalle_str = json.dumps(detalle_info, ensure_ascii=False)

        sql = f"""
            INSERT INTO {self.table_name}
            (HistorialID, CargoID, Accion, UsuarioID, UsuarioNombre, Detalle, EstadoAnterior, EstadoNuevo, Fecha)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """

        params = (
            log_id,
            cargo_id,
            accion,
            usuario_id,
            usuario_rol or "",
            detalle_str,
            estatus_anterior,
            estatus_nuevo,
            now,
        )
        cursor.execute(sql, params)
        if cursor.rowcount != 1:
            raise RuntimeError("CARGO_AUDIT_UNEXPECTED_ROWCOUNT")
        return log_id

    async def registrar_log(
        self,
        cargo_id: str,
        accion: str,
        estatus_anterior: str,
        estatus_nuevo: str,
        usuario_id: str,
        comentario: str,
        monto_al_momento: float,
        usuario_rol: Optional[str] = None,
        motivo_codigo: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> str:
        """Registro independiente para llamadores sin una transaccion de transicion."""
        conn = self._get_connection()
        cursor = None
        try:
            cursor = conn.cursor()
            log_id = self._insertar_log(
                cursor, cargo_id=cargo_id, accion=accion,
                estatus_anterior=estatus_anterior, estatus_nuevo=estatus_nuevo,
                usuario_id=usuario_id, comentario=comentario,
                monto_al_momento=monto_al_momento, usuario_rol=usuario_rol,
                motivo_codigo=motivo_codigo, ip_address=ip_address, user_agent=user_agent,
            )
            conn.commit()
            return log_id
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()

    async def get_by_cargo(self, cargo_id: str, limit: int = 100) -> List[Dict]:
        """Obtiene el historial de logs de un cargo."""
        sql = f"""
            SELECT TOP {limit} * FROM {self.table_name}
            WHERE CargoID = %s
            ORDER BY Fecha DESC
        """

        conn = None
        cursor = None
        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, (cargo_id,))
            rows = cursor.fetchall()
            return [self._row_to_log_dict(row) for row in rows]
        except Exception as e:
            logger.error(f"[CARGOS_LOG_REPO] Error get_by_cargo: {e}")
            return []
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                if conn is not None:
                    conn.close()

    async def get_ultimos_logs(self, limit: int = 50) -> List[Dict]:
        """Obtiene los últimos logs del sistema."""
        sql = f"""
            SELECT TOP {limit} * FROM {self.table_name}
            ORDER BY Fecha DESC
        """

        conn = None
        cursor = None
        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql)
            rows = cursor.fetchall()
            return [self._row_to_log_dict(row) for row in rows]
        except Exception as e:
            logger.error(f"[CARGOS_LOG_REPO] Error get_ultimos_logs: {e}")
            return []
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                if conn is not None:
                    conn.close()

    async def contar_acciones_por_usuario(self, usuario_id: str) -> Dict[str, int]:
        """Cuenta las acciones realizadas por un usuario."""
        sql = f"""
            SELECT Accion, COUNT(*) as count
            FROM {self.table_name}
            WHERE UsuarioID = %s
            GROUP BY Accion
        """

        conn = None
        cursor = None
        try:
            conn = self._get_connection()
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, (usuario_id,))
            rows = cursor.fetchall()
            return {row["Accion"]: row["count"] for row in rows if row.get("Accion")}
        except Exception as e:
            logger.error(f"[CARGOS_LOG_REPO] Error contar_acciones_por_usuario: {e}")
            return {}
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                if conn is not None:
                    conn.close()

    def _row_to_log_dict(self, row: Dict) -> Optional[Dict]:
        """
        Convierte una fila SQL a formato compatible con la API.
        """
        if not row:
            return None

        # Parsear detalle JSON si existe
        detalle = row.get("Detalle", "{}")
        import json
        try:
            detalle_dict = json.loads(detalle) if detalle else {}
        except Exception:
            detalle_dict = {"raw": detalle}

        return {
            "id": row.get("HistorialID"),
            "cargo_id": row.get("CargoID"),
            "accion": row.get("Accion"),
            "estatus_anterior": row.get("EstadoAnterior"),
            "estatus_nuevo": row.get("EstadoNuevo"),
            "usuario_id": row.get("UsuarioID"),
            "usuario_rol": row.get("UsuarioNombre"),
            "comentario": detalle_dict.get("comentario", ""),
            "motivo_codigo": detalle_dict.get("motivo_codigo"),
            "monto_al_momento": detalle_dict.get("monto_al_momento", 0),
            "fecha": row.get("Fecha").isoformat() if row.get("Fecha") else None,
            "ip_address": detalle_dict.get("ip_address"),
            "user_agent": detalle_dict.get("user_agent"),
        }

    # Métodos de compatibilidad para código legacy
    def _serialize_id(self, doc: Optional[Dict]) -> Optional[Dict]:
        """Compatibilidad - No necesario en SQL."""
        return doc
