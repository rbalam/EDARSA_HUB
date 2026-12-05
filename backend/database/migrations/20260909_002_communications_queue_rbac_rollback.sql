SET NOCOUNT ON;
SET XACT_ABORT ON;

-- Queue infrastructure is retained; physical retirement is a separately governed operation.
-- This rollback removes only RBAC records tracked as created by Gate5D.
BEGIN TRY
    BEGIN TRANSACTION;

    DECLARE @QueueMarkerName sysname=N'EDARSAHUB_G5D_QUEUE_PROVENANCE';
    DECLARE @QueueMarker nvarchar(128);
    DECLARE @PermissionMarkerName sysname=N'EDARSAHUB_G5D_RBAC_PERMISSION_IDS';
    DECLARE @LinkMarkerName sysname=N'EDARSAHUB_G5D_RBAC_ROLE_LINK_IDS';
    DECLARE @PermissionIds nvarchar(4000);
    DECLARE @LinkIds nvarchar(4000);

    IF OBJECT_ID(N'dbo.Sistema_RBAC_Permisos',N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_RBAC_RolesPermisos',N'U') IS NULL
        THROW 51060,'GATE5D_ROLLBACK_RBAC_OBJECTS_MISSING',1;

    SELECT @PermissionIds=CONVERT(nvarchar(4000),ep.value)
    FROM sys.extended_properties ep
    WHERE ep.class=1 AND ep.major_id=OBJECT_ID(N'dbo.Sistema_RBAC_Permisos',N'U')
      AND ep.minor_id=0 AND ep.name=@PermissionMarkerName;

    SELECT @LinkIds=CONVERT(nvarchar(4000),ep.value)
    FROM sys.extended_properties ep
    WHERE ep.class=1 AND ep.major_id=OBJECT_ID(N'dbo.Sistema_RBAC_RolesPermisos',N'U')
      AND ep.minor_id=0 AND ep.name=@LinkMarkerName;

    IF @PermissionIds IS NULL OR @LinkIds IS NULL
        THROW 51061,'GATE5D_ROLLBACK_PROVENANCE_REQUIRED',1;
    IF ISJSON(@PermissionIds)<>1 OR ISJSON(@LinkIds)<>1
        THROW 51062,'GATE5D_ROLLBACK_PROVENANCE_INVALID',1;

    SELECT @QueueMarker=CONVERT(nvarchar(128),ep.value)
    FROM sys.extended_properties ep
    WHERE ep.class=1 AND ep.major_id=OBJECT_ID(N'dbo.Operativo_Notificaciones_Queue',N'U')
      AND ep.minor_id=0 AND ep.name=@QueueMarkerName;

    IF @QueueMarker IS NOT NULL
       AND @QueueMarker<>N'GATE5D_COMMUNICATIONS_QUEUE_CREATED_20260909_002'
        THROW 51063,'GATE5D_ROLLBACK_QUEUE_PROVENANCE_CONFLICT',1;

    IF OBJECT_ID(N'dbo.Operativo_Notificaciones_Queue',N'U') IS NOT NULL
       AND EXISTS(SELECT 1 FROM dbo.Operativo_Notificaciones_Queue)
        THROW 51064,'GATE5D_ROLLBACK_QUEUE_HAS_DATA',1;

    DELETE rp
    FROM dbo.Sistema_RBAC_RolesPermisos rp
    JOIN OPENJSON(@LinkIds) WITH(
        rol_permiso_id uniqueidentifier N'$.rol_permiso_id',
        rol_id uniqueidentifier N'$.rol_id',
        permiso_id uniqueidentifier N'$.permiso_id'
    ) recorded
      ON recorded.rol_permiso_id=rp.rol_permiso_id
     AND recorded.rol_id=rp.rol_id
     AND recorded.permiso_id=rp.permiso_id
    WHERE rp.activo=1;

    DELETE p
    FROM dbo.Sistema_RBAC_Permisos p
    JOIN OPENJSON(@PermissionIds) WITH(
        permiso_id uniqueidentifier N'$.permiso_id',
        codigo nvarchar(300) N'$.codigo',
        nombre nvarchar(400) N'$.nombre',
        descripcion nvarchar(1000) N'$.descripcion'
    ) recorded
      ON recorded.permiso_id=p.permiso_id
     AND recorded.codigo=p.codigo
     AND recorded.nombre=p.nombre
     AND recorded.descripcion=p.descripcion
    WHERE p.modulo=N'COMMUNICATIONS'
      AND p.activo=1
      AND NOT EXISTS(
          SELECT 1 FROM dbo.Sistema_RBAC_RolesPermisos rp
          WHERE rp.permiso_id=p.permiso_id
      );

    DECLARE @RemainingPermissionIds nvarchar(4000);
    DECLARE @RemainingLinkIds nvarchar(4000);

    SELECT @RemainingPermissionIds=COALESCE((
        SELECT recorded.permiso_id,recorded.codigo,recorded.nombre,recorded.descripcion
        FROM OPENJSON(@PermissionIds) WITH(
            permiso_id uniqueidentifier N'$.permiso_id',
            codigo nvarchar(300) N'$.codigo',
            nombre nvarchar(400) N'$.nombre',
            descripcion nvarchar(1000) N'$.descripcion'
        ) recorded
        JOIN dbo.Sistema_RBAC_Permisos p
          ON p.permiso_id=recorded.permiso_id
        FOR JSON PATH
    ),N'[]');

    SELECT @RemainingLinkIds=COALESCE((
        SELECT recorded.rol_permiso_id,recorded.rol_id,recorded.permiso_id
        FROM OPENJSON(@LinkIds) WITH(
            rol_permiso_id uniqueidentifier N'$.rol_permiso_id',
            rol_id uniqueidentifier N'$.rol_id',
            permiso_id uniqueidentifier N'$.permiso_id'
        ) recorded
        JOIN dbo.Sistema_RBAC_RolesPermisos rp
          ON rp.rol_permiso_id=recorded.rol_permiso_id
        FOR JSON PATH
    ),N'[]');

    IF @RemainingPermissionIds=N'[]' AND @RemainingLinkIds=N'[]'
    BEGIN
        EXEC sys.sp_dropextendedproperty
            @name=@PermissionMarkerName,
            @level0type=N'SCHEMA',@level0name=N'dbo',
            @level1type=N'TABLE',@level1name=N'Sistema_RBAC_Permisos';
        EXEC sys.sp_dropextendedproperty
            @name=@LinkMarkerName,
            @level0type=N'SCHEMA',@level0name=N'dbo',
            @level1type=N'TABLE',@level1name=N'Sistema_RBAC_RolesPermisos';
    END
    ELSE
    BEGIN
        EXEC sys.sp_updateextendedproperty
            @name=@PermissionMarkerName,@value=@RemainingPermissionIds,
            @level0type=N'SCHEMA',@level0name=N'dbo',
            @level1type=N'TABLE',@level1name=N'Sistema_RBAC_Permisos';
        EXEC sys.sp_updateextendedproperty
            @name=@LinkMarkerName,@value=@RemainingLinkIds,
            @level0type=N'SCHEMA',@level0name=N'dbo',
            @level1type=N'TABLE',@level1name=N'Sistema_RBAC_RolesPermisos';
    END;

    -- Keep the queue table and its provenance marker for separately governed retirement.
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT>0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
