/*
EDARSAHUB / FINANZAS_CXP / Gate 3F-H.
Repository artifact only. Separate DBA authorization required for execution.
No data modification, ERP connection or payment execution.
*/
SET NOCOUNT ON;
SET XACT_ABORT ON;
SET ANSI_NULLS ON;
SET ANSI_PADDING ON;
SET ANSI_WARNINGS ON;
SET ARITHABORT ON;
SET CONCAT_NULL_YIELDS_NULL ON;
SET QUOTED_IDENTIFIER ON;
SET NUMERIC_ROUNDABORT OFF;

IF DB_NAME() <> N'EDARSAHUB'
    THROW 51100, 'Database must be EDARSAHUB.', 1;
IF @@TRANCOUNT <> 0
    THROW 51101, 'Run in a dedicated transaction-free session.', 1;

BEGIN TRY
    BEGIN TRANSACTION;
    DECLARE @q INT = OBJECT_ID(N'dbo.Finanzas_CxP_PagosOrigenQueue', N'U');
    DECLARE @p INT = OBJECT_ID(N'dbo.Finanzas_Pagos', N'U');
    IF @q IS NULL OR @p IS NULL
        THROW 51102, 'Canonical CxP tables are missing.', 1;
    IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id=@q AND name=N'PagoOrigenQueueID' AND system_type_id=127 AND user_type_id=127 AND is_nullable=0)
       OR NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id=@q AND name=N'DecisionPagoID' AND system_type_id=127 AND user_type_id=127 AND is_nullable=0)
       OR NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id=@q AND name=N'Activo' AND system_type_id=104 AND user_type_id=104 AND is_nullable=0)
       OR NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id=@p AND name=N'PagoID' AND system_type_id=127 AND user_type_id=127 AND is_nullable=0)
        THROW 51103, 'Canonical CxP key contract mismatch.', 1;
    DECLARE @qi INT = (SELECT index_id FROM sys.indexes WHERE object_id=@q AND name=N'UX_Finanzas_CxP_Queue_Decision_Activo');
    DECLARE @pi INT = (SELECT index_id FROM sys.indexes WHERE object_id=@p AND name=N'UX_Finanzas_Pagos_PagoOrigenQueueID');
    DECLARE @col INT = COLUMNPROPERTY(@p,N'PagoOrigenQueueID','ColumnId');
    DECLARE @fk INT = OBJECT_ID(N'dbo.FK_Finanzas_Pagos_PagoOrigenQueue',N'F');
    DECLARE @artifacts INT = CASE WHEN @qi IS NULL THEN 0 ELSE 1 END
                           + CASE WHEN @pi IS NULL THEN 0 ELSE 1 END
                           + CASE WHEN @col IS NULL THEN 0 ELSE 1 END
                           + CASE WHEN @fk IS NULL THEN 0 ELSE 1 END;
    IF @artifacts NOT IN (0,4)
        THROW 51104, 'Partial or conflicting idempotency artifacts; manual review required.', 1;
    -- Validate exact existing definitions before accepting reexecution or removing artifacts.
    IF @artifacts = 4
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM sys.indexes i
            WHERE i.object_id=@q AND i.index_id=@qi AND i.type=2
              AND i.is_unique=1 AND i.has_filter=1 AND i.is_disabled=0 AND i.is_hypothetical=0
              AND i.ignore_dup_key=0 AND i.is_primary_key=0 AND i.is_unique_constraint=0
              AND UPPER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(i.filter_definition,N'[',N''),N']',N''),N'(',N''),N')',N''),N' ',N''))=N'ACTIVO=1'
              AND EXISTS (SELECT 1 FROM sys.index_columns ic JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE ic.object_id=@q AND ic.index_id=@qi AND ic.key_ordinal=1 AND c.name=N'DecisionPagoID')
              AND (SELECT COUNT(*) FROM sys.index_columns WHERE object_id=@q AND index_id=@qi AND (key_ordinal>0 OR is_included_column=1))=1
        )
            THROW 51105, 'Queue unique index definition conflict.', 1;
        IF NOT EXISTS (
            SELECT 1 FROM sys.columns WHERE object_id=@p AND column_id=@col
              AND system_type_id=127 AND user_type_id=127 AND is_nullable=1 AND is_computed=0 AND is_identity=0 AND default_object_id=0 AND rule_object_id=0
        )
            THROW 51106, 'Payment queue reference column definition conflict.', 1;
        IF NOT EXISTS (
            SELECT 1 FROM sys.indexes i
            WHERE i.object_id=@p AND i.index_id=@pi AND i.type=2
              AND i.is_unique=1 AND i.has_filter=1 AND i.is_disabled=0 AND i.is_hypothetical=0
              AND i.ignore_dup_key=0 AND i.is_primary_key=0 AND i.is_unique_constraint=0
              AND UPPER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(i.filter_definition,N'[',N''),N']',N''),N'(',N''),N')',N''),N' ',N''))=N'PAGOORIGENQUEUEIDISNOTNULL'
              AND EXISTS (SELECT 1 FROM sys.index_columns WHERE object_id=@p AND index_id=@pi AND key_ordinal=1 AND column_id=@col)
              AND (SELECT COUNT(*) FROM sys.index_columns WHERE object_id=@p AND index_id=@pi AND (key_ordinal>0 OR is_included_column=1))=1
        )
            THROW 51107, 'Payment unique index definition conflict.', 1;
        IF NOT EXISTS (
            SELECT 1 FROM sys.foreign_keys f
            WHERE f.object_id=@fk AND f.parent_object_id=@p AND f.referenced_object_id=@q
              AND f.is_disabled=0 AND f.is_not_trusted=0 AND f.is_not_for_replication=0
              AND f.delete_referential_action=0 AND f.update_referential_action=0
              AND EXISTS (SELECT 1 FROM sys.foreign_key_columns fc JOIN sys.columns c ON c.object_id=fc.referenced_object_id AND c.column_id=fc.referenced_column_id WHERE fc.constraint_object_id=@fk AND fc.parent_column_id=@col AND c.name=N'PagoOrigenQueueID')
              AND (SELECT COUNT(*) FROM sys.foreign_key_columns WHERE constraint_object_id=@fk)=1
        )
            THROW 51108, 'Payment queue FK definition conflict.', 1;
    END;
    IF @artifacts = 0
    BEGIN
        -- Hold the queue lock through DDL; uniqueness is enforced structurally.
        IF EXISTS (
            SELECT DecisionPagoID
            FROM dbo.Finanzas_CxP_PagosOrigenQueue WITH (TABLOCKX,HOLDLOCK)
            WHERE Activo=1
            GROUP BY DecisionPagoID
            HAVING COUNT_BIG(*)>1
        )
            THROW 51109, 'Duplicate active queue decisions; no automatic cleanup.', 1;

        CREATE UNIQUE INDEX UX_Finanzas_CxP_Queue_Decision_Activo
            ON dbo.Finanzas_CxP_PagosOrigenQueue(DecisionPagoID)
            WHERE Activo = 1;

        ALTER TABLE dbo.Finanzas_Pagos ADD PagoOrigenQueueID BIGINT NULL;
        -- Compile dependent statements only after the column is created.
        EXEC sys.sp_executesql N'
            ALTER TABLE dbo.Finanzas_Pagos WITH CHECK
                ADD CONSTRAINT FK_Finanzas_Pagos_PagoOrigenQueue
                FOREIGN KEY (PagoOrigenQueueID)
                REFERENCES dbo.Finanzas_CxP_PagosOrigenQueue(PagoOrigenQueueID);
            CREATE UNIQUE INDEX UX_Finanzas_Pagos_PagoOrigenQueueID
                ON dbo.Finanzas_Pagos(PagoOrigenQueueID)
                WHERE PagoOrigenQueueID IS NOT NULL;';
    END;
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
