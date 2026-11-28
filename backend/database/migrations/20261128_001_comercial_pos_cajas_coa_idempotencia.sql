/*
 CAJAS Gate 12 - DDL INERTE, NO EJECUTAR SIN GATE SQL SEPARADO.
 Owner: COMERCIAL_POS. Fuente de verdad: EDARSAHUB SQL Server.
 Este objeto NO sustituye COA_Expedientes; relaciona la solicitud
 idempotente de Cajas con exactamente un expediente COA.
*/
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    IF DB_NAME() <> N'EDARSAHUB'
        THROW 51000, 'CAJAS_DATABASE_MISMATCH', 1;
    IF OBJECT_ID(N'dbo.COA_Expedientes', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_Gobierno_Tablas', N'U') IS NULL
        THROW 51001, 'CAJAS_CANONICAL_DEPENDENCY_MISSING', 1;
    IF OBJECT_ID(N'dbo.Comercial_Cajas_ExpedienteIdempotencia', N'U') IS NOT NULL
        THROW 51002, 'CAJAS_IDEMPOTENCY_TABLE_ALREADY_EXISTS', 1;
    IF EXISTS (
        SELECT 1 FROM dbo.Sistema_Gobierno_Tablas WITH (UPDLOCK, HOLDLOCK)
        WHERE esquema = N'dbo'
          AND nombre_tabla = N'Comercial_Cajas_ExpedienteIdempotencia'
    )
        THROW 51003, 'CAJAS_GOVERNANCE_COLLISION', 1;
    IF EXISTS (
        SELECT 1 FROM sys.tables t JOIN sys.schemas s ON t.schema_id = s.schema_id
        WHERE s.name = N'dbo'
          AND t.name LIKE N'%Caja%Expedient%Idemp%'
    )
        THROW 51004, 'CAJAS_SIMILAR_OBJECT_REQUIRES_REVIEW', 1;

    -- Gobierno ANTES de crear la tabla, dentro de la misma transaccion.
    INSERT INTO dbo.Sistema_Gobierno_Tablas
      (nombre_tabla, esquema, modulo, categoria, estado, fuente_verdad,
       permite_insert, permite_update, permite_delete, observaciones)
    VALUES
      (N'Comercial_Cajas_ExpedienteIdempotencia', N'dbo', N'COMERCIAL_POS',
       N'CANONICA', N'ACTIVA', N'EDARSAHUB SQL', 1, 0, 0,
       N'Gate12: vinculo inmutable de idempotencia Cajas con COA_Expedientes; rollback solo vacio.');

    CREATE TABLE dbo.Comercial_Cajas_ExpedienteIdempotencia (
        CajaExpedienteIdempotenciaID bigint IDENTITY(1,1) NOT NULL,
        ExpedienteID bigint NOT NULL,
        IdempotenciaAmbito char(64) NOT NULL,
        HuellaSolicitud char(64) NOT NULL,
        EmpresaID int NOT NULL,
        UnidadNegocioID uniqueidentifier NOT NULL,
        SucursalID nvarchar(100) NOT NULL,
        SistemaOrigen nvarchar(40) NOT NULL,
        ServerID nvarchar(100) NOT NULL,
        UsuarioID int NOT NULL,
        FechaAlta datetime2(3) NOT NULL CONSTRAINT DF_Comercial_Cajas_ExpIdemp_FechaAlta DEFAULT (SYSUTCDATETIME()),
        CONSTRAINT PK_Comercial_Cajas_ExpIdemp PRIMARY KEY (CajaExpedienteIdempotenciaID),
        CONSTRAINT UQ_Comercial_Cajas_ExpIdemp_Ambito UNIQUE (IdempotenciaAmbito),
        CONSTRAINT UQ_Comercial_Cajas_ExpIdemp_Expediente UNIQUE (ExpedienteID),
        CONSTRAINT FK_Comercial_Cajas_ExpIdemp_Expediente FOREIGN KEY (ExpedienteID)
            REFERENCES dbo.COA_Expedientes(ExpedienteID),
        CONSTRAINT FK_Comercial_Cajas_ExpIdemp_Empresa FOREIGN KEY (EmpresaID)
            REFERENCES dbo.Sistema_Empresas(EmpresaID),
        CONSTRAINT FK_Comercial_Cajas_ExpIdemp_Unidad FOREIGN KEY (UnidadNegocioID)
            REFERENCES dbo.Unidades_Negocio(id),
        CONSTRAINT FK_Comercial_Cajas_ExpIdemp_Usuario FOREIGN KEY (UsuarioID)
            REFERENCES dbo.Usuario_Catalogo(UsuarioID),
        CONSTRAINT CK_Comercial_Cajas_ExpIdemp_AmbitoHex CHECK
          (LEN(IdempotenciaAmbito) = 64 AND IdempotenciaAmbito NOT LIKE '%[^0-9a-f]%'),
        CONSTRAINT CK_Comercial_Cajas_ExpIdemp_HuellaHex CHECK
          (LEN(HuellaSolicitud) = 64 AND HuellaSolicitud NOT LIKE '%[^0-9a-f]%'),
        CONSTRAINT CK_Comercial_Cajas_ExpIdemp_Contexto CHECK
          (LEN(TRIM(SucursalID)) > 0 AND LEN(TRIM(SistemaOrigen)) > 0
           AND LEN(TRIM(ServerID)) > 0)
    );
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
