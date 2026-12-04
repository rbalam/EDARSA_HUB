-- ============================================================================
-- EDARSAHUB BOS — FRENTE 1 INFRAESTRUCTURA ADMINISTRATIVA (DEV ONLY)
-- Migracion idempotente para:
--   1. Sembrar acciones EDITAR y EJECUTAR del modulo centro_control para SUPERADMIN
--   2. Reconciliar filas inactivas (Activo=0, Permitido=0) de SUPERADMIN respecto
--      a permisos activos de otros roles, preservando restricciones explicitas (Activo=1, Permitido=0)
--   3. Provisionar las 5 tablas faltantes de Catalogos Maestros SAT/Medida/CentroCosto
--      (SIN crear Global_Cat_Empresas; dbo.Sistema_Empresas es la unica fuente canonica)
-- REQUIERE AUTORIZACION EXPLICITA SQL_MIGRATION_DEVELOPMENT ANTES DE EJECUTAR.
-- NO EJECUTAR EN PRODUCCION.
-- ============================================================================
SET XACT_ABORT ON;
BEGIN TRANSACTION;

-- 1. Centro de Control: permisos separados EDITAR y EJECUTAR para SUPERADMIN
DECLARE @ModCentroControl INT = (SELECT TOP 1 ModuloID FROM dbo.Usuario_Modulos WHERE CodigoModulo = 'centro_control' AND Activo = 1);
DECLARE @RolSuperAdmin INT = (SELECT TOP 1 RolID FROM dbo.Usuario_Roles WHERE CodigoRol = 'SUPERADMIN' AND Activo = 1);
DECLARE @AccEditar INT = (SELECT TOP 1 AccionID FROM dbo.Usuario_Acciones WHERE CodigoAccion = 'EDITAR' AND Activo = 1);
DECLARE @AccEjecutar INT = (SELECT TOP 1 AccionID FROM dbo.Usuario_Acciones WHERE CodigoAccion = 'EJECUTAR' AND Activo = 1);

IF @ModCentroControl IS NOT NULL AND @RolSuperAdmin IS NOT NULL
BEGIN
    IF @AccEditar IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM dbo.Usuario_PermisosRolModulo
        WHERE RolID = @RolSuperAdmin AND ModuloID = @ModCentroControl AND AccionID = @AccEditar
    )
    BEGIN
        INSERT INTO dbo.Usuario_PermisosRolModulo (RolID, ModuloID, AccionID, Permitido, Activo, FechaCreacion)
        VALUES (@RolSuperAdmin, @ModCentroControl, @AccEditar, 1, 1, SYSDATETIME());
    END;

    IF @AccEjecutar IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM dbo.Usuario_PermisosRolModulo
        WHERE RolID = @RolSuperAdmin AND ModuloID = @ModCentroControl AND AccionID = @AccEjecutar
    )
    BEGIN
        INSERT INTO dbo.Usuario_PermisosRolModulo (RolID, ModuloID, AccionID, Permitido, Activo, FechaCreacion)
        VALUES (@RolSuperAdmin, @ModCentroControl, @AccEjecutar, 1, 1, SYSDATETIME());
    END;
END;

-- 2. Reconciliar filas legacy soft-deleted (Activo=0, Permitido=0) de SUPERADMIN
--    que estan activas y permitidas en otro rol activo.
--    Nunca sobrescribe una restriccion explicita activa (Activo=1, Permitido=0).
IF @RolSuperAdmin IS NOT NULL
BEGIN
    UPDATE prm_sa
    SET prm_sa.Activo = 1,
        prm_sa.Permitido = 1,
        prm_sa.FechaModificacion = SYSDATETIME()
    FROM dbo.Usuario_PermisosRolModulo prm_sa
    WHERE prm_sa.RolID = @RolSuperAdmin
      AND prm_sa.Activo = 0
      AND prm_sa.Permitido = 0
      AND EXISTS (
          SELECT 1
          FROM dbo.Usuario_PermisosRolModulo prm_other
          INNER JOIN dbo.Usuario_Roles r_other ON r_other.RolID = prm_other.RolID AND r_other.Activo = 1
          WHERE prm_other.ModuloID = prm_sa.ModuloID
            AND prm_other.AccionID = prm_sa.AccionID
            AND prm_other.Activo = 1
            AND prm_other.Permitido = 1
      );
END;

