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
