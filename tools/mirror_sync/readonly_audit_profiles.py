"""Preapproved READ_ONLY_SQL audit profiles for Universal Worker.

Profiles keep SQL out of worker queue payloads. Jobs reference only a stable
profile name; the dispatcher materializes the allow-listed SELECT statements.
"""

from __future__ import annotations

from typing import Any, Dict, List


CHAPUR_CONNECTION_DISCOVERY_V1 = "chapur_connection_discovery_v1"
CHAPUR_NORTE_OPERATIONAL_VISIBILITY_V1 = "chapur_norte_operational_visibility_v1"
API_FACTORY_PERSISTENCE_STATE_V1 = "api_factory_persistence_state_v1"
CHAPUR_EXTERNAL_INTEGRATION_READINESS_V1 = "chapur_external_integration_readiness_v1"
SQL_RUNTIME_PRINCIPAL_PERMISSIONS_V1 = "sql_runtime_principal_permissions_v1"
WORKER_OPERATIONS_SQL_STATE_V1 = "worker_operations_sql_state_v1"
WORKER_CONSOLE_ENTERPRISE_MENU_V1 = "worker_console_enterprise_menu_v1"
COMERCIAL_KPI_CATALOG_STATE_V1 = "comercial_kpi_catalog_state_v1"
COMERCIAL_KPI_INTRADAY_PARITY_V1 = "COMERCIAL_KPI_INTRADAY_PARITY_V1"
COMERCIAL_KPI_COMPARATIVOS_V1 = "COMERCIAL_KPI_COMPARATIVOS_V1"
COMERCIAL_SR_OPEN_TRACE_V1 = "COMERCIAL_SR_OPEN_TRACE_V1"
COMERCIAL_SR_TICKET_TRACE_V1 = "COMERCIAL_SR_TICKET_TRACE_V1"
RH_WHATSAPP_OTP_SCHEMA_METADATA_V1 = "RH_WHATSAPP_OTP_SCHEMA_METADATA_V1"
COMPRAS_CANONICAL_SCHEMA_METADATA = "COMPRAS_CANONICAL_SCHEMA_METADATA"

SEC_RBAC_REMOTE_ACCESS_MIGRATION_STATE_V1 = "sec_rbac_remote_access_migration_state_v1"
CATALOGO_AMPLIADO_NESTOR_MENU_V1 = "catalogo_ampliado_nestor_menu_v1"

_ALLOWED = {
    SEC_RBAC_REMOTE_ACCESS_MIGRATION_STATE_V1,
    CATALOGO_AMPLIADO_NESTOR_MENU_V1,
    CHAPUR_CONNECTION_DISCOVERY_V1,
    RH_WHATSAPP_OTP_SCHEMA_METADATA_V1,
    COMPRAS_CANONICAL_SCHEMA_METADATA,
    CHAPUR_NORTE_OPERATIONAL_VISIBILITY_V1,
    API_FACTORY_PERSISTENCE_STATE_V1,
    CHAPUR_EXTERNAL_INTEGRATION_READINESS_V1,
    SQL_RUNTIME_PRINCIPAL_PERMISSIONS_V1,
    WORKER_OPERATIONS_SQL_STATE_V1,
    WORKER_CONSOLE_ENTERPRISE_MENU_V1,
    COMERCIAL_KPI_CATALOG_STATE_V1,
    COMERCIAL_KPI_INTRADAY_PARITY_V1,
    COMERCIAL_KPI_COMPARATIVOS_V1,
    COMERCIAL_SR_TICKET_TRACE_V1,
    COMERCIAL_SR_OPEN_TRACE_V1,
}


def is_allowed_readonly_audit_profile(value: str) -> bool:
    return str(value or "").strip() in _ALLOWED


