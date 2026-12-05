/*
 EDARSAHUB BOS | INVENTARIOS | Tablajeria Gate 2C
 Registro canonico de tipos de transformacion. Archivo versionado e INERTE.
 NO EJECUTAR sin aprobacion y verificacion SQL_MIGRATION_DEVELOPMENT
 en Desarrollo, nunca en Produccion con este consentimiento.

 ENTRADA_PRODUCCION: E, afecta promedio (alta de derivados a costo conciliado).
 SALIDA_PRODUCCION: S, no revalora promedio del insumo base por su consumo.
 Sin tablas, vistas, indices, cambios de esquema ni IDs fijos.
*/
SET XACT_ABORT ON;
SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;

BEGIN TRY
    BEGIN TRANSACTION;

    IF DB_NAME() <> N'EDARSAHUB'
        THROW 52700, 'TABLAJERIA_G2C_DATABASE_MISMATCH', 1;

    IF OBJECT_ID(N'dbo.Inventario_TipoMovimiento', N'U') IS NULL
        THROW 52701, 'TABLAJERIA_G2C_CANONICAL_CATALOG_MISSING', 1;

    IF COL_LENGTH(N'dbo.Inventario_TipoMovimiento', N'TipoMovimientoID') IS NULL
       OR COL_LENGTH(N'dbo.Inventario_TipoMovimiento', N'Codigo') IS NULL
       OR COL_LENGTH(N'dbo.Inventario_TipoMovimiento', N'Descripcion') IS NULL
       OR COL_LENGTH(N'dbo.Inventario_TipoMovimiento', N'Naturaleza') IS NULL
       OR COL_LENGTH(N'dbo.Inventario_TipoMovimiento', N'AfectaCostoPromedio') IS NULL
       OR COL_LENGTH(N'dbo.Inventario_TipoMovimiento', N'Activo') IS NULL
        THROW 52702, 'TABLAJERIA_G2C_CANONICAL_COLUMNS_MISSING', 1;

    IF (SELECT COUNT(*) FROM sys.columns
        WHERE object_id = OBJECT_ID(N'dbo.Inventario_TipoMovimiento')
          AND name = N'TipoMovimientoID'
          AND system_type_id = TYPE_ID(N'tinyint')) <> 1
        THROW 52703, 'TABLAJERIA_G2C_TYPE_ID_NOT_TINYINT', 1;

    -- TABLOCKX/HOLDLOCK: no se permite que otro writer cambie el catálogo
    -- durante comprobación de códigos, reserva de IDs y alta de ambos tipos.
    DECLARE @presentes int;
    SELECT @presentes = COUNT(*)
    FROM dbo.Inventario_TipoMovimiento WITH (TABLOCKX, HOLDLOCK)
    WHERE Codigo IN ('ENTRADA_PRODUCCION', 'SALIDA_PRODUCCION');

    IF @presentes NOT IN (0, 2)
        THROW 52704, 'TABLAJERIA_G2C_PARTIAL_TYPE_STATE', 1;

    -- Los códigos existentes solo se aceptan como resultado propio previo,
    -- nunca se sobreescriben tipos que pertenezcan a otra operación.
    IF @presentes = 2 AND (
        SELECT COUNT(*)
        FROM dbo.Inventario_TipoMovimiento WITH (HOLDLOCK)
        WHERE
            (Codigo = 'ENTRADA_PRODUCCION'
              AND Descripcion = 'Tablajeria G2C: entrada de derivados'
              AND Naturaleza = 'E' AND AfectaCostoPromedio = 1 AND Activo = 1)
            OR
            (Codigo = 'SALIDA_PRODUCCION'
              AND Descripcion = 'Tablajeria G2C: salida de insumo base'
              AND Naturaleza = 'S' AND AfectaCostoPromedio = 0 AND Activo = 1)
    ) <> 2
        THROW 52705, 'TABLAJERIA_G2C_TYPE_COLLISION_OR_DRIFT', 1;

    IF @presentes = 0
    BEGIN
        DECLARE @isIdentity int = COLUMNPROPERTY(
            OBJECT_ID(N'dbo.Inventario_TipoMovimiento'),
            N'TipoMovimientoID', N'IsIdentity');
        IF @isIdentity IS NULL
            THROW 52706, 'TABLAJERIA_G2C_IDENTITY_NOT_RESOLVED', 1;

        IF @isIdentity = 1
        BEGIN
            INSERT INTO dbo.Inventario_TipoMovimiento
                (Codigo, Descripcion, Naturaleza, AfectaCostoPromedio, Activo)
            VALUES
                ('ENTRADA_PRODUCCION', 'Tablajeria G2C: entrada de derivados', 'E', 1, 1),
                ('SALIDA_PRODUCCION', 'Tablajeria G2C: salida de insumo base', 'S', 0, 1);
        END
        ELSE
        BEGIN
            -- ID asignado dinámicamente por SQL, no por código ni por empresa.
            DECLARE @maxId int;
            SELECT @maxId = ISNULL(MAX(CONVERT(int, TipoMovimientoID)), 0)
            FROM dbo.Inventario_TipoMovimiento WITH (TABLOCKX, HOLDLOCK);
            IF @maxId > 253
                THROW 52707, 'TABLAJERIA_G2C_TINYINT_IDS_EXHAUSTED', 1;

            INSERT INTO dbo.Inventario_TipoMovimiento
                (TipoMovimientoID, Codigo, Descripcion, Naturaleza, AfectaCostoPromedio, Activo)
            VALUES
                (CONVERT(tinyint, @maxId + 1),
                 'ENTRADA_PRODUCCION', 'Tablajeria G2C: entrada de derivados', 'E', 1, 1),
                (CONVERT(tinyint, @maxId + 2),
                 'SALIDA_PRODUCCION', 'Tablajeria G2C: salida de insumo base', 'S', 0, 1);
        END

        IF @@ROWCOUNT <> 2
            THROW 52708, 'TABLAJERIA_G2C_INSERT_COUNT_MISMATCH', 1;
    END

    -- Aun en reejecucion idempotente, el contrato final se verifica.
    IF (
        SELECT COUNT(*) FROM dbo.Inventario_TipoMovimiento WITH (HOLDLOCK)
        WHERE (Codigo = 'ENTRADA_PRODUCCION' AND Naturaleza = 'E'
               AND AfectaCostoPromedio = 1 AND Activo = 1
               AND Descripcion = 'Tablajeria G2C: entrada de derivados')
           OR (Codigo = 'SALIDA_PRODUCCION' AND Naturaleza = 'S'
               AND AfectaCostoPromedio = 0 AND Activo = 1
               AND Descripcion = 'Tablajeria G2C: salida de insumo base')
    ) <> 2
        THROW 52709, 'TABLAJERIA_G2C_POSTCONDITION_FAILED', 1;

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
