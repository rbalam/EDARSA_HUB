/*
 CAJAS Gate12: rollback SOLO de objeto vacio y ownership confirmado.
 NO EJECUTAR SIN AUTORIZACION SQL DISTINTA DE LA DE CREAR ARCHIVOS.
*/
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    IF DB_NAME() <> N'EDARSAHUB'
        THROW 51100, 'CAJAS_ROLLBACK_DATABASE_MISMATCH', 1;
    IF OBJECT_ID(N'dbo.Sistema_Gobierno_Tablas', N'U') IS NULL
        THROW 51101, 'CAJAS_ROLLBACK_GOVERNANCE_MISSING', 1;
    IF NOT EXISTS (
        SELECT 1 FROM dbo.Sistema_Gobierno_Tablas WITH (UPDLOCK, HOLDLOCK)
        WHERE esquema = N'dbo'
          AND nombre_tabla = N'Comercial_Cajas_ExpedienteIdempotencia'
          AND modulo = N'COMERCIAL_POS' AND categoria = N'CANONICA'
    )
        THROW 51102, 'CAJAS_ROLLBACK_OWNERSHIP_NOT_VERIFIED', 1;
    IF OBJECT_ID(N'dbo.Comercial_Cajas_ExpedienteIdempotencia', N'U') IS NULL
        THROW 51103, 'CAJAS_ROLLBACK_TABLE_MISSING', 1;
    IF EXISTS (SELECT 1 FROM dbo.Comercial_Cajas_ExpedienteIdempotencia WITH (TABLOCKX, HOLDLOCK))
        THROW 51104, 'CAJAS_ROLLBACK_REFUSED_NONEMPTY_TABLE', 1;
    DROP TABLE dbo.Comercial_Cajas_ExpedienteIdempotencia;
    DELETE FROM dbo.Sistema_Gobierno_Tablas
      WHERE esquema = N'dbo'
        AND nombre_tabla = N'Comercial_Cajas_ExpedienteIdempotencia'
        AND modulo = N'COMERCIAL_POS' AND categoria = N'CANONICA';
    IF @@ROWCOUNT <> 1
        THROW 51105, 'CAJAS_ROLLBACK_GOVERNANCE_DELETE_MISMATCH', 1;
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
