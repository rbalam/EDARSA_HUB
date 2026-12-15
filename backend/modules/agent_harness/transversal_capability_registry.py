from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from core.agent_capability_policy import DataClassification, RiskLevel


class CapabilityRegistryError(ValueError):
    pass


@dataclass(frozen=True)
class DomainCapabilitySpec:
    code: str
    domain: str
    procedure: str
    required_permission: str
    risk: RiskLevel
    data_classification: DataClassification
    tool_codes: tuple[str, ...]
    permission_aliases: tuple[str, ...] = ()
    side_effect: bool = False
    approval_required: bool = False
    display_name_es: str = ''
    domain_aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field_name in ('code', 'domain', 'procedure', 'required_permission'):
            if not str(getattr(self, field_name) or '').strip():
                raise CapabilityRegistryError(f'{field_name.upper()}_REQUIRED')
        if not self.tool_codes:
            raise CapabilityRegistryError('TOOL_CODES_REQUIRED')
        if any(not str(value or '').strip() for value in self.permission_aliases):
            raise CapabilityRegistryError('PERMISSION_ALIAS_INVALID')
        if any(not str(value or '').strip() for value in self.domain_aliases):
            raise CapabilityRegistryError('DOMAIN_ALIAS_INVALID')
        if self.side_effect and not self.approval_required:
            raise CapabilityRegistryError('SIDE_EFFECT_REQUIRES_APPROVAL')

    @property
    def accepted_permissions(self) -> tuple[str, ...]:
        values = (self.required_permission, *self.permission_aliases)
        return tuple(dict.fromkeys(str(value).strip().upper() for value in values if str(value or '').strip()))

    @property
    def accepted_domains(self) -> tuple[str, ...]:
        values = (self.domain, *self.domain_aliases)
        return tuple(dict.fromkeys(str(value).strip().upper() for value in values if str(value or '').strip()))


