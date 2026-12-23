/*
================================================================================
EDARSAHUB BOS — FIN_DOCUMENT_EDITION V1.0 — G3B PERSISTENCIA SQL (ROLLBACK)
================================================================================
Rollback determinista, transaccional y NO DESTRUCTIVO (compatible con
backend/tools/edarsahub_sql_runner.py sin operaciones destructivas de objetos):
  1. Verifica base canonica y prohibe ejecucion como HRLectura.
  2. Rechaza rollback si cualquiera de las 3 tablas contiene registros operativos
     para impedir perdida silenciosa de datos.
  3. Retira indices secundarios no-PK creados por la migracion forward.
  4. Aplica cuarentena de escritura (CHECK (1 = 0)) sobre las 3 tablas vacias.
  5. Marca el registro de gobierno en dbo.Sistema_Gobierno_Tablas como DEPRECADA
     con escritura deshabilitada (permite_insert=0, permite_update=0, permite_delete=0).
================================================================================
*/
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    IF DB_NAME() <> N'EDARSAHUB'
        THROW 51410, 'FIN_DOC_ED_ROLLBACK_DATABASE_MISMATCH', 1;

    IF LOWER(ISNULL(SUSER_SNAME(), N'')) = N'hrlectura'
        OR LOWER(ISNULL(USER_NAME(), N'')) = N'hrlectura'
        THROW 51411, 'FIN_DOC_ED_ROLLBACK_HRLECTURA_FORBIDDEN', 1;

    IF OBJECT_ID(N'dbo.Sistema_Gobierno_Tablas', N'U') IS NULL
        THROW 51412, 'FIN_DOC_ED_ROLLBACK_GOVERNANCE_MISSING', 1;

    IF OBJECT_ID(N'dbo.Fin_Document_Edition_IntentosEjecucion', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Fin_Document_Edition_Eventos', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U') IS NULL
        THROW 51413, 'FIN_DOC_ED_ROLLBACK_TABLE_MISSING', 1;

    -- Negar rollback si existe cualquier registro operativo (cero perdida de datos)
    IF EXISTS (SELECT 1 FROM dbo.Fin_Document_Edition_IntentosEjecucion WITH (TABLOCKX, HOLDLOCK))
       OR EXISTS (SELECT 1 FROM dbo.Fin_Document_Edition_Eventos WITH (TABLOCKX, HOLDLOCK))
       OR EXISTS (SELECT 1 FROM dbo.Fin_Document_Edition_Solicitudes WITH (TABLOCKX, HOLDLOCK))
        THROW 51414, 'FIN_DOC_ED_ROLLBACK_REFUSED_NONEMPTY_TABLE', 1;

    -- 1. Retirar indices secundarios de forma idempotente
    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_IntentosEjecucion', N'U')
          AND name = N'UX_FinDocEdInt_Solicitud_BloqueoActivo'
    )
        DROP INDEX UX_FinDocEdInt_Solicitud_BloqueoActivo ON dbo.Fin_Document_Edition_IntentosEjecucion;

    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_IntentosEjecucion', N'U')
          AND name = N'IX_FinDocEdInt_Solicitud_Adquirido'
    )
        DROP INDEX IX_FinDocEdInt_Solicitud_Adquirido ON dbo.Fin_Document_Edition_IntentosEjecucion;

    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Eventos', N'U')
          AND name = N'IX_FinDocEdEv_Solicitud_Secuencia'
    )
        DROP INDEX IX_FinDocEdEv_Solicitud_Secuencia ON dbo.Fin_Document_Edition_Eventos;

    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U')
          AND name = N'UX_FinDocEdSol_Activa'
    )
        DROP INDEX UX_FinDocEdSol_Activa ON dbo.Fin_Document_Edition_Solicitudes;

    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U')
          AND name = N'IX_FinDocEdSol_Estado_UpdatedAt'
    )
        DROP INDEX IX_FinDocEdSol_Estado_UpdatedAt ON dbo.Fin_Document_Edition_Solicitudes;

    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.Fin_Document_Edition_Solicitudes', N'U')
          AND name = N'IX_FinDocEdSol_Solicitante_CreatedAt'
    )
        DROP INDEX IX_FinDocEdSol_Solicitante_CreatedAt ON dbo.Fin_Document_Edition_Solicitudes;

    -- 2. Cuarentena no destructiva de escritura sobre las tres tablas vacias
    IF OBJECT_ID(N'dbo.CK_FinDocEdInt_RollbackLock', N'C') IS NULL
        ALTER TABLE dbo.Fin_Document_Edition_IntentosEjecucion
            WITH CHECK ADD CONSTRAINT CK_FinDocEdInt_RollbackLock CHECK (1 = 0);

    IF OBJECT_ID(N'dbo.CK_FinDocEdEv_RollbackLock', N'C') IS NULL
        ALTER TABLE dbo.Fin_Document_Edition_Eventos
            WITH CHECK ADD CONSTRAINT CK_FinDocEdEv_RollbackLock CHECK (1 = 0);

    IF OBJECT_ID(N'dbo.CK_FinDocEdSol_RollbackLock', N'C') IS NULL
        ALTER TABLE dbo.Fin_Document_Edition_Solicitudes
            WITH CHECK ADD CONSTRAINT CK_FinDocEdSol_RollbackLock CHECK (1 = 0);

    -- 3. Marcar gobierno como DEPRECADA y bloquear banderas de escritura
    UPDATE dbo.Sistema_Gobierno_Tablas
    SET estado = N'DEPRECADA',
        permite_insert = 0,
        permite_update = 0,
        permite_delete = 0,
        observaciones = N'FIN_DOCUMENT_EDITION G3B rollback no destructivo aplicado - tablas vacias en cuarentena',
        fecha_ultima_actualizacion = SYSDATETIME()
    WHERE esquema = N'dbo'
      AND modulo = N'FIN_DOCUMENT_EDITION'
      AND nombre_tabla IN (
          N'Fin_Document_Edition_Solicitudes',
          N'Fin_Document_Edition_Eventos',
          N'Fin_Document_Edition_IntentosEjecucion'
      );

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
