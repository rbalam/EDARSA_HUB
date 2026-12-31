from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
EDARSA HUB - RH Service (Catálogos)
===================================
Lógica de negocio del módulo de Recursos Humanos.

FASE 6B DEL REFACTOR MODULAR (Diciembre 2025):
- Orquesta validaciones de negocio
- Coordina acceso a repositorio
- Maneja excepciones y respuestas

RESPONSABILIDADES:
- Validar reglas de negocio (ej: no eliminar puesto con colaboradores asignados)
- Obtener servidor EDARSA HUB
- Delegar operaciones de datos al repositorio
"""

from typing import Dict, Any, Optional, List
from fastapi import HTTPException
import logging

from modules.rh.repository import (
    get_edarsa_hub_server,
    query_listar_puestos,
    query_crear_puesto,
    query_actualizar_puesto,
    query_verificar_colaboradores_puesto,
    query_eliminar_puesto,
    query_listar_sucursales,
    query_listar_tipos_incidencias,
    query_crear_tipo_incidencia,
    query_actualizar_tipo_incidencia,
    query_desactivar_tipo_incidencia,
)
from modules.rh.schemas import (
    PuestoCreate,
    PuestoUpdate,
    TipoIncidenciaCreate,
    TipoIncidenciaUpdate,
)


# ============================================================================
# SCRIPT DE INICIALIZACIÓN (CONSTANTE)
# ============================================================================

SCRIPT_INICIALIZACION_SQL = """
-- ============================================
-- SCRIPT DE INICIALIZACIÓN - CATÁLOGOS RRHH
-- Compatible con: NomiPAQ, MPRO, Excel
-- Base de datos: EDARSA HUB
-- ============================================

-- ========== MODIFICAR TABLA PUESTOS ==========
-- Agregar columnas de mapeo si no existen
IF NOT EXISTS (SELECT * FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'RH_Cat_Puestos' AND COLUMN_NAME = 'NomiPAQ_ID')
BEGIN
    ALTER TABLE RH_Cat_Puestos ADD NomiPAQ_ID NVARCHAR(50) NULL;
    PRINT 'Columna NomiPAQ_ID agregada a RH_Cat_Puestos';
END

IF NOT EXISTS (SELECT * FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'RH_Cat_Puestos' AND COLUMN_NAME = 'MPRO_ID')
BEGIN
    ALTER TABLE RH_Cat_Puestos ADD MPRO_ID NVARCHAR(50) NULL;
    PRINT 'Columna MPRO_ID agregada a RH_Cat_Puestos';
END

IF NOT EXISTS (SELECT * FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'RH_Cat_Puestos' AND COLUMN_NAME = 'Fecha_Creacion')
BEGIN
    ALTER TABLE RH_Cat_Puestos ADD Fecha_Creacion DATETIME DEFAULT GETDATE();
    ALTER TABLE RH_Cat_Puestos ADD Fecha_Modificacion DATETIME NULL;
    ALTER TABLE RH_Cat_Puestos ADD Creado_Por NVARCHAR(100) NULL;
    PRINT 'Columnas de auditoría agregadas a RH_Cat_Puestos';
END
GO

-- ========== TABLA TIPOS DE INCIDENCIAS ==========
IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='RH_Cat_Tipos_Incidencias' AND xtype='U')
BEGIN
    CREATE TABLE RH_Cat_Tipos_Incidencias (
        TipoIncidenciaID INT IDENTITY(1,1) PRIMARY KEY,
        Codigo NVARCHAR(10) NOT NULL UNIQUE,
        Descripcion NVARCHAR(100) NOT NULL,
        Categoria NVARCHAR(20) NOT NULL CHECK (Categoria IN ('Ingreso', 'Descuento')),
        Afectacion INT NOT NULL DEFAULT -1,  -- 1 = suma, -1 = resta
        Calculo_Monto NVARCHAR(20) DEFAULT 'Manual',  -- Manual, Porcentaje, Formula
        Formula NVARCHAR(500) NULL,  -- Fórmula personalizada si aplica
        Activo BIT DEFAULT 1,
        
        -- Mapeo con sistemas externos
        NomiPAQ_ID NVARCHAR(50) NULL,  -- ID en NomiPAQ
        NomiPAQ_Tipo NVARCHAR(50) NULL,  -- Tipo de concepto en NomiPAQ
        MPRO_ID NVARCHAR(50) NULL,  -- ID en MPRO
        Excel_Columna NVARCHAR(50) NULL,  -- Nombre de columna en Excel
        
        -- Auditoría
        Fecha_Creacion DATETIME DEFAULT GETDATE(),
        Fecha_Modificacion DATETIME NULL,
        Creado_Por NVARCHAR(100) NULL
    );
    
    CREATE INDEX IX_TiposIncidencias_Categoria ON RH_Cat_Tipos_Incidencias(Categoria);
    CREATE INDEX IX_TiposIncidencias_Activo ON RH_Cat_Tipos_Incidencias(Activo);
    
    PRINT 'Tabla RH_Cat_Tipos_Incidencias creada exitosamente';
END
GO

-- ========== INSERTAR TIPOS DE INCIDENCIAS POR DEFECTO ==========
IF NOT EXISTS (SELECT 1 FROM RH_Cat_Tipos_Incidencias)
BEGIN
    -- INGRESOS (+)
    INSERT INTO RH_Cat_Tipos_Incidencias (Codigo, Descripcion, Categoria, Afectacion, Calculo_Monto) VALUES
    ('BON', 'Bono', 'Ingreso', 1, 'Manual'),
    ('HEX', 'Horas Extra', 'Ingreso', 1, 'Formula'),
    ('COM', 'Comisión', 'Ingreso', 1, 'Porcentaje'),
    ('INC', 'Incentivo', 'Ingreso', 1, 'Manual'),
    ('GRA', 'Gratificación', 'Ingreso', 1, 'Manual'),
    ('AGU', 'Aguinaldo', 'Ingreso', 1, 'Formula'),
    ('PTU', 'PTU', 'Ingreso', 1, 'Formula'),
    ('PVA', 'Prima Vacacional', 'Ingreso', 1, 'Formula');
    
    -- DESCUENTOS (-)
    INSERT INTO RH_Cat_Tipos_Incidencias (Codigo, Descripcion, Categoria, Afectacion, Calculo_Monto) VALUES
    ('FAL', 'Falta', 'Descuento', -1, 'Formula'),
    ('RET', 'Retardo', 'Descuento', -1, 'Manual'),
    ('DES', 'Descuento General', 'Descuento', -1, 'Manual'),
    ('VAC', 'Vacaciones', 'Descuento', -1, 'Formula'),
    ('INA', 'Incapacidad', 'Descuento', -1, 'Formula'),
    ('PER', 'Permiso', 'Descuento', -1, 'Manual'),
    ('PRE', 'Préstamo', 'Descuento', -1, 'Manual'),
    ('INF', 'INFONAVIT', 'Descuento', -1, 'Porcentaje'),
    ('FON', 'FONACOT', 'Descuento', -1, 'Manual'),
    ('ISR', 'ISR', 'Descuento', -1, 'Formula'),
    ('IMSS', 'IMSS', 'Descuento', -1, 'Formula');
    
    PRINT 'Tipos de incidencias por defecto insertados';
