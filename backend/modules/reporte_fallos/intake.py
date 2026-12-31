"""Run off the event loop after authentication. No database access here."""
import json
from io import BytesIO
from uuid import UUID
from PIL import Image, ImageOps
from .contract import validate_report


def sanitize_image(raw):
    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG"]) as src:
            if src.width * src.height > 12000000 or getattr(src, "is_animated", False):
                raise ValueError("Dimensiones o animación no admitidas")
            src.load()
            image = ImageOps.exif_transpose(src).convert("RGBA")
            clean = Image.new("RGB", image.size, "white")
            clean.paste(image, mask=image.getchannel("A"))
            out = BytesIO()
            clean.save(out, format="JPEG", quality=88)
            return out.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Captura no válida") from exc


def receive(*, report, images, request_id, trusted_scope, permitted, persist_once):
    """Caller must atomically deduplicate by trusted scope and request ID."""
    if permitted is not True:
        raise PermissionError("Sin acceso")
    if not isinstance(report, str) or len(report.encode("utf-8")) > 16384:
        raise ValueError("Reporte inválido")
    if not isinstance(request_id, str) or len(request_id) != 36 or UUID(request_id).version != 4:
        raise ValueError("Identificador inválido")
    item = validate_report(json.loads(report), trusted_scope=trusted_scope,
                           permitted=permitted, images=images, sanitize_image=sanitize_image)
    receipt = persist_once(str(UUID(request_id)), item)
    if not receipt:
        raise RuntimeError("Registro sin confirmar")
    return {"id": str(receipt)}
