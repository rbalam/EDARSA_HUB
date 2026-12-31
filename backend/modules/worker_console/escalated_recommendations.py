"""Recomendaciones del agente para los 8 expedientes escalados (memory/MATRIZ_HANDOFFS_ESCALADOS_Y_CICLOS_20261223.md). Solo sugieren; decide una persona con sesión RBAC_ADMIN."""
from __future__ import annotations

from typing import Any, Dict, Optional

RECOMMENDATIONS: Dict[str, Dict[str, Any]] = {
    "HO-DBAINFRA-WORKERCONTROLP-C158D88EF0D10332": {
        "action": "DEVOLVER",
        "reason": "Bloqueo exacto: EDARSAHUB_QA no existe y no hay atestación LAB-EDARSAHUB-QA-DBA. Se resuelve con la solicitud M0 de QA aislado a DBA_INFRA.",
        "requires": "Nada adicional; el criterio admite devolver con el bloqueo exacto.",
    },
    "HO-SECRBAC-WORKERCONTROLP-016DD376CA8A93DC": {
        "action": "MANTENER",
        "reason": "No hay evidencia certificada de ambos criterios y el trabajo de origen no tiene certificación terminal.",
        "requires": "Esperar evidencia certificada; no decidir todavía.",
    },
    "HO-SECRBAC-WORKERCONTROLP-2D07C66B42D517FA": {
        "action": "DEVOLVER",
        "reason": "El trabajo de origen falló y no es certificable; WK14-P0-USUARIOS-JSX-FIX-R2 ya se integró por otra vía. SEC_RBAC debe decidir si el objetivo sigue vigente.",
        "requires": "Nada adicional.",
    },
    "HO-SECRBAC-WORKERCONTROLP-2D6CF0D42A377FF1": {
        "action": "MANTENER",
        "reason": "Dependencia real: falta evidencia independiente pre/post del perfil de migración SEC_RBAC; depende de QA aislado (M0).",
        "requires": "QA aislado aprobado por DBA_INFRA.",
    },
    "HO-SECRBAC-WORKERCONTROLP-40C0B0AD10B546A8": {
        "action": "RESOLVER",
        "reason": "La evidencia certificada responde propietario, autorización y causa de SEMANTIC_DEV_PATH_FORBIDDEN para Usuarios.js; SEC_RBAC confirma el cuarto criterio.",
        "requires": "Confirmación de SEC_RBAC del cuarto criterio antes de presionar Resolver.",
    },
    "HO-SECRBAC-WORKERCONTROLP-655664978510C668": {
        "action": "REEMPLAZAR",
        "reason": "El Worker ya exige frontend_build y desde esta fase agrega revisión de código, análisis de impacto y pruebas consumidoras a todo cambio de código.",
        "requires": "Indicar un trabajo certificado que lo acredite y tu GO; WK14-P0-MANDATORY-FRONTEND-BUILD-GATE-R1 no está certificado.",
    },
    "HO-SECRBAC-WORKERCONTROLP-6D7A318051033FB6": {
        "action": "MANTENER",
        "reason": "Dependencia real de QA aislado: no se permiten cuentas sintéticas ni escrituras en la base compartida.",
        "requires": "QA aislado aprobado por DBA_INFRA y SEC_RBAC.",
    },
    "HO-SECRBAC-WORKERCONTROLP-B897DB2680970A42": {
        "action": "RESOLVER",
        "reason": "Existe la capacidad canónica SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY y el guard validate_rbac_permission_coverage.py; identifica el mecanismo con mínimo privilegio.",
        "requires": "Confirmación de SEC_RBAC antes de presionar Resolver.",
    },
}


def recommendation_for(handoff_id: str) -> Optional[Dict[str, Any]]:
    rec = RECOMMENDATIONS.get(handoff_id)
    return dict(rec) if rec else None
