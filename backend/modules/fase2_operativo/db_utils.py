from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Utilidades de Base de Datos para Fase 2A (SQL-Only)
CAB-003 | EDARSA HUB

M4 Frente A:
- Eliminada toda dependencia operativa de MongoDB en fase2_operativo.
- EDARSAHUB SQL Server es la única fuente operativa de verdad.
- Se mantiene get_database() como contrato compatible sin conexión Mongo ni fallback.
"""

_FORBIDDEN_MONGO_PREFIXES = ("pymongo", "motor", "mongomock")


def ensure_sql_only_handle(db=None):
    """Falla cerrado si se intenta inyectar un cliente MongoDB real."""
    if db is None:
        return None
    mod_name = str(getattr(type(db), "__module__", "") or "").lower()
    cls_name = str(getattr(type(db), "__name__", "") or "")
    if any(mod_name.startswith(pref) for pref in _FORBIDDEN_MONGO_PREFIXES) or cls_name in {
        "MongoClient",
        "AsyncIOMotorClient",
        "AsyncIOMotorDatabase",
    }:
        raise RuntimeError(
            "MONGO_RUNTIME_FORBIDDEN: fase2_operativo opera exclusivamente sobre EDARSAHUB SQL Server"
        )
    return None


def get_database():
    """
    Retorna el handle compatible SQL-only (None).

    Todos los repositorios de fase2_operativo heredan de SQLBaseRepository
    y consultan directamente EDARSAHUB SQL Server vía core.sql_first.db.
    Nunca crea conexiones MongoDB ni realiza fallback silencioso.
    """
    return None


def close_database():
    """No-op SQL-only mantenido por compatibilidad de firma."""
    return None