END
GO

-- ========== MODIFICAR TABLA INCIDENCIAS NÓMINA ==========
-- Agregar columna para vincular con catálogo de tipos
IF NOT EXISTS (SELECT * FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'RH_Incidencias_Nomina' AND COLUMN_NAME = 'TipoIncidenciaID')
BEGIN
    ALTER TABLE RH_Incidencias_Nomina ADD TipoIncidenciaID INT NULL;
    ALTER TABLE RH_Incidencias_Nomina ADD CONSTRAINT FK_Incidencia_Tipo 
        FOREIGN KEY (TipoIncidenciaID) REFERENCES RH_Cat_Tipos_Incidencias(TipoIncidenciaID);
    PRINT 'Columna TipoIncidenciaID agregada a RH_Incidencias_Nomina';
END

-- Agregar columnas de mapeo externo
IF NOT EXISTS (SELECT * FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'RH_Incidencias_Nomina' AND COLUMN_NAME = 'Origen_Sistema')
BEGIN
    ALTER TABLE RH_Incidencias_Nomina ADD Origen_Sistema NVARCHAR(20) DEFAULT 'EDARSA_HUB';  -- EDARSA_HUB, NomiPAQ, MPRO, Excel
    ALTER TABLE RH_Incidencias_Nomina ADD Origen_ID NVARCHAR(50) NULL;  -- ID en sistema origen
    ALTER TABLE RH_Incidencias_Nomina ADD Fecha_Importacion DATETIME NULL;
    PRINT 'Columnas de origen agregadas a RH_Incidencias_Nomina';
END
GO

-- ========== TABLA DE MAPEO SISTEMAS EXTERNOS ==========
IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='RH_Mapeo_Sistemas' AND xtype='U')
BEGIN
    CREATE TABLE RH_Mapeo_Sistemas (
        MapeoID INT IDENTITY(1,1) PRIMARY KEY,
        Sistema_Origen NVARCHAR(20) NOT NULL,  -- NomiPAQ, MPRO, Excel
        Tabla_Origen NVARCHAR(100) NOT NULL,
        Campo_Origen NVARCHAR(100) NOT NULL,
        Tabla_Destino NVARCHAR(100) NOT NULL,  -- Tabla en EDARSA HUB
        Campo_Destino NVARCHAR(100) NOT NULL,
        Transformacion NVARCHAR(500) NULL,  -- SQL o fórmula de transformación
        Activo BIT DEFAULT 1,
        Fecha_Creacion DATETIME DEFAULT GETDATE()
    );
    
    PRINT 'Tabla RH_Mapeo_Sistemas creada para configurar importaciones';
END
GO

-- ========== INSERTAR MAPEOS POR DEFECTO PARA NOMIPAQ ==========
IF NOT EXISTS (SELECT 1 FROM RH_Mapeo_Sistemas WHERE Sistema_Origen = 'NomiPAQ')
BEGIN
    INSERT INTO RH_Mapeo_Sistemas (Sistema_Origen, Tabla_Origen, Campo_Origen, Tabla_Destino, Campo_Destino) VALUES
    ('NomiPAQ', 'nom10001', 'numtrab', 'RH_Colaboradores_Expediente', 'NomiPAQ_ID'),
    ('NomiPAQ', 'nom10001', 'nombre', 'RH_Colaboradores_Expediente', 'Nombre_Completo'),
    ('NomiPAQ', 'nom10001', 'rfc', 'RH_Colaboradores_Expediente', 'RFC'),
    ('NomiPAQ', 'nom10001', 'curp', 'RH_Colaboradores_Expediente', 'CURP'),
    ('NomiPAQ', 'nom10003', 'idconcepto', 'RH_Cat_Tipos_Incidencias', 'NomiPAQ_ID'),
    ('NomiPAQ', 'nom10007', 'idmovto', 'RH_Incidencias_Nomina', 'Origen_ID');
    
    PRINT 'Mapeos NomiPAQ insertados';
END
GO

