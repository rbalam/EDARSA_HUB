"""Contract tests for MB02: COMERCIAL_KPI_INTRADAY_PARITY_V1 sealed SQL READ_ONLY profile & fail-closed handoff verifier."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tools.mirror_sync import readonly_audit_profiles as profiles
from modules.worker_ingress import semantic_capabilities as caps


def test_comparativos_sellados():
    code = "COMERCIAL_KPI_COMPARATIVOS_V1"
    profile = caps.sql_readonly_profiles()[code]
    checks = profiles.build_readonly_audit_checks(code)
    assert profile.login_policy == "HRLectura" and profile.read_only
    assert tuple(profile.bounded_contexts) == ("COMERCIAL_ANALYTICS",)
    assert profile.queries == tuple(caps._validate_readonly_sql_query(q) for q in checks[0]["queries"])
    sql = profile.queries[1]["sql"].lower()
    for token in ("dateadd(day,-1", "dateadd(year,-1", "nullif(r.ventas_runtime,0)",
                  "c.copias=1", "k.filas_base=1", "r.filas_runtime=1", "k.cerrado=1",
                  "k.abierta=0", "k.ventas_base=r.ventas_runtime", "variacion_parcial_vs_cierre_pct"):
        assert token in sql
