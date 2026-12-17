"""BLK-04: exercise both dashboard endpoints without a database or live app."""
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from fastapi.routing import APIRouter
from modules.dashboard_ejecutivo import routes


@pytest.mark.parametrize("endpoint", [routes.resumen, routes.rentabilidad_base])
@pytest.mark.parametrize("status", [401, 403])
def test_dashboard_rejects_before_handler(endpoint, status):
    app = FastAPI()
    routers = {id(r): r for r in vars(routes).values()
               if isinstance(r, APIRouter)
               and any(getattr(t, "endpoint", None) is endpoint for t in r.routes)}
    assert len(routers) == 1
    app.include_router(next(iter(routers.values())))
    route, = [r for r in app.routes if getattr(r, "endpoint", None) is endpoint]
    calls = []

    async def denied():
        calls.append(status)
        raise HTTPException(status_code=status, detail="blocked")

    async def forbidden_handler(**kwargs):
        pytest.fail("Dashboard handler reached after denied access")

    route.dependant.call = forbidden_handler
    app.dependency_overrides[routes.get_current_user] = denied
    with TestClient(app) as client:
        response = client.get(route.path)
    assert calls == [status]
    assert response.status_code == status
    assert response.json() == {"detail": "blocked"}