PRINT '=== Script de catálogos RRHH completado ===';
PRINT 'Las tablas están listas para importar datos de NomiPAQ, MPRO o Excel';
"""


# ============================================================================
# SERVICIOS DE CATÁLOGOS RH
# ============================================================================

class RHCatalogosService:
    """Servicio para gestionar los catálogos de Recursos Humanos."""
    
    async def _get_server(self) -> Dict:
        """Obtiene el servidor EDARSA HUB o lanza excepción."""
        server = await get_edarsa_hub_server()
        if not server:
            raise HTTPException(status_code=404, detail="Servidor EDARSA HUB no configurado")
        return server
    
    def _check_admin_role(self, current_user: Dict) -> None:
        """Verifica que el usuario tenga rol de Administrador."""
        if current_user.get('role') != 'Administrador':
            raise HTTPException(
                status_code=403, 
                detail="Solo administradores pueden realizar esta acción"
            )
    
    # ---------- PUESTOS ----------
    
    async def listar_puestos(self) -> Dict[str, Any]:
        """Lista todos los puestos del catálogo."""
        server = await self._get_server()
        result = query_listar_puestos(server)
        return {"puestos": result.get("datos", []), "total": result.get("registros", 0)}
    
    async def crear_puesto(self, data: PuestoCreate, current_user: Dict) -> Dict[str, Any]:
        """Crea un nuevo puesto (solo admin)."""
        self._check_admin_role(current_user)
        server = await self._get_server()
        
        query_crear_puesto(
            server,
            descripcion=data.descripcion,
            departamento=data.departamento,
            sueldo_base=float(data.sueldo_base),
            nomipaq_id=data.nomipaq_id,
            mpro_id=data.mpro_id,
            creado_por=current_user.get("email", "")
        )
        
        return {"success": True, "message": "Puesto creado"}
    
    async def actualizar_puesto(
        self, 
        puesto_id: int, 
        data: PuestoUpdate, 
        current_user: Dict
    ) -> Dict[str, Any]:
        """Actualiza un puesto existente (solo admin)."""
        self._check_admin_role(current_user)
        server = await self._get_server()
        
        # Convertir Pydantic model a dict excluyendo None
        updates = data.model_dump(exclude_none=True)
        
        if not updates:
            raise HTTPException(status_code=400, detail="No hay campos para actualizar")
        
        result = query_actualizar_puesto(server, puesto_id, updates)
        
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        
        return {"success": True, "message": "Puesto actualizado"}
    
    async def eliminar_puesto(self, puesto_id: int, current_user: Dict) -> Dict[str, Any]:
        """Elimina un puesto (solo admin, verifica colaboradores)."""
        self._check_admin_role(current_user)
        server = await self._get_server()
        
        # Verificar si hay colaboradores con este puesto
        total_colaboradores = query_verificar_colaboradores_puesto(server, puesto_id)
        if total_colaboradores > 0:
            raise HTTPException(
                status_code=400, 
                detail="No se puede eliminar: hay colaboradores asignados a este puesto"
            )
        
        result = query_eliminar_puesto(server, puesto_id)
        
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        
        return {"success": True, "message": "Puesto eliminado"}
    
    # ---------- SUCURSALES ----------
    
    async def listar_sucursales(self) -> Dict[str, Any]:
        """Lista todas las sucursales del catálogo."""
        server = await self._get_server()
        result = query_listar_sucursales(server)
        return {"sucursales": result.get("datos", []), "total": result.get("registros", 0)}
    
    # ---------- TIPOS DE INCIDENCIAS ----------
    
    async def listar_tipos_incidencias(self) -> Dict[str, Any]:
        """Lista todos los tipos de incidencias activos."""
        server = await self._get_server()
        result = query_listar_tipos_incidencias(server)
        
        response = {
            "tipos_incidencias": result.get("datos", []),
            "total": result.get("registros", 0)
        }
        
        if result.get("nota"):
            response["nota"] = result["nota"]
        
        return response
    
    async def crear_tipo_incidencia(
        self, 
        data: TipoIncidenciaCreate, 
        current_user: Dict
    ) -> Dict[str, Any]:
        """Crea un nuevo tipo de incidencia (solo admin)."""
        self._check_admin_role(current_user)
        server = await self._get_server()
        
        query_crear_tipo_incidencia(
            server,
            codigo=data.codigo,
            descripcion=data.descripcion,
            categoria=data.categoria,
            calculo_monto=data.calculo_monto,
            nomipaq_id=data.nomipaq_id,
            mpro_id=data.mpro_id,
            creado_por=current_user.get("email", "")
        )
        
        return {"success": True, "message": "Tipo de incidencia creado"}
    
    async def actualizar_tipo_incidencia(
        self, 
        tipo_id: int, 
        data: TipoIncidenciaUpdate, 
        current_user: Dict
    ) -> Dict[str, Any]:
        """Actualiza un tipo de incidencia existente (solo admin)."""
        self._check_admin_role(current_user)
        server = await self._get_server()
        
        # Convertir Pydantic model a dict excluyendo None
        updates = data.model_dump(exclude_none=True)
        
        if not updates:
            raise HTTPException(status_code=400, detail="No hay campos para actualizar")
        
        result = query_actualizar_tipo_incidencia(server, tipo_id, updates)
        
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        
        return {"success": True, "message": "Tipo de incidencia actualizado"}
    
    async def eliminar_tipo_incidencia(
        self, 
        tipo_id: int, 
        current_user: Dict
    ) -> Dict[str, Any]:
        """Desactiva un tipo de incidencia (soft delete, solo admin)."""
        self._check_admin_role(current_user)
        server = await self._get_server()
        
        result = query_desactivar_tipo_incidencia(server, tipo_id)
        
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        
        return {"success": True, "message": "Tipo de incidencia desactivado"}
    
    # ---------- SCRIPT INICIALIZACIÓN ----------
    
    def obtener_script_inicializacion(self) -> Dict[str, Any]:
        """Retorna el script SQL para crear/actualizar las tablas de catálogos RRHH."""
        return {
            "script": SCRIPT_INICIALIZACION_SQL,
            "instrucciones": [
                "1. Copia el script SQL completo",
                "2. Ve a 'Explorador BD' en el menú lateral",
                "3. Selecciona el servidor EDARSA HUB",
                "4. Ejecuta el script con credenciales de administrador",
                "5. Las tablas quedarán preparadas para:",
                "   - Gestionar catálogos de Puestos e Incidencias",
                "   - Importar datos desde NomiPAQ",
                "   - Importar datos desde MPRO",
                "   - Importar datos desde Excel",
                "   - Migrar a EDARSA HUB sin pérdida de datos"
            ],
            "compatibilidad": {
                "nomipaq": "Mapeo con nom10001 (empleados), nom10003 (conceptos), nom10007 (movimientos)",
                "mpro": "Campos MPRO_ID en todas las tablas para vincular registros",
                "excel": "Campo Excel_Columna para mapear columnas de importación"
            }
        }


# Instancia singleton del servicio
rh_catalogos_service = RHCatalogosService()


# ============================================================================
# SERVICIO DE COLABORADORES (FASE 6C-B)
# ============================================================================

from modules.rh.repository import (
    query_listar_colaboradores,
    query_obtener_colaborador,
    query_incidencias_colaborador,
    query_asistencias_colaborador,
    query_auditoria_colaborador,
    query_crear_colaborador,
    query_actualizar_colaborador,
    query_dar_baja_colaborador,
)
from modules.rh.schemas import (
    ColaboradorCreate,
    ColaboradorUpdate,
)


class RHColaboradoresService:
    """Servicio para gestionar colaboradores de Recursos Humanos."""
    
    async def _get_server(self) -> Dict:
        """Obtiene el servidor EDARSA HUB o lanza excepción."""
        server = await get_edarsa_hub_server()
        if not server:
            raise HTTPException(status_code=404, detail="Servidor EDARSA HUB no configurado")
        return server
    
    def _enforce_sucursal_in_scope(
        self,
        target_sucursal_id: Optional[int],
        allowed_sucursal_ids: Optional[List[int]],
    ) -> None:
        if target_sucursal_id is not None and int(target_sucursal_id) <= 0:
            raise HTTPException(status_code=400, detail="Filtro sucursal_id inválido")
        if allowed_sucursal_ids is None:
            return
        allowed = {int(x) for x in allowed_sucursal_ids if int(x) > 0}
        if not allowed:
            raise HTTPException(status_code=403, detail="Sin alcance efectivo de sucursales RH")
        if target_sucursal_id is None or int(target_sucursal_id) not in allowed:
            raise HTTPException(status_code=403, detail="Acceso denegado a sucursal fuera de alcance RH")

    async def listar_colaboradores(
        self,
        sucursal_id: Optional[int] = None,
        puesto_id: Optional[int] = None,
        estatus: Optional[str] = None,
        buscar: Optional[str] = None,
        page: int = 1,
        limit: int = 50,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Lista colaboradores con filtros, aislamiento RBAC por sucursal y paginación."""
        if sucursal_id is not None:
            self._enforce_sucursal_in_scope(sucursal_id, allowed_sucursal_ids)
        elif allowed_sucursal_ids is not None and not allowed_sucursal_ids:
            raise HTTPException(status_code=403, detail="Sin alcance efectivo de sucursales RH")

        server = await self._get_server()

        result = query_listar_colaboradores(
            server,
            sucursal_id=sucursal_id,
            puesto_id=puesto_id,
            estatus=estatus,
            buscar=buscar,
            page=page,
            limit=limit,
            allowed_sucursal_ids=allowed_sucursal_ids,
        )

        return {
            "colaboradores": result.get("datos", []),
            "total": result.get("total", 0),
            "page": result.get("page", page),
            "limit": result.get("limit", limit),
            "pages": result.get("pages", 1),
        }

    async def obtener_colaborador_detalle(
        self,
        colaborador_id: int,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Obtiene detalle de un colaborador validando aislamiento RBAC antes de exponer CURP/RFC/CLABE."""
        if int(colaborador_id) <= 0:
            raise HTTPException(status_code=400, detail="ID de colaborador inválido")
        server = await self._get_server()

        # Datos del colaborador
        result_col = query_obtener_colaborador(server, colaborador_id)

        if not result_col.get("datos"):
            raise HTTPException(status_code=404, detail="Colaborador no encontrado")

        col_sucursal = result_col["datos"].get("SucursalID")
        self._enforce_sucursal_in_scope(col_sucursal, allowed_sucursal_ids)

        # Datos relacionados (consultas secundarias)
        incidencias = query_incidencias_colaborador(server, colaborador_id)
        asistencias = query_asistencias_colaborador(server, colaborador_id)
        auditoria = query_auditoria_colaborador(server, colaborador_id)

        return {
            "colaborador": result_col["datos"],
            "incidencias": incidencias,
            "asistencias": asistencias,
            "auditoria_fiscal": auditoria,
        }

    async def crear_colaborador(
        self,
        data: ColaboradorCreate,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Crea un nuevo colaborador validando alcance RBAC de sucursal."""
        self._enforce_sucursal_in_scope(data.sucursal_id, allowed_sucursal_ids)
        server = await self._get_server()

        result = query_crear_colaborador(
            server,
            nombre_completo=data.nombre_completo,
            curp=data.curp,
            rfc=data.rfc,
            clabe_bancaria=data.clabe_bancaria,
            sucursal_id=data.sucursal_id,
            puesto_id=data.puesto_id,
            estatus_laboral=data.estatus_laboral,
        )

        if not result.get("success"):
            raise HTTPException(
                status_code=500,
                detail=result.get("error", "Error al crear colaborador"),
            )

        return {
            "success": True,
            "message": "Colaborador creado exitosamente",
            "colaborador_id": result.get("colaborador_id"),
        }

    async def actualizar_colaborador(
        self,
        colaborador_id: int,
        data: ColaboradorUpdate,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Actualiza datos de un colaborador validando alcance RBAC actual y destino."""
        if int(colaborador_id) <= 0:
            raise HTTPException(status_code=400, detail="ID de colaborador inválido")
        server = await self._get_server()

        if allowed_sucursal_ids is not None:
            existing = query_obtener_colaborador(server, colaborador_id)
            if not existing.get("datos"):
                raise HTTPException(status_code=404, detail="Colaborador no encontrado")
            self._enforce_sucursal_in_scope(existing["datos"].get("SucursalID"), allowed_sucursal_ids)

        # Convertir Pydantic model a dict excluyendo None
        updates = data.model_dump(exclude_none=True)

        if not updates:
            raise HTTPException(status_code=400, detail="No hay campos para actualizar")

        if "sucursal_id" in updates:
            self._enforce_sucursal_in_scope(updates["sucursal_id"], allowed_sucursal_ids)

        result = query_actualizar_colaborador(server, colaborador_id, updates)

        if not result.get("success"):
            raise HTTPException(
                status_code=400,
                detail=result.get("error", "Error al actualizar colaborador"),
            )

        return {"success": True, "message": "Colaborador actualizado"}

    async def dar_baja_colaborador(
        self,
        colaborador_id: int,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Da de baja lógica a un colaborador validando alcance RBAC de sucursal."""
        if int(colaborador_id) <= 0:
            raise HTTPException(status_code=400, detail="ID de colaborador inválido")
        server = await self._get_server()

        if allowed_sucursal_ids is not None:
            existing = query_obtener_colaborador(server, colaborador_id)
            if not existing.get("datos"):
                raise HTTPException(status_code=404, detail="Colaborador no encontrado")
            self._enforce_sucursal_in_scope(existing["datos"].get("SucursalID"), allowed_sucursal_ids)

        result = query_dar_baja_colaborador(server, colaborador_id)

        if not result.get("success"):
            raise HTTPException(
                status_code=400,
                detail=result.get("error", "Error al dar de baja colaborador"),
            )

        return {"success": True, "message": "Colaborador dado de baja"}


# Instancia singleton del servicio de colaboradores
rh_colaboradores_service = RHColaboradoresService()



# ============================================================================
# SERVICIO DE INCIDENCIAS (FASE 6D-B)
# ============================================================================

from modules.rh.repository import (
    query_obtener_tipos_incidencias_validos,
    query_listar_incidencias,
    query_crear_incidencia,
    query_obtener_colaboradores_activos_para_importacion,
    query_insertar_incidencia_importacion,
)
from modules.rh.schemas import (
    IncidenciaCreate,
    TIPOS_INCIDENCIA_FALLBACK,
)


class RHIncidenciasService:
    """
    Servicio para gestionar incidencias de nómina.
    
    COMPORTAMIENTO DE IMPORTACIÓN EXCEL:
    - La importación es PARCIAL, NO transaccional
    - Si una fila falla, las anteriores ya fueron insertadas
    - Esto permite importar archivos grandes sin perder todo por un error puntual
    - El cliente recibe información detallada de qué filas fallaron
    """
    
    async def _get_server(self) -> Dict:
        """Obtiene el servidor EDARSA HUB o lanza excepción."""
        server = await get_edarsa_hub_server()
        if not server:
            raise HTTPException(status_code=404, detail="Servidor EDARSA HUB no configurado")
        return server
    
    async def _validar_tipo_incidencia(self, server: Dict, tipo: str) -> bool:
        """
        Valida que el tipo de incidencia sea válido contra el catálogo.
        
        FUENTE PRINCIPAL: RH_Cat_Tipos_Incidencias
        FALLBACK: Lista TIPOS_INCIDENCIA_FALLBACK cuando el catálogo no está disponible
        """
        tipos_validos = query_obtener_tipos_incidencias_validos(server)
        return tipo in tipos_validos
    
    def _enforce_incidencia_scope(
        self,
        *,
        sucursal_id: Optional[int],
        allowed_sucursal_ids: Optional[List[int]],
    ) -> None:
        if sucursal_id is not None and int(sucursal_id) <= 0:
            raise HTTPException(status_code=400, detail="Filtro sucursal_id inválido")
        if allowed_sucursal_ids is None:
            return
        allowed = {int(x) for x in allowed_sucursal_ids if int(x) > 0}
        if not allowed:
            raise HTTPException(status_code=403, detail="Sin alcance efectivo de sucursales RH")
        if sucursal_id is not None and int(sucursal_id) not in allowed:
            raise HTTPException(status_code=403, detail="Acceso denegado a sucursal fuera de alcance RH")

    async def listar_incidencias(
        self,
        colaborador_id: Optional[int] = None,
        tipo: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        sucursal_id: Optional[int] = None,
        page: int = 1,
        limit: int = 50,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """Lista incidencias con filtros, aislamiento RBAC por sucursal y paginación."""
        if colaborador_id is not None and int(colaborador_id) <= 0:
            raise HTTPException(status_code=400, detail="Filtro colaborador_id inválido")
        self._enforce_incidencia_scope(
            sucursal_id=sucursal_id,
            allowed_sucursal_ids=allowed_sucursal_ids,
        )
        server = await self._get_server()

        if colaborador_id is not None and allowed_sucursal_ids is not None:
            col = query_obtener_colaborador(server, colaborador_id)
            if not col.get("datos"):
                raise HTTPException(status_code=404, detail="Colaborador no encontrado")
            self._enforce_incidencia_scope(
                sucursal_id=col["datos"].get("SucursalID"),
                allowed_sucursal_ids=allowed_sucursal_ids,
            )

        result = query_listar_incidencias(
            server,
            colaborador_id=colaborador_id,
            tipo=tipo,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
            sucursal_id=sucursal_id,
            page=page,
            limit=limit,
            allowed_sucursal_ids=allowed_sucursal_ids,
        )

        return {
            "incidencias": result.get("datos", []),
            "total": result.get("total", 0),
            "page": result.get("page", page),
            "limit": result.get("limit", limit),
        }

    async def crear_incidencia(
        self,
        data: IncidenciaCreate,
        current_user: Dict,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """
        Crea una nueva incidencia validando aislamiento RBAC del colaborador y catálogo.
        """
        if int(data.colaborador_id) <= 0:
            raise HTTPException(status_code=400, detail="ID de colaborador inválido")
        server = await self._get_server()

        if allowed_sucursal_ids is not None:
            col = query_obtener_colaborador(server, data.colaborador_id)
            if not col.get("datos"):
                raise HTTPException(status_code=404, detail="Colaborador no encontrado")
            allowed = {int(x) for x in allowed_sucursal_ids if int(x) > 0}
            col_suc = col["datos"].get("SucursalID")
            if not allowed or col_suc is None or int(col_suc) not in allowed:
                raise HTTPException(
                    status_code=403,
                    detail="Acceso denegado: colaborador fuera de sucursales autorizadas RH",
                )

        # Validar tipo de incidencia contra catálogo
        if not await self._validar_tipo_incidencia(server, data.tipo_incidencia):
            tipos_validos = query_obtener_tipos_incidencias_validos(server)
            raise HTTPException(
                status_code=400,
                detail=f"Tipo de incidencia inválido. Tipos válidos: {', '.join(tipos_validos[:10])}",
            )
        
        result = query_crear_incidencia(
            server,
            colaborador_id=data.colaborador_id,
            tipo_incidencia=data.tipo_incidencia,
            monto=float(data.monto),
            unidades=float(data.unidades),
            fecha_incidencia=data.fecha_incidencia,
            capturado_por=current_user.get("email")
        )
        
        if not result.get("success"):
            raise HTTPException(
                status_code=500,
                detail=result.get("error", "Error al crear incidencia")
            )
        
        return {
            "success": True,
            "message": "Incidencia registrada",
            "incidencia_id": result.get("incidencia_id")
        }
    
    async def importar_desde_excel(self, file_contents: bytes, filename: str) -> Dict[str, Any]:
        """
        Importa incidencias desde un archivo Excel.
        
        COMPORTAMIENTO DOCUMENTADO:
        - La importación es PARCIAL, NO transaccional
        - Si una fila falla, las anteriores ya fueron insertadas
        - Esto permite importar archivos grandes sin perder todo por un error puntual
        - La respuesta incluye lista de errores (max 20) y total de errores
        
        Formato esperado del Excel:
        - Columna A: RFC o ColaboradorID
        - Columna B: Tipo de Incidencia
        - Columna C: Fecha (YYYY-MM-DD o DD/MM/YYYY)
        - Columna D: Monto (opcional)
        - Columna E: Unidades (opcional)
        """
        import openpyxl
        from io import BytesIO
        from datetime import datetime as dt
        
        if not filename.endswith(('.xlsx', '.xls')):
            raise HTTPException(status_code=400, detail="Solo se aceptan archivos Excel (.xlsx, .xls)")
        
        server = await self._get_server()
        
        try:
            wb = openpyxl.load_workbook(BytesIO(file_contents))
            ws = wb.active
            
            # Obtener mapeo de colaboradores
            colaboradores_map = query_obtener_colaboradores_activos_para_importacion(server)
            
            # Obtener tipos válidos del catálogo
            tipos_validos = query_obtener_tipos_incidencias_validos(server)
            
            registros_importados = 0
            errores = []
            
            # Leer filas (empezando en la 2 para saltar encabezado)
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                if not row or not row[0]:  # Fila vacía
                    continue
                
                try:
                    # Columna A: RFC o ID
                    identificador = str(row[0]).strip().upper()
                    colaborador_id = colaboradores_map.get(identificador)
                    
                    if not colaborador_id:
                        errores.append(f"Fila {row_idx}: Colaborador '{row[0]}' no encontrado")
                        continue
                    
                    # Columna B: Tipo
                    tipo = str(row[1]).strip() if row[1] else None
                    if not tipo or tipo not in tipos_validos:
                        errores.append(f"Fila {row_idx}: Tipo de incidencia inválido '{tipo}'")
                        continue
                    
                    # Columna C: Fecha
                    fecha_raw = row[2]
                    if isinstance(fecha_raw, dt):
                        fecha = fecha_raw.strftime('%Y-%m-%d')
                    elif fecha_raw:
                        fecha_str = str(fecha_raw).strip()
                        try:
                            if '/' in fecha_str:
                                fecha = dt.strptime(fecha_str, '%d/%m/%Y').strftime('%Y-%m-%d')
                            else:
                                fecha = dt.strptime(fecha_str, '%Y-%m-%d').strftime('%Y-%m-%d')
                        except ValueError:
                            errores.append(f"Fila {row_idx}: Formato de fecha inválido '{fecha_raw}'")
                            continue
                    else:
                        errores.append(f"Fila {row_idx}: Fecha requerida")
                        continue
                    
                    # Columna D: Monto (opcional)
                    try:
                        monto = float(row[3]) if row[3] and len(row) > 3 else 0
                    except (ValueError, TypeError):
                        monto = 0
                    
                    # Columna E: Unidades (opcional)
                    try:
                        unidades = float(row[4]) if len(row) > 4 and row[4] else 0
                    except (ValueError, TypeError):
                        unidades = 0
                    
                    # Insertar incidencia (NO transaccional - comportamiento documentado)
                    if query_insertar_incidencia_importacion(server, colaborador_id, tipo, monto, unidades, fecha):
                        registros_importados += 1
                    else:
                        errores.append(f"Fila {row_idx}: Error al insertar en BD")
                    
                except Exception as e:
                    errores.append(f"Fila {row_idx}: Error - {str(e)}")
            
            return {
                "success": True,
                "registros_importados": registros_importados,
                "errores": errores[:20],  # Limitar a 20 errores
                "total_errores": len(errores)
            }
            
        except Exception as e:
            logging.error(f"Error importando Excel: {str(e)}")
            raise HTTPException(status_code=500, detail=f"Error procesando archivo")
    
    def generar_plantilla_excel(self) -> bytes:
        """
        Genera una plantilla Excel para importar incidencias.
        
        Returns:
            bytes del archivo Excel
        """
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        from io import BytesIO
        
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Incidencias"
        
        # Encabezados
        headers = ["RFC/ID Colaborador", "Tipo Incidencia", "Fecha (DD/MM/YYYY)", "Monto", "Unidades"]
        header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")
        
        # Ejemplos
        ejemplos = [
            ["XAXX010101000", "Falta", "01/04/2026", 0, 1],
            ["XAXX010101001", "Bono", "01/04/2026", 500, 0],
            ["XAXX010101002", "Horas Extra", "01/04/2026", 150, 2],
        ]
        
        for row_idx, ejemplo in enumerate(ejemplos, 2):
            for col_idx, value in enumerate(ejemplo, 1):
                ws.cell(row=row_idx, column=col_idx, value=value)
        
        # Ajustar anchos
        ws.column_dimensions['A'].width = 20
        ws.column_dimensions['B'].width = 18
        ws.column_dimensions['C'].width = 18
        ws.column_dimensions['D'].width = 12
        ws.column_dimensions['E'].width = 12
        
        # Hoja de tipos válidos
        ws2 = wb.create_sheet(title="Tipos Válidos")
        ws2.cell(row=1, column=1, value="Tipos de Incidencia Válidos")
        ws2.cell(row=1, column=1).font = Font(bold=True)
        
        tipos = TIPOS_INCIDENCIA_FALLBACK
        for i, tipo in enumerate(tipos, 2):
            ws2.cell(row=i, column=1, value=tipo)
        
        # Guardar en memoria
        output = BytesIO()
        wb.save(output)
        output.seek(0)
        
        return output.getvalue()


# Instancia singleton del servicio de incidencias
rh_incidencias_service = RHIncidenciasService()


# ============================================================================
# SERVICIO DE ASISTENCIA (FASE 6E-B)
# ============================================================================

from modules.rh.repository import (
    query_listar_asistencias,
    query_registrar_asistencia,
    query_validar_asistencia,
)
from modules.rh.schemas import (
    AsistenciaCreate,
)


class RHAsistenciaService:
    """
    Servicio para gestionar registros de asistencia (reloj checador).
    
    LÓGICA DE NEGOCIO INTACTA (FASE 6E-B):
    - NO se validan duplicados de entrada/salida en el mismo día
    - El sistema actual permite múltiples registros del mismo tipo
    - Esto se documentó explícitamente en la autorización del usuario
    """
    
    async def _get_server(self) -> Dict:
        """Obtiene el servidor EDARSA HUB o lanza excepción."""
        server = await get_edarsa_hub_server()
        if not server:
            raise HTTPException(status_code=404, detail="Servidor EDARSA HUB no configurado")
        return server
    
    async def listar_asistencias(
        self,
        colaborador_id: Optional[int] = None,
        sucursal_id: Optional[int] = None,
        fecha: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        page: int = 1,
        limit: int = 100,
        allowed_sucursal_ids: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """
        Lista registros del reloj checador con filtros y paginación.
        
        Parámetros de filtro:
        - colaborador_id: Filtrar por colaborador
        - sucursal_id: Filtrar por sucursal
        - fecha: Fecha específica (YYYY-MM-DD)
        - fecha_desde: Fecha inicial (YYYY-MM-DD)
        - fecha_hasta: Fecha final (YYYY-MM-DD)
        """
        if allowed_sucursal_ids is not None:
            try:
                allowed = {int(x) for x in allowed_sucursal_ids if int(x) > 0}
            except (TypeError, ValueError):
                raise HTTPException(status_code=403, detail="Alcance RH inválido")
            if not allowed:
                raise HTTPException(status_code=403, detail="Sin alcance efectivo de sucursales RH")
            if sucursal_id is not None and int(sucursal_id) not in allowed:
                raise HTTPException(status_code=403, detail="Sucursal fuera de alcance RH")
        server = await self._get_server()
        
        result = query_listar_asistencias(
            server,
            colaborador_id=colaborador_id,
            sucursal_id=sucursal_id,
            fecha=fecha,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
            page=page,
            limit=limit,
            allowed_sucursal_ids=allowed_sucursal_ids,
        )
        
        return {
            "asistencias": result.get("datos", []),
            "total": result.get("total", 0),
            "page": result.get("page", page),
            "limit": result.get("limit", limit)
        }
    
    async def registrar_asistencia(
        self, data: AsistenciaCreate, allowed_sucursal_ids: Optional[List[int]] = None
    ) -> Dict[str, Any]:
        """
        Registra una entrada o salida.
        
        LÓGICA DE NEGOCIO INTACTA:
        - NO se validan duplicados de entrada/salida en el mismo día
        - El tipo_registro ya fue validado por Pydantic (Entrada/Salida)
        - La geolocalización es opcional sin formato forzado
        """
        if allowed_sucursal_ids is not None:
            try:
                allowed_sucursal_ids = sorted({int(x) for x in allowed_sucursal_ids if int(x) > 0})
            except (ValueError, TypeError):
                raise HTTPException(status_code=403, detail="Alcance RH inválido")
            if not allowed_sucursal_ids:
                raise HTTPException(status_code=403, detail="Sin sucursales RH autorizadas")
        server = await self._get_server()
        
        result = query_registrar_asistencia(
            server,
            colaborador_id=data.colaborador_id,
            tipo_registro=data.tipo_registro,
            geolocalizacion=data.geolocalizacion,
            allowed_sucursal_ids=allowed_sucursal_ids,
        )
        
        if not result.get("success"):
            if result.get("error_code") == "COLABORADOR_NO_AUTORIZADO":
                raise HTTPException(status_code=403, detail="Colaborador fuera del alcance RH")
            raise HTTPException(
                status_code=500,
                detail=result.get("error", "Error al registrar asistencia")
            )
        
        return {
            "success": True,
            "message": "Asistencia registrada",
            "check_id": result.get("check_id")
        }
    
    async def validar_asistencia(
        self, check_id: int, allowed_sucursal_ids: Optional[List[int]] = None
    ) -> Dict[str, Any]:
        """Valida la asistencia gerencial con alcance efectivo de sucursales."""
        if allowed_sucursal_ids is not None:
            try:
                allowed = sorted({int(x) for x in allowed_sucursal_ids if int(x) > 0})
            except (TypeError, ValueError):
                raise HTTPException(status_code=403, detail="Alcance RH invalido")
            if not allowed:
                raise HTTPException(status_code=403, detail="Sin sucursales RH autorizadas")
            allowed_sucursal_ids = allowed
        server = await self._get_server()
        result = query_validar_asistencia(
            server, check_id, allowed_sucursal_ids=allowed_sucursal_ids
        )
        if not result.get("success"):
            raise HTTPException(status_code=403, detail="Registro inexistente o fuera de alcance")
        return {"success": True, "message": "Asistencia validada"}



# Instancia singleton del servicio de asistencia
rh_asistencia_service = RHAsistenciaService()



# ============================================================================
# SERVICIO DE FLUJO NÓMINA (FASE 6F-B)
# ============================================================================

from modules.rh.repository import (
    query_listar_flujos_nomina,
    query_verificar_flujo_existente,
    query_obtener_estatus_flujo,
    query_crear_flujo_nomina,
    query_actualizar_estatus_flujo,
)
from modules.rh.schemas import (
    FlujoNominaCreate,
    ValidacionGerenteRequest,
    TRANSICIONES_FLUJO_NOMINA,
)


class RHFlujoNominaService:
    """
    Servicio para gestionar el flujo de nómina por sucursal.
    
    MÁQUINA DE ESTADOS:
    Captura → Enviado_RH → Validacion_Gerente → Autorizacion_DG → Enviado_Tesoreria → Pagado
                     ↓
               Rechazado_Gerente (puede reenviar)
    
    VALIDACIÓN DE TRANSICIONES:
    - Se valida que la transición de estado sea permitida
    - Esto previene saltos de estado absurdos (ej: Captura → Pagado)
    - Las transiciones válidas están definidas en TRANSICIONES_FLUJO_NOMINA
    """
    
    async def _get_server(self) -> Dict:
        """Obtiene el servidor EDARSA HUB o lanza excepción."""
        server = await get_edarsa_hub_server()
        if not server:
            raise HTTPException(status_code=404, detail="Servidor EDARSA HUB no configurado")
        return server
    
    def _validar_transicion(self, estatus_actual: str, estatus_destino: str) -> bool:
        """
        Valida que la transición de estado sea permitida.
        
        Returns:
            True si la transición es válida, False en caso contrario
        """
        transiciones_permitidas = TRANSICIONES_FLUJO_NOMINA.get(estatus_actual, [])
        return estatus_destino in transiciones_permitidas
    
    async def listar_flujos(
        self,
        sucursal_id: Optional[int] = None,
        semana_anio: Optional[int] = None,
        estatus: Optional[str] = None
    ) -> Dict[str, Any]:
        """Lista flujos de nómina con filtros opcionales."""
        server = await self._get_server()
        
        result = query_listar_flujos_nomina(
            server,
            sucursal_id=sucursal_id,
            semana_anio=semana_anio,
            estatus=estatus
        )
        
        return {
            "flujos": result.get("datos", []),
            "total": result.get("total", 0)
        }
    
    async def crear_flujo(self, data: FlujoNominaCreate) -> Dict[str, Any]:
        """
        Crea un nuevo flujo de nómina para una sucursal.
        
        Valida que no exista ya un flujo para la combinación sucursal+semana.
        """
        server = await self._get_server()
        
        # Verificar si ya existe
        if query_verificar_flujo_existente(server, data.sucursal_id, data.semana_anio):
            raise HTTPException(
                status_code=400,
                detail="Ya existe un flujo para esta sucursal y semana"
            )
        
        result = query_crear_flujo_nomina(
            server,
            sucursal_id=data.sucursal_id,
            semana_anio=data.semana_anio
        )
        
        if not result.get("success"):
            raise HTTPException(
                status_code=500,
                detail=result.get("error", "Error al crear flujo de nómina")
            )
        
        return {
            "success": True,
            "message": "Flujo de nómina creado",
            "flujo_id": result.get("flujo_id")
        }
    
    async def _transicion_estado(
        self,
        flujo_id: int,
        estatus_destino: str,
        campo_hora: str,
        mensaje_exito: str,
        motivo_rechazo: Optional[str] = None,
        incrementar_intentos: bool = False
    ) -> Dict[str, Any]:
        """
        Método interno para realizar transiciones de estado con validación.
        
        Valida que la transición sea permitida antes de ejecutarla.
        """
        server = await self._get_server()
        
        # Obtener estatus actual
        estatus_actual = query_obtener_estatus_flujo(server, flujo_id)
        
        if estatus_actual is None:
            raise HTTPException(status_code=404, detail="Flujo de nómina no encontrado")
        
        # Validar transición
        if not self._validar_transicion(estatus_actual, estatus_destino):
            raise HTTPException(
                status_code=400,
                detail=f"Transición no permitida: {estatus_actual} → {estatus_destino}"
            )
        
        # Ejecutar transición
        result = query_actualizar_estatus_flujo(
            server,
            flujo_id=flujo_id,
            nuevo_estatus=estatus_destino,
            campo_hora=campo_hora,
            motivo_rechazo=motivo_rechazo,
            incrementar_intentos=incrementar_intentos
        )
        
        if not result.get("success"):
            raise HTTPException(
                status_code=500,
                detail=result.get("error", "Error al actualizar flujo")
            )
        
        return {"success": True, "message": mensaje_exito}
    
    async def enviar_a_rh(self, flujo_id: int) -> Dict[str, Any]:
        """
        Marca la nómina como enviada a RH.
        
        Transición: Captura → Enviado_RH
                    Rechazado_Gerente → Enviado_RH (reenvío)
        """
        server = await self._get_server()
        
        # Obtener estatus actual para manejar ambos casos
        estatus_actual = query_obtener_estatus_flujo(server, flujo_id)
        
        if estatus_actual is None:
            raise HTTPException(status_code=404, detail="Flujo de nómina no encontrado")
        
        # Permitir transición desde Captura o Rechazado_Gerente
        if estatus_actual not in ["Captura", "Rechazado_Gerente"]:
            raise HTTPException(
                status_code=400,
                detail=f"Transición no permitida: {estatus_actual} → Enviado_RH"
            )
        
        result = query_actualizar_estatus_flujo(
            server,
            flujo_id=flujo_id,
            nuevo_estatus="Enviado_RH",
            campo_hora="Hora_Entrega_RH"
        )
        
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("error"))
        
        return {"success": True, "message": "Nómina enviada a RH"}
    
    async def validar_gerente(self, flujo_id: int, data: ValidacionGerenteRequest) -> Dict[str, Any]:
        """
        Validación o rechazo de nómina por gerente.
        
        Transición si aprobado=True: Enviado_RH → Validacion_Gerente
        Transición si aprobado=False: Enviado_RH → Rechazado_Gerente (+1 intento)
        """
        if data.aprobado:
            return await self._transicion_estado(
                flujo_id=flujo_id,
                estatus_destino="Validacion_Gerente",
                campo_hora="Hora_Validacion_Gerente",
                mensaje_exito="Nómina validada"
            )
        else:
            return await self._transicion_estado(
                flujo_id=flujo_id,
                estatus_destino="Rechazado_Gerente",
                campo_hora="Hora_Validacion_Gerente",
                mensaje_exito="Nómina rechazada",
                motivo_rechazo=data.motivo_rechazo,
                incrementar_intentos=True
            )
    
    async def autorizar_dg(self, flujo_id: int) -> Dict[str, Any]:
        """
        Autorización de nómina por Dirección General.
        
        Transición: Validacion_Gerente → Autorizacion_DG
        """
        return await self._transicion_estado(
            flujo_id=flujo_id,
            estatus_destino="Autorizacion_DG",
            campo_hora="Hora_Autorizacion_DG",
            mensaje_exito="Nómina autorizada por DG"
        )
    
    async def enviar_tesoreria(self, flujo_id: int) -> Dict[str, Any]:
        """
        Envía nómina a tesorería para pago.
        
        Transición: Autorizacion_DG → Enviado_Tesoreria
        """
        return await self._transicion_estado(
            flujo_id=flujo_id,
            estatus_destino="Enviado_Tesoreria",
            campo_hora="Hora_Envio_Tesoreria",
            mensaje_exito="Nómina enviada a tesorería"
        )
    
    async def marcar_pagado(self, flujo_id: int) -> Dict[str, Any]:
        """
        Marca la nómina como pagada.
        
        Transición: Enviado_Tesoreria → Pagado (estado final)
        """
        return await self._transicion_estado(
            flujo_id=flujo_id,
            estatus_destino="Pagado",
            campo_hora="Hora_Pago_Ejecutado",
            mensaje_exito="Nómina marcada como pagada"
        )


# Instancia singleton del servicio de flujo nómina
rh_flujo_nomina_service = RHFlujoNominaService()


# ============================================================================
# SERVICIO DE AUDITORÍA + DASHBOARD RH (FASE 6G-B)
# ============================================================================

from modules.rh.repository import (
    query_listar_auditoria_fiscal,
    query_dashboard_rh,
)


class RHAuditoriaService:
    """
    Servicio para gestionar auditoría fiscal y dashboard RH.
    
    Proporciona métricas agregadas de:
    - Auditoría fiscal (alertas de fraude)
    - Dashboard con resumen de colaboradores, incidencias, flujos
    """
    
    async def _get_server(self) -> Dict:
        """Obtiene el servidor EDARSA HUB o lanza excepción."""
        server = await get_edarsa_hub_server()
        if not server:
            raise HTTPException(status_code=404, detail="Servidor EDARSA HUB no configurado")
        return server
    
    async def listar_auditoria(
        self,
        colaborador_id: Optional[int] = None,
        semana: Optional[int] = None,
        solo_alertas: bool = False
    ) -> Dict[str, Any]:
        """Lista auditoría fiscal con filtros opcionales."""
        server = await self._get_server()
        
        result = query_listar_auditoria_fiscal(
            server,
            colaborador_id=colaborador_id,
            semana=semana,
            solo_alertas=solo_alertas
        )
        
        return {
            "auditoria": result.get("datos", []),
            "total": result.get("total", 0),
            "total_alertas": result.get("total_alertas", 0)
        }
    
    async def get_dashboard(self, sucursal_id: Optional[int] = None) -> Dict[str, Any]:
        """Obtiene métricas del dashboard RH."""
        server = await self._get_server()
        
        return query_dashboard_rh(server, sucursal_id=sucursal_id)


# Instancia singleton del servicio de auditoría
rh_auditoria_service = RHAuditoriaService()


# ============================================================================
# SERVICIO DE RECLUTAMIENTO RH (FASE 6H-B)
# ============================================================================

from modules.rh.repository import (
    query_listar_vacantes,
    query_crear_vacante,
    query_actualizar_vacante,
    query_eliminar_vacante,
    query_listar_candidatos,
    query_crear_candidato,
    query_actualizar_candidato,
    query_eliminar_candidato,
    query_dashboard_reclutamiento,
    get_script_reclutamiento,
)
from modules.rh.schemas import (
    VacanteCreate,
    VacanteUpdate,
    CandidatoCreate,
    CandidatoUpdate,
)


class RHReclutamientoService:
    """
    Servicio para gestionar el módulo de reclutamiento.
    
    Incluye CRUD de:
    - Vacantes
    - Candidatos
    - Dashboard de reclutamiento
    """
    
    async def _get_server(self) -> Dict:
        """Obtiene el servidor EDARSA HUB o lanza excepción."""
        server = await get_edarsa_hub_server()
        if not server:
            raise HTTPException(status_code=404, detail="Servidor EDARSA HUB no configurado")
        return server
    
    # -------------------- VACANTES --------------------
    
    async def listar_vacantes(
        self,
        sucursal_id: Optional[int] = None,
        estatus: Optional[str] = None
    ) -> Dict[str, Any]:
        """Lista vacantes con filtros opcionales."""
        try:
            server = await self._get_server()
            result = query_listar_vacantes(server, sucursal_id=sucursal_id, estatus=estatus)
            return {
                "vacantes": result.get("datos", []),
                "total": result.get("total", 0)
            }
        except HTTPException:
            raise
        except Exception:
            return {"vacantes": [], "total": 0, "nota": "Tablas no disponibles"}
    
    async def crear_vacante(self, data: VacanteCreate, creado_por: str) -> Dict[str, Any]:
        """Crea una nueva vacante."""
        server = await self._get_server()
        
        result = query_crear_vacante(
            server,
            sucursal_id=data.sucursal_id,
            puesto_id=data.puesto_id,
            titulo=data.titulo,
            descripcion=data.descripcion,
            requisitos=data.requisitos,
            salario_min=data.salario_min or 0,
            salario_max=data.salario_max or 0,
            tipo_contrato=data.tipo_contrato,
            creado_por=creado_por
        )
        
        return {
            "success": True,
            "message": "Vacante creada",
            "vacante_id": result.get("vacante_id")
        }
    
    async def actualizar_vacante(self, vacante_id: int, data: VacanteUpdate) -> Dict[str, Any]:
        """Actualiza una vacante existente."""
        server = await self._get_server()
        
        result = query_actualizar_vacante(
            server,
            vacante_id=vacante_id,
            titulo=data.titulo,
            descripcion=data.descripcion,
            requisitos=data.requisitos,
            salario_min=data.salario_min,
            salario_max=data.salario_max,
            estatus=data.estatus
        )
        
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "Error al actualizar"))
        
        return {"success": True, "message": "Vacante actualizada"}
    
    async def eliminar_vacante(self, vacante_id: int) -> Dict[str, Any]:
        """Elimina una vacante y sus candidatos asociados."""
        server = await self._get_server()
        
        result = query_eliminar_vacante(server, vacante_id)
        
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "Error al eliminar"))
        
        return {"success": True, "message": "Vacante eliminada"}
    
    # -------------------- CANDIDATOS --------------------
    
    async def listar_candidatos(
        self,
        vacante_id: Optional[int] = None,
        estatus: Optional[str] = None
    ) -> Dict[str, Any]:
        """Lista candidatos con filtros opcionales."""
        try:
            server = await self._get_server()
            result = query_listar_candidatos(server, vacante_id=vacante_id, estatus=estatus)
            return {
                "candidatos": result.get("datos", []),
                "total": result.get("total", 0)
            }
        except HTTPException:
            raise
        except Exception:
            return {"candidatos": [], "total": 0, "nota": "Tablas no disponibles"}
    
    async def crear_candidato(self, data: CandidatoCreate) -> Dict[str, Any]:
        """Registra un nuevo candidato."""
        server = await self._get_server()
        
        result = query_crear_candidato(
            server,
            vacante_id=data.vacante_id,
            nombre=data.nombre,
            email=data.email,
            telefono=data.telefono,
            cv_url=data.cv_url
        )
        
        return {
            "success": True,
            "message": "Candidato registrado",
            "candidato_id": result.get("candidato_id")
        }
    
    async def actualizar_candidato(self, candidato_id: int, data: CandidatoUpdate) -> Dict[str, Any]:
        """Actualiza un candidato existente."""
        server = await self._get_server()
        
        result = query_actualizar_candidato(
            server,
            candidato_id=candidato_id,
            estatus=data.estatus,
            puntuacion=data.puntuacion,
            notas=data.notas,
            fecha_entrevista=data.fecha_entrevista,
            entrevistador=data.entrevistador
        )
        
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "Error al actualizar"))
        
        return {"success": True, "message": "Candidato actualizado"}
    
    async def eliminar_candidato(self, candidato_id: int) -> Dict[str, Any]:
        """Elimina un candidato."""
        server = await self._get_server()
        
        result = query_eliminar_candidato(server, candidato_id)
        
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "Error al eliminar"))
        
        return {"success": True, "message": "Candidato eliminado"}
    
    # -------------------- DASHBOARD --------------------
    
    async def get_dashboard(self) -> Dict[str, Any]:
        """Obtiene métricas del dashboard de reclutamiento."""
        try:
            server = await self._get_server()
            return query_dashboard_reclutamiento(server)
        except HTTPException:
            raise
        except Exception:
            return {
                "vacantes_por_estatus": [],
                "candidatos_por_estatus": [],
                "top_vacantes": [],
                "nota": "Tablas no disponibles"
            }
    
    def get_script_inicializacion(self) -> str:
        """Retorna el script SQL para crear las tablas de reclutamiento."""
        return get_script_reclutamiento()


# Instancia singleton del servicio de reclutamiento
rh_reclutamiento_service = RHReclutamientoService()