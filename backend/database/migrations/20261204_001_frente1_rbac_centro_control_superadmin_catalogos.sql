-- ============================================================================
-- EDARSAHUB BOS — FRENTE 1 INFRAESTRUCTURA ADMINISTRATIVA (DEV ONLY)
-- Migracion idempotente y transaccional validada pre-consentimiento Gate19:
--   1. Sembrar acciones canonicas EDITAR (AccionID=3) y EJECUTAR (AccionID=10)
--      del modulo centro_control para SUPERADMIN usando esquema real
--      (FechaAlta, CreatedBy='FRENTE1_SQL_MIGRATION').
--   2. Reconciliar exclusivamente las 65 filas de SUPERADMIN desactivadas por
--      sobrescritura masiva de UI (Activo=0, Permitido=0, ModifiedBy='admin-sql')
--      donde otro rol activo conserva Activo=1 y Permitido=1.
--      NUNCA reactiva restricciones explicitas activas (Activo=1, Permitido=0)
--      ni revocaciones manuales fuera de ModifiedBy='admin-sql'.
--   3. Provisionar con idempotencia por fila las 5 tablas faltantes de Catalogos
--      Maestros (Global_Cat_UnidadesMedida, Global_Cat_CentrosCosto,
--      Global_Cat_MetodoPagoSAT, Global_Cat_UsoCFDI, Global_Cat_RegimenFiscal).
--      NO crea Global_Cat_Empresas (dbo.Sistema_Empresas es la unica autoridad).
--      Los catalogos opcionales NO bloquean altas de servidores ni almacenes.
-- REQUIERE CONSENTIMIENTO HUMANO SQL_MIGRATION_DEVELOPMENT (DEDICATED_ONLY).
-- PRODUCCION ESTRICTAMENTE PROHIBIDA.
-- ============================================================================
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    -- 1. Centro de Control: permisos separados EDITAR y EJECUTAR para SUPERADMIN
    DECLARE @ModCentroControl INT = (
        SELECT TOP 1 ModuloID
        FROM dbo.Usuario_Modulos
        WHERE CodigoModulo = 'centro_control' AND Activo = 1
    );
    DECLARE @RolSuperAdmin INT = (
        SELECT TOP 1 RolID
        FROM dbo.Usuario_Roles
        WHERE CodigoRol = 'SUPERADMIN' AND Activo = 1
    );
    DECLARE @AccEditar SMALLINT = (
        SELECT TOP 1 AccionID
        FROM dbo.Usuario_Acciones
        WHERE CodigoAccion = 'EDITAR' AND Activo = 1
    );
    DECLARE @AccEjecutar SMALLINT = (
        SELECT TOP 1 AccionID
        FROM dbo.Usuario_Acciones
        WHERE CodigoAccion = 'EJECUTAR' AND Activo = 1
    );

    IF @ModCentroControl IS NOT NULL AND @RolSuperAdmin IS NOT NULL
    BEGIN
        IF @AccEditar IS NOT NULL AND NOT EXISTS (
            SELECT 1
            FROM dbo.Usuario_PermisosRolModulo
            WHERE RolID = @RolSuperAdmin
              AND ModuloID = @ModCentroControl
              AND AccionID = @AccEditar
        )
        BEGIN
            INSERT INTO dbo.Usuario_PermisosRolModulo (
                RolID, ModuloID, AccionID, Permitido,
                RestriccionPropietario, RestriccionSucursal, RequiereAutorizacion,
                Activo, FechaAlta, CreatedBy
            )
            VALUES (
                @RolSuperAdmin, @ModCentroControl, @AccEditar, 1,
                0, 0, 0,
                1, SYSDATETIME(), 'FRENTE1_SQL_MIGRATION'
            );
        END
        ELSE IF @AccEditar IS NOT NULL
        BEGIN
            UPDATE dbo.Usuario_PermisosRolModulo
            SET Activo = 1,
                Permitido = 1,
                FechaModificacion = SYSDATETIME(),
                ModifiedBy = 'FRENTE1_SQL_MIGRATION'
            WHERE RolID = @RolSuperAdmin
              AND ModuloID = @ModCentroControl
              AND AccionID = @AccEditar
              AND CreatedBy = 'FRENTE1_SQL_MIGRATION'
              AND (Activo = 0 OR Permitido = 0);
        END;

        IF @AccEjecutar IS NOT NULL AND NOT EXISTS (
            SELECT 1
            FROM dbo.Usuario_PermisosRolModulo
            WHERE RolID = @RolSuperAdmin
              AND ModuloID = @ModCentroControl
              AND AccionID = @AccEjecutar
        )
        BEGIN
            INSERT INTO dbo.Usuario_PermisosRolModulo (
                RolID, ModuloID, AccionID, Permitido,
                RestriccionPropietario, RestriccionSucursal, RequiereAutorizacion,
                Activo, FechaAlta, CreatedBy
            )
            VALUES (
                @RolSuperAdmin, @ModCentroControl, @AccEjecutar, 1,
                0, 0, 0,
                1, SYSDATETIME(), 'FRENTE1_SQL_MIGRATION'
            );
        END
        ELSE IF @AccEjecutar IS NOT NULL
        BEGIN
            UPDATE dbo.Usuario_PermisosRolModulo
            SET Activo = 1,
                Permitido = 1,
                FechaModificacion = SYSDATETIME(),
                ModifiedBy = 'FRENTE1_SQL_MIGRATION'
            WHERE RolID = @RolSuperAdmin
              AND ModuloID = @ModCentroControl
              AND AccionID = @AccEjecutar
              AND CreatedBy = 'FRENTE1_SQL_MIGRATION'
              AND (Activo = 0 OR Permitido = 0);
        END;
    END;

    -- 2. Reconciliar exclusivamente las filas de SUPERADMIN desactivadas por
    --    sobrescritura masiva de admin-sql (2026-07-29 23:51:59) donde otro rol
    --    activo mantiene Activo=1 y Permitido=1 (65 filas auditadas).
    --    Preserva intacta cualquier restriccion explicita (Activo=1, Permitido=0)
    --    y cualquier permiso sin otro rol activo (39 filas).
    IF @RolSuperAdmin IS NOT NULL
    BEGIN
        UPDATE prm_sa
        SET prm_sa.Activo = 1,
            prm_sa.Permitido = 1,
            prm_sa.FechaModificacion = SYSDATETIME(),
            prm_sa.ModifiedBy = 'FRENTE1_SQL_MIGRATION'
        FROM dbo.Usuario_PermisosRolModulo prm_sa
        WHERE prm_sa.RolID = @RolSuperAdmin
          AND prm_sa.Activo = 0
          AND prm_sa.Permitido = 0
          AND prm_sa.ModifiedBy = 'admin-sql'
          AND EXISTS (
              SELECT 1
              FROM dbo.Usuario_PermisosRolModulo prm_other
              INNER JOIN dbo.Usuario_Roles r_other
                  ON r_other.RolID = prm_other.RolID
                 AND r_other.Activo = 1
              WHERE prm_other.ModuloID = prm_sa.ModuloID
                AND prm_other.AccionID = prm_sa.AccionID
                AND prm_other.Activo = 1
                AND prm_other.Permitido = 1
          );
    END;

    -- 3. Catalogos Maestros faltantes (creacion e insercion idempotentes)
    --    dbo.Sistema_Empresas ya existe y es la unica fuente canonica de empresas.
    IF OBJECT_ID('dbo.Global_Cat_UnidadesMedida', 'U') IS NULL
    BEGIN
        CREATE TABLE dbo.Global_Cat_UnidadesMedida (
            UnidadMedidaID INT IDENTITY(1,1) PRIMARY KEY,
            ClaveSAT VARCHAR(10) NOT NULL UNIQUE,
            Nombre VARCHAR(50) NOT NULL,
            Descripcion VARCHAR(150) NULL,
            Activo BIT NOT NULL DEFAULT 1
        );
    END;

    INSERT INTO dbo.Global_Cat_UnidadesMedida (ClaveSAT, Nombre, Descripcion)
    SELECT v.ClaveSAT, v.Nombre, v.Descripcion
    FROM (VALUES
        ('H87', 'Pieza', 'Unidad'),
        ('KGM', 'Kilogramo', 'Kilogramo'),
        ('LTR', 'Litro', 'Litro'),
        ('MTR', 'Metro', 'Metro'),
        ('E48', 'Servicio', 'Unidad de servicio'),
        ('ACT', 'Actividad', 'Unidad de actividad'),
        ('XBX', 'Caja', 'Caja'),
        ('XPK', 'Paquete', 'Paquete')
    ) AS v(ClaveSAT, Nombre, Descripcion)
    WHERE NOT EXISTS (
        SELECT 1 FROM dbo.Global_Cat_UnidadesMedida t WHERE t.ClaveSAT = v.ClaveSAT
    );

    IF OBJECT_ID('dbo.Global_Cat_CentrosCosto', 'U') IS NULL
    BEGIN
        CREATE TABLE dbo.Global_Cat_CentrosCosto (
            CentroCostoID INT IDENTITY(1,1) PRIMARY KEY,
            Codigo VARCHAR(20) NOT NULL,
            Nombre VARCHAR(100) NOT NULL,
            Descripcion VARCHAR(250) NULL,
            EmpresaID INT NULL REFERENCES dbo.Sistema_Empresas(EmpresaID),
            Activo BIT NOT NULL DEFAULT 1,
            FechaAlta DATETIME2 NOT NULL DEFAULT SYSDATETIME(),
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
    END;

    INSERT INTO dbo.Global_Cat_MetodoPagoSAT (Clave, Descripcion)
    SELECT v.Clave, v.Descripcion
    FROM (VALUES
        ('PUE', 'Pago en una sola exhibicion'),
        ('PPD', 'Pago en parcialidades o diferido')
    ) AS v(Clave, Descripcion)
    WHERE NOT EXISTS (
        SELECT 1 FROM dbo.Global_Cat_MetodoPagoSAT t WHERE t.Clave = v.Clave
    );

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
    END;

    INSERT INTO dbo.Global_Cat_UsoCFDI (Clave, Descripcion, AplicaFisica, AplicaMoral)
    SELECT v.Clave, v.Descripcion, v.AplicaFisica, v.AplicaMoral
    FROM (VALUES
        ('G01', 'Adquisicion de mercancias', 1, 1),
        ('G02', 'Devoluciones, descuentos o bonificaciones', 1, 1),
        ('G03', 'Gastos en general', 1, 1),
        ('I01', 'Construcciones', 1, 1),
        ('I04', 'Equipo de computo y accesorios', 1, 1),
        ('S01', 'Sin efectos fiscales', 1, 1),
        ('CP01', 'Pagos', 1, 1)
    ) AS v(Clave, Descripcion, AplicaFisica, AplicaMoral)
    WHERE NOT EXISTS (
        SELECT 1 FROM dbo.Global_Cat_UsoCFDI t WHERE t.Clave = v.Clave
    );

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
    END;

    INSERT INTO dbo.Global_Cat_RegimenFiscal (Clave, Descripcion, AplicaFisica, AplicaMoral)
    SELECT v.Clave, v.Descripcion, v.AplicaFisica, v.AplicaMoral
    FROM (VALUES
        ('601', 'General de Ley Personas Morales', 0, 1),
        ('603', 'Personas Morales con Fines no Lucrativos', 0, 1),
        ('605', 'Sueldos y Salarios e Ingresos Asimilados a Salarios', 1, 0),
        ('606', 'Arrendamiento', 1, 0),
        ('612', 'Personas Fisicas con Actividades Empresariales y Profesionales', 1, 0),
        ('616', 'Sin obligaciones fiscales', 1, 0),
        ('626', 'Regimen Simplificado de Confianza', 1, 1)
    ) AS v(Clave, Descripcion, AplicaFisica, AplicaMoral)
    WHERE NOT EXISTS (
        SELECT 1 FROM dbo.Global_Cat_RegimenFiscal t WHERE t.Clave = v.Clave
    );

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
