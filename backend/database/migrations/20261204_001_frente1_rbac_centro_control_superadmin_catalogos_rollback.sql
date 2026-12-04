-- ============================================================================
-- ROLLBACK SEGURO — FRENTE 1 INFRAESTRUCTURA ADMINISTRATIVA (DEV ONLY)
-- ============================================================================
SET XACT_ABORT ON;
BEGIN TRANSACTION;

DECLARE @ModCentroControl INT = (SELECT TOP 1 ModuloID FROM dbo.Usuario_Modulos WHERE CodigoModulo = 'centro_control');
DECLARE @RolSuperAdmin INT = (SELECT TOP 1 RolID FROM dbo.Usuario_Roles WHERE CodigoRol = 'SUPERADMIN');
DECLARE @AccEditar INT = (SELECT TOP 1 AccionID FROM dbo.Usuario_Acciones WHERE CodigoAccion = 'EDITAR');
DECLARE @AccEjecutar INT = (SELECT TOP 1 AccionID FROM dbo.Usuario_Acciones WHERE CodigoAccion = 'EJECUTAR');

IF @ModCentroControl IS NOT NULL AND @RolSuperAdmin IS NOT NULL
BEGIN
    UPDATE dbo.Usuario_PermisosRolModulo
    SET Activo = 0, Permitido = 0, FechaModificacion = SYSDATETIME()
    WHERE RolID = @RolSuperAdmin
      AND ModuloID = @ModCentroControl
      AND AccionID IN (@AccEditar, @AccEjecutar);
END;

-- Las tablas de catalogos SAT/Medida/CentroCosto solo se eliminan si estan vacias de datos productivos.
COMMIT TRANSACTION;
