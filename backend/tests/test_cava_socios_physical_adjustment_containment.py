"""G1-P0-01A: contencion de ajustes fisicos, sin SQL ni servicios externos.

Se cargan completos el servicio y las rutas reales en un paquete aislado.
Los dobles sustituyen exclusivamente fronteras externas (SQL, identidad,
permisos y contexto). No certifican la matriz RBAC SQL ni el runtime.
"""

from contextlib import ExitStack
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


_ROOT = Path(__file__).resolve().parents[2]
_DOMAIN = _ROOT / "backend/modules/cava_socios"
_PACKAGE = "_cava_physical_containment_test"
_UNIT = "00000000-0000-0000-0000-000000000001"
_OTHER_UNIT = "00000000-0000-0000-0000-000000000002"
_ERROR_CODE = "CAVA_SOCIOS_AJUSTE_FISICO_REQUIERE_APROBACION"
_APPLY_PATH = "/api/cava-socios/inventario-fisico/aplicar"


def _module(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, _DOMAIN / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class TestPhysicalAdjustmentContainment(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.permissions = {"CAVA_SOCIOS_EDITAR", "CAVA_SOCIOS_VER"}
        self.context = {
            "unidad_activa": _UNIT,
            "unidades_permitidas": [{"UnidadNegocioID": _UNIT}],
        }
        self.connection_factory = Mock(
            side_effect=AssertionError("La contencion no debe abrir SQL")
        )
        self.context_read = Mock(side_effect=lambda *a, **kw: self.context)

        def require_permission(permission):
            async def dependency():
                if permission not in self.permissions:
                    raise HTTPException(status_code=403, detail="Permiso denegado")
                return {"id": "test-actor", "public_uuid": "test-actor"}

            dependency.required_permission = permission
            return dependency

        class ContextBoundary:
            def get_user_context(inner_self, *args, **kwargs):
                return self.context_read(*args, **kwargs)

        unavailable = Mock(side_effect=AssertionError("Frontera ajena al alcance"))
        stubs = {
            "core": _module("core", __path__=[]),
            "core.sql_first": _module("core.sql_first", __path__=[]),
            "core.sql_first.connection_factory": _module(
                "core.sql_first.connection_factory",
                get_edarsahub_pymssql_connection=self.connection_factory,
            ),
            "core.auth": _module("core.auth", __path__=[]),
            "core.auth.sql_user_identity": _module(
                "core.auth.sql_user_identity",
                enrich_current_user_with_sql_id=lambda user: dict(user),
            ),
            "core.rbac": _module("core.rbac", require_explicit_permission=require_permission),
            "modules": _module("modules", __path__=[]),
            "modules.rbac_context_sql": _module("modules.rbac_context_sql", __path__=[]),
            "modules.rbac_context_sql.context_service": _module(
                "modules.rbac_context_sql.context_service", RBACContextService=ContextBoundary
            ),
            _PACKAGE: _module(_PACKAGE, __path__=[str(_DOMAIN)]),
            f"{_PACKAGE}.persona_link_service": _module(
                f"{_PACKAGE}.persona_link_service",
                get_cava_socios_persona_link_service=unavailable,
            ),
            f"{_PACKAGE}.notification_service": _module(
                f"{_PACKAGE}.notification_service", get_notification_service=unavailable
            ),
        }
        self.stack.enter_context(patch.dict(sys.modules, stubs))
        self.service_module = _load(f"{_PACKAGE}.service", "service.py")
        _load(f"{_PACKAGE}.blind_audit", "blind_audit.py")
        _load(f"{_PACKAGE}.blind_audit_operational_service", "blind_audit_operational_service.py")
        self.routes = _load(f"{_PACKAGE}.routes", "routes.py")
        self.service = self.service_module.CavaSociosService()
        self.service_factory = self.stack.enter_context(
            patch.object(self.routes, "get_cava_socios_service", return_value=self.service)
        )
        app = FastAPI()
        app.include_router(self.routes.router)
        self.client = self.stack.enter_context(TestClient(app))

    def _post(self, payload, unit=_UNIT):
        return self.client.post(
            _APPLY_PATH, params={"unidad_negocio_pk": unit}, json=payload
        )

    def _assert_conflict(self, response):
        self.assertEqual(response.status_code, 409, response.text)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], _ERROR_CODE)
        self.assertTrue(detail["requires_review"])
        self.assertFalse(detail["automatic_inventory_adjustment"])
        self.assertFalse(detail["automatic_inventory_movement"])
        self.assertTrue(detail["message"])

    def test_direct_calls_reject_every_legacy_adjustment_before_sql(self):
        cases = {
            "faltante": [{"botella_id": "B1", "encontrada": False}],
            "agotada": [{"botella_id": "B1", "nivel_fisico_pct": 0}],
            "parcial": [{"botella_id": "B1", "nivel_fisico_pct": 25}],
            "llena": [{"botella_id": "B1", "nivel_fisico_pct": 100}],
            "vacia": [],
        }
        for name, counts in cases.items():
            with self.subTest(case=name):
                original = deepcopy(counts)
                for _ in range(2):
                    with self.assertRaises(PermissionError) as raised:
                        self.service.aplicar_ajustes_inventario_fisico(
                            empresa_id=_UNIT,
                            conteos=counts,
                            observaciones_generales="Conteo de prueba",
                            usuario_id="test-actor",
                        )
                    self.assertEqual(raised.exception.code, _ERROR_CODE)
                self.assertEqual(counts, original)
        self.connection_factory.assert_not_called()

    def test_http_retries_return_conflict_without_inventory_writes(self):
        payload = {
            "conteos": [
                {"botella_id": "B1", "nivel_fisico_pct": 0, "encontrada": True},
                {"botella_id": "B2", "nivel_fisico_pct": 100, "encontrada": False},
            ]
        }
        first = self._post(payload)
        second = self._post(payload)
        self._assert_conflict(first)
        self._assert_conflict(second)
        self.assertEqual(first.json(), second.json())
        self.connection_factory.assert_not_called()

    def test_client_approval_flags_cannot_enable_legacy_adjustment(self):
        response = self._post({
            "conteos": [],
            "approved": True,
            "authorization_ref": "unverified-client-text",
            "force": True,
        })
        self._assert_conflict(response)
        self.connection_factory.assert_not_called()

    def test_apply_requires_edit_permission_even_when_read_is_allowed(self):
        self.permissions = {"CAVA_SOCIOS_VER"}
        response = self._post({"conteos": []})
        self.assertEqual(response.status_code, 403, response.text)
        self.context_read.assert_not_called()
        self.service_factory.assert_not_called()
        self.connection_factory.assert_not_called()

    def test_unresolved_or_unauthorized_unit_is_rejected_before_service(self):
        cases = [
            None,
            {"unidad_activa": "invalid", "unidades_permitidas": []},
            {"unidad_activa": _OTHER_UNIT, "unidades_permitidas": [{"UnidadNegocioID": _UNIT}]},
        ]
        for context in cases:
            with self.subTest(context=context):
                self.context = context
                response = self._post({"conteos": []}, unit=_OTHER_UNIT)
                self.assertEqual(response.status_code, 403, response.text)
        self.service_factory.assert_not_called()
        self.connection_factory.assert_not_called()

    def test_readonly_count_sheet_keeps_authorized_scope(self):
        self.permissions = {"CAVA_SOCIOS_VER"}
        sheet = {"hoja_conteo": [{"botella_id": "B1", "nivel_teorico_pct": 0}]}
        with patch.object(self.service, "obtener_hoja_inventario_fisico", return_value=sheet) as read:
            response = self.client.get(
                "/api/cava-socios/inventario-fisico/hoja",
                params={"unidad_negocio_pk": _UNIT},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), sheet)
        read.assert_called_once_with(empresa_id=_UNIT, ubicacion=None, socio_id=None)
        self.connection_factory.assert_not_called()

    def test_blind_reconciliation_remains_readonly_and_repeatable(self):
        self.permissions = {"CAVA_SOCIOS_VER"}
        payload = {
            "idempotency_key": "physical-containment-readonly-test",
            "observations": [{
                "observation_id": "O1",
                "observed_reference": "manual:B1",
                "observed_quantity": 1,
                "observed_level_pct": 0,
            }],
            "observation_to_bottle": {"O1": "B1"},
        }
        with patch.object(self.service, "obtener_inventario_global", return_value={
            "botellas": [{"botella_id": "B1", "porcentaje_restante": 80}],
            "total": 1,
        }) as read:
            responses = [
                self.client.post(
                    "/api/cava-socios/auditorias-ciegas/reconciliar",
                    params={"unidad_negocio_pk": _UNIT},
                    json=payload,
                ) for _ in range(2)
            ]
        for response in responses:
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["outcome"], "DIFFERENCE")
            self.assertFalse(body["automatic_inventory_adjustment"])
            self.assertFalse(body["automatic_inventory_movement"])
            self.assertEqual(body["unidad_negocio_pk"], _UNIT)
        self.assertEqual(responses[0].json()["request_fingerprint"], responses[1].json()["request_fingerprint"])
        self.assertEqual(read.call_count, 2)
        self.assertTrue(all(call.kwargs["empresa_id"] == _UNIT for call in read.call_args_list))
        self.connection_factory.assert_not_called()

    def test_blind_reconciliation_rejects_incomplete_inventory_before_reconcile(self):
        self.permissions = {"CAVA_SOCIOS_VER"}
        payload = {
            "idempotency_key": "partial-audit",
            "observations": [],
            "observation_to_bottle": {},
        }
        rows = [{"botella_id": "B1", "porcentaje_restante": 80}]
        cases = [
            {"botellas": rows, "total": 1001},
            {"botellas": rows, "total": 0},
            {"botellas": rows},
            {"botellas": rows, "total": True},
            {"botellas": rows, "total": "1"},
            {"botellas": None, "total": 0},
            {"botellas": [], "total": 1},
        ]
        for inventory in cases:
            with self.subTest(inventory=inventory):
                with patch.object(self.service, "obtener_inventario_global", return_value=inventory):
                    with patch.object(self.routes, "get_cava_blind_audit_operational_service") as audit:
                        response = self.client.post(
                            "/api/cava-socios/auditorias-ciegas/reconciliar",
                            params={"unidad_negocio_pk": _UNIT}, json=payload,
                        )
                self.assertEqual(response.status_code, 409, response.text)
                audit.assert_not_called()
        self.connection_factory.assert_not_called()

    def test_blind_reconciliation_distinguishes_empty_complete_inventory(self):
        with patch.object(self.service, "obtener_inventario_global",
                          return_value={"botellas": [], "total": 0}):
            with patch.object(self.routes, "get_cava_blind_audit_operational_service") as audit:
                response = self.client.post(
                    "/api/cava-socios/auditorias-ciegas/reconciliar",
                    params={"unidad_negocio_pk": _UNIT},
                    json={"idempotency_key": "empty-audit", "observations": [],
                          "observation_to_bottle": {}},
                )
        self.assertEqual(response.status_code, 404, response.text)
        audit.assert_not_called()
        self.connection_factory.assert_not_called()

    def test_inventory_summary_missing_fails_closed(self):
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchall.return_value = []
        for summary in (None, {}, {"total": None}, {"total": True}, {"total": -1}):
            with self.subTest(summary=summary):
                cursor.fetchone.return_value = summary
                with patch.object(self.service, "_get_connection", return_value=connection):
                    with self.assertRaisesRegex(ValueError, "total canonico"):
                        self.service.obtener_inventario_global(empresa_id=_UNIT)
        self.connection_factory.assert_not_called()

    def test_inventory_query_is_scope_safe_and_stably_ordered(self):
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchall.return_value = [{"botella_id": "B1"}]
        cursor.fetchone.return_value = {"total": 1, "valor_total": 0, "total_volumen_pz": 0}
        with patch.object(self.service, "_get_connection", return_value=connection):
            result = self.service.obtener_inventario_global(empresa_id=_UNIT, skip=0, limit=500)
        sql, args = cursor.execute.call_args_list[0].args
        self.assertIn("b.EmpresaID = s.EmpresaID", sql)
        self.assertIn("ORDER BY b.FechaIngreso DESC, b.BotellaID", sql)
        self.assertEqual(args, (_UNIT, 0, 500))
        self.assertEqual(result["total"], 1)
        connection.close.assert_called_once()
        self.connection_factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
