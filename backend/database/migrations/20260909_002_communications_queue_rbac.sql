SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    DECLARE @QueueMarkerName sysname = N'EDARSAHUB_G5D_QUEUE_PROVENANCE';
    DECLARE @QueueMarkerValue nvarchar(128) = N'GATE5D_COMMUNICATIONS_QUEUE_CREATED_20260909_002';
    DECLARE @QueueMarker nvarchar(128);

    IF OBJECT_ID('dbo.Operativo_Notificaciones_Queue','U') IS NULL
    BEGIN
        CREATE TABLE dbo.Operativo_Notificaciones_Queue (
            ID uniqueidentifier NOT NULL CONSTRAINT PK_Operativo_Notificaciones_Queue PRIMARY KEY,
            Canal varchar(50) NOT NULL,
            Modulo varchar(100) NOT NULL,
            EventoNegocio varchar(100) NOT NULL,
            ReferenciaID varchar(100) NULL,
            WorkflowID varchar(100) NULL,
            TareaID varchar(100) NULL,
            Prioridad int NOT NULL CONSTRAINT DF_Operativo_Notificaciones_Queue_Prioridad DEFAULT(3),
            DestinatariosJSON nvarchar(max) NOT NULL,
            TemplateCodigo varchar(200) NOT NULL,
            PayloadJSON nvarchar(max) NOT NULL,
            PayloadRenderizado nvarchar(max) NULL,
            Estado varchar(50) NOT NULL CONSTRAINT DF_Operativo_Notificaciones_Queue_Estado DEFAULT('pendiente'),
            Intentos int NOT NULL CONSTRAINT DF_Operativo_Notificaciones_Queue_Intentos DEFAULT(0),
            ProximoIntentoUTC datetime2(3) NULL,
            LockedAtUTC datetime2(3) NULL,
            LockedBy varchar(100) NULL,
            CreatedAtUTC datetime2(3) NOT NULL CONSTRAINT DF_Operativo_Notificaciones_Queue_Created DEFAULT(SYSUTCDATETIME()),
            UpdatedAtUTC datetime2(3) NULL,
            ErrorMensaje nvarchar(1000) NULL,
            CONSTRAINT CK_Operativo_Notificaciones_Queue_Prioridad CHECK(Prioridad BETWEEN 1 AND 5),
            CONSTRAINT CK_Operativo_Notificaciones_Queue_Intentos CHECK(Intentos>=0),
            CONSTRAINT CK_Operativo_Notificaciones_Queue_DestinatariosJSON CHECK(ISJSON(DestinatariosJSON)=1),
            CONSTRAINT CK_Operativo_Notificaciones_Queue_PayloadJSON CHECK(ISJSON(PayloadJSON)=1)
        );

        CREATE INDEX IX_Operativo_Notificaciones_Queue_Pendientes
            ON dbo.Operativo_Notificaciones_Queue(Estado,ProximoIntentoUTC,Prioridad,CreatedAtUTC);
        CREATE INDEX IX_Operativo_Notificaciones_Queue_Lock
            ON dbo.Operativo_Notificaciones_Queue(LockedAtUTC,LockedBy);

        EXEC sys.sp_addextendedproperty
            @name=@QueueMarkerName,@value=@QueueMarkerValue,
            @level0type=N'SCHEMA',@level0name=N'dbo',
            @level1type=N'TABLE',@level1name=N'Operativo_Notificaciones_Queue';
    END
    ELSE
    BEGIN
        IF (SELECT COUNT(*) FROM sys.columns WHERE object_id=OBJECT_ID('dbo.Operativo_Notificaciones_Queue','U'))<>20
            THROW 51050,'GATE5D_QUEUE_SCHEMA_MISMATCH',1;

        IF (SELECT COUNT(*) FROM sys.indexes
            WHERE object_id=OBJECT_ID('dbo.Operativo_Notificaciones_Queue','U')
              AND name IN(N'IX_Operativo_Notificaciones_Queue_Pendientes',N'IX_Operativo_Notificaciones_Queue_Lock'))<>2
            THROW 51051,'GATE5D_QUEUE_INDEX_MISMATCH',1;

        SELECT @QueueMarker=CONVERT(nvarchar(128),ep.value)
        FROM sys.extended_properties ep
        WHERE ep.class=1
          AND ep.major_id=OBJECT_ID('dbo.Operativo_Notificaciones_Queue','U')
          AND ep.minor_id=0
          AND ep.name=@QueueMarkerName;

        IF @QueueMarker IS NOT NULL AND @QueueMarker<>@QueueMarkerValue
            THROW 51052,'GATE5D_QUEUE_PROVENANCE_CONFLICT',1;
    END;

    IF OBJECT_ID(N'dbo.Sistema_RBAC_Permisos',N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_RBAC_Roles',N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_RBAC_RolesPermisos',N'U') IS NULL
        THROW 51053,'GATE5D_CANONICAL_RBAC_OBJECTS_REQUIRED',1;

    DECLARE @PermissionMarkerName sysname=N'EDARSAHUB_G5D_RBAC_PERMISSION_IDS';
    DECLARE @LinkMarkerName sysname=N'EDARSAHUB_G5D_RBAC_ROLE_LINK_IDS';
    DECLARE @PermissionIds nvarchar(4000);
    DECLARE @LinkIds nvarchar(4000);

    SELECT @PermissionIds=CONVERT(nvarchar(4000),ep.value)
    FROM sys.extended_properties ep
    WHERE ep.class=1
      AND ep.major_id=OBJECT_ID(N'dbo.Sistema_RBAC_Permisos',N'U')
      AND ep.minor_id=0
      AND ep.name=@PermissionMarkerName;

    SELECT @LinkIds=CONVERT(nvarchar(4000),ep.value)
    FROM sys.extended_properties ep
    WHERE ep.class=1
      AND ep.major_id=OBJECT_ID(N'dbo.Sistema_RBAC_RolesPermisos',N'U')
      AND ep.minor_id=0
      AND ep.name=@LinkMarkerName;

    IF (@PermissionIds IS NULL AND @LinkIds IS NOT NULL)
       OR (@PermissionIds IS NOT NULL AND @LinkIds IS NULL)
        THROW 51054,'GATE5D_RBAC_PROVENANCE_PARTIAL',1;

    IF @PermissionIds IS NULL AND @LinkIds IS NULL
    BEGIN
        DECLARE @Permisos TABLE(
            codigo nvarchar(300) NOT NULL,
            nombre nvarchar(400) NOT NULL,
            descripcion nvarchar(1000) NOT NULL
        );
        DECLARE @CreatedPermissions TABLE(
            permiso_id uniqueidentifier NOT NULL PRIMARY KEY,
            codigo nvarchar(300) NOT NULL,
            nombre nvarchar(400) NOT NULL,
            descripcion nvarchar(1000) NOT NULL
        );
        DECLARE @CreatedLinks TABLE(
            rol_permiso_id uniqueidentifier NOT NULL PRIMARY KEY,
            rol_id uniqueidentifier NOT NULL,
            permiso_id uniqueidentifier NOT NULL
        );

        INSERT INTO @Permisos(codigo,nombre,descripcion) VALUES
            (N'NOTIFICACIONES_VER',N'Ver comunicaciones y notificaciones',N'Permite consultar configuracion, providers, cola y auditoria de Communications.'),
            (N'NOTIFICACIONES_CONFIGURAR',N'Configurar comunicaciones y notificaciones',N'Permite administrar configuraciones, templates y providers de Communications.'),
            (N'NOTIFICACIONES_ENVIAR',N'Enviar comunicaciones y notificaciones',N'Permite ejecutar pruebas y despachos autorizados de Communications.');

        IF EXISTS(
            SELECT 1
            FROM dbo.Sistema_RBAC_Permisos p
            JOIN @Permisos e ON e.codigo=p.codigo
            WHERE ISNULL(p.activo,0)<>1 OR ISNULL(p.modulo,N'')<>N'COMMUNICATIONS'
        )
            THROW 51055,'GATE5D_EXISTING_PERMISSION_REQUIRES_MANUAL_REVIEW',1;

        INSERT INTO dbo.Sistema_RBAC_Permisos
            (permiso_id,codigo,nombre,modulo,descripcion,activo,fecha_alta,fecha_ultima_actualizacion)
        OUTPUT inserted.permiso_id,inserted.codigo,inserted.nombre,inserted.descripcion
            INTO @CreatedPermissions(permiso_id,codigo,nombre,descripcion)
        SELECT NEWID(),e.codigo,e.nombre,N'COMMUNICATIONS',e.descripcion,1,SYSDATETIME(),SYSDATETIME()
        FROM @Permisos e
        WHERE NOT EXISTS(
            SELECT 1 FROM dbo.Sistema_RBAC_Permisos p WHERE p.codigo=e.codigo
        );

        IF EXISTS(
            SELECT 1
            FROM dbo.Sistema_RBAC_Roles r
            CROSS JOIN dbo.Sistema_RBAC_Permisos p
            WHERE r.codigo=N'SUPERADMIN'
              AND r.activo=1
              AND p.codigo IN(N'NOTIFICACIONES_VER',N'NOTIFICACIONES_CONFIGURAR',N'NOTIFICACIONES_ENVIAR')
              AND p.activo=1
              AND EXISTS(
                  SELECT 1
                  FROM dbo.Sistema_RBAC_RolesPermisos rp
                  WHERE rp.rol_id=r.rol_id
                    AND rp.permiso_id=p.permiso_id
                    AND ISNULL(rp.activo,0)<>1
              )
        )
            THROW 51056,'GATE5D_EXISTING_SUPERADMIN_LINK_REQUIRES_MANUAL_REVIEW',1;

        INSERT INTO dbo.Sistema_RBAC_RolesPermisos
            (rol_permiso_id,rol_id,permiso_id,activo,fecha_alta)
        OUTPUT inserted.rol_permiso_id,inserted.rol_id,inserted.permiso_id
            INTO @CreatedLinks(rol_permiso_id,rol_id,permiso_id)
        SELECT NEWID(),r.rol_id,p.permiso_id,1,SYSDATETIME()
        FROM dbo.Sistema_RBAC_Roles r
        CROSS JOIN dbo.Sistema_RBAC_Permisos p
        WHERE r.codigo=N'SUPERADMIN'
          AND r.activo=1
          AND p.codigo IN(N'NOTIFICACIONES_VER',N'NOTIFICACIONES_CONFIGURAR',N'NOTIFICACIONES_ENVIAR')
          AND p.activo=1
          AND NOT EXISTS(
              SELECT 1 FROM dbo.Sistema_RBAC_RolesPermisos rp
              WHERE rp.rol_id=r.rol_id AND rp.permiso_id=p.permiso_id
          );

        SELECT @PermissionIds=COALESCE((
            SELECT CONVERT(nvarchar(36),permiso_id) AS permiso_id,codigo,nombre,descripcion
            FROM @CreatedPermissions
            FOR JSON PATH
        ),N'[]');

        SELECT @LinkIds=COALESCE((
            SELECT CONVERT(nvarchar(36),rol_permiso_id) AS rol_permiso_id,
                   CONVERT(nvarchar(36),rol_id) AS rol_id,
                   CONVERT(nvarchar(36),permiso_id) AS permiso_id
            FROM @CreatedLinks
            FOR JSON PATH
        ),N'[]');

        EXEC sys.sp_addextendedproperty
            @name=@PermissionMarkerName,@value=@PermissionIds,
            @level0type=N'SCHEMA',@level0name=N'dbo',
            @level1type=N'TABLE',@level1name=N'Sistema_RBAC_Permisos';

        EXEC sys.sp_addextendedproperty
            @name=@LinkMarkerName,@value=@LinkIds,
            @level0type=N'SCHEMA',@level0name=N'dbo',
            @level1type=N'TABLE',@level1name=N'Sistema_RBAC_RolesPermisos';
    END
    ELSE IF ISJSON(@PermissionIds)<>1 OR ISJSON(@LinkIds)<>1
        THROW 51057,'GATE5D_RBAC_PROVENANCE_INVALID',1;

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT>0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
