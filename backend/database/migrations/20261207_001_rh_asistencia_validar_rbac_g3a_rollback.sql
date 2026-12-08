-- EDARSAHUB BOS - RH ASISTENCIA Gate3A RBAC rollback.
-- Separate explicit SQL rollback consent required; never execute in shared Production database.
SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    -- Detect any external updates, scope changes, or orphaned rows first.
    IF EXISTS (
        SELECT 1 FROM dbo.Usuario_PermisosRolModulo p WITH (UPDLOCK, HOLDLOCK)
        LEFT JOIN dbo.Usuario_Roles r ON r.RolID = p.RolID
        LEFT JOIN dbo.Usuario_Modulos m ON m.ModuloID = p.ModuloID
        LEFT JOIN dbo.Usuario_Acciones a ON a.AccionID = p.AccionID
        WHERE p.CreatedBy = 'RH_ASISTENCIA_VALIDAR_G3A_R1'
          AND (
              r.CodigoRol NOT IN ('SUPERADMIN','DIRECCION')
              OR r.RolID IS NULL OR m.ModuloID IS NULL OR a.AccionID IS NULL
              OR LOWER(m.CodigoModulo) <> 'recursos_humanos'
              OR UPPER(a.CodigoAccion) <> 'VALIDAR'
              OR ISNULL(p.Activo, 0) <> 1 OR ISNULL(p.Permitido, 0) <> 1
              OR ISNULL(p.RestriccionSucursal, 0) <> 1
              OR ISNULL(p.RestriccionPropietario, 0) <> 0
              OR ISNULL(p.RequiereAutorizacion, 0) <> 0
              OR p.NivelAutorizacionRequerido IS NOT NULL
              OR p.ModifiedBy IS NOT NULL OR p.FechaModificacion IS NOT NULL
          )
    )
        THROW 51006, 'Rollback bloqueado: registros del Gate modificados o fuera de alcance.', 1;

    DELETE p
    FROM dbo.Usuario_PermisosRolModulo p
    INNER JOIN dbo.Usuario_Roles r ON r.RolID = p.RolID
    INNER JOIN dbo.Usuario_Modulos m ON m.ModuloID = p.ModuloID
    INNER JOIN dbo.Usuario_Acciones a ON a.AccionID = p.AccionID
    WHERE p.CreatedBy = 'RH_ASISTENCIA_VALIDAR_G3A_R1'
      AND r.CodigoRol IN ('SUPERADMIN','DIRECCION')
      AND LOWER(m.CodigoModulo) = 'recursos_humanos'
      AND UPPER(a.CodigoAccion) = 'VALIDAR'
      AND p.Permitido = 1 AND p.Activo = 1
      AND p.RestriccionSucursal = 1
      AND p.ModifiedBy IS NULL AND p.FechaModificacion IS NULL;

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
