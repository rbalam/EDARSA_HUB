"""Transactional guards for the canonical CxP producer, never payment execution."""
from decimal import Decimal
from uuid import UUID

from core.sql_first.db import sql_connection
from .models import OriginIdentity, valid_sql_amount

_DEFAULT_SQL_CONNECTION = sql_connection


class ProducerConflict(ValueError):
    """Unsafe mutation against the locked canonical state."""


def _require(condition, reason):
    if not condition:
        raise ProducerConflict(reason)


def _origin(hash_origen, unidad):
    try:
        return OriginIdentity(hash_origen, UUID(str(unidad)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProducerConflict("Identidad canonica CxP invalida.") from exc


def _rows(cursor, sql, params):
    cursor.execute(sql, params)
    columns = [col[0] for col in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _lock_origin(cursor, origin):
    # Common order: decision identity, all queue history, then synchronized balance.
    decisions = _rows(cursor, """
        SELECT DecisionPagoID, HashOrigen, UnidadNegocioID, Activo,
               DecisionPago, ImporteAPagar, EstadoAutorizacion, CxpSyncID
        FROM dbo.Finanzas_CxP_DecisionesPago WITH (UPDLOCK, HOLDLOCK)
        WHERE HashOrigen = %s
        """, (origin.hash_origen,))
    history = _rows(cursor, """
        SELECT q.PagoOrigenQueueID, q.DecisionPagoID, q.HashOrigen,
               q.UnidadNegocioID, q.EstadoEnvio, q.Intentos, q.Activo
        FROM dbo.Finanzas_CxP_PagosOrigenQueue q WITH (UPDLOCK, HOLDLOCK)
        WHERE q.HashOrigen = %s OR EXISTS (
            SELECT 1 FROM dbo.Finanzas_CxP_DecisionesPago d WITH (UPDLOCK, HOLDLOCK)
            WHERE d.DecisionPagoID=q.DecisionPagoID AND d.HashOrigen=%s
        )
        """, (origin.hash_origen, origin.hash_origen))
    return _validate_history(origin, decisions, history)


def _validate_history(origin, decisions, history):
    ids = set()
    active = []
    for row in decisions:
        _require(_origin(row["HashOrigen"], row["UnidadNegocioID"]) == origin,
                 "Identidad de decision inconsistente.")
        _require(row["DecisionPagoID"] not in ids and row["Activo"] in (0, 1),
                 "Historial de decisiones inconsistente.")
        ids.add(row["DecisionPagoID"])
        if row["Activo"]:
            active.append(row)
    _require(len(active) <= 1, "Multiples decisiones activas.")
    pending = []
    for row in history:
        _require(_origin(row["HashOrigen"], row["UnidadNegocioID"]) == origin
                 and row["DecisionPagoID"] in ids,
                 "Identidad de cola inconsistente.")
        _require(type(row["Intentos"]) is int and row["Intentos"] == 0
                 and row["EstadoEnvio"] in ("PENDIENTE", "CANCELADO"),
                 "Existe historial de pago; requiere reconciliacion.")
        _require(row["Activo"] in (0, 1), "Estado de cola invalido.")
        if row["Activo"]:
            _require(row["EstadoEnvio"] == "PENDIENTE" and active
                     and row["DecisionPagoID"] == active[0]["DecisionPagoID"],
                     "Orden activa inconsistente.")
            pending.append(row)
        else:
            _require(row["EstadoEnvio"] == "CANCELADO",
                     "Orden inactiva no cancelada; requiere reconciliacion.")
    _require(len(pending) <= 1, "Multiples ordenes activas.")
    return (active[0] if active else None, pending[0] if pending else None)


def _lock_balance(cursor, origin, sync_id, amount):
    rows = _rows(cursor, """
        SELECT c.CxpSyncID, c.Saldo, u.id AS UnidadNegocioID
        FROM dbo.Finanzas_CxP_Sync c WITH (UPDLOCK, HOLDLOCK)
        JOIN dbo.Unidades_Negocio u WITH (HOLDLOCK)
          ON UPPER(LTRIM(RTRIM(c.UnidadNegocio)))=UPPER(LTRIM(RTRIM(u.codigo)))
         AND ISNULL(u.activo,1)=1
        WHERE c.HashOrigen=%s AND c.Activo=1 AND c.EsDemo=0 AND c.Saldo>0
        """, (origin.hash_origen,))
    _require(len(rows) == 1, "Saldo canonico ausente o ambiguo.")
    row = rows[0]
    _require(row["CxpSyncID"] == sync_id
             and _origin(origin.hash_origen, row["UnidadNegocioID"]) == origin
             and valid_sql_amount(row["Saldo"])
             and row["Saldo"] >= amount,
             "La sincronizacion cambio; actualice la factura.")


def _one(cursor, sql, params):
    cursor.execute(sql, params)
    _require(cursor.rowcount == 1, "Conflicto de escritura CxP.")


def _atomic(operation):
    using_canonical = sql_connection is _DEFAULT_SQL_CONNECTION
    ctx = sql_connection("writer") if using_canonical else sql_connection()
    with ctx as conn:
        cursor = conn.cursor()
        try:
            if using_canonical:
                cursor.execute("SET XACT_ABORT ON")
                cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            operation(cursor)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cursor.close()


def save_decision(*, hash_origen, unidad, sync_id, expected_decision_id,
                  selected, amount, actor_id):
    origin = _origin(hash_origen, unidad)
    _require(type(selected) is bool and valid_sql_amount(amount, positive=selected)
             and (selected or amount == Decimal("0.00")),
             "Importe de decision invalido.")
    _require(type(actor_id) is int and actor_id > 0, "Identidad de usuario invalida.")
    def operation(cursor):
        decision, pending = _lock_origin(cursor, origin)
        actual_id = decision["DecisionPagoID"] if decision else None
        _require(actual_id == expected_decision_id, "La decision cambio; actualice la factura.")
        _lock_balance(cursor, origin, sync_id, amount)
        state = "PENDIENTE_AUTORIZACION" if selected else "CANCELADO"
        if decision:
            _one(cursor, """
                UPDATE dbo.Finanzas_CxP_DecisionesPago
                SET CxpSyncID=%s, DecisionPago=%s, ImporteAPagar=%s,
                    UsuarioID=%s, EstadoAutorizacion=%s,
                    AutorizadoPorUsuarioID=NULL, FechaAutorizacion=NULL,
                    RechazadoPorUsuarioID=NULL, FechaRechazo=NULL,
                    ComentarioAutorizacion=NULL, FechaDecision=SYSUTCDATETIME(),
                    FechaModificacion=SYSUTCDATETIME()
                WHERE DecisionPagoID=%s AND Activo=1
                """, (sync_id, int(selected), amount, actor_id, state, actual_id))
        else:
            _one(cursor, """
                INSERT INTO dbo.Finanzas_CxP_DecisionesPago
                (HashOrigen,CxpSyncID,UnidadNegocioID,DecisionPago,ImporteAPagar,
                 UsuarioID,EstadoAutorizacion,Activo,FechaDecision,FechaAlta)
                VALUES (%s,%s,CONVERT(uniqueidentifier,%s),%s,%s,%s,%s,1,
                        SYSUTCDATETIME(),SYSUTCDATETIME())
                """, (origin.hash_origen, sync_id, str(origin.unidad_negocio_id),
                      int(selected), amount, actor_id, state))
        if pending:
            _one(cursor, """
                UPDATE dbo.Finanzas_CxP_PagosOrigenQueue
                SET EstadoEnvio='CANCELADO', Activo=0, FechaModificacion=SYSUTCDATETIME()
                WHERE PagoOrigenQueueID=%s AND Activo=1 AND EstadoEnvio='PENDIENTE' AND Intentos=0
                """, (pending["PagoOrigenQueueID"],))
    _atomic(operation)


def enqueue_decision(*, decision, actor_id, fecha_programada=None):
    origin = _origin(decision["HashOrigen"], decision["UnidadNegocioID"])
    amount = decision["ImporteAPagar"]
    _require(valid_sql_amount(amount), "Importe de pago invalido.")
    _require(type(actor_id) is int and actor_id > 0, "Identidad de usuario invalida.")
    def operation(cursor):
        locked, pending = _lock_origin(cursor, origin)
        _require(locked is not None
                 and locked["DecisionPagoID"] == decision["DecisionPagoID"]
                 and locked["DecisionPago"] == 1
                 and locked["EstadoAutorizacion"] == "AUTORIZADO"
                 and locked["ImporteAPagar"] == amount
                 and locked["CxpSyncID"] == decision["CxpSyncID"],
                 "La decision autorizada cambio o no esta vigente.")
        sync_id = locked["CxpSyncID"]
        _lock_balance(cursor, origin, sync_id, amount)
        if pending:
            if fecha_programada is not None:
                _one(cursor, """
                    UPDATE dbo.Finanzas_CxP_PagosOrigenQueue
                    SET CxpSyncID=%s, ImporteAPagar=%s, UsuarioAutorizacionID=%s,
                        UltimoError=NULL, FechaProgramada=%s,
                        FechaModificacion=SYSUTCDATETIME()
                    WHERE PagoOrigenQueueID=%s AND Activo=1 AND EstadoEnvio='PENDIENTE' AND Intentos=0
                    """, (sync_id, amount, actor_id, fecha_programada, pending["PagoOrigenQueueID"]))
            else:
                _one(cursor, """
                    UPDATE dbo.Finanzas_CxP_PagosOrigenQueue
                    SET CxpSyncID=%s, ImporteAPagar=%s, UsuarioAutorizacionID=%s,
                        UltimoError=NULL, FechaProgramada=SYSUTCDATETIME(),
                        FechaModificacion=SYSUTCDATETIME()
                    WHERE PagoOrigenQueueID=%s AND Activo=1 AND EstadoEnvio='PENDIENTE' AND Intentos=0
                    """, (sync_id, amount, actor_id, pending["PagoOrigenQueueID"]))
        else:
            if fecha_programada is not None:
                _one(cursor, """
                    INSERT INTO dbo.Finanzas_CxP_PagosOrigenQueue
                    (DecisionPagoID,HashOrigen,UnidadNegocioID,CxpSyncID,ImporteAPagar,
                     EstadoEnvio,Intentos,FechaProgramada,UsuarioAutorizacionID,Activo,FechaAlta)
                    VALUES (%s,%s,CONVERT(uniqueidentifier,%s),%s,%s,
                            'PENDIENTE',0,%s,%s,1,SYSUTCDATETIME())
                    """, (locked["DecisionPagoID"], origin.hash_origen,
                          str(origin.unidad_negocio_id), sync_id, amount,
                          fecha_programada, actor_id))
            else:
                _one(cursor, """
                    INSERT INTO dbo.Finanzas_CxP_PagosOrigenQueue
                    (DecisionPagoID,HashOrigen,UnidadNegocioID,CxpSyncID,ImporteAPagar,
                     EstadoEnvio,Intentos,FechaProgramada,UsuarioAutorizacionID,Activo,FechaAlta)
                    VALUES (%s,%s,CONVERT(uniqueidentifier,%s),%s,%s,
                            'PENDIENTE',0,SYSUTCDATETIME(),%s,1,SYSUTCDATETIME())
                    """, (locked["DecisionPagoID"], origin.hash_origen,
                          str(origin.unidad_negocio_id), sync_id, amount, actor_id))
    _atomic(operation)


def schedule_queued_payment(*, decision, actor_id, fecha_programada):
    """Programa o reprograma de forma atomica una decision autorizada en la cola canonica.

    Nunca ejecuta pagos reales ni modifica ordenes con intentos previos (Intentos > 0).
    """
    _require(fecha_programada is not None, "Fecha programada requerida.")
    enqueue_decision(
        decision=decision,
        actor_id=actor_id,
        fecha_programada=fecha_programada,
    )
