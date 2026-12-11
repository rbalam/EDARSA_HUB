/*
================================================================================
EDARSAHUB BOS — FIN_DOCUMENT_EDITION V1.0 — G3B PERSISTENCIA SQL (FORWARD)
================================================================================
Objetivo:
  Desplegar las tres tablas canonicas de persistencia para FIN_DOCUMENT_EDITION:
    1. dbo.Fin_Document_Edition_Solicitudes
    2. dbo.Fin_Document_Edition_Eventos
    3. dbo.Fin_Document_Edition_IntentosEjecucion

Reglas de gobierno y seguridad:
  - Destino exclusivo: entorno SQL de Desarrollo aislado y verificado.
  - Prohibida su ejecucion con HRLectura o con credenciales de entornos productivos.
  - Idempotente, transaccional (XACT_ABORT ON) y sin ampliacion de permisos globales.
  - No duplica ni altera tablas canonicas existentes (Usuario_Autorizaciones,
    Sistema_Tareas, Compras_Recepciones, Finanzas_CuentasPorPagar, Unidades_Negocio).
  - Refuerza a nivel motor SQL Server: integridad referencial (FK a Usuario_Catalogo),
    segregacion basica solicitante != ejecutor, formato SHA-256, JSON valido,
    unicidad filtrada de solicitud activa por (ClaveIdentidadCompuesta, CampoCodigo)
    y unicidad filtrada de reclamo activo/completado por SolicitudID.
================================================================================
*/
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    -- 1. Guardrails de base, principal y dependencias canonicas
    IF DB_NAME() <> N'EDARSAHUB'
        THROW 51400, 'FIN_DOC_ED_DATABASE_MISMATCH', 1;

    IF LOWER(ISNULL(SUSER_SNAME(), N'')) = N'hrlectura'
        OR LOWER(ISNULL(USER_NAME(), N'')) = N'hrlectura'
        THROW 51401, 'FIN_DOC_ED_HRLECTURA_WRITER_FORBIDDEN', 1;

    IF ISNULL(HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION'), 0) <> 1
        THROW 51402, 'FIN_DOC_ED_METADATA_VISIBILITY_REQUIRED', 1;

    IF OBJECT_ID(N'dbo.Sistema_Gobierno_Tablas', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Usuario_Catalogo', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Unidades_Negocio', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Sistema_Tareas', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Compras_Recepciones', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Compras_DocumentosFiscales', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Finanzas_CuentasPorPagar', N'U') IS NULL
        THROW 51403, 'FIN_DOC_ED_CANONICAL_DEPENDENCY_MISSING', 1;

    -- 2. Tabla principal de solicitudes de edicion documental
    IF OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.Fin_Document_Edition_Solicitudes (
            SolicitudID NVARCHAR(64) NOT NULL,
            FolioSolicitud NVARCHAR(64) NOT NULL,
            IdempotencyKey NVARCHAR(128) NOT NULL,
            PayloadFingerprint CHAR(64) NOT NULL,
            ClaveIdentidadCompuesta NVARCHAR(500) NOT NULL,
            IdentidadJSON NVARCHAR(MAX) NOT NULL,
            CampoCodigo NVARCHAR(64) NOT NULL,
            ValorOriginalVerificado NVARCHAR(1000) NOT NULL,
            NuevoValor NVARCHAR(1000) NOT NULL,
            Motivo NVARCHAR(500) NOT NULL,
            EvidenciaRefsJSON NVARCHAR(MAX) NOT NULL,
            SolicitanteUsuarioID INT NOT NULL,
            Estado NVARCHAR(40) NOT NULL,
            Version INT NOT NULL CONSTRAINT DF_FinDocEdSol_Version DEFAULT (1),
            RequiereValidacionContabilidad BIT NOT NULL CONSTRAINT DF_FinDocEdSol_ReqContab DEFAULT (0),
            TipoAutorizacionCodigo NVARCHAR(80) NOT NULL,
            EntidadNombreCanonica NVARCHAR(100) NOT NULL CONSTRAINT DF_FinDocEdSol_Entidad DEFAULT (N'Compras_Recepciones'),
            CanalOrigen NVARCHAR(40) NOT NULL,
            AutorizacionCanonicaID NVARCHAR(80) NULL,
            VersionAutorizada INT NULL,
            AutorizacionesInvalidadasJSON NVARCHAR(MAX) NOT NULL CONSTRAINT DF_FinDocEdSol_AutInv DEFAULT (N'[]'),
            AutorizadoresJSON NVARCHAR(MAX) NOT NULL CONSTRAINT DF_FinDocEdSol_Auts DEFAULT (N'[]'),
            ContabilidadValidadorUsuarioID INT NULL,
            EjecutorUsuarioID INT NULL,
            SelloValoresAutorizados CHAR(64) NULL,
            TareaSistemaRef NVARCHAR(128) NULL,
            EvidenciaEjecucionJSON NVARCHAR(MAX) NULL,
            EvidenciaConciliacionJSON NVARCHAR(MAX) NULL,
            MotivosContableJSON NVARCHAR(MAX) NOT NULL CONSTRAINT DF_FinDocEdSol_MotContab DEFAULT (N'[]'),
            CreatedAtUTC DATETIME2(3) NOT NULL CONSTRAINT DF_FinDocEdSol_CreatedAt DEFAULT (SYSUTCDATETIME()),
            UpdatedAtUTC DATETIME2(3) NOT NULL CONSTRAINT DF_FinDocEdSol_UpdatedAt DEFAULT (SYSUTCDATETIME()),
            RowVer ROWVERSION NOT NULL,
            CONSTRAINT PK_FinDocEdSol PRIMARY KEY CLUSTERED (SolicitudID),
            CONSTRAINT UQ_FinDocEdSol_Folio UNIQUE (FolioSolicitud),
            CONSTRAINT UQ_FinDocEdSol_IdempotencyKey UNIQUE (IdempotencyKey),
            CONSTRAINT FK_FinDocEdSol_Solicitante FOREIGN KEY (SolicitanteUsuarioID)
                REFERENCES dbo.Usuario_Catalogo (UsuarioID),
            CONSTRAINT FK_FinDocEdSol_ContabValidador FOREIGN KEY (ContabilidadValidadorUsuarioID)
                REFERENCES dbo.Usuario_Catalogo (UsuarioID),
            CONSTRAINT FK_FinDocEdSol_Ejecutor FOREIGN KEY (EjecutorUsuarioID)
                REFERENCES dbo.Usuario_Catalogo (UsuarioID),
            CONSTRAINT CK_FinDocEdSol_Estado CHECK (
                Estado IN (
                    N'BORRADOR',
                    N'PENDIENTE_AUTORIZACION',
                    N'INFO_ADICIONAL_REQUERIDA',
                    N'RECHAZADA',
                    N'AUTORIZADA',
                    N'PENDIENTE_EJECUCION',
                    N'EN_EJECUCION',
                    N'PENDIENTE_RECONCILIACION_ORIGEN',
                    N'EJECUTADA',
                    N'PENDIENTE_SINCRONIZACION',
                    N'CONCILIADA',
                    N'ERROR_EJECUCION',
                    N'CANCELADA'
                )
            ),
            CONSTRAINT CK_FinDocEdSol_Version CHECK (
                Version >= 1
                AND (VersionAutorizada IS NULL OR VersionAutorizada >= 1)
            ),
            CONSTRAINT CK_FinDocEdSol_Hashes CHECK (
                LEN(PayloadFingerprint) = 64
                AND PayloadFingerprint NOT LIKE '%[^0-9a-fA-F]%'
                AND (
                    SelloValoresAutorizados IS NULL
                    OR (
                        LEN(SelloValoresAutorizados) = 64
                        AND SelloValoresAutorizados NOT LIKE '%[^0-9a-fA-F]%'
                    )
                )
            ),
            CONSTRAINT CK_FinDocEdSol_JSON CHECK (
                ISJSON(IdentidadJSON) = 1
                AND ISJSON(EvidenciaRefsJSON) = 1
                AND ISJSON(AutorizacionesInvalidadasJSON) = 1
                AND ISJSON(AutorizadoresJSON) = 1
                AND ISJSON(MotivosContableJSON) = 1
                AND (EvidenciaEjecucionJSON IS NULL OR ISJSON(EvidenciaEjecucionJSON) = 1)
                AND (EvidenciaConciliacionJSON IS NULL OR ISJSON(EvidenciaConciliacionJSON) = 1)
            ),
            CONSTRAINT CK_FinDocEdSol_Segregacion CHECK (
                EjecutorUsuarioID IS NULL OR EjecutorUsuarioID <> SolicitanteUsuarioID
            ),
            CONSTRAINT CK_FinDocEdSol_CamposNoVacios CHECK (
                LEN(LTRIM(RTRIM(ClaveIdentidadCompuesta))) > 0
                AND LEN(LTRIM(RTRIM(CampoCodigo))) > 0
                AND LEN(LTRIM(RTRIM(Motivo))) > 0
                AND LEN(LTRIM(RTRIM(TipoAutorizacionCodigo))) > 0
                AND LEN(LTRIM(RTRIM(CanalOrigen))) > 0
            )
        );
    END;

    -- Retirar bloqueo de cuarentena si se re-aplica migracion tras rollback no destructivo
    IF OBJECT_ID(N'dbo.CK_FinDocEdSol_RollbackLock', N'C') IS NOT NULL
        ALTER TABLE dbo.Fin_Document_Edition_Solicitudes DROP CONSTRAINT CK_FinDocEdSol_RollbackLock;

    -- Unicidad filtrada de solicitud activa por identidad documental + campo
    IF NOT EXISTS (
        SELECT 1
        FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U')
          AND name = N'UX_FinDocEdSol_Activa'
    )
    BEGIN
        CREATE UNIQUE NONCLUSTERED INDEX UX_FinDocEdSol_Activa
            ON dbo.Fin_Document_Edition_Solicitudes (ClaveIdentidadCompuesta, CampoCodigo)
            WHERE Estado IN (
                N'BORRADOR',
                N'PENDIENTE_AUTORIZACION',
                N'INFO_ADICIONAL_REQUERIDA',
                N'AUTORIZADA',
                N'PENDIENTE_EJECUCION',
                N'EN_EJECUCION',
                N'PENDIENTE_RECONCILIACION_ORIGEN',
                N'EJECUTADA',
                N'PENDIENTE_SINCRONIZACION'
            );
    END;

    IF NOT EXISTS (
        SELECT 1
        FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U')
          AND name = N'IX_FinDocEdSol_Estado_UpdatedAt'
    )
    BEGIN
        CREATE NONCLUSTERED INDEX IX_FinDocEdSol_Estado_UpdatedAt
            ON dbo.Fin_Document_Edition_Solicitudes (Estado, UpdatedAtUTC DESC);
    END;

    IF NOT EXISTS (
        SELECT 1
        FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U')
          AND name = N'IX_FinDocEdSol_Solicitante_CreatedAt'
    )
    BEGIN
        CREATE NONCLUSTERED INDEX IX_FinDocEdSol_Solicitante_CreatedAt
            ON dbo.Fin_Document_Edition_Solicitudes (SolicitanteUsuarioID, CreatedAtUTC DESC);
    END;

    -- 3. Bitacora append-only de transiciones y auditoria
    IF OBJECT_ID(N'dbo.Fin_Document_Edition_Eventos', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.Fin_Document_Edition_Eventos (
            SecuenciaID BIGINT IDENTITY(1,1) NOT NULL,
            EventoID NVARCHAR(64) NOT NULL,
            SolicitudID NVARCHAR(64) NOT NULL,
            EstadoAnterior NVARCHAR(40) NULL,
            EstadoNuevo NVARCHAR(40) NOT NULL,
            Accion NVARCHAR(80) NOT NULL,
            ActorUsuarioID INT NOT NULL,
            Canal NVARCHAR(40) NOT NULL,
            TimestampUTC DATETIME2(3) NOT NULL CONSTRAINT DF_FinDocEdEv_Timestamp DEFAULT (SYSUTCDATETIME()),
            DetalleJSON NVARCHAR(MAX) NOT NULL CONSTRAINT DF_FinDocEdEv_Detalle DEFAULT (N'{}'),
            CONSTRAINT PK_FinDocEdEv PRIMARY KEY CLUSTERED (SecuenciaID),
            CONSTRAINT UQ_FinDocEdEv_EventoID UNIQUE (EventoID),
            CONSTRAINT FK_FinDocEdEv_Solicitud FOREIGN KEY (SolicitudID)
                REFERENCES dbo.Fin_Document_Edition_Solicitudes (SolicitudID),
            CONSTRAINT FK_FinDocEdEv_Actor FOREIGN KEY (ActorUsuarioID)
                REFERENCES dbo.Usuario_Catalogo (UsuarioID),
            CONSTRAINT CK_FinDocEdEv_EstadoNuevo CHECK (
                EstadoNuevo IN (
                    N'BORRADOR',
                    N'PENDIENTE_AUTORIZACION',
                    N'INFO_ADICIONAL_REQUERIDA',
                    N'RECHAZADA',
                    N'AUTORIZADA',
                    N'PENDIENTE_EJECUCION',
                    N'EN_EJECUCION',
                    N'PENDIENTE_RECONCILIACION_ORIGEN',
                    N'EJECUTADA',
                    N'PENDIENTE_SINCRONIZACION',
                    N'CONCILIADA',
                    N'ERROR_EJECUCION',
                    N'CANCELADA'
                )
            ),
            CONSTRAINT CK_FinDocEdEv_EstadoAnterior CHECK (
                EstadoAnterior IS NULL
                OR EstadoAnterior IN (
                    N'BORRADOR',
                    N'PENDIENTE_AUTORIZACION',
                    N'INFO_ADICIONAL_REQUERIDA',
                    N'RECHAZADA',
                    N'AUTORIZADA',
                    N'PENDIENTE_EJECUCION',
                    N'EN_EJECUCION',
                    N'PENDIENTE_RECONCILIACION_ORIGEN',
                    N'EJECUTADA',
                    N'PENDIENTE_SINCRONIZACION',
                    N'CONCILIADA',
                    N'ERROR_EJECUCION',
                    N'CANCELADA'
                )
            ),
            CONSTRAINT CK_FinDocEdEv_DetalleJSON CHECK (ISJSON(DetalleJSON) = 1),
            CONSTRAINT CK_FinDocEdEv_AccionCanal CHECK (
                LEN(LTRIM(RTRIM(Accion))) > 0
                AND LEN(LTRIM(RTRIM(Canal))) > 0
            )
        );
    END;

    IF OBJECT_ID(N'dbo.CK_FinDocEdEv_RollbackLock', N'C') IS NOT NULL
        ALTER TABLE dbo.Fin_Document_Edition_Eventos DROP CONSTRAINT CK_FinDocEdEv_RollbackLock;

    IF NOT EXISTS (
        SELECT 1
        FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Eventos', N'U')
          AND name = N'IX_FinDocEdEv_Solicitud_Secuencia'
    )
    BEGIN
        CREATE NONCLUSTERED INDEX IX_FinDocEdEv_Solicitud_Secuencia
            ON dbo.Fin_Document_Edition_Eventos (SolicitudID, SecuenciaID ASC);
    END;

    -- 4. Registro atomico de reclamos e intentos de ejecucion en sistema origen
    IF OBJECT_ID(N'dbo.Fin_Document_Edition_IntentosEjecucion', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.Fin_Document_Edition_IntentosEjecucion (
            ClaimID NVARCHAR(64) NOT NULL,
            SolicitudID NVARCHAR(64) NOT NULL,
            VersionReclamada INT NOT NULL,
            EjecutorUsuarioID INT NOT NULL,
            AutorizacionCanonicaID NVARCHAR(80) NOT NULL,
            IdempotencyKeyExterna NVARCHAR(128) NOT NULL,
            EstadoIntento NVARCHAR(40) NOT NULL,
            DetalleEstado NVARCHAR(500) NULL,
            AdquiridoAtUTC DATETIME2(3) NOT NULL CONSTRAINT DF_FinDocEdInt_Adquirido DEFAULT (SYSUTCDATETIME()),
            FinalizadoAtUTC DATETIME2(3) NULL,
            RowVer ROWVERSION NOT NULL,
            CONSTRAINT PK_FinDocEdInt PRIMARY KEY CLUSTERED (ClaimID),
            CONSTRAINT UQ_FinDocEdInt_IdempotencyExterna UNIQUE (IdempotencyKeyExterna),
            CONSTRAINT FK_FinDocEdInt_Solicitud FOREIGN KEY (SolicitudID)
                REFERENCES dbo.Fin_Document_Edition_Solicitudes (SolicitudID),
            CONSTRAINT FK_FinDocEdInt_Ejecutor FOREIGN KEY (EjecutorUsuarioID)
                REFERENCES dbo.Usuario_Catalogo (UsuarioID),
            CONSTRAINT CK_FinDocEdInt_VersionReclamada CHECK (VersionReclamada >= 1),
            CONSTRAINT CK_FinDocEdInt_EstadoIntento CHECK (
                EstadoIntento IN (
                    N'EN_EJECUCION',
                    N'PENDIENTE_RECONCILIACION_ORIGEN',
                    N'COMPLETADO',
                    N'FALLIDO_SIN_EFECTO'
                )
            ),
            CONSTRAINT CK_FinDocEdInt_Finalizado CHECK (
                (
                    EstadoIntento IN (N'EN_EJECUCION', N'PENDIENTE_RECONCILIACION_ORIGEN')
                    AND FinalizadoAtUTC IS NULL
                )
                OR (
                    EstadoIntento IN (N'COMPLETADO', N'FALLIDO_SIN_EFECTO')
                    AND FinalizadoAtUTC IS NOT NULL
                )
            )
        );
    END;

    IF OBJECT_ID(N'dbo.CK_FinDocEdInt_RollbackLock', N'C') IS NOT NULL
        ALTER TABLE dbo.Fin_Document_Edition_IntentosEjecucion DROP CONSTRAINT CK_FinDocEdInt_RollbackLock;

    -- Impide a nivel motor SQL dos reclamos simultaneos, reintentos ciegos en reconciliacion
    -- o re-ejecucion despues de COMPLETADO
    IF NOT EXISTS (
        SELECT 1
        FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_IntentosEjecucion', N'U')
          AND name = N'UX_FinDocEdInt_Solicitud_BloqueoActivo'
    )
    BEGIN
        CREATE UNIQUE NONCLUSTERED INDEX UX_FinDocEdInt_Solicitud_BloqueoActivo
            ON dbo.Fin_Document_Edition_IntentosEjecucion (SolicitudID)
            WHERE EstadoIntento IN (
                N'EN_EJECUCION',
                N'PENDIENTE_RECONCILIACION_ORIGEN',
                N'COMPLETADO'
            );
    END;

    IF NOT EXISTS (
        SELECT 1
        FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_IntentosEjecucion', N'U')
          AND name = N'IX_FinDocEdInt_Solicitud_Adquirido'
    )
    BEGIN
        CREATE NONCLUSTERED INDEX IX_FinDocEdInt_Solicitud_Adquirido
            ON dbo.Fin_Document_Edition_IntentosEjecucion (SolicitudID, AdquiridoAtUTC DESC);
    END;

    -- 5. Registro canonico idempotente en dbo.Sistema_Gobierno_Tablas
    IF NOT EXISTS (
        SELECT 1 FROM dbo.Sistema_Gobierno_Tablas WITH (UPDLOCK, HOLDLOCK)
        WHERE esquema = N'dbo' AND nombre_tabla = N'Fin_Document_Edition_Solicitudes'
    )
    BEGIN
        INSERT INTO dbo.Sistema_Gobierno_Tablas
            (nombre_tabla, esquema, modulo, categoria, estado, fuente_verdad,
             permite_insert, permite_update, permite_delete, observaciones)
        VALUES
            (N'Fin_Document_Edition_Solicitudes', N'dbo', N'FIN_DOCUMENT_EDITION', N'CANONICA', N'ACTIVA',
             N'EDARSAHUB SQL', 1, 1, 0, N'G3B persistencia canonica de solicitudes de edicion documental');
    END
    ELSE
    BEGIN
        UPDATE dbo.Sistema_Gobierno_Tablas
        SET modulo = N'FIN_DOCUMENT_EDITION',
            categoria = N'CANONICA',
            estado = N'ACTIVA',
            fuente_verdad = N'EDARSAHUB SQL',
            permite_insert = 1,
            permite_update = 1,
            permite_delete = 0,
            observaciones = N'G3B persistencia canonica de solicitudes de edicion documental',
            fecha_ultima_actualizacion = SYSDATETIME()
        WHERE esquema = N'dbo' AND nombre_tabla = N'Fin_Document_Edition_Solicitudes';
    END;

    IF NOT EXISTS (
        SELECT 1 FROM dbo.Sistema_Gobierno_Tablas WITH (UPDLOCK, HOLDLOCK)
        WHERE esquema = N'dbo' AND nombre_tabla = N'Fin_Document_Edition_Eventos'
    )
    BEGIN
        INSERT INTO dbo.Sistema_Gobierno_Tablas
            (nombre_tabla, esquema, modulo, categoria, estado, fuente_verdad,
             permite_insert, permite_update, permite_delete, observaciones)
        VALUES
            (N'Fin_Document_Edition_Eventos', N'dbo', N'FIN_DOCUMENT_EDITION', N'CANONICA', N'ACTIVA',
             N'EDARSAHUB SQL', 1, 0, 0, N'G3B bitacora append-only inmutable de eventos de edicion documental');
    END
    ELSE
    BEGIN
        UPDATE dbo.Sistema_Gobierno_Tablas
        SET modulo = N'FIN_DOCUMENT_EDITION',
            categoria = N'CANONICA',
            estado = N'ACTIVA',
            fuente_verdad = N'EDARSAHUB SQL',
            permite_insert = 1,
            permite_update = 0,
            permite_delete = 0,
            observaciones = N'G3B bitacora append-only inmutable de eventos de edicion documental',
            fecha_ultima_actualizacion = SYSDATETIME()
        WHERE esquema = N'dbo' AND nombre_tabla = N'Fin_Document_Edition_Eventos';
    END;

    IF NOT EXISTS (
        SELECT 1 FROM dbo.Sistema_Gobierno_Tablas WITH (UPDLOCK, HOLDLOCK)
        WHERE esquema = N'dbo' AND nombre_tabla = N'Fin_Document_Edition_IntentosEjecucion'
    )
    BEGIN
        INSERT INTO dbo.Sistema_Gobierno_Tablas
            (nombre_tabla, esquema, modulo, categoria, estado, fuente_verdad,
             permite_insert, permite_update, permite_delete, observaciones)
        VALUES
            (N'Fin_Document_Edition_IntentosEjecucion', N'dbo', N'FIN_DOCUMENT_EDITION', N'CANONICA', N'ACTIVA',
             N'EDARSAHUB SQL', 1, 1, 0, N'G3B control atomico de reclamos e intentos de ejecucion en origen');
    END
    ELSE
    BEGIN
        UPDATE dbo.Sistema_Gobierno_Tablas
        SET modulo = N'FIN_DOCUMENT_EDITION',
            categoria = N'CANONICA',
            estado = N'ACTIVA',
            fuente_verdad = N'EDARSAHUB SQL',
            permite_insert = 1,
            permite_update = 1,
            permite_delete = 0,
            observaciones = N'G3B control atomico de reclamos e intentos de ejecucion en origen',
            fecha_ultima_actualizacion = SYSDATETIME()
        WHERE esquema = N'dbo' AND nombre_tabla = N'Fin_Document_Edition_IntentosEjecucion';
    END;

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
