"""H2B1 offline SQL transaction plan. It does not connect or execute.

Only direct corporate-owned documents are eligible in this preliminary plan.
PERSONA/RELACION ownership requires a separately audited scope mapping.
This module must not be wired to the H1 canary or Scheduler without H2 certification.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

MODULE = "catalogo_ampliado"
EVENT = "DOCUMENTO_VENCIMIENTO"
TEMPLATE = "catalogo_ampliado_documento_vencimiento"
BLOCKED_STATUS = "sandbox_bloqueado"

# Bound parameters: AlertID, EmpresaID, QueueID, Canal, DestinatariosJSON,
# PayloadJSON, RecipientUserID. Caller MUST obtain allowed recipient and payload
# through canonical SQL/RBAC and NEVER execute this batch from the H1 canary.
TRANSACTION_SQL = """
SET XACT_ABORT ON;
BEGIN TRY
    BEGIN TRANSACTION;
    DECLARE @AlertID bigint = %s;
    DECLARE @EmpresaID int = %s;
    DECLARE @QueueID uniqueidentifier = %s;
    DECLARE @Canal varchar(50) = %s;
    DECLARE @DestinatariosJSON nvarchar(max) = %s;
    DECLARE @PayloadJSON nvarchar(max) = %s;
    DECLARE @RecipientUserID int = %s;

    IF DB_NAME() <> N'EDARSAHUB'
        THROW 52001, 'H2B_DATABASE_FORBIDDEN', 1;
    IF ISJSON(@DestinatariosJSON) <> 1 OR ISJSON(@PayloadJSON) <> 1
        THROW 52002, 'H2B_JSON_INVALID', 1;
    IF @Canal NOT IN ('email', 'whatsapp')
        THROW 52003, 'H2B_CHANNEL_FORBIDDEN', 1;

    -- Lock the same alert row before checking queue. One transaction, no
    -- separate repository enqueue and lock commits.
    DECLARE @PriorRef varchar(50), @PriorStatus varchar(20);
    SELECT @PriorRef = a.NotificacionReferencia, @PriorStatus = a.Estado
    FROM dbo.Gobierno_AlertaEvento a WITH (UPDLOCK, HOLDLOCK)
    JOIN dbo.Gobierno_DocumentoVersion v ON v.DocumentoVersionID = a.DocumentoVersionID
    JOIN dbo.Gobierno_Documento d ON d.DocumentoID = v.DocumentoID
    JOIN dbo.Gobierno_AlertaRegla r ON r.AlertaReglaID = a.AlertaReglaID
    WHERE a.AlertaEventoID = @AlertID
      AND d.PropietarioTipo = 'EMPRESA' AND d.EmpresaID = @EmpresaID
      AND (r.EmpresaID IS NULL OR r.EmpresaID = @EmpresaID)
      AND r.UsuarioObjetivoID = @RecipientUserID AND r.Activo = 1
      AND LOWER(r.Canal) = @Canal;

    IF @PriorStatus NOT IN ('PENDIENTE', 'GENERADA') OR @PriorStatus IS NULL
        THROW 52004, 'H2B_ALERT_SCOPE_OR_STATE_INVALID', 1;
    IF @PriorRef IS NOT NULL AND @PriorRef <> CONVERT(varchar(36), @QueueID)
        THROW 52005, 'H2B_IDEMPOTENCY_CONFLICT', 1;

    IF EXISTS (
        SELECT 1 FROM dbo.Operativo_Notificaciones_Queue WITH (UPDLOCK, HOLDLOCK)
        WHERE ID = @QueueID
    )
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM dbo.Operativo_Notificaciones_Queue
            WHERE ID = @QueueID AND Modulo = 'catalogo_ampliado'
              AND EventoNegocio = 'DOCUMENTO_VENCIMIENTO'
              AND ReferenciaID = CONVERT(varchar(100), @AlertID)
              AND Canal = @Canal AND DestinatariosJSON = @DestinatariosJSON
              AND PayloadJSON = @PayloadJSON AND Estado = 'sandbox_bloqueado'
        )
            THROW 52006, 'H2B_EXISTING_QUEUE_PAYLOAD_CONFLICT', 1;
    END
    ELSE
    BEGIN
        INSERT INTO dbo.Operativo_Notificaciones_Queue
          (ID, Canal, Modulo, EventoNegocio, ReferenciaID, Prioridad,
           DestinatariosJSON, TemplateCodigo, PayloadJSON, Estado, Intentos)
        VALUES
          (@QueueID, @Canal, 'catalogo_ampliado', 'DOCUMENTO_VENCIMIENTO',
           CONVERT(varchar(100), @AlertID), 3,
           @DestinatariosJSON, 'catalogo_ampliado_documento_vencimiento',
           @PayloadJSON, 'sandbox_bloqueado', 0);
    END;

    UPDATE dbo.Gobierno_AlertaEvento
       SET NotificacionReferencia = CONVERT(varchar(36), @QueueID),
           Estado = 'GENERADA', ErrorMensaje = NULL
     WHERE AlertaEventoID = @AlertID
       AND Estado IN ('PENDIENTE', 'GENERADA')
       AND (NotificacionReferencia IS NULL
            OR NotificacionReferencia = CONVERT(varchar(36), @QueueID));
    IF @@ROWCOUNT <> 1
        THROW 52007, 'H2B_ALERT_UPDATE_CONFLICT', 1;
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
"""


class AtomicQueuePlanDenied(ValueError):
    """The plan cannot be assembled without complete sandbox context."""


@dataclass(frozen=True)
class AtomicQueuePlan:
    """Descriptive SQL batch, not an executable repository method."""
    queue_id: str
    sql: str
    params: tuple
    would_send: bool = False
    would_drain: bool = False


def build_atomic_queue_plan(
    *, alert_id: int, empresa_id: int, recipient_user_id: int,
    channel: str, sandbox_key: str, recipients_json: str, payload_json: str,
) -> AtomicQueuePlan:
    """Build an inert, tenant-scoped, deterministic transaction proposal.

    This does not grant recipient authorization; caller must enforce H2A allowlist
    with canonical identity and RBAC before future activation. No SQL is run.
    """
    if any(type(x) is not int or x <= 0 for x in (alert_id, empresa_id, recipient_user_id)):
        raise AtomicQueuePlanDenied("H2B_SCOPE_IDS_INVALID")
    channel = str(channel or "").strip().lower()
    if channel not in {"email", "whatsapp"}:
        raise AtomicQueuePlanDenied("H2B_CHANNEL_FORBIDDEN")
    key = str(sandbox_key or "").strip()
    if not key or len(key) > 128:
        raise AtomicQueuePlanDenied("H2B_IDEMPOTENCY_KEY_REQUIRED")
    if not isinstance(recipients_json, str) or not recipients_json.strip():
        raise AtomicQueuePlanDenied("H2B_RECIPIENTS_REQUIRED")
    if not isinstance(payload_json, str) or not payload_json.strip():
        raise AtomicQueuePlanDenied("H2B_PAYLOAD_REQUIRED")
    # UUID5 is unique per tenant, alert, recipient, channel and sandbox key.
    qid = str(uuid5(NAMESPACE_URL, f"edarsahub:{MODULE}:h2b1:{empresa_id}:{alert_id}:{recipient_user_id}:{channel}:{key}"))
    return AtomicQueuePlan(
        queue_id=qid,
        sql=TRANSACTION_SQL,
        params=(alert_id, empresa_id, UUID(qid), channel, recipients_json, payload_json, recipient_user_id),
    )