-- 3. Catalogos Maestros faltantes (Unidades de Medida, Centros de Costo, SAT CFDI / Regimen)
IF OBJECT_ID('dbo.Global_Cat_UnidadesMedida', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.Global_Cat_UnidadesMedida (
        UnidadMedidaID INT IDENTITY(1,1) PRIMARY KEY,
        ClaveSAT VARCHAR(10) NOT NULL UNIQUE,
        Nombre VARCHAR(50) NOT NULL,
        Descripcion VARCHAR(150) NULL,
        Activo BIT NOT NULL DEFAULT 1
    );
    INSERT INTO dbo.Global_Cat_UnidadesMedida (ClaveSAT, Nombre, Descripcion) VALUES
    ('H87', 'Pieza', 'Unidad'),
    ('KGM', 'Kilogramo', 'Kilogramo'),
    ('LTR', 'Litro', 'Litro'),
    ('MTR', 'Metro', 'Metro'),
    ('E48', 'Servicio', 'Unidad de servicio'),
    ('ACT', 'Actividad', 'Unidad de actividad'),
    ('XBX', 'Caja', 'Caja'),
    ('XPK', 'Paquete', 'Paquete');
END;

IF OBJECT_ID('dbo.Global_Cat_CentrosCosto', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.Global_Cat_CentrosCosto (
        CentroCostoID INT IDENTITY(1,1) PRIMARY KEY,
        Codigo VARCHAR(20) NOT NULL,
        Nombre VARCHAR(100) NOT NULL,
        Descripcion VARCHAR(250) NULL,
        EmpresaID INT NULL REFERENCES dbo.Sistema_Empresas(EmpresaID),
        Activo BIT NOT NULL DEFAULT 1,
        FechaAlta DATETIME2 NOT NULL DEFAULT GETDATE(),
        CONSTRAINT UQ_CentroCosto_Codigo_Empresa UNIQUE (Codigo, EmpresaID)
    );
END;

IF OBJECT_ID('dbo.Global_Cat_MetodoPagoSAT', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.Global_Cat_MetodoPagoSAT (
        MetodoPagoID INT IDENTITY(1,1) PRIMARY KEY,
        Clave VARCHAR(5) NOT NULL UNIQUE,
        Descripcion VARCHAR(100) NOT NULL,
        Activo BIT NOT NULL DEFAULT 1
    );
    INSERT INTO dbo.Global_Cat_MetodoPagoSAT (Clave, Descripcion) VALUES
    ('PUE', 'Pago en una sola exhibición'),
    ('PPD', 'Pago en parcialidades o diferido');
END;

IF OBJECT_ID('dbo.Global_Cat_UsoCFDI', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.Global_Cat_UsoCFDI (
        UsoCFDIID INT IDENTITY(1,1) PRIMARY KEY,
        Clave VARCHAR(5) NOT NULL UNIQUE,
        Descripcion VARCHAR(150) NOT NULL,
        AplicaFisica BIT NOT NULL DEFAULT 1,
        AplicaMoral BIT NOT NULL DEFAULT 1,
        Activo BIT NOT NULL DEFAULT 1
    );
    INSERT INTO dbo.Global_Cat_UsoCFDI (Clave, Descripcion, AplicaFisica, AplicaMoral) VALUES
    ('G01', 'Adquisición de mercancías', 1, 1),
    ('G02', 'Devoluciones, descuentos o bonificaciones', 1, 1),
    ('G03', 'Gastos en general', 1, 1),
    ('I01', 'Construcciones', 1, 1),
    ('I04', 'Equipo de cómputo y accesorios', 1, 1),
    ('S01', 'Sin efectos fiscales', 1, 1),
    ('CP01', 'Pagos', 1, 1);
END;

IF OBJECT_ID('dbo.Global_Cat_RegimenFiscal', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.Global_Cat_RegimenFiscal (
        RegimenFiscalID INT IDENTITY(1,1) PRIMARY KEY,
        Clave VARCHAR(5) NOT NULL UNIQUE,
        Descripcion VARCHAR(200) NOT NULL,
        AplicaFisica BIT NOT NULL DEFAULT 1,
        AplicaMoral BIT NOT NULL DEFAULT 1,
        Activo BIT NOT NULL DEFAULT 1
    );
    INSERT INTO dbo.Global_Cat_RegimenFiscal (Clave, Descripcion, AplicaFisica, AplicaMoral) VALUES
    ('601', 'General de Ley Personas Morales', 0, 1),
    ('603', 'Personas Morales con Fines no Lucrativos', 0, 1),
    ('605', 'Sueldos y Salarios e Ingresos Asimilados a Salarios', 1, 0),
    ('606', 'Arrendamiento', 1, 0),
    ('612', 'Personas Físicas con Actividades Empresariales y Profesionales', 1, 0),
    ('616', 'Sin obligaciones fiscales', 1, 0),
    ('626', 'Régimen Simplificado de Confianza', 1, 1);
END;

COMMIT TRANSACTION;
