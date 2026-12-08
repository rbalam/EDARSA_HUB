-- EDARSAHUB BOS - RH ASISTENCIA Gate3A RBAC - Development-only migration.
-- REVIEWED ARTIFACT ONLY. Never run against a SQL DB used by Production.
-- Requires dedicated Development SQL database, approved SQL migration scope,
-- dedicated least-privileged writer and separate canonical rollback consent.
SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    DECLARE @ModuloID INT, @AccionID INT;
    DECLARE @Objetivos TABLE (CodigoRol VARCHAR(64) NOT NULL PRIMARY KEY);

    INSERT INTO @Objetivos (CodigoRol) VALUES ('SUPERADMIN'), ('DIRECCION');

    IF (SELECT COUNT(*) FROM dbo.Usuario_Roles r
        INNER JOIN @Objetivos o ON o.CodigoRol = r.CodigoRol
        WHERE ISNULL(r.Activo, 0) = 1) <> 2
        THROW 51001, 'Los dos roles objetivo deben existir y estar activos.', 1;

    IF (SELECT COUNT(*) FROM dbo.Usuario_Modulos
        WHERE LOWER(CodigoModulo) = 'recursos_humanos' AND Activo = 1) <> 1
        THROW 51002, 'Modulo recursos_humanos activo inexistente o ambiguo.', 1;

    IF (SELECT COUNT(*) FROM dbo.Usuario_Acciones
        WHERE UPPER(CodigoAccion) = 'VALIDAR' AND Activo = 1) <> 1
        THROW 51003, 'Accion VALIDAR activa inexistente o ambigua.', 1;

    SELECT @ModuloID = ModuloID FROM dbo.Usuario_Modulos
        WHERE LOWER(CodigoModulo) = 'recursos_humanos' AND Activo = 1;
    SELECT @AccionID = AccionID FROM dbo.Usuario_Acciones
        WHERE UPPER(CodigoAccion) = 'VALIDAR' AND Activo = 1;

    -- Existing rows owned by anyone else remain untouched, including denies.
    IF EXISTS (
        SELECT 1
        FROM dbo.Usuario_PermisosRolModulo p WITH (UPDLOCK, HOLDLOCK)
        INNER JOIN dbo.Usuario_Roles r ON r.RolID = p.RolID
        INNER JOIN @Objetivos o ON o.CodigoRol = r.CodigoRol
        WHERE p.ModuloID = @ModuloID AND p.AccionID = @AccionID
          AND (
             ISNULL(p.CreatedBy, '') <> 'RH_ASISTENCIA_VALIDAR_G3A_R1'
             OR ISNULL(p.Activo, 0) <> 1 OR ISNULL(p.Permitido, 0) <> 1
             OR ISNULL(p.RestriccionSucursal, 0) <> 1
             OR ISNULL(p.RestriccionPropietario, 0) <> 0
             OR ISNULL(p.RequiereAutorizacion, 0) <> 0
             OR p.NivelAutorizacionRequerido IS NOT NULL
             OR p.ModifiedBy IS NOT NULL
          )
    )
        THROW 51004, 'Colision con permiso preexistente o modificado; no sobrescribir.', 1;

    INSERT INTO dbo.Usuario_PermisosRolModulo
        (RolID, ModuloID, AccionID, Permitido, RestriccionPropietario,
         RestriccionSucursal, RequiereAutorizacion, NivelAutorizacionRequerido,
         Activo, FechaAlta, CreatedBy)
    SELECT r.RolID, @ModuloID, @AccionID, 1, 0, 1, 0, NULL,
           1, SYSUTCDATETIME(), 'RH_ASISTENCIA_VALIDAR_G3A_R1'
    FROM dbo.Usuario_Roles r
    INNER JOIN @Objetivos o ON o.CodigoRol = r.CodigoRol
    WHERE r.Activo = 1
      AND NOT EXISTS (
          SELECT 1 FROM dbo.Usuario_PermisosRolModulo p WITH (UPDLOCK, HOLDLOCK)
          WHERE p.RolID = r.RolID AND p.ModuloID = @ModuloID
            AND p.AccionID = @AccionID
      );

    -- Strict postcondition, also rejects duplicate rows for either role.
    IF (SELECT COUNT_BIG(*) FROM dbo.Usuario_PermisosRolModulo p
        INNER JOIN dbo.Usuario_Roles r ON r.RolID = p.RolID
        INNER JOIN @Objetivos o ON o.CodigoRol = r.CodigoRol
        WHERE p.ModuloID = @ModuloID AND p.AccionID = @AccionID
          AND p.CreatedBy = 'RH_ASISTENCIA_VALIDAR_G3A_R1' AND p.Permitido = 1
          AND p.Activo = 1 AND p.RestriccionSucursal = 1) <> 2
        THROW 51005, 'Postcondicion de dos permisos unicos incumplida.', 1;

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
