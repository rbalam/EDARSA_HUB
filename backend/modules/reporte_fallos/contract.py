"""Pure intake validation. Caller supplies server-verified scope and private image decoder."""
import re

FIELDS = {"action", "actual", "expected", "blocked", "events"}
KINDS = {"js", "network", "server", "timeout"}

def validate_report(payload, *, trusted_scope, permitted, images, sanitize_image):
    if permitted is not True or not isinstance(trusted_scope, dict) or not all(
        trusted_scope.get(k) for k in ("user_id", "empresa_id", "sucursal_id")
    ):
        raise PermissionError("Sin acceso al reporte")
    if not isinstance(payload, dict) or set(payload) != FIELDS or type(payload["blocked"]) is not bool:
        raise ValueError("Formato inválido")
    result = {}
    for key in ("action", "actual", "expected"):
        value = payload[key]
        if not isinstance(value, str) or not value.strip() or len(value) > 1000:
            raise ValueError("Revisa los campos del reporte")
        if re.search(r"(?i)\b(?:bearer\s+|(?:token|password|contrase[nñ]a|secret|api_key)\s*[:=])", value):
            raise ValueError("Elimina las credenciales")
        result[key] = value.strip()
    events = payload["events"]
    if not isinstance(events, list) or len(events) > 30:
        raise ValueError("Eventos inválidos")
    for event in events:
        if (not isinstance(event, dict) or set(event) != {"kind", "ageMs"}
                or not isinstance(event["kind"], str) or event["kind"] not in KINDS
                or type(event["ageMs"]) is not int or not 0 <= event["ageMs"] <= 60000):
            raise ValueError("Evento inválido")
    if not isinstance(images, (tuple, list)) or len(images) > 3:
        raise ValueError("Máximo tres capturas")
    clean = []
    for raw in images:
        if not isinstance(raw, bytes) or not 0 < len(raw) <= 2097152:
            raise ValueError("Captura inválida")
        image = sanitize_image(raw)
        if not isinstance(image, bytes) or not 0 < len(image) <= 2097152:
            raise ValueError("Captura rechazada")
        clean.append(image)
    return dict(result, blocked=payload["blocked"], events=[dict(e) for e in events],
                images=clean, scope={k: trusted_scope[k] for k in ("user_id","empresa_id","sucursal_id")})
