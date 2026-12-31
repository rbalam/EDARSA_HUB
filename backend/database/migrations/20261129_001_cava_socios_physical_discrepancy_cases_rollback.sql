/*
 CAVA_SOCIOS rollback artifact. Separate SQL approval mandatory.
 Refuse data loss and ownership ambiguity. Preserve COA and existing Cavas tables.
*/
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    IF DB_NAME() <> N'EDARSAHUB'
        THROW 51300, 'CAVA_ROLLBACK_DATABASE_MISMATCH', 1;
    IF OBJECT_ID(N'dbo.Sistema_Gobierno_Tablas', N'U') IS NULL
        THROW 51301, 'CAVA_ROLLBACK_GOVERNANCE_MISSING', 1;
    IF (SELECT COUNT(*) FROM dbo.Sistema_Gobierno_Tablas WITH (UPDLOCK,HOLDLOCK)
        WHERE esquema=N'dbo' AND modulo=N'CAVA_SOCIOS' AND categoria=N'CANONICA'
          AND ((nombre_tabla=N'CavaSocios_AuditoriaCiega'
               AND observaciones=N'G1-P0-01B3 immutable canonical reconciliation snapshot')
            OR (nombre_tabla=N'CavaSocios_InvestigacionVinculos'
               AND observaciones=N'G1-P0-01B3 immutable COA investigation opening link'))) <> 2
        THROW 51302, 'CAVA_ROLLBACK_OWNERSHIP_NOT_VERIFIED', 1;
    IF OBJECT_ID(N'dbo.CavaSocios_InvestigacionVinculos', N'U') IS NULL
       OR OBJECT_ID(N'dbo.CavaSocios_AuditoriaCiega', N'U') IS NULL
        THROW 51303, 'CAVA_ROLLBACK_TABLE_MISSING', 1;
    IF EXISTS(SELECT 1 FROM dbo.CavaSocios_InvestigacionVinculos WITH(TABLOCKX,HOLDLOCK))
       OR EXISTS(SELECT 1 FROM dbo.CavaSocios_AuditoriaCiega WITH(TABLOCKX,HOLDLOCK))
        THROW 51304, 'CAVA_ROLLBACK_REFUSED_NONEMPTY_TABLE', 1;
    DROP TABLE dbo.CavaSocios_InvestigacionVinculos;
    DROP TABLE dbo.CavaSocios_AuditoriaCiega;
    DELETE FROM dbo.Sistema_Gobierno_Tablas
      WHERE esquema=N'dbo' AND modulo=N'CAVA_SOCIOS' AND categoria=N'CANONICA'
        AND nombre_tabla IN(N'CavaSocios_AuditoriaCiega',N'CavaSocios_InvestigacionVinculos');
    IF @@ROWCOUNT <> 2
        THROW 51305, 'CAVA_ROLLBACK_GOVERNANCE_DELETE_MISMATCH', 1;
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
