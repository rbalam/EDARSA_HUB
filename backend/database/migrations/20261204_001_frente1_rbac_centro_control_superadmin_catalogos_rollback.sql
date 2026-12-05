-- ============================================================================
-- ROLLBACK DETERMINISTA Y NO DESTRUCTIVO — FRENTE 1 (DEV ONLY)
-- Revierte unicamente las filas marcadas por FRENTE1_SQL_MIGRATION sin eliminar tablas.
-- ============================================================================
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    DECLARE @ModCentroControl INT = (
        SELECT TOP 1 ModuloID
        FROM dbo.Usuario_Modulos
        WHERE CodigoModulo = 'centro_control'
    );
    DECLARE @RolSuperAdmin INT = (
        SELECT TOP 1 RolID
        FROM dbo.Usuario_Roles
        WHERE CodigoRol = 'SUPERADMIN'
    );
    DECLARE @AccEditar SMALLINT = (
        SELECT TOP 1 AccionID
        FROM dbo.Usuario_Acciones
        WHERE CodigoAccion = 'EDITAR'
    );
    DECLARE @AccEjecutar SMALLINT = (
        SELECT TOP 1 AccionID
        FROM dbo.Usuario_Acciones
        WHERE CodigoAccion = 'EJECUTAR'
    );

    -- 1. Desactivar permisos EDITAR/EJECUTAR insertados por FRENTE1_SQL_MIGRATION
    IF @ModCentroControl IS NOT NULL AND @RolSuperAdmin IS NOT NULL
    BEGIN
        UPDATE dbo.Usuario_PermisosRolModulo
        SET Activo = 0,
            Permitido = 0,
            FechaModificacion = SYSDATETIME(),
            ModifiedBy = 'FRENTE1_SQL_ROLLBACK'
        WHERE RolID = @RolSuperAdmin
          AND ModuloID = @ModCentroControl
          AND AccionID IN (@AccEditar, @AccEjecutar)
          AND CreatedBy = 'FRENTE1_SQL_MIGRATION';
    END;

    -- 2. Revertir unicamente las filas reconciliadas por FRENTE1_SQL_MIGRATION
    IF @RolSuperAdmin IS NOT NULL
    BEGIN
        UPDATE dbo.Usuario_PermisosRolModulo
        SET Activo = 0,
            Permitido = 0,
            FechaModificacion = SYSDATETIME(),
            ModifiedBy = 'admin-sql'
        WHERE RolID = @RolSuperAdmin
          AND ModifiedBy = 'FRENTE1_SQL_MIGRATION';
    END;

    -- 3. Desactivar registros semilla sin eliminar tablas ni datos capturados
    IF OBJECT_ID('dbo.Global_Cat_UnidadesMedida', 'U') IS NOT NULL
        UPDATE dbo.Global_Cat_UnidadesMedida SET Activo = 0 WHERE ClaveSAT IN ('H87','KGM','LTR','MTR','E48','ACT','XBX','XPK');
    IF OBJECT_ID('dbo.Global_Cat_MetodoPagoSAT', 'U') IS NOT NULL
        UPDATE dbo.Global_Cat_MetodoPagoSAT SET Activo = 0 WHERE Clave IN ('PUE','PPD');
    IF OBJECT_ID('dbo.Global_Cat_UsoCFDI', 'U') IS NOT NULL
        UPDATE dbo.Global_Cat_UsoCFDI SET Activo = 0 WHERE Clave IN ('G01','G02','G03','I01','I04','S01','CP01');
    IF OBJECT_ID('dbo.Global_Cat_RegimenFiscal', 'U') IS NOT NULL
        UPDATE dbo.Global_Cat_RegimenFiscal SET Activo = 0 WHERE Clave IN ('601','603','605','606','612','616','626');

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
