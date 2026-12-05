/*
 CAVA_SOCIOS G1-P0-01B3: INERT DEVELOPMENT MIGRATION ARTIFACT.
 DO NOT EXECUTE WITHOUT SEPARATE SQL GOVERNANCE AND ENVIRONMENT AUTHORIZATION.
 COA owns the expediente and events; this domain owns audit snapshots and links.
 Canonical storage contains evidence binaries; SQL holds authenticated references.
 No existing table alterations, grants, operational rows or inventory adjustments.
*/
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    IF DB_NAME() <> N'EDARSAHUB'
        THROW 51200, 'CAVA_DATABASE_MISMATCH', 1;
    IF ISNULL(HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION'), 0) <> 1
        THROW 51201, 'CAVA_METADATA_VISIBILITY_REQUIRED', 1;
    IF OBJECT_ID(N'dbo.COA_Expedientes', N'U') IS NULL
       OR OBJECT_ID(N'dbo.COA_ExpedienteEventos', N'U') IS NULL
       OR OBJECT_ID(N'dbo.CavaSocios_Botellas', N'U') IS NULL
       OR OBJECT_ID(N'dbo.CavaSocios_Socios', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_Gobierno_Tablas', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_Empresas', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_Sucursales', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Unidades_Negocio', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Usuario_Catalogo', N'U') IS NULL
        THROW 51202, 'CAVA_CANONICAL_DEPENDENCY_MISSING', 1;
    IF EXISTS (
        SELECT 1 FROM dbo.Sistema_Gobierno_Tablas WITH (UPDLOCK, HOLDLOCK)
        WHERE esquema=N'dbo' AND nombre_tabla IN
            (N'CavaSocios_AuditoriaCiega', N'CavaSocios_InvestigacionVinculos')
    )
        THROW 51203, 'CAVA_GOVERNANCE_COLLISION', 1;
    IF EXISTS (
        SELECT 1 FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id
        WHERE s.name=N'dbo' AND o.type IN ('U','V','SN')
          AND (o.name LIKE N'%Cava%Auditor%' OR o.name LIKE N'%Cava%Investig%'
               OR o.name LIKE N'%Cava%Expedient%' OR o.name LIKE N'%Cava%Incidenc%'
               OR o.name LIKE N'%Cava%Discrep%')
    )
        THROW 51204, 'CAVA_SIMILAR_OBJECT_REQUIRES_REVIEW', 1;

    -- Govern both new objects before creating either; rollback atomically on error.
    INSERT INTO dbo.Sistema_Gobierno_Tablas
      (nombre_tabla,esquema,modulo,categoria,estado,fuente_verdad,
       permite_insert,permite_update,permite_delete,observaciones)
    VALUES
      (N'CavaSocios_AuditoriaCiega',N'dbo',N'CAVA_SOCIOS',N'CANONICA',N'ACTIVA',
       N'EDARSAHUB SQL',1,0,0,N'G1-P0-01B3 immutable canonical reconciliation snapshot'),
      (N'CavaSocios_InvestigacionVinculos',N'dbo',N'CAVA_SOCIOS',N'CANONICA',N'ACTIVA',
       N'EDARSAHUB SQL',1,0,0,N'G1-P0-01B3 immutable COA investigation opening link');

    CREATE TABLE dbo.CavaSocios_AuditoriaCiega (
        AuditoriaID uniqueidentifier NOT NULL,
        EmpresaID int NOT NULL,
        UnidadNegocioID uniqueidentifier NOT NULL,
        SucursalID int NOT NULL,
        UsuarioID int NOT NULL,
        ClaveSolicitudHash char(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        HuellaAuditoria char(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        VersionHuella smallint NOT NULL,
        SnapshotJson nvarchar(max) NOT NULL,
        SnapshotSHA256 char(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        FechaAltaUTC datetime2(3) NOT NULL CONSTRAINT DF_CavaAudit_Fecha DEFAULT(SYSUTCDATETIME()),
        CONSTRAINT PK_CavaAudit PRIMARY KEY(AuditoriaID),
        CONSTRAINT UQ_CavaAudit_UnitRequest UNIQUE(UnidadNegocioID,ClaveSolicitudHash),
        CONSTRAINT UQ_CavaAudit_Context UNIQUE(AuditoriaID,EmpresaID,UnidadNegocioID,SucursalID),
        CONSTRAINT FK_CavaAudit_Empresa FOREIGN KEY(EmpresaID) REFERENCES dbo.Sistema_Empresas(EmpresaID),
        CONSTRAINT FK_CavaAudit_Unidad FOREIGN KEY(UnidadNegocioID) REFERENCES dbo.Unidades_Negocio(id),
        CONSTRAINT FK_CavaAudit_Sucursal FOREIGN KEY(SucursalID) REFERENCES dbo.Sistema_Sucursales(SucursalID),
        CONSTRAINT FK_CavaAudit_Usuario FOREIGN KEY(UsuarioID) REFERENCES dbo.Usuario_Catalogo(UsuarioID),
        CONSTRAINT CK_CavaAudit_Hashes CHECK(
            LEN(ClaveSolicitudHash)=64 AND ClaveSolicitudHash NOT LIKE '%[^0-9a-f]%'
            AND LEN(HuellaAuditoria)=64 AND HuellaAuditoria NOT LIKE '%[^0-9a-f]%'
            AND LEN(SnapshotSHA256)=64 AND SnapshotSHA256 NOT LIKE '%[^0-9a-f]%'),
        CONSTRAINT CK_CavaAudit_Snapshot CHECK(ISJSON(SnapshotJson)=1 AND VersionHuella>0)
    );

    CREATE TABLE dbo.CavaSocios_InvestigacionVinculos (
        ExpedienteID bigint NOT NULL,
        AuditoriaID uniqueidentifier NOT NULL,
        EmpresaID int NOT NULL,
        UnidadNegocioID uniqueidentifier NOT NULL,
        SucursalID int NOT NULL,
        BotellaID uniqueidentifier NOT NULL,
        SocioID uniqueidentifier NOT NULL,
        UsuarioID int NOT NULL,
        IdempotenciaAmbito char(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        HuellaSolicitud char(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        CadenaEvidenciaSHA256 char(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        EvidenciasJson nvarchar(max) NOT NULL,
        FechaAltaUTC datetime2(3) NOT NULL CONSTRAINT DF_CavaInv_Fecha DEFAULT(SYSUTCDATETIME()),
        CONSTRAINT PK_CavaInv PRIMARY KEY(ExpedienteID),
        CONSTRAINT UQ_CavaInv_AuditBottle UNIQUE(AuditoriaID,BotellaID),
        CONSTRAINT UQ_CavaInv_Idempotencia UNIQUE(IdempotenciaAmbito),
        CONSTRAINT FK_CavaInv_COA FOREIGN KEY(ExpedienteID) REFERENCES dbo.COA_Expedientes(ExpedienteID),
        CONSTRAINT FK_CavaInv_AuditContext FOREIGN KEY(AuditoriaID,EmpresaID,UnidadNegocioID,SucursalID)
            REFERENCES dbo.CavaSocios_AuditoriaCiega(AuditoriaID,EmpresaID,UnidadNegocioID,SucursalID),
        CONSTRAINT FK_CavaInv_Botella FOREIGN KEY(BotellaID) REFERENCES dbo.CavaSocios_Botellas(BotellaID),
        CONSTRAINT FK_CavaInv_Socio FOREIGN KEY(SocioID) REFERENCES dbo.CavaSocios_Socios(SocioID),
        CONSTRAINT FK_CavaInv_Usuario FOREIGN KEY(UsuarioID) REFERENCES dbo.Usuario_Catalogo(UsuarioID),
        CONSTRAINT CK_CavaInv_Hashes CHECK(
            LEN(IdempotenciaAmbito)=64 AND IdempotenciaAmbito NOT LIKE '%[^0-9a-f]%'
            AND LEN(HuellaSolicitud)=64 AND HuellaSolicitud NOT LIKE '%[^0-9a-f]%'
            AND LEN(CadenaEvidenciaSHA256)=64 AND CadenaEvidenciaSHA256 NOT LIKE '%[^0-9a-f]%'),
        CONSTRAINT CK_CavaInv_Evidencias CHECK(ISJSON(EvidenciasJson)=1)
    );
    CREATE INDEX IX_CavaInv_Botella ON dbo.CavaSocios_InvestigacionVinculos(BotellaID,FechaAltaUTC);

    -- The repository must bind COA, company/unit/branch, actor, bottle and
    -- socio to authorized SQL rows; individual FKs do not prove their scope.
    -- Recompute snapshot/request hashes and verify persisted evidence content.
    -- No runtime grant, state machine duplication or inventory change here.
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