def build_readonly_audit_checks(profile: str) -> List[Dict[str, Any]]:
    name = str(profile or "").strip()
    if name == CATALOGO_AMPLIADO_NESTOR_MENU_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 50,
                "queries": [
                    {"name": "nestor_menu_sql_identity", "sql": "SELECT @@SERVERNAME AS server_name,DB_NAME() AS db_name,SUSER_SNAME() AS login_name,USER_NAME() AS db_user"},
                    {"name": "catalogos_module_status", "sql": "SELECT ModuloID,Codigo,Nombre,Orden,Activo FROM dbo.Sistema_Modulos WHERE Codigo='CATALOGOS'"},
                    {"name": "nestor_menu_row", "sql": "SELECT mm.MenuID,mm.ModuloID,m.Codigo AS modulo_codigo,mm.MenuPadreID,mm.Codigo,mm.Nombre,mm.Icono,mm.Ruta,mm.Orden,mm.RequierePermiso,mm.Activo FROM dbo.Sistema_ModulosMenus mm JOIN dbo.Sistema_Modulos m ON m.ModuloID=mm.ModuloID WHERE mm.Codigo='gobierno.catalogo_ampliado' OR mm.Ruta='/catalogo-ampliado' ORDER BY mm.MenuID"},
                ],
            }
        ]
    if name == SEC_RBAC_REMOTE_ACCESS_MIGRATION_STATE_V1:
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "max_rows": 150,
            "queries": [
                {"name": "sec_rbac_remote_migration_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user"},
                {"name": "sec_rbac_remote_tables", "sql": "SELECT s.name AS schema_name,t.name AS table_name,t.type_desc FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name='dbo' AND t.name IN ('Usuario_Modulos','Usuario_Acciones','Usuario_PermisosRolModulo') ORDER BY t.name"},
                {"name": "sec_rbac_remote_columns", "sql": "SELECT t.name AS table_name,c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,dc.definition AS default_definition FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id LEFT JOIN sys.default_constraints dc ON dc.object_id=c.default_object_id WHERE s.name='dbo' AND t.name IN ('Usuario_Modulos','Usuario_Acciones','Usuario_PermisosRolModulo') ORDER BY t.name,c.column_id"},
                {"name": "sec_rbac_remote_keys", "sql": "SELECT t.name AS table_name,i.name AS index_name,i.is_unique,i.is_primary_key,i.has_filter,c.name AS column_name,ic.key_ordinal FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.indexes i ON i.object_id=t.object_id JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=ic.column_id WHERE s.name='dbo' AND t.name IN ('Usuario_Modulos','Usuario_Acciones','Usuario_PermisosRolModulo') AND i.is_unique=1 AND ic.key_ordinal>0 ORDER BY t.name,i.name,ic.key_ordinal"},
                {"name": "sec_rbac_remote_foreign_keys", "sql": "SELECT parent_table.name AS parent_table,fk.name AS foreign_key_name,ref_table.name AS referenced_table,c_parent.name AS parent_column,c_ref.name AS referenced_column,fk.is_disabled,fk.is_not_trusted FROM sys.foreign_keys fk JOIN sys.tables parent_table ON parent_table.object_id=fk.parent_object_id JOIN sys.tables ref_table ON ref_table.object_id=fk.referenced_object_id JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id JOIN sys.columns c_parent ON c_parent.object_id=fkc.parent_object_id AND c_parent.column_id=fkc.parent_column_id JOIN sys.columns c_ref ON c_ref.object_id=fkc.referenced_object_id AND c_ref.column_id=fkc.referenced_column_id WHERE parent_table.name IN ('Usuario_Modulos','Usuario_Acciones','Usuario_PermisosRolModulo') OR ref_table.name IN ('Usuario_Modulos','Usuario_Acciones','Usuario_PermisosRolModulo') ORDER BY parent_table.name,fk.name,fkc.constraint_column_id"},
                {"name": "sec_rbac_remote_existing_module", "sql": "SELECT ModuloID,CodigoModulo,NombreModulo,TipoModulo,ModuloPadreID,Activo,EsVisibleMenu,Ruta,Icono,OrdenMenu FROM dbo.Usuario_Modulos WHERE UPPER(CodigoModulo)='ACCESO_REMOTO' ORDER BY ModuloID"},
                {"name": "sec_rbac_remote_reusable_actions", "sql": "SELECT AccionID,CodigoAccion,NombreAccion,Activo FROM dbo.Usuario_Acciones WHERE UPPER(CodigoAccion) IN ('VER','EJECUTAR','AUTORIZAR','CONFIGURAR','GESTIONAR') ORDER BY CodigoAccion,AccionID"},
                {"name": "sec_rbac_remote_existing_grants_aggregate", "sql": "SELECT COUNT_BIG(*) AS permission_row_count,COALESCE(SUM(CASE WHEN ISNULL(Activo,1)=1 AND ISNULL(Permitido,0)=1 THEN 1 ELSE 0 END),0) AS active_allowed_count FROM dbo.Usuario_PermisosRolModulo prm JOIN dbo.Usuario_Modulos m ON m.ModuloID=prm.ModuloID WHERE UPPER(m.CodigoModulo)='ACCESO_REMOTO'"},
            ],
        }]
    if name == COMPRAS_CANONICAL_SCHEMA_METADATA:
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "max_rows": 200,
            "queries": [
            {
                        "name": "compras_identity",
                        "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user, HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata"
            },
            {
                        "name": "compras_object_visibility",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT 'dbo' AS schema_name, table_name, object_id, CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status, HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','VIEW DEFINITION') AS can_view_object_metadata, HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(table_name),'OBJECT','SELECT') AS can_select_object, COUNT(*) OVER() AS total_rows FROM target_tables ORDER BY table_name"
            },
            {
                        "name": "compras_columns",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, c.column_id, c.name AS column_name, ty.name AS type_name, c.max_length, c.precision, c.scale, c.is_nullable, c.is_identity, c.is_computed, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id ORDER BY t.table_name, c.column_id"
            },
            {
                        "name": "compras_key_constraints",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, kc.name AS constraint_name, kc.type_desc, kc.is_system_named, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.key_constraints kc ON kc.parent_object_id=t.object_id ORDER BY t.table_name, kc.name"
            },
            {
                        "name": "compras_foreign_keys",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, fk.name AS foreign_key_name, pc.name AS parent_column, rt.name AS referenced_table, rc.name AS referenced_column, fk.is_disabled, fk.is_not_trusted, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id JOIN sys.columns pc ON pc.object_id=t.object_id AND pc.column_id=fkc.parent_column_id JOIN sys.tables rt ON rt.object_id=fkc.referenced_object_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fkc.referenced_column_id ORDER BY t.table_name, fk.name, fkc.constraint_column_id"
            },
            {
                        "name": "compras_indexes",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, i.name AS index_name, i.type_desc, i.is_unique, i.is_primary_key, i.is_unique_constraint, i.is_disabled, ic.key_ordinal, ic.is_included_column, c.name AS column_name, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.indexes i ON i.object_id=t.object_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE i.index_id > 0 ORDER BY t.table_name, i.index_id, ic.key_ordinal"
            },
            {
                        "name": "compras_checks_and_defaults",
                        "sql": "WITH target_tables AS (SELECT expected.table_name, t.object_id FROM (VALUES ('Compras_Ordenes'),('Compras_OrdenesDetalle'),('Compras_Pedidos'),('Compras_PedidosDetalle'),('Compras_Recepciones'),('Compras_RecepcionesDetalle'),('Compras_Requisiciones_Sync'),('Compras_Inventarios_Fisicos_Detalle_Sync'),('Inventario_Almacenes'),('Inventario_Existencias'),('Inventario_Movimientos'),('Inventario_MovimientosDetalle'),('Proveedor_Catalogo'),('Operaciones_Tablaje_Ordenes'),('Operaciones_Tablaje_OrdenesDetalle'),('Operaciones_Tablaje_PlantillasDetalle'),('Tablajeria_LonjasDisponibles'),('Tablajeria_LotesProveedorRendimiento'),('Tablajeria_NotificacionesLote'),('Tablajeria_ReclamosProveedor'),('Tablajeria_ReportesLote'),('Unidades_Negocio')) AS expected(table_name) LEFT JOIN sys.schemas s ON s.name='dbo' LEFT JOIN sys.tables t ON t.schema_id=s.schema_id AND t.name=expected.table_name) SELECT t.table_name, 'CHECK' AS constraint_kind, cc.name AS constraint_name, cc.is_disabled, cc.is_not_trusted, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.check_constraints cc ON cc.parent_object_id=t.object_id UNION ALL SELECT t.table_name, 'DEFAULT' AS constraint_kind, dc.name AS constraint_name, CAST(0 AS bit) AS is_disabled, CAST(0 AS bit) AS is_not_trusted, COUNT(*) OVER() AS total_rows FROM target_tables t JOIN sys.default_constraints dc ON dc.parent_object_id=t.object_id ORDER BY table_name, constraint_kind, constraint_name"
            }
],
        }]
    if name == RH_WHATSAPP_OTP_SCHEMA_METADATA_V1:
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "max_rows": 200,
            "queries": [
                {"name": "rh_otp_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,OBJECT_ID('dbo.RH_WhatsApp_OTP_Challenges','U') AS otp_object_id"},
                {"name": "rh_otp_tables", "sql": "SELECT s.name AS schema_name,t.name AS table_name,t.object_id FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges'"},
                {"name": "rh_otp_columns", "sql": "SELECT c.column_id,c.name AS column_name,ty.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,c.is_computed FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY c.column_id"},
                {"name": "rh_otp_indexes", "sql": "SELECT i.name AS index_name,i.is_unique,i.is_primary_key,i.is_unique_constraint,i.type_desc,ic.key_ordinal,ic.is_included_column,c.name AS column_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.indexes i ON i.object_id=t.object_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY i.index_id,ic.key_ordinal"},
                {"name": "rh_otp_fks", "sql": "SELECT fk.name AS foreign_key_name,pc.name AS parent_column,rt.name AS referenced_table,rc.name AS referenced_column,fk.is_disabled,fk.is_not_trusted FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.foreign_keys fk ON fk.parent_object_id=t.object_id JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id JOIN sys.columns pc ON pc.object_id=t.object_id AND pc.column_id=fkc.parent_column_id JOIN sys.tables rt ON rt.object_id=fkc.referenced_object_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fkc.referenced_column_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY fk.name,fkc.constraint_column_id"},
                {"name": "rh_otp_checks", "sql": "SELECT cc.name AS check_name,cc.is_disabled,cc.is_not_trusted,cc.parent_column_id FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.check_constraints cc ON cc.parent_object_id=t.object_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY cc.name"},
                {"name": "rh_otp_defaults", "sql": "SELECT dc.name AS default_name,c.name AS column_name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.default_constraints dc ON dc.parent_object_id=t.object_id JOIN sys.columns c ON c.object_id=t.object_id AND c.column_id=dc.parent_column_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY dc.name"},
                {"name": "rh_otp_triggers", "sql": "SELECT tr.name AS trigger_name,tr.is_disabled,tr.is_instead_of_trigger FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id JOIN sys.triggers tr ON tr.parent_id=t.object_id WHERE s.name='dbo' AND t.name='RH_WhatsApp_OTP_Challenges' ORDER BY tr.name"},
                {"name": "rh_otp_permissions", "sql": "SELECT USER_NAME() AS database_user,HAS_PERMS_BY_NAME('dbo.RH_WhatsApp_OTP_Challenges','OBJECT','SELECT') AS can_select,dp.permission_name,dp.state_desc FROM sys.database_permissions dp WHERE dp.major_id=OBJECT_ID('dbo.RH_WhatsApp_OTP_Challenges','U') AND dp.class_desc='OBJECT_OR_COLUMN'"},
            ],
        }]
    if name == COMERCIAL_KPI_COMPARATIVOS_V1:
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "max_rows": 100,
            "queries": [
                {"name": "comparativos_identity", "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user"},
                {"name": "comparativos_cortes", "sql": """WITH latest AS (
 SELECT u.id,u.codigo,a.fecha_operacion,a.snapshot_timestamp,a.total_estimado_dia,a.ventas_abiertas,a.ventas_cerradas_dia,
 COUNT_BIG(*) OVER(PARTITION BY u.id,a.fecha_operacion) AS copias,
 ROW_NUMBER() OVER(PARTITION BY u.id ORDER BY a.fecha_operacion DESC,a.snapshot_timestamp DESC,a.fecha_ultima_actualizacion DESC) AS rn
 FROM dbo.Unidades_Negocio u LEFT JOIN dbo.Comercial_Ventas_Dia_Abiertas_v2 a ON a.unidad_negocio_id=u.codigo WHERE u.activo=1
), cortes AS (
 SELECT l.*,v.periodo,v.dia FROM latest l CROSS APPLY (VALUES
 ('actual',CAST(l.fecha_operacion AS date)),('anterior',DATEADD(day,-1,CAST(l.fecha_operacion AS date))),
 ('interanual',DATEADD(year,-1,CAST(l.fecha_operacion AS date)))) v(periodo,dia) WHERE rn=1
)
SELECT c.codigo,c.fecha_operacion,c.snapshot_timestamp,c.copias,c.total_estimado_dia,c.ventas_abiertas,c.ventas_cerradas_dia,
 c.periodo,c.dia,k.filas_base,k.cerrado,k.abierta,k.ventas_base,r.filas_runtime,r.ventas_runtime,
 CASE WHEN c.copias=1 AND c.total_estimado_dia=c.ventas_abiertas+c.ventas_cerradas_dia AND c.periodo<>'actual'
 AND k.filas_base=1 AND r.filas_runtime=1 AND k.cerrado=1 AND k.abierta=0 AND k.ventas_base=r.ventas_runtime
 THEN CAST(100.0*(c.total_estimado_dia-r.ventas_runtime)/NULLIF(r.ventas_runtime,0) AS decimal(19,4)) END AS variacion_parcial_vs_cierre_pct
FROM cortes c OUTER APPLY (
 SELECT COUNT_BIG(*) filas_base,MAX(CAST(b.es_corte_cerrado AS int)) cerrado,MAX(CAST(b.es_venta_abierta AS int)) abierta,SUM(b.ventas_total) ventas_base
 FROM dbo.Comercial_KPIs_Diarios_v2 b WHERE b.unidad_negocio_pk=c.id AND b.fecha_operacion=c.dia AND ISNULL(b.activo,1)=1 AND ISNULL(b.es_demo,0)=0
) k OUTER APPLY (
 SELECT COUNT_BIG(*) filas_runtime,SUM(d.ventas_total) ventas_runtime FROM dbo.vw_Comercial_KPIs_Diarios_v2_Runtime d
 WHERE d.unidad_negocio_pk=c.id AND d.fecha_operacion=c.dia
) r ORDER BY c.codigo,c.dia"""},
            ],
        }]
    if name == COMERCIAL_SR_TICKET_TRACE_V1:
        return [{
            "type": "sql_readonly_audit", "source": "EDARSAHUB", "max_rows": 100,
            "queries": [
                {"name": "sr_ticket_identity", "sql": "SELECT DB_NAME() AS db_name,SUSER_SNAME() AS login_name,USER_NAME() AS db_user"},
                {"name": "sr_ticket_dates", "sql": """WITH jornadas AS (
 SELECT u.codigo, a.fecha_operacion dia, a.snapshot_timestamp marca,
 a.tickets_cerrados_dia n, a.ventas_cerradas_dia monto,
 ROW_NUMBER() OVER(PARTITION BY u.id ORDER BY a.fecha_operacion DESC,a.snapshot_timestamp DESC,a.id DESC) rn
 FROM dbo.Unidades_Negocio u JOIN dbo.Comercial_Ventas_Dia_Abiertas_v2 a ON a.unidad_negocio_id=u.codigo
 WHERE u.activo=1 AND UPPER(u.system_type) LIKE '%SOFT%' AND a.tickets_cerrados_dia>0
), tickets AS (
 SELECT j.codigo,j.dia,j.marca,j.n,j.monto,d.id_transaccion,d.numero_ticket,
 MIN(d.ticket_fecha) apertura,MAX(d.ticket_fecha) ultima_apertura,
 MIN(d.ticket_fecha_cierre) cierre,MAX(d.ticket_fecha_cierre) ultimo_cierre,
 MIN(d.fecha_hora) primera_marca_detalle,MAX(d.fecha_hora) ultima_marca_detalle,
 MIN(d.ticket_total) total_min,MAX(d.ticket_total) total_max,SUM(d.importe_neto) neto_lineas,
 COUNT(d.numero_ticket) lineas
 FROM jornadas j LEFT JOIN dbo.Comercial_Inteligencia_VentasDetalleProducto d
 ON d.unidad_negocio_id=j.codigo AND d.fecha_operacion=j.dia AND ISNULL(d.activo,1)=1
 AND d.es_kpi_valido=1 AND ISNULL(d.cancelado_origen,0)=0
 WHERE j.rn<=7
 GROUP BY j.codigo,j.dia,j.marca,j.n,j.monto,d.id_transaccion,d.numero_ticket
)
SELECT TOP (100) t.*,hist.otras_jornadas,COUNT(*) OVER() AS total_rows
FROM tickets t OUTER APPLY (
 SELECT COUNT(DISTINCT f.fecha_operacion) otras_jornadas FROM dbo.Comercial_Inteligencia_VentasDetalleProducto f
 WHERE f.unidad_negocio_id=t.codigo AND f.id_transaccion=t.id_transaccion AND f.numero_ticket=t.numero_ticket
 AND f.fecha_operacion>=DATEADD(day,-7,t.dia) AND f.fecha_operacion<t.dia
 AND ISNULL(f.activo,1)=1 AND f.es_kpi_valido=1 AND ISNULL(f.cancelado_origen,0)=0
) hist ORDER BY t.dia DESC,t.n,t.codigo,t.numero_ticket,t.id_transaccion"""},
                {"name": "sr_ticket_date_fields", "sql": "SELECT name FROM sys.columns WHERE object_id=OBJECT_ID('dbo.Comercial_Inteligencia_VentasDetalleProducto') AND (name LIKE '%fecha%' OR name LIKE '%hora%' OR name LIKE '%corte%' OR name LIKE '%turno%' OR name LIKE '%comanda%') ORDER BY name"},
            ],
        }]
    if name == COMERCIAL_SR_OPEN_TRACE_V1:
        # Sólo referencias internas. El detalle de producto no acredita un corte por folio.
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "max_rows": 100,
            "queries": [
                {"name": "comercial_sr_trace_identity",
                 "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user"},
                {
                    "name": "comercial_sr_trace_scope",
                    "sql": (
                        "WITH ranked AS ( "
                        "SELECT a.unidad_negocio_id AS unidad,a.fecha_operacion AS dia,a.snapshot_timestamp AS marca, "
                        "a.tickets_abiertos,a.pax_abiertos,a.ventas_abiertas,a.tickets_cerrados_dia, "
                        "a.detalle_abiertas_json AS detalle, "
                        "DENSE_RANK() OVER(PARTITION BY a.unidad_negocio_id ORDER BY a.fecha_operacion DESC) AS jornada, "
                        "ROW_NUMBER() OVER(PARTITION BY a.unidad_negocio_id,a.fecha_operacion ORDER BY a.snapshot_timestamp DESC,a.id DESC) AS rn "
                        "FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 a "
                        "JOIN dbo.Unidades_Negocio u ON u.codigo=a.unidad_negocio_id AND u.activo=1 "
                        "WHERE UPPER(a.sistema_origen) LIKE '%SOFT%' "
                        "), muestra AS ( "
                        "SELECT * FROM ranked WHERE rn=1 AND jornada<=7 AND tickets_abiertos>0 "
                        ") "
                        "SELECT TOP (100) m.unidad,m.dia,m.marca,m.tickets_abiertos,m.pax_abiertos,m.ventas_abiertas, "
                        "m.tickets_cerrados_dia,ISJSON(m.detalle) AS json_valido, "
                        "k.filas_kpi,k.con_corte,k.tickets_kpi,k.ventas_kpi,COUNT(*) OVER() AS total_rows "
                        "FROM muestra m "
                        "OUTER APPLY ( "
                        "SELECT COUNT(*) AS filas_kpi,MAX(CAST(b.es_corte_cerrado AS int)) AS con_corte, "
                        "SUM(b.tickets_total) AS tickets_kpi,SUM(b.ventas_total) AS ventas_kpi "
                        "FROM dbo.Comercial_KPIs_Diarios_v2 b "
                        "JOIN dbo.Unidades_Negocio u ON u.id=b.unidad_negocio_pk "
                        "WHERE u.codigo=m.unidad AND b.fecha_operacion=m.dia "
                        "AND ISNULL(b.activo,1)=1 AND ISNULL(b.es_demo,0)=0 "
                        ") k ORDER BY m.dia DESC,m.unidad "
                    ),
                },
                {
                    "name": "comercial_sr_trace_open_days",
                    "sql": (
                        "WITH ranked AS ( "
                        "SELECT a.unidad_negocio_id AS unidad,a.fecha_operacion AS dia,a.snapshot_timestamp AS marca, "
                        "a.tickets_abiertos,a.pax_abiertos,a.ventas_abiertas,a.tickets_cerrados_dia, "
                        "a.detalle_abiertas_json AS detalle, "
                        "DENSE_RANK() OVER(PARTITION BY a.unidad_negocio_id ORDER BY a.fecha_operacion DESC) AS jornada, "
                        "ROW_NUMBER() OVER(PARTITION BY a.unidad_negocio_id,a.fecha_operacion ORDER BY a.snapshot_timestamp DESC,a.id DESC) AS rn "
                        "FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 a "
                        "JOIN dbo.Unidades_Negocio u ON u.codigo=a.unidad_negocio_id AND u.activo=1 "
                        "WHERE UPPER(a.sistema_origen) LIKE '%SOFT%' "
                        "), muestra AS ( "
                        "SELECT * FROM ranked WHERE rn=1 AND jornada<=7 AND tickets_abiertos>0 "
                        "), lineas AS ( "
                        "SELECT m.unidad,m.dia,m.marca,NULLIF(TRIM(j.origen),'') AS origen,NULLIF(TRIM(j.numero),'') AS numero, "
                        "TRY_CONVERT(datetime2,j.apertura,126) AS apertura,TRY_CONVERT(decimal(19,2),j.importe) AS importe, "
                        "TRY_CONVERT(int,j.personas) AS personas,j.estado "
                        "FROM muestra m CROSS APPLY OPENJSON(CASE WHEN ISJSON(m.detalle)=1 THEN m.detalle ELSE N'[]' END) "
                        "WITH (origen nvarchar(200) '$.folio_origen',numero nvarchar(200) '$.folio', "
                        "apertura nvarchar(64) '$.fecha_hora',importe nvarchar(50) '$.total_ticket', "
                        "personas nvarchar(30) '$.pax',estado nvarchar(24) '$.estado_ticket') j "
                        "), cuentas AS ( "
                        "SELECT unidad,dia,marca,origen,MAX(numero) AS numero,MIN(apertura) AS hora, "
                        "MAX(importe) AS monto,MAX(personas) AS pax, "
                        "MAX(CASE WHEN estado='ABIERTA' AND origen IS NOT NULL AND origen<>'0' AND apertura IS NOT NULL "
                        "AND importe IS NOT NULL AND personas IS NOT NULL THEN 0 ELSE 1 END) AS invalida, "
                        "COUNT(DISTINCT apertura)+COUNT(DISTINCT importe)+COUNT(DISTINCT personas)+COUNT(DISTINCT numero) AS firmas "
                        "FROM lineas GROUP BY unidad,dia,marca,origen "
                        "), cotejo AS ( "
                        "SELECT c.*,CASE WHEN c.invalida=1 OR c.firmas<>4 THEN 'AMBIGUA' "
                        "WHEN d.exacto=1 THEN 'ID_Y_HORA' WHEN d.posible=1 THEN 'SOLO_REFERENCIA' "
                        "ELSE 'SIN_COINCIDENCIA' END AS vinculo "
                        "FROM cuentas c OUTER APPLY ( "
                        "SELECT TOP (1) CASE WHEN d.id_transaccion=c.origen AND d.fecha_hora=c.hora THEN 1 ELSE 0 END AS exacto, "
                        "1 AS posible "
                        "FROM dbo.Comercial_Inteligencia_VentasDetalleProducto d "
                        "WHERE d.unidad_negocio_id=c.unidad AND d.fecha_operacion>=DATEADD(day,-1,c.dia) "
                        "AND d.fecha_operacion<DATEADD(day,3,c.dia) AND ISNULL(d.activo,1)=1 AND d.es_kpi_valido=1 "
                        "AND ISNULL(d.cancelado_origen,0)=0 AND UPPER(d.sistema_origen) LIKE '%SOFT%' "
                        "AND (d.id_transaccion=c.origen OR d.numero_ticket=c.origen OR (c.numero<>'0' AND d.numero_ticket=c.numero)) "
                        "ORDER BY exacto DESC) d "
                        ") "
                        "SELECT TOP (100) unidad,dia,marca,CAST(hora AS date) AS dia_apertura,vinculo,COUNT(*) AS grupos, "
                        "MIN(hora) AS primera_apertura,MAX(hora) AS ultima_apertura, "
                        "SUM(CASE WHEN vinculo<>'AMBIGUA' THEN monto END) AS bruto, "
                        "SUM(CASE WHEN vinculo<>'AMBIGUA' THEN pax END) AS personas,COUNT(*) OVER() AS total_rows "
                        "FROM cotejo GROUP BY unidad,dia,marca,CAST(hora AS date),vinculo ORDER BY dia DESC,unidad,dia_apertura,vinculo "
                    ),
                },
            ],
        }]

    if name == COMERCIAL_KPI_INTRADAY_PARITY_V1:
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "max_rows": 100,
            "queries": [
                {
                    "name": "comercial_intraday_identity",
                    "sql": (
                        "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,"
                        "USER_NAME() AS database_user,"
                        "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata"
                    ),
                },
                {
                    "name": "comercial_intraday_object_visibility",
                    "sql": (
                        "WITH targets AS ("
                        "SELECT v.object_name,o.object_id,o.type_desc FROM (VALUES "
                        "('Unidades_Negocio'),('Comercial_Ventas_Dia_Abiertas_v2'),"
                        "('Comercial_KPIs_Diarios_v2'),('vw_Comercial_KPIs_Diarios_v2_Runtime'),"
                        "('Comercial_SyncLog_v2'),('Sistema_HorariosServicioUnidad'),"
                        "('Comercial_Metricas_Canonicas'),('Comercial_Metricas_Sinonimos'),"
                        "('Finanzas_Presupuestos')) AS v(object_name) "
                        "LEFT JOIN sys.objects o ON o.name=v.object_name "
                        "AND o.schema_id=SCHEMA_ID('dbo') AND o.type IN ('U','V')) "
                        "SELECT 'dbo' AS schema_name,object_name,object_id,type_desc,"
                        "CASE WHEN object_id IS NULL THEN 'NOT_VISIBLE_OR_ABSENT' ELSE 'VISIBLE' END AS metadata_status,"
                        "HAS_PERMS_BY_NAME('dbo.'+QUOTENAME(object_name),'OBJECT','SELECT') AS can_select_object,"
                        "COUNT(*) OVER() AS total_rows FROM targets ORDER BY object_name"
                    ),
                },
                {
                    "name": "comercial_intraday_open_closed_parity",
                    "sql": (
                        "WITH unidades AS ("
                        "SELECT id AS unidad_negocio_pk,codigo AS unidad_negocio_id,system_type "
                        "FROM dbo.Unidades_Negocio WHERE activo=1"
                        "), abiertas_ranked AS ("
                        "SELECT a.unidad_negocio_id,CAST(a.fecha_operacion AS date) AS fecha_operacion,"
                        "a.snapshot_timestamp,a.fecha_ultima_actualizacion,a.ventas_abiertas,"
                        "a.tickets_abiertos,a.pax_abiertos,a.ventas_cerradas_dia,a.tickets_cerrados_dia,"
                        "a.pax_cerrados_dia,a.total_estimado_dia,a.propinas_abiertas,a.propinas_cerradas_dia,"
                        "a.propinas_total,a.sistema_origen,a.fuente_original,"
                        "COUNT(*) OVER(PARTITION BY a.unidad_negocio_id,CAST(a.fecha_operacion AS date)) AS abiertas_dup_rows,"
                        "ROW_NUMBER() OVER(PARTITION BY a.unidad_negocio_id ORDER BY a.fecha_operacion DESC,a.snapshot_timestamp DESC) AS rn "
                        "FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 a"
                        "), av AS ("
                        "SELECT * FROM abiertas_ranked WHERE rn=1"
                        "), kb AS ("
                        "SELECT k.unidad_negocio_pk,CAST(k.fecha_operacion AS date) AS fecha_operacion,"
                        "COUNT_BIG(*) AS base_rows,SUM(k.ventas_total) AS base_ventas,"
                        "SUM(k.propinas_total) AS base_propinas,SUM(k.tickets_total) AS base_tickets,"
                        "SUM(k.pax_total) AS base_pax,SUM(k.ventas_abiertas) AS base_ventas_abiertas,"
                        "SUM(k.ventas_cerradas) AS base_ventas_cerradas "
                        "FROM dbo.Comercial_KPIs_Diarios_v2 k "
                        "WHERE ISNULL(k.activo,1)=1 AND ISNULL(k.es_demo,0)=0 "
                        "GROUP BY k.unidad_negocio_pk,CAST(k.fecha_operacion AS date)"
                        "), rt AS ("
                        "SELECT r.unidad_negocio_pk,CAST(r.fecha_operacion AS date) AS fecha_operacion,"
                        "COUNT_BIG(*) AS runtime_rows,SUM(r.ventas_total) AS runtime_ventas,"
                        "SUM(r.propinas_total) AS runtime_propinas,SUM(r.tickets_total) AS runtime_tickets,"
                        "SUM(r.pax_total) AS runtime_pax "
                        "FROM dbo.vw_Comercial_KPIs_Diarios_v2_Runtime r "
                        "GROUP BY r.unidad_negocio_pk,CAST(r.fecha_operacion AS date)) "
                        "SELECT CONVERT(varchar(36),u.unidad_negocio_pk) AS unidad_pk,u.unidad_negocio_id,"
                        "u.system_type,av.fecha_operacion AS fecha_operativa_vigente,"
                        "av.snapshot_timestamp,av.fecha_ultima_actualizacion,av.abiertas_dup_rows,"
                        "av.ventas_abiertas,av.tickets_abiertos,av.pax_abiertos,"
                        "av.ventas_cerradas_dia,av.tickets_cerrados_dia,av.pax_cerrados_dia,"
                        "av.total_estimado_dia,av.propinas_total AS abiertas_propinas_total,"
                        "CASE WHEN (ISNULL(av.tickets_abiertos,0)+ISNULL(av.tickets_cerrados_dia,0))>0 "
                        "THEN CAST(av.total_estimado_dia AS decimal(18,4))/(ISNULL(av.tickets_abiertos,0)+ISNULL(av.tickets_cerrados_dia,0)) ELSE NULL END AS intraday_cheque_promedio,"
                        "CASE WHEN (ISNULL(av.pax_abiertos,0)+ISNULL(av.pax_cerrados_dia,0))>0 "
                        "THEN CAST(av.total_estimado_dia AS decimal(18,4))/(ISNULL(av.pax_abiertos,0)+ISNULL(av.pax_cerrados_dia,0)) ELSE NULL END AS intraday_consumo_promedio,"
                        "ISNULL(kb.base_rows,0) AS kpi_base_same_day_rows,kb.base_ventas AS kpi_base_ventas,"
                        "kb.base_tickets AS kpi_base_tickets,kb.base_pax AS kpi_base_pax,"
                        "ISNULL(rt.runtime_rows,0) AS runtime_same_day_rows,rt.runtime_ventas,"
                        "rt.runtime_tickets,rt.runtime_pax,"
                        "CASE WHEN rt.runtime_ventas IS NOT NULL AND av.total_estimado_dia IS NOT NULL "
                        "THEN rt.runtime_ventas-av.total_estimado_dia ELSE NULL END AS delta_runtime_vs_abiertas_ventas,"
                        "COUNT(*) OVER() AS total_rows "
                        "FROM unidades u "
                        "LEFT JOIN av ON av.unidad_negocio_id=u.unidad_negocio_id "
                        "LEFT JOIN kb ON kb.unidad_negocio_pk=u.unidad_negocio_pk AND kb.fecha_operacion=av.fecha_operacion "
                        "LEFT JOIN rt ON rt.unidad_negocio_pk=u.unidad_negocio_pk AND rt.fecha_operacion=av.fecha_operacion "
                        "ORDER BY u.unidad_negocio_id"
                    ),
                },
                {
                    "name": "comercial_intraday_turnos_and_freshness",
                    "sql": (
                        "WITH unidades AS ("
                        "SELECT id AS unidad_negocio_pk,codigo AS unidad_negocio_id,system_type "
                        "FROM dbo.Unidades_Negocio WHERE activo=1"
                        "), horarios AS ("
                        "SELECT unidad_negocio_id,COUNT(*) AS horarios_dias_activos,"
                        "MIN(hora_inicio_operativo) AS hora_inicio_min,MAX(hora_fin_operativo) AS hora_fin_max,"
                        "SUM(CASE WHEN cruza_medianoche=1 THEN 1 ELSE 0 END) AS dias_cruza_medianoche "
                        "FROM dbo.Sistema_HorariosServicioUnidad WHERE activo=1 GROUP BY unidad_negocio_id"
                        "), abiertas AS ("
                        "SELECT a.unidad_negocio_id,CAST(a.fecha_operacion AS date) AS fecha_operativa_vigente,"
                        "a.snapshot_timestamp,a.fecha_ultima_actualizacion,"
                        "ROW_NUMBER() OVER(PARTITION BY a.unidad_negocio_id ORDER BY a.fecha_operacion DESC,a.snapshot_timestamp DESC) AS rn "
                        "FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 a"
                        "), sync_ranked AS ("
                        "SELECT s.unidad_negocio_id,s.run_type,s.run_timestamp,s.status,s.error_code,"
                        "ROW_NUMBER() OVER(PARTITION BY s.unidad_negocio_id,s.run_type ORDER BY s.run_timestamp DESC) AS rn "
                        "FROM dbo.Comercial_SyncLog_v2 s WHERE s.run_type IN ('VENTAS_DIA','INCREMENTAL')"
                        ") "
                        "SELECT CONVERT(varchar(36),u.unidad_negocio_pk) AS unidad_pk,u.unidad_negocio_id,u.system_type,"
                        "ISNULL(h.horarios_dias_activos,0) AS horarios_dias_activos,h.hora_inicio_min,h.hora_fin_max,"
                        "ISNULL(h.dias_cruza_medianoche,0) AS dias_cruza_medianoche,"
                        "av.fecha_operativa_vigente,av.snapshot_timestamp,av.fecha_ultima_actualizacion,"
                        "sv.run_timestamp AS last_sync_ventas_dia_ts,sv.status AS last_sync_ventas_dia_status,sv.error_code AS last_sync_ventas_dia_error,"
                        "si.run_timestamp AS last_sync_incremental_ts,si.status AS last_sync_incremental_status,si.error_code AS last_sync_incremental_error,"
                        "COUNT(*) OVER() AS total_rows "
                        "FROM unidades u "
                        "LEFT JOIN horarios h ON h.unidad_negocio_id=u.unidad_negocio_id "
                        "LEFT JOIN abiertas av ON av.unidad_negocio_id=u.unidad_negocio_id AND av.rn=1 "
                        "LEFT JOIN sync_ranked sv ON sv.unidad_negocio_id=CONVERT(varchar(36),u.unidad_negocio_pk) AND sv.run_type='VENTAS_DIA' AND sv.rn=1 "
                        "LEFT JOIN sync_ranked si ON si.unidad_negocio_id=CONVERT(varchar(36),u.unidad_negocio_pk) AND si.run_type='INCREMENTAL' AND si.rn=1 "
                        "ORDER BY u.unidad_negocio_id"
                    ),
                },
                {
                    "name": "comercial_intraday_closed_and_projection_parity",
                    "sql": (
                        "WITH u AS ("
                        "SELECT id AS pk,codigo AS cid,system_type FROM dbo.Unidades_Negocio WHERE activo=1"
                        "), vig AS ("
                        "SELECT u.pk,u.cid,u.system_type,MAX(CAST(a.fecha_operacion AS date)) AS fv "
                        "FROM u LEFT JOIN dbo.Comercial_Ventas_Dia_Abiertas_v2 a ON a.unidad_negocio_id=u.cid "
                        "GROUP BY u.pk,u.cid,u.system_type"
                        "), win AS ("
                        "SELECT pk,cid,system_type,fv,DATEFROMPARTS(YEAR(fv),MONTH(fv),1) AS m0,DAY(EOMONTH(fv)) AS dm "
                        "FROM vig WHERE fv IS NOT NULL"
                        "), mb AS ("
                        "SELECT w.pk,COUNT_BIG(*) AS rows_c,COUNT(DISTINCT CAST(k.fecha_operacion AS date)) AS days_c,"
                        "SUM(k.ventas_total) AS v_tot,SUM(k.tickets_total) AS t_tot,SUM(k.pax_total) AS p_tot "
                        "FROM win w JOIN dbo.Comercial_KPIs_Diarios_v2 k ON k.unidad_negocio_pk=w.pk "
                        "AND k.fecha_operacion>=w.m0 AND k.fecha_operacion<w.fv "
                        "AND ISNULL(k.activo,1)=1 AND ISNULL(k.es_demo,0)=0 GROUP BY w.pk"
                        "), mr AS ("
                        "SELECT w.pk,COUNT_BIG(*) AS rows_c,COUNT(DISTINCT CAST(r.fecha_operacion AS date)) AS days_c,"
                        "SUM(r.ventas_total) AS v_tot,SUM(r.tickets_total) AS t_tot,SUM(r.pax_total) AS p_tot "
                        "FROM win w JOIN dbo.vw_Comercial_KPIs_Diarios_v2_Runtime r ON r.unidad_negocio_pk=w.pk "
                        "AND r.fecha_operacion>=w.m0 AND r.fecha_operacion<w.fv GROUP BY w.pk"
                        "), wh AS ("
                        "SELECT w.pk,COUNT(DISTINCT CAST(r.fecha_operacion AS date)) AS wd_days,"
                        "AVG(CAST(r.ventas_total AS decimal(18,4))) AS wd_avg "
                        "FROM win w JOIN dbo.vw_Comercial_KPIs_Diarios_v2_Runtime r ON r.unidad_negocio_pk=w.pk "
                        "AND r.fecha_operacion>=DATEADD(day,-56,w.fv) AND r.fecha_operacion<w.fv "
                        "AND DATEDIFF(day,CAST(r.fecha_operacion AS date),w.fv)%7=0 GROUP BY w.pk"
                        "), pr AS ("
                        "SELECT w.pk,COUNT_BIG(*) AS pr_rows,SUM(p.Monto_Presupuestado) AS pr_tot "
                        "FROM win w JOIN dbo.Finanzas_Presupuestos p ON p.UnidadNegocioID=w.pk "
                        "AND p.Anio=YEAR(w.fv) AND p.Mes=MONTH(w.fv) AND ISNULL(p.Activo,1)=1 GROUP BY w.pk) "
                        "SELECT CONVERT(varchar(36),w.pk) AS unidad_pk,w.cid AS unidad_negocio_id,w.system_type,"
                        "w.fv AS fecha_vigente,w.m0 AS mes_inicio,w.dm AS dias_mes,"
                        "ISNULL(mb.rows_c,0) AS mtd_closed_base_rows,ISNULL(mb.days_c,0) AS mtd_closed_base_days,"
                        "mb.v_tot AS mtd_closed_base_ventas,mb.t_tot AS mtd_closed_base_tickets,mb.p_tot AS mtd_closed_base_pax,"
                        "ISNULL(mr.rows_c,0) AS mtd_closed_runtime_rows,ISNULL(mr.days_c,0) AS mtd_closed_runtime_days,"
                        "mr.v_tot AS mtd_closed_runtime_ventas,mr.t_tot AS mtd_closed_runtime_tickets,mr.p_tot AS mtd_closed_runtime_pax,"
                        "CASE WHEN ISNULL(mr.t_tot,0)>0 THEN CAST(mr.v_tot AS decimal(18,4))/mr.t_tot ELSE NULL END AS mtd_cheque_promedio_runtime,"
                        "CASE WHEN ISNULL(mr.p_tot,0)>0 THEN CAST(mr.v_tot AS decimal(18,4))/mr.p_tot ELSE NULL END AS mtd_consumo_promedio_runtime,"
                        "ISNULL(wh.wd_days,0) AS weekday_sample_days,wh.wd_avg AS weekday_avg_ventas,"
                        "ISNULL(pr.pr_rows,0) AS presupuesto_rows,pr.pr_tot AS presupuesto_mensual,"
                        "COUNT(*) OVER() AS total_rows "
                        "FROM win w LEFT JOIN mb ON mb.pk=w.pk LEFT JOIN mr ON mr.pk=w.pk "
                        "LEFT JOIN wh ON wh.pk=w.pk LEFT JOIN pr ON pr.pk=w.pk ORDER BY w.cid"
                    ),
                },
                {
                    "name": "comercial_intraday_history_coverage",
                    "sql": """WITH vig AS (
 SELECT unidad_negocio_id u,MAX(CAST(fecha_operacion AS date)) corte
 FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 GROUP BY unidad_negocio_id
), semanas AS (
 SELECT v.u,v.corte,DATEADD(day,-7*n.num,v.corte) dia
 FROM vig v CROSS JOIN (VALUES(1),(2),(3),(4),(5)) n(num)
 WHERE v.corte IS NOT NULL
), referencia AS (
 SELECT v.u,v.corte,v.dia,SUM(k.ventas_total) ventas,SUM(k.tickets_total) tickets
 FROM semanas v LEFT JOIN dbo.vw_Comercial_KPIs_Diarios_v2_Runtime k
 ON k.unidad_negocio_id=v.u AND k.fecha_operacion=v.dia
 GROUP BY v.u,v.corte,v.dia
), folios AS (
 SELECT r.u,r.dia,d.numero_ticket,CASE WHEN MIN(d.sistema_origen)<>MAX(d.sistema_origen) THEN NULL
 WHEN MAX(d.sistema_origen)='MPRO' THEN
 CASE WHEN MIN(d.ticket_fecha)<>MAX(d.ticket_fecha) THEN NULL
 WHEN MIN(d.ticket_fecha)>=CAST(r.dia AS date) AND CAST(MIN(d.ticket_fecha) AS time)<>'00:00:00' THEN MIN(d.ticket_fecha)
 WHEN MIN(d.ticket_fecha_alta)>=CAST(r.dia AS date) AND MIN(d.ticket_fecha_alta)=MAX(d.ticket_fecha_alta)
 AND CAST(MIN(d.ticket_fecha_alta) AS time)<>'00:00:00'
 AND (MIN(d.ticket_fecha) IS NULL OR (CAST(MIN(d.ticket_fecha) AS time)='00:00:00' AND CAST(MIN(d.ticket_fecha) AS date)=CAST(MIN(d.ticket_fecha_alta) AS date)))
 THEN MIN(d.ticket_fecha_alta) END
 WHEN MIN(d.fecha_hora)=MAX(d.fecha_hora) AND
 (MIN(d.fecha_hora)>=CAST(r.dia AS date) OR
 (MAX(d.sistema_origen)='SOFTRESTAURANT' AND MIN(d.ticket_fecha)=MIN(d.fecha_hora)
 AND MAX(d.ticket_fecha)=MIN(d.fecha_hora) AND MIN(d.ticket_fecha_cierre)=MAX(d.ticket_fecha_cierre)
 AND MIN(d.ticket_fecha_cierre)>=CAST(r.dia AS date) AND MAX(d.ticket_fecha_cierre)<DATEADD(day,2,CAST(r.dia AS date))))
 THEN MIN(d.fecha_hora) END marca,
 MIN(d.fecha_hora) original,MIN(d.ticket_fecha) comanda,MIN(d.ticket_fecha_alta) alta,MAX(d.ticket_fecha_cierre) cierre,SUM(d.importe_neto) neto,
 MAX(d.ticket_total) total_ticket
 FROM referencia r JOIN dbo.Comercial_Inteligencia_VentasDetalleProducto d
 ON d.unidad_negocio_id=r.u AND d.fecha_operacion=r.dia
 WHERE ISNULL(d.activo,1)=1 AND ISNULL(d.es_kpi_valido,1)=1
 AND ISNULL(d.cancelado_origen,0)=0 AND d.numero_ticket IS NOT NULL
 GROUP BY r.u,r.dia,d.numero_ticket
), clasificados AS (
 SELECT f.*,CASE WHEN EXISTS (SELECT 1 FROM dbo.Sistema_TurnosOperativosUnidad t
 WHERE t.unidad_negocio_id=f.u AND t.activo=1 AND t.aplica_ventas_dia=1 AND
 ((t.hora_fin>t.hora_inicio AND CAST(f.marca AS time)>=t.hora_inicio AND CAST(f.marca AS time)<t.hora_fin)
 OR (t.cruza_medianoche=1 AND t.hora_fin<=t.hora_inicio AND
 (CAST(f.marca AS time)>=t.hora_inicio OR CAST(f.marca AS time)<t.hora_fin))))
 THEN 1 ELSE 0 END dentro FROM folios f
)
SELECT TOP (100) r.u unidad,r.corte,r.dia,r.ventas,r.tickets,COUNT(f.numero_ticket) folios_validos,
 SUM(f.neto) neto_detalle,SUM(f.total_ticket) suma_cabeceras,
 ROUND(SUM(f.neto),2)-ROUND(r.ventas,2) diferencia_neta,
 SUM(CASE WHEN f.marca<r.dia THEN f.neto ELSE 0 END) neto_previo,
 SUM(CASE WHEN f.marca<>f.original THEN 1 ELSE 0 END) recuperados,
 MIN(f.comanda) primera_fecha_ticket,MIN(f.alta) primera_alta,MAX(f.cierre) ultimo_cierre,
 COUNT(f.numero_ticket)-COUNT(f.marca) sin_marca,
 SUM(CASE WHEN f.marca IS NOT NULL AND f.dentro=0 THEN 1 ELSE 0 END) fuera_turno_reloj,
 SUM(CASE WHEN f.neto<0 THEN 1 ELSE 0 END) negativos,
 SUM(CASE WHEN f.marca<r.dia OR f.marca>=DATEADD(day,2,r.dia) THEN 1 ELSE 0 END) fecha_atipica,
 MIN(DATEDIFF(minute,r.dia,f.marca)) minuto_inicial,MAX(DATEDIFF(minute,r.dia,f.marca)) minuto_final,
 COUNT(*) OVER() AS total_rows
FROM referencia r LEFT JOIN clasificados f ON f.u=r.u AND f.dia=r.dia
GROUP BY r.u,r.corte,r.dia,r.ventas,r.tickets ORDER BY r.u,r.dia DESC""",
                },
                {
                    "name": "comercial_intraday_metric_catalog",
                    "sql": (
                        "SELECT m.codigo,m.operacion,m.campo_base,m.numerador,m.denominador,m.version,"
                        "COUNT(s.id) AS active_alias_count,COUNT(*) OVER() AS total_rows "
                        "FROM dbo.Comercial_Metricas_Canonicas m "
                        "LEFT JOIN dbo.Comercial_Metricas_Sinonimos s ON s.metrica_codigo=m.codigo AND s.activo=1 "
                        "WHERE m.activo=1 "
                        "GROUP BY m.codigo,m.operacion,m.campo_base,m.numerador,m.denominador,m.version "
                        "ORDER BY m.codigo"
                    ),
                },
            ],
        }]
    if name == COMERCIAL_KPI_CATALOG_STATE_V1:
        return [{
            "type": "sql_readonly_audit",
            "source": "EDARSAHUB",
            "max_rows": 100,
            "queries": [
                {
                    "name": "comercial_catalog_identity",
                    "sql": "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS can_view_database_metadata",
                },
                {
                    "name": "comercial_catalog_definitions",
                    "sql": "SELECT codigo,label,descripcion,formato,operacion,campo_base,numerador,denominador,excluye_propina,fuente_tabla,orden,version,activo,created_at,updated_at,COUNT(*) OVER() AS total_rows FROM dbo.Comercial_Metricas_Canonicas ORDER BY codigo",
                },
                {
                    "name": "comercial_catalog_aliases",
                    "sql": "SELECT sinonimo,metrica_codigo,activo,COUNT(*) OVER() AS total_rows FROM dbo.Comercial_Metricas_Sinonimos ORDER BY sinonimo",
                },
                {
                    "name": "comercial_catalog_columns",
                    "sql": "SELECT o.name AS object_name,c.name AS column_name,t.name AS type_name,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,COUNT(*) OVER() AS total_rows FROM sys.objects o JOIN sys.columns c ON c.object_id=o.object_id JOIN sys.types t ON t.user_type_id=c.user_type_id WHERE o.schema_id=SCHEMA_ID('dbo') AND o.name IN ('Comercial_Metricas_Canonicas','Comercial_Metricas_Sinonimos') ORDER BY o.name,c.column_id",
                },
                {
                    "name": "comercial_catalog_unique_keys",
                    "sql": "SELECT o.name AS object_name,i.name AS index_name,i.is_unique,i.is_primary_key,i.is_disabled,i.has_filter,c.name AS column_name,ic.key_ordinal,COUNT(*) OVER() AS total_rows FROM sys.objects o JOIN sys.indexes i ON i.object_id=o.object_id JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE o.schema_id=SCHEMA_ID('dbo') AND o.name IN ('Comercial_Metricas_Canonicas','Comercial_Metricas_Sinonimos') AND i.is_unique=1 AND ic.key_ordinal>0 ORDER BY o.name,i.name,ic.key_ordinal",
                },
                {
                    "name": "comercial_runtime_definition_fingerprint",
                    "sql": "SELECT o.name AS object_name,o.type_desc,CONVERT(varchar(64),HASHBYTES('SHA2_256',OBJECT_DEFINITION(o.object_id)),2) AS definition_sha256,COUNT(*) OVER() AS total_rows FROM sys.objects o WHERE o.schema_id=SCHEMA_ID('dbo') AND o.name IN ('Comercial_KPIs_Diarios_v2','Comercial_Ventas_Dia_Abiertas_v2','vw_Comercial_KPIs_Diarios_v2_Runtime') ORDER BY o.name",
                },
            ],
        }]
    if name == WORKER_CONSOLE_ENTERPRISE_MENU_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 50,
                "queries": [
                    {
                        "name": "worker_console_menu_sql_identity",
                        "sql": (
                            "SELECT @@SERVERNAME AS server_name,DB_NAME() AS db_name,"
                            "SUSER_SNAME() AS login_name,USER_NAME() AS db_user"
                        ),
                    },
                    {
                        "name": "sistema_module_status",
                        "sql": (
                            "SELECT ModuloID,Codigo,Nombre,Orden,Activo "
                            "FROM dbo.Sistema_Modulos "
                            "WHERE Codigo='SISTEMA'"
                        ),
                    },
                    {
                        "name": "worker_console_menu_row",
                        "sql": (
                            "SELECT mm.MenuID,mm.ModuloID,m.Codigo AS modulo_codigo,"
                            "mm.Codigo AS menu_codigo,mm.Nombre,mm.Icono,mm.Ruta,"
                            "mm.Orden,mm.RequierePermiso,mm.Activo "
                            "FROM dbo.Sistema_ModulosMenus mm "
                            "INNER JOIN dbo.Sistema_Modulos m ON m.ModuloID=mm.ModuloID "
                            "WHERE mm.Codigo='sistema.worker_console' OR mm.Ruta='/worker-console' "
                            "ORDER BY mm.MenuID"
                        ),
                    },
                ],
            }
        ]
    if name == WORKER_OPERATIONS_SQL_STATE_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 100,
                "queries": [
                    {
                        "name": "worker_sql_identity",
                        "sql": (
                            "SELECT @@SERVERNAME AS server_name,DB_NAME() AS db_name,"
                            "SUSER_SNAME() AS login_name,USER_NAME() AS db_user"
                        ),
                    },
                    {
                        "name": "worker_sql_tables",
                        "sql": (
                            "SELECT s.name AS schema_name,t.name AS table_name "
                            "FROM sys.tables t "
                            "INNER JOIN sys.schemas s ON s.schema_id=t.schema_id "
                            "WHERE s.name='dbo' AND t.name IN ("
                            "'Sys_Worker_Jobs','Sys_Worker_Incidents',"
                            "'Sys_Worker_RecoveryEvents','Sys_Worker_Capabilities'"
                            ") ORDER BY t.name"
                        ),
                    },
                    {
                        "name": "worker_sql_procedures",
                        "sql": (
                            "SELECT s.name AS schema_name,p.name AS procedure_name "
                            "FROM sys.procedures p "
                            "INNER JOIN sys.schemas s ON s.schema_id=p.schema_id "
                            "WHERE s.name='dbo' AND p.name IN ("
                            "'sp_Worker_UpsertJobState','sp_Worker_UpsertIncident',"
                            "'sp_Worker_RecordRecoveryEvent','sp_Worker_UpsertCapability'"
                            ") ORDER BY p.name"
                        ),
                    },
                    {
                        "name": "worker_sql_hrlectura_permissions",
                        "sql": (
                            "SELECT p.name AS procedure_name,"
                            "HAS_PERMS_BY_NAME('dbo.'+p.name,'OBJECT','EXECUTE') AS can_execute "
                            "FROM sys.procedures p "
                            "INNER JOIN sys.schemas s ON s.schema_id=p.schema_id "
                            "WHERE s.name='dbo' AND p.name IN ("
                            "'sp_Worker_UpsertJobState','sp_Worker_UpsertIncident',"
                            "'sp_Worker_RecordRecoveryEvent','sp_Worker_UpsertCapability'"
                            ") ORDER BY p.name"
                        ),
                    },
                    {
                        "name": "worker_sql_row_counts",
                        "sql": (
                            "SELECT t.name AS table_name,SUM(pt.rows) AS row_count "
                            "FROM sys.tables t "
                            "INNER JOIN sys.schemas s ON s.schema_id=t.schema_id "
                            "INNER JOIN sys.partitions pt ON pt.object_id=t.object_id AND pt.index_id IN (0,1) "
                            "WHERE s.name='dbo' AND t.name IN ("
                            "'Sys_Worker_Jobs','Sys_Worker_Incidents',"
                            "'Sys_Worker_RecoveryEvents','Sys_Worker_Capabilities'"
                            ") GROUP BY t.name ORDER BY t.name"
                        ),
                    },
                ],
            }
        ]
    if name == SQL_RUNTIME_PRINCIPAL_PERMISSIONS_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 200,
                "queries": [
                    {
                        "name": "sql_runtime_principals",
                        "sql": (
                            "SELECT p.name,p.type_desc,p.authentication_type_desc,"
                            "p.default_schema_name,SUSER_SNAME(p.sid) AS login_name "
                            "FROM sys.database_principals p "
                            "WHERE p.name IN ('HRLectura','ChatGPT_Escritura','HUB_Escritura','GptEscritura') "
                            "ORDER BY p.name"
                        ),
                    },
                    {
                        "name": "sql_runtime_role_memberships",
                        "sql": (
                            "SELECT m.name AS member_name,r.name AS role_name "
                            "FROM sys.database_role_members drm "
                            "JOIN sys.database_principals r ON r.principal_id=drm.role_principal_id "
                            "JOIN sys.database_principals m ON m.principal_id=drm.member_principal_id "
                            "WHERE m.name IN ('HRLectura','ChatGPT_Escritura','HUB_Escritura','GptEscritura') "
                            "ORDER BY m.name,r.name"
                        ),
                    },
                    {
                        "name": "sql_runtime_explicit_permissions",
                        "sql": (
                            "SELECT grantee.name AS principal_name,dp.state_desc,dp.permission_name,dp.class_desc,"
                            "CASE dp.class WHEN 0 THEN DB_NAME() "
                            "WHEN 1 THEN COALESCE(QUOTENAME(OBJECT_SCHEMA_NAME(dp.major_id))+'.'+QUOTENAME(OBJECT_NAME(dp.major_id)),CONVERT(varchar(50),dp.major_id)) "
                            "WHEN 3 THEN SCHEMA_NAME(dp.major_id) ELSE CONVERT(varchar(50),dp.major_id) END AS securable_name "
                            "FROM sys.database_permissions dp "
                            "JOIN sys.database_principals grantee ON grantee.principal_id=dp.grantee_principal_id "
                            "WHERE grantee.name IN ('HRLectura','ChatGPT_Escritura','HUB_Escritura','GptEscritura') "
                            "ORDER BY grantee.name,dp.class_desc,securable_name,dp.permission_name"
                        ),
                    },
                    {
                        "name": "sql_runtime_inherited_role_permissions",
                        "sql": (
                            "SELECT m.name AS member_name,r.name AS role_name,dp.state_desc,dp.permission_name,dp.class_desc,"
                            "CASE dp.class WHEN 0 THEN DB_NAME() "
                            "WHEN 1 THEN COALESCE(QUOTENAME(OBJECT_SCHEMA_NAME(dp.major_id))+'.'+QUOTENAME(OBJECT_NAME(dp.major_id)),CONVERT(varchar(50),dp.major_id)) "
                            "WHEN 3 THEN SCHEMA_NAME(dp.major_id) ELSE CONVERT(varchar(50),dp.major_id) END AS securable_name "
                            "FROM sys.database_role_members drm "
                            "JOIN sys.database_principals r ON r.principal_id=drm.role_principal_id "
                            "JOIN sys.database_principals m ON m.principal_id=drm.member_principal_id "
                            "LEFT JOIN sys.database_permissions dp ON dp.grantee_principal_id=r.principal_id "
                            "WHERE m.name IN ('HRLectura','ChatGPT_Escritura','HUB_Escritura','GptEscritura') "
                            "ORDER BY m.name,r.name,dp.class_desc,securable_name,dp.permission_name"
                        ),
                    },
                ],
            }
        ]
    if name == API_FACTORY_PERSISTENCE_STATE_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 300,
                "queries": [
                    {
                        "name": "api_factory_tables",
                        "sql": (
                            "SELECT TABLE_SCHEMA,TABLE_NAME "
                            "FROM INFORMATION_SCHEMA.TABLES "
                            "WHERE TABLE_SCHEMA='dbo' AND TABLE_NAME IN ("
                            "'Sistema_ApiFactoryApi','Sistema_ApiFactoryVersion',"
                            "'Sistema_ApiFactoryConsumer','Sistema_ApiFactoryConsumerGrant',"
                            "'Sistema_ApiFactoryConsumerEmpresa','Sistema_ApiFactoryConsumerUnidad'"
                            ") ORDER BY TABLE_NAME"
                        ),
                    },
                    {
                        "name": "api_factory_columns",
                        "sql": (
                            "SELECT TABLE_NAME,COLUMN_NAME,DATA_TYPE,IS_NULLABLE,ORDINAL_POSITION "
                            "FROM INFORMATION_SCHEMA.COLUMNS "
                            "WHERE TABLE_SCHEMA='dbo' AND TABLE_NAME IN ("
                            "'Sistema_ApiFactoryApi','Sistema_ApiFactoryVersion',"
                            "'Sistema_ApiFactoryConsumer','Sistema_ApiFactoryConsumerGrant',"
                            "'Sistema_ApiFactoryConsumerEmpresa','Sistema_ApiFactoryConsumerUnidad'"
                            ") ORDER BY TABLE_NAME,ORDINAL_POSITION"
                        ),
                    },
                ],
            }
        ]
    if name == CHAPUR_NORTE_OPERATIONAL_VISIBILITY_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 20,
                "queries": [
                    {
                        "name": "chapur_norte_connection",
                        "sql": (
                            "SELECT CONVERT(varchar(36),id) AS connection_id,nombre,tipo_conexion,"
                            "system_type,activo,visible_en_operaciones "
                            "FROM dbo.Servidores_Conexiones "
                            "WHERE id='d8b2d1eb-2e1f-4e43-b7d9-822bf671e315'"
                        ),
                    },
                    {
                        "name": "chapur_norte_units",
                        "sql": (
                            "SELECT CONVERT(varchar(36),id) AS unidad_negocio_pk,codigo,nombre,"
                            "CONVERT(varchar(36),server_id) AS server_id,sucursal_origen_id,system_type,activo "
                            "FROM dbo.Unidades_Negocio "
                            "WHERE server_id='d8b2d1eb-2e1f-4e43-b7d9-822bf671e315' ORDER BY id"
                        ),
                    },
                ],
            }
        ]
    if name == CHAPUR_EXTERNAL_INTEGRATION_READINESS_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 20,
                "queries": [
                    {
                        "name": "chapur_external_readiness",
                        "sql": (
                            "SELECT CONVERT(varchar(36), sc.id) AS connection_id,"
                            "sc.nombre,sc.tipo_conexion,sc.system_type,sc.activo,"
                            "sc.visible_en_operaciones,sc.queries_configured,"
                            "CASE WHEN NULLIF(LTRIM(RTRIM(ISNULL(sc.api_key_encrypted,''))), '') IS NOT NULL THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS api_key_configured,"
                            "CASE WHEN NULLIF(LTRIM(RTRIM(ISNULL(sc.password_encrypted,''))), '') IS NOT NULL THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS password_configured,"
                            "CASE WHEN sc.EmpresaID IS NULL AND NULLIF(LTRIM(RTRIM(ISNULL(sc.empresa_id,''))), '') IS NULL THEN CAST(0 AS bit) ELSE CAST(1 AS bit) END AS corporate_scope_configured "
                            "FROM dbo.Servidores_Conexiones sc "
                            "WHERE sc.id IN ('8CBDCC89-6495-49C3-BE9C-A965DB82C77F','D8B2D1EB-2E1F-4E43-B7D9-822BF671E315') "
                            "ORDER BY sc.nombre"
                        ),
                    },
                    {
                        "name": "chapur_endpoint_contract_shape",
                        "sql": (
                            "SELECT CONVERT(varchar(36),sc.id) AS connection_id,sc.nombre,sc.system_type,"
                            "CASE WHEN NULLIF(LTRIM(RTRIM(ISNULL(sc.api_url,''))), '') IS NULL THEN CAST(0 AS bit) ELSE CAST(1 AS bit) END AS url_present,"
                            "CASE WHEN RIGHT(LOWER(RTRIM(ISNULL(sc.api_url,''))),6)='/query' THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS ends_with_query,"
                            "LEN(ISNULL(sc.api_url,'')) AS url_length "
                            "FROM dbo.Servidores_Conexiones sc "
                            "WHERE sc.id IN ('8CBDCC89-6495-49C3-BE9C-A965DB82C77F','D8B2D1EB-2E1F-4E43-B7D9-822BF671E315') "
                            "ORDER BY sc.nombre"
                        ),
                    },
                    {
                        "name": "chapur_external_health",
                        "sql": (
                            "SELECT CONVERT(varchar(36), e.ServidorID) AS connection_id,"
                            "e.EstadoConexion,e.UltimoCheck,e.UltimaPruebaUTC,e.UltimoExitoUTC,"
                            "e.UltimoErrorUTC,e.UltimoErrorCodigo,e.LatenciaMs,e.UltimoSyncUTC,"
                            "e.UltimoSyncExitosoUTC,e.FechaActualizacionUTC "
                            "FROM dbo.Servidores_ConexionEstado e "
                            "WHERE e.ServidorID IN ('8CBDCC89-6495-49C3-BE9C-A965DB82C77F','D8B2D1EB-2E1F-4E43-B7D9-822BF671E315') "
                            "ORDER BY e.ServidorID"
                        ),
                    },
                    {
                        "name": "chapur_query_contract_metadata",
                        "sql": (
                            "SELECT CONVERT(varchar(36),sc.id) AS connection_id,sc.nombre,sc.system_type,sc.queries_configured,"
                            "CASE WHEN NULLIF(LTRIM(RTRIM(ISNULL(sc.query_ventas,''))), '') IS NULL THEN CAST(0 AS bit) ELSE CAST(1 AS bit) END AS query_ventas_present,"
                            "CASE WHEN ISJSON(sc.query_ventas)=1 THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS query_ventas_json,"
                            "CASE WHEN ISJSON(sc.query_ventas)=1 THEN JSON_VALUE(sc.query_ventas,'$.validated') ELSE NULL END AS query_ventas_validated,"
                            "LEN(ISNULL(sc.query_ventas,'')) AS query_ventas_len,"
                            "CASE WHEN NULLIF(LTRIM(RTRIM(ISNULL(sc.query_inventario,''))), '') IS NULL THEN CAST(0 AS bit) ELSE CAST(1 AS bit) END AS query_inventario_present,"
                            "CASE WHEN ISJSON(sc.query_inventario)=1 THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS query_inventario_json,"
                            "CASE WHEN ISJSON(sc.query_inventario)=1 THEN JSON_VALUE(sc.query_inventario,'$.validated') ELSE NULL END AS query_inventario_validated,"
                            "LEN(ISNULL(sc.query_inventario,'')) AS query_inventario_len,"
                            "CASE WHEN NULLIF(LTRIM(RTRIM(ISNULL(sc.query_movimientos,''))), '') IS NULL THEN CAST(0 AS bit) ELSE CAST(1 AS bit) END AS query_movimientos_present,"
                            "CASE WHEN ISJSON(sc.query_movimientos)=1 THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS query_movimientos_json,"
                            "CASE WHEN ISJSON(sc.query_movimientos)=1 THEN JSON_VALUE(sc.query_movimientos,'$.validated') ELSE NULL END AS query_movimientos_validated,"
                            "LEN(ISNULL(sc.query_movimientos,'')) AS query_movimientos_len "
                            "FROM dbo.Servidores_Conexiones sc "
                            "WHERE sc.id IN ('8CBDCC89-6495-49C3-BE9C-A965DB82C77F','D8B2D1EB-2E1F-4E43-B7D9-822BF671E315') "
                            "ORDER BY sc.nombre"
                        ),
                    },
                    {
                        "name": "chapur_connection_roles",
                        "sql": (
                            "SELECT CONVERT(varchar(36),ses.ServidorID) AS connection_id,"
                            "ses.EmpresaID,ses.RolConexion,ses.NumeroSucursalSistema,ses.Activo "
                            "FROM dbo.Sistema_EmpresasServidores ses "
                            "WHERE ses.ServidorID IN ('8CBDCC89-6495-49C3-BE9C-A965DB82C77F','D8B2D1EB-2E1F-4E43-B7D9-822BF671E315') "
                            "ORDER BY ses.ServidorID,ses.RolConexion"
                        ),
                    },
                ],
            }
        ]
    if name == CHAPUR_CONNECTION_DISCOVERY_V1:
        return [
            {
                "type": "sql_readonly_audit",
                "source": "EDARSAHUB",
                "max_rows": 100,
                "queries": [
                    {
                        "name": "chapur_enterprise_connections",
                        "sql": (
                            "SELECT "
                            "CONVERT(varchar(36), sc.id) AS connection_id,"
                            "sc.nombre,sc.tipo_conexion,sc.system_type,"
                            "CONVERT(varchar(36), sc.sistema_version_id) AS sistema_version_id,"
                            "sc.activo,sc.visible_en_operaciones,sc.EmpresaID,sc.empresa_id "
                            "FROM dbo.Servidores_Conexiones sc "
                            "WHERE UPPER(ISNULL(sc.nombre,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(sc.system_type,''))='ENTERPRISE' "
                            "ORDER BY sc.nombre"
                        ),
                    },
                    {
                        "name": "chapur_units",
                        "sql": (
                            "SELECT "
                            "CONVERT(varchar(36), u.id) AS unidad_negocio_pk,"
                            "u.codigo,u.nombre,u.sucursal_origen_id,u.system_type,"
                            "CONVERT(varchar(36), u.server_id) AS server_id,u.activo "
                            "FROM dbo.Unidades_Negocio u "
                            "WHERE UPPER(ISNULL(u.nombre,'')) LIKE '%CHAPUR%' "
                            "OR CONVERT(varchar(36), u.server_id) IN ("
                            "SELECT CONVERT(varchar(36), sc.id) "
                            "FROM dbo.Servidores_Conexiones sc "
                            "WHERE UPPER(ISNULL(sc.nombre,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(sc.system_type,''))='ENTERPRISE'"
                            ") ORDER BY u.nombre"
                        ),
                    },
                    {
                        "name": "chapur_company_candidates",
                        "sql": (
                            "SELECT EmpresaID,CodigoEmpresa,NombreEmpresa,NombreComercial,Activo "
                            "FROM dbo.Sistema_Empresas "
                            "WHERE UPPER(ISNULL(CodigoEmpresa,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(NombreEmpresa,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(NombreComercial,'')) LIKE '%CHAPUR%' "
                            "ORDER BY EmpresaID"
                        ),
                    },
                    {
                        "name": "chapur_branch_candidates",
                        "sql": (
                            "SELECT s.SucursalID,s.CodigoSucursal,s.NombreSucursal,s.EmpresaID,"
                            "e.CodigoEmpresa,e.NombreEmpresa,e.NombreComercial,s.Activo "
                            "FROM dbo.Sistema_Sucursales s "
                            "LEFT JOIN dbo.Sistema_Empresas e ON e.EmpresaID=s.EmpresaID "
                            "WHERE UPPER(ISNULL(s.CodigoSucursal,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(s.NombreSucursal,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(s.NombreSucursal,'')) LIKE '%NORTE%' "
                            "OR UPPER(ISNULL(e.CodigoEmpresa,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(e.NombreEmpresa,'')) LIKE '%CHAPUR%' "
                            "OR UPPER(ISNULL(e.NombreComercial,'')) LIKE '%CHAPUR%' "
                            "ORDER BY s.EmpresaID,s.SucursalID"
                        ),
                    },
                    {
                        "name": "chapur_versions",
                        "sql": (
                            "SELECT "
                            "CONVERT(varchar(36), v.sistema_version_id) AS sistema_version_id,"
                            "v.tipo_sistema,v.nombre_sistema,v.version_sistema,"
                            "v.proveedor,v.motor_base_datos,v.es_version_default,v.activo "
                            "FROM dbo.Sistema_VersionesSistemas v "
                            "WHERE UPPER(ISNULL(v.tipo_sistema,''))='ENTERPRISE' "
                            "OR UPPER(ISNULL(v.nombre_sistema,'')) LIKE '%ENTERPRISE%' "
                            "ORDER BY v.version_sistema"
                        ),
                    },
                ],
            }
        ]
    raise ValueError("READ_ONLY_SQL_AUDIT_PROFILE_INVALID")