_CAPABILITIES: Mapping[str, DomainCapabilitySpec] = {
    'FINANCE_RECONCILIATION_ANALYZE': DomainCapabilitySpec(
        code='FINANCE_RECONCILIATION_ANALYZE',
        display_name_es='Analizar conciliaciones financieras',
        domain='FINANZAS',
        procedure='finance-reconciliation-analyze',
        required_permission='TES_CUADRES_Z_VER',
        risk=RiskLevel.R1,
        data_classification=DataClassification.FINANCIAL_PRIVATE,
        tool_codes=('edarsahub_sql_read', 'finance_reconciliation_read'),
    ),
    'FINANCE_RECONCILIATION_PROPOSE': DomainCapabilitySpec(
        code='FINANCE_RECONCILIATION_PROPOSE',
        display_name_es='Proponer ajustes de conciliación',
        domain='FINANZAS',
        procedure='finance-reconciliation-propose',
        required_permission='TES_CUADRES_Z_VER',
        risk=RiskLevel.R2,
        data_classification=DataClassification.FINANCIAL_PRIVATE,
        tool_codes=('edarsahub_sql_read', 'finance_reconciliation_read', 'ai_inference'),
    ),
    'COMMUNICATION_READ': DomainCapabilitySpec(
        code='COMMUNICATION_READ',
        display_name_es='Consultar comunicaciones',
        domain='COMMUNICATIONS',
        procedure='communication-read',
        required_permission='NOTIFICACIONES_VER',
        risk=RiskLevel.R1,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('communications_read',),
    ),
    'COMMUNICATION_CLASSIFY': DomainCapabilitySpec(
        code='COMMUNICATION_CLASSIFY',
        display_name_es='Clasificar comunicaciones',
        domain='COMMUNICATIONS',
        procedure='communication-classify',
        required_permission='NOTIFICACIONES_VER',
        risk=RiskLevel.R1,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('communications_read', 'ai_inference'),
    ),
    'COMMUNICATION_DRAFT_REPLY': DomainCapabilitySpec(
        code='COMMUNICATION_DRAFT_REPLY',
        display_name_es='Preparar borradores de respuesta',
        domain='COMMUNICATIONS',
        procedure='communication-draft-reply',
        required_permission='NOTIFICACIONES_VER',
        risk=RiskLevel.R2,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('communications_read', 'ai_inference'),
    ),
    'PURCHASE_ANALYZE': DomainCapabilitySpec(
        code='PURCHASE_ANALYZE',
        display_name_es='Analizar compras',
        domain='COMPRAS',
        procedure='purchase-analyze',
        required_permission='COMPRAS_FACT_VER',
        risk=RiskLevel.R1,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'compras_read'),
    ),
    'PURCHASE_PROPOSE': DomainCapabilitySpec(
        code='PURCHASE_PROPOSE',
        display_name_es='Proponer acciones de compras',
        domain='COMPRAS',
        procedure='purchase-propose',
        required_permission='COMPRAS_FACT_VER',
        risk=RiskLevel.R2,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'compras_read', 'ai_inference'),
    ),
    'INVENTORY_ANALYZE': DomainCapabilitySpec(
        code='INVENTORY_ANALYZE',
        display_name_es='Analizar inventarios',
        domain='INVENTARIOS',
        procedure='inventory-analyze',
        required_permission='COMPRAS_INVENTARIOS_VER',
        risk=RiskLevel.R1,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'inventory_read'),
    ),
    'INVENTORY_REPLENISHMENT_PROPOSE': DomainCapabilitySpec(
        code='INVENTORY_REPLENISHMENT_PROPOSE',
        display_name_es='Proponer reposiciones de inventario',
        domain='INVENTARIOS',
        procedure='inventory-replenishment-propose',
        required_permission='COMPRAS_INVENTARIOS_VER',
        risk=RiskLevel.R2,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'inventory_read', 'compras_read', 'ai_inference'),
    ),
    'CRM_SUMMARIZE': DomainCapabilitySpec(
        code='CRM_SUMMARIZE',
        display_name_es='Resumir información comercial de clientes',
        domain='CRM',
        procedure='crm-summarize',
        required_permission='COMERCIAL_VER',
        risk=RiskLevel.R1,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'crm_read', 'ai_inference'),
    ),
    'CRM_NEXT_ACTION_PROPOSE': DomainCapabilitySpec(
        code='CRM_NEXT_ACTION_PROPOSE',
        display_name_es='Proponer siguientes acciones comerciales',
        domain='CRM',
        procedure='crm-next-action-propose',
        required_permission='COMERCIAL_VER',
        risk=RiskLevel.R2,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'crm_read', 'ai_inference'),
    ),
    'COMMERCIAL_KPI_ANALYZE': DomainCapabilitySpec(
        code='COMMERCIAL_KPI_ANALYZE',
        display_name_es='Analizar indicadores comerciales',
        domain='COMERCIAL',
        procedure='commercial-kpi-analyze',
        required_permission='COMERCIAL_VER',
        risk=RiskLevel.R1,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'commercial_read'),
    ),
    'COMMERCIAL_ACTION_PROPOSE': DomainCapabilitySpec(
        code='COMMERCIAL_ACTION_PROPOSE',
        display_name_es='Proponer acciones comerciales',
        domain='COMERCIAL',
        procedure='commercial-action-propose',
        required_permission='COMERCIAL_VER',
        risk=RiskLevel.R2,
        data_classification=DataClassification.CONFIDENTIAL,
        tool_codes=('edarsahub_sql_read', 'commercial_read', 'ai_inference'),
    ),
    'HR_DOCUMENT_ANALYZE': DomainCapabilitySpec(
        code='HR_DOCUMENT_ANALYZE',
        display_name_es='Analizar documentos de recursos humanos',
        domain='RH',
        procedure='hr-document-analyze',
        required_permission='RH_VER',
        permission_aliases=('RECURSOS_HUMANOS_VER',),
        risk=RiskLevel.R1,
        data_classification=DataClassification.PII,
        tool_codes=('edarsahub_sql_read', 'hr_read', 'ai_inference'),
    ),
    'HR_EMPLOYEE_CASE_SUMMARIZE': DomainCapabilitySpec(
        code='HR_EMPLOYEE_CASE_SUMMARIZE',
        display_name_es='Resumir casos de colaboradores',
        domain='RH',
        procedure='hr-employee-case-summarize',
        required_permission='RH_VER',
        permission_aliases=('RECURSOS_HUMANOS_VER',),
        risk=RiskLevel.R2,
        data_classification=DataClassification.PII,
        tool_codes=('edarsahub_sql_read', 'hr_read', 'ai_inference'),
    ),
    'HR_RECRUITMENT_ASSIST': DomainCapabilitySpec(
        code='HR_RECRUITMENT_ASSIST',
        display_name_es='Asistir en reclutamiento',
        domain='RH',
        procedure='hr-recruitment-assist',
        required_permission='RH_VER',
        permission_aliases=('RECURSOS_HUMANOS_VER',),
        risk=RiskLevel.R2,
        data_classification=DataClassification.PII,
        tool_codes=('edarsahub_sql_read', 'hr_read', 'ai_inference'),
    ),
    'HR_PAYROLL_EXPLAIN': DomainCapabilitySpec(
        code='HR_PAYROLL_EXPLAIN',
        display_name_es='Explicar conceptos de nómina',
        domain='RH',
        procedure='hr-payroll-explain',
        required_permission='RH_VER',
        permission_aliases=('RECURSOS_HUMANOS_VER',),
        risk=RiskLevel.R2,
        data_classification=DataClassification.FINANCIAL_PRIVATE,
        tool_codes=('edarsahub_sql_read', 'hr_read', 'payroll_read', 'ai_inference'),
    ),
    'WORKER_PREPARED_PACKAGE_EXCHANGE': DomainCapabilitySpec(
        code='WORKER_PREPARED_PACKAGE_EXCHANGE',
        display_name_es='Intercambio autenticado de paquetes preparados entre agentes (PREPARE/GET)',
        domain='WORKER_CONTROL_PLANE',
        procedure='worker-prepared-package-exchange',
        required_permission='RBAC_ADMIN',
        risk=RiskLevel.R2,
        data_classification=DataClassification.INTERNAL,
        tool_codes=('worker_ingress_prepare', 'worker_ingress_get', 'worker_consent_request'),
        side_effect=True,
        approval_required=True,
    ),
    'QA_STRESS_ISOLATED_LOAD_EXECUTE': DomainCapabilitySpec(
        code='QA_STRESS_ISOLATED_LOAD_EXECUTE',
        display_name_es='Ejecutor canonico de pruebas de estres en laboratorio sintetico aislado (100 a 1M usuarios)',
        domain='BOS_QA_STRESS',
        domain_aliases=('QA_STRESS',),
        procedure='qa-stress-isolated-load-execute',
        required_permission='RBAC_ADMIN',
        risk=RiskLevel.R2,
        data_classification=DataClassification.INTERNAL,
        tool_codes=('worker_qa_stress_isolated_load',),
    ),
    'AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE': DomainCapabilitySpec(
        code='AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE',
        display_name_es='Autodiagnostico, triaje de handoffs, aislamiento SQL DEV/PROD y scorecard M4 no compensatorio',
        domain='WORKER_CONTROL_PLANE',
        procedure='autonomous-engineering-self-diagnose',
        required_permission='RBAC_ADMIN',
        risk=RiskLevel.R1,
        data_classification=DataClassification.INTERNAL,
        tool_codes=('worker_autonomous_engineering_audit',),
    ),
}


def get_domain_capability(code: str) -> DomainCapabilitySpec:
    key = str(code or '').strip().upper()
    try:
        return _CAPABILITIES[key]
    except KeyError as exc:
        raise CapabilityRegistryError('CAPABILITY_NOT_REGISTERED') from exc


def list_domain_capabilities(domain: str | None = None) -> tuple[DomainCapabilitySpec, ...]:
    items = tuple(_CAPABILITIES.values())
    if domain is None:
        return tuple(sorted(items, key=lambda item: item.code))
    token = str(domain or '').strip().upper()
    return tuple(sorted((item for item in items if token in item.accepted_domains), key=lambda item: item.code))
