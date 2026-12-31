"""Alta transaccional de cabeceras de Inventarios en SQL Server."""
from contextlib import closing


class WorkflowConflict(Exception):
    """La clave ya existe. No continuar con los efectos del alta."""


def insert_workflow(connect, statement, values, *, scope=None, procesado_id=None):
    """Usar una conexión propia y conservar los bloqueos hasta confirmar el INSERT."""
    if scope is not None and procesado_id is None:
        if len(scope) != 4 or any(v is None or not str(v).strip() for v in (scope[0], scope[2], scope[3])):
            raise ValueError("Clave de folio incompleta")
        predicate = """ServerID = %s AND ISNULL(SucursalID, '') = %s
            AND AlmacenID = %s AND FolioFinalKey = %s
            AND (Estado IS NULL OR Estado NOT IN ('completado', 'cancelado'))"""
        params = scope
    elif scope is None and procesado_id is not None and str(procesado_id).strip():
        predicate = "ProcesadoID = %s"
        params = (procesado_id,)
    else:
        raise ValueError("Clave de workflow inválida")

    with closing(connect()) as conn:
        conn.autocommit(False)
        try:
            with closing(conn.cursor(as_dict=True)) as cursor:
                cursor.execute(
                    "SELECT TOP (1) WorkflowID FROM dbo.Workflow_Inventarios "
                    "WITH (UPDLOCK, HOLDLOCK) WHERE " + predicate, params
                )
                if cursor.fetchone() is not None:
                    raise WorkflowConflict()
                cursor.execute(statement, values)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
