/*
 EDARSAHUB BOS | INVENTARIOS | Tablajeria Gate 2C
 Rollback reversible, acotado y seguro: NO ejecutable en Produccion
 sin autorización propia del canal SQL_MIGRATION_DEVELOPMENT.
 Nunca eliminar tipos ya referenciados ni inventarios históricos.
*/
SET XACT_ABORT ON;
SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;

BEGIN TRY
    BEGIN TRANSACTION;

    IF DB_NAME() <> N'EDARSAHUB'
        THROW 52800, 'TABLAJERIA_G2C_ROLLBACK_DATABASE_MISMATCH', 1;

    IF OBJECT_ID(N'dbo.Inventario_TipoMovimiento', N'U') IS NULL
       OR OBJECT_ID(N'dbo.Inventario_Movimientos', N'U') IS NULL
        THROW 52801, 'TABLAJERIA_G2C_ROLLBACK_CANONICAL_TABLE_MISSING', 1;

    DECLARE @presentes int;
    SELECT @presentes = COUNT(*)
    FROM dbo.Inventario_TipoMovimiento WITH (TABLOCKX, HOLDLOCK)
    WHERE Codigo IN ('ENTRADA_PRODUCCION', 'SALIDA_PRODUCCION');

    IF @presentes NOT IN (0, 2)
        THROW 52802, 'TABLAJERIA_G2C_ROLLBACK_PARTIAL_STATE', 1;

    IF @presentes = 2
    BEGIN
        -- La firma funcional identifica SOLO registros propios del Gate.
        IF (
            SELECT COUNT(*) FROM dbo.Inventario_TipoMovimiento WITH (HOLDLOCK)
            WHERE (Codigo = 'ENTRADA_PRODUCCION'
                   AND Descripcion = 'Tablajeria G2C: entrada de derivados'
                   AND Naturaleza = 'E' AND AfectaCostoPromedio = 1 AND Activo = 1)
               OR (Codigo = 'SALIDA_PRODUCCION'
                   AND Descripcion = 'Tablajeria G2C: salida de insumo base'
                   AND Naturaleza = 'S' AND AfectaCostoPromedio = 0 AND Activo = 1)
        ) <> 2
            THROW 52803, 'TABLAJERIA_G2C_ROLLBACK_OWNERSHIP_MISMATCH', 1;

        -- No afectar movimientos canónicos ya contabilizados.
        IF EXISTS (
            SELECT 1 FROM dbo.Inventario_Movimientos m WITH (UPDLOCK, HOLDLOCK)
            INNER JOIN dbo.Inventario_TipoMovimiento t WITH (HOLDLOCK)
                ON t.TipoMovimientoID = m.TipoMovimientoID
            WHERE t.Codigo IN ('ENTRADA_PRODUCCION', 'SALIDA_PRODUCCION')
        )
            THROW 52804, 'TABLAJERIA_G2C_ROLLBACK_MOVEMENTS_EXIST', 1;

        -- Si existe mapeo por concepto, también se respeta.
        IF OBJECT_ID(N'dbo.Inventario_ConceptoMapeoOrigen', N'U') IS NOT NULL
        BEGIN
            DECLARE @mapReferences int = 0;
            EXEC sys.sp_executesql
                N'SELECT @hits = COUNT(*) FROM dbo.Inventario_ConceptoMapeoOrigen x WITH (UPDLOCK, HOLDLOCK)
                  INNER JOIN dbo.Inventario_TipoMovimiento t WITH (HOLDLOCK)
                  ON t.TipoMovimientoID = x.TipoMovimientoID
                  WHERE t.Codigo IN (''ENTRADA_PRODUCCION'', ''SALIDA_PRODUCCION'')',
                N'@hits int OUTPUT', @hits = @mapReferences OUTPUT;
            IF @mapReferences > 0
                THROW 52805, 'TABLAJERIA_G2C_ROLLBACK_SOURCE_MAPPINGS_EXIST', 1;
        END

        DELETE FROM dbo.Inventario_TipoMovimiento
        WHERE Codigo IN ('ENTRADA_PRODUCCION', 'SALIDA_PRODUCCION')
          AND Activo = 1;
        IF @@ROWCOUNT <> 2
            THROW 52806, 'TABLAJERIA_G2C_ROLLBACK_DELETE_COUNT_MISMATCH', 1;
    END

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
