"""Hermetic contract tests for EDARSAHUB BOS Architecture Macrolote G3-G8."""
from __future__ import annotations

import json
import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ARCH_DIR = REPO_ROOT / "docs" / "BOS" / "architecture"
MANIFEST_PATH = ARCH_DIR / "bos_architecture_program_manifest.json"
REG_PATH = REPO_ROOT / "frontend" / "src" / "config" / "enterpriseNavigationRegistry.json"
ROUTE_BASE_PATH = REPO_ROOT / "frontend" / "src" / "config" / "enterpriseRouteBaseline.json"
TAB_BASE_PATH = REPO_ROOT / "frontend" / "src" / "config" / "enterpriseTabBaseline.json"
TAB_REG_PATH = REPO_ROOT / "frontend" / "src" / "config" / "enterpriseTabRegistry.json"
APP_JS_PATH = REPO_ROOT / "frontend" / "src" / "App.js"


def _load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _norm_route(route: str) -> str:
    r = str(route or "").strip()
    if not r or r == "*":
        return r
    return r if r.startswith("/") else "/" + r


def test_bos_architecture_deliverables_exist_and_production_untouched():
    required_files = [
        MANIFEST_PATH,
        ARCH_DIR / "BOS_G3_NOMINAL_MODULE_MATRIX_AND_RECONCILIATION.md",
        ARCH_DIR / "BOS_G4_G5_MASTER_ORDER_AND_GOVERNANCE.md",
        ARCH_DIR / "BOS_G6_TRANSVERSAL_COORDINATION_LEDGER.md",
        ARCH_DIR / "BOS_G7_G8_M4_CERTIFICATION_AND_PERMANENT_GOVERNANCE.md",
    ]
    for path in required_files:
        assert path.is_file(), f"Missing BOS architecture deliverable: {path}"
        assert path.stat().st_size > 500

    manifest = _load_manifest()
    assert manifest["schema"] == "edarsahub.bos-architecture-program.v1"
    assert manifest["branch"] == "Edarsahub_Desarrollo"
    assert manifest["production_touched"] is False
    assert set(manifest["continuity"]["reused_handoffs"]) == {
        "HO-BOSARCHITECTUR-WORKERCONTROLP-B408E916821A5435",
        "HO-BOSARCHITECTUR-ARQUITECTURA-8C57B93B0C6FC130",
    }
    assert set(manifest["continuity"]["certified_source_evidences"]) == {
        "SEM-REQUEST-EEF08AD2B95AF426550FA47B",
        "SEM-REQUEST-DC5F3CC6B00FEB60931CB1D4",
        "SEM-REQUEST-D50B86CA3799B5AEDDDE0E64",
    }
    assert "PREP-WORKER_CONTROL-0A253EC9E5BF" in manifest["continuity"]["not_republished_packages"]


def test_g3_sql_catalog_reconciliation_and_no_artificial_modules():
    manifest = _load_manifest()
    rec = manifest["reconciliation"]
    totals = rec["sql_totals"]

    assert totals["module_total"] == 29
    assert totals["active_module_total"] == 29
    assert totals["menu_total"] == 69
    assert totals["active_menu_total"] == 65
    assert totals["inactive_menu_total"] == 4
    assert totals["orphan_menu_total"] == 0
    assert totals["active_modules_without_sql_menus"] == 8

    sql_mods = manifest["canonical_modules_sql_29"]
    assert len(sql_mods) == 29
    assert len({m["module_code"] for m in sql_mods}) == 29
    assert sum(m["sql_menu_count"] for m in sql_mods) == 69
    assert sum(m["sql_active_menu_count"] for m in sql_mods) == 65
    assert sum(m["sql_inactive_menu_count"] for m in sql_mods) == 4
    assert sum(1 for m in sql_mods if m["sql_menu_count"] == 0) == 8

    # Historical 33 vs 29 explanation: strictly zero artificial modules created
    delta_exp = rec["historical_33_vs_29_explanation"]
    assert delta_exp["sql_canonical_active_modules"] == 29
    assert delta_exp["historical_target_modules"] == 33
    assert delta_exp["delta_count"] == 4
    assert delta_exp["artificial_modules_created"] == 0
    assert len(manifest["historical_delta_modules_4"]) == 4

    # Live parity against repository frontend contracts
    reg = json.loads(REG_PATH.read_text(encoding="utf-8"))
    route_base = json.loads(ROUTE_BASE_PATH.read_text(encoding="utf-8"))
    tab_base = json.loads(TAB_BASE_PATH.read_text(encoding="utf-8"))
    tab_reg = json.loads(TAB_REG_PATH.read_text(encoding="utf-8"))
    app_txt = APP_JS_PATH.read_text(encoding="utf-8")
    app_routes = sorted(set(_norm_route(r) for r in re.findall(r'path="([^"]+)"', app_txt)))

    fc = rec["frontend_contracts"]
    assert fc["navigation_registry_module_mappings"] == len(reg["moduleMappings"])
    assert fc["navigation_registry_menu_mappings"] == len(reg["menuMappings"])
    assert fc["route_baseline_count"] == len(route_base["routes"])
    assert fc["tab_baseline_signatures_count"] == len(tab_base["signatures"])
    assert fc["tab_registry_governed_tabs_count"] == len(tab_reg["tabs"])
    assert fc["app_js_effective_routes_count"] == len(app_routes)

    disc = rec["discrepancies"]
    assert disc["sql_modules_missing_in_registry_module_mappings"] == ["ARBITROA"]
    assert disc["sql_active_routes_missing_in_app_js"] == ["/arbitroa"]
    assert disc["sql_menus_missing_in_registry_menu_mappings"] == ["arbitroa.inicio", "cava.corporativas"]
    assert disc["duplicate_sql_routes"] == []


def test_g3_maturity_is_valid_and_honest_no_false_m4():
    manifest = _load_manifest()
    valid_levels = {"M0", "M1", "M2", "M3", "M4"}
    for mod in manifest["canonical_modules_sql_29"]:
        assert mod["maturity"] in valid_levels
        assert mod["owner_domain"]
        assert mod["next_action"]
        assert mod["pending_certification_criteria"]
        assert mod["terminal_evidence"]
        # Fail-closed: no module with 0 menus or unresolved blockers may be claimed M4
        if mod["maturity"] == "M4":
            assert mod["sql_active_menu_count"] > 0
            assert not mod["blockers"]
            assert not mod["pending_certification_criteria"]
    assert manifest["maturity_summary_sql_29"].get("M4", 0) == 0


def test_g4_master_completion_order_is_complete_and_acyclic_dag():
    manifest = _load_manifest()
    mods = {m["module_code"]: m for m in manifest["canonical_modules_sql_29"]}

    # Every canonical SQL module is assigned to exactly one wave (1..8)
    waves = manifest["g4_master_completion_order"]
    assert [w["wave"] for w in waves] == list(range(1, 9))
    seen_in_waves: list[str] = []
    for w in waves:
        seen_in_waves.extend(w["modules"])
    assert sorted(seen_in_waves) == sorted(mods.keys())
    assert len(seen_in_waves) == 29

    # Verify dependency graph has valid nodes and ZERO cycles (Kahn topological sort)
    in_degree = {code: 0 for code in mods}
    adj: dict[str, list[str]] = {code: [] for code in mods}
    for code, m in mods.items():
        for dep in m["dependencies"]:
            assert dep in mods, f"Unknown dependency {dep} for module {code}"
            adj[dep].append(code)
            in_degree[code] += 1

    queue = [c for c, deg in in_degree.items() if deg == 0]
    visited = 0
    while queue:
        node = queue.pop(0)
        visited += 1
        for nxt in adj[node]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    assert visited == len(mods), "Cycle detected in G4 module dependency DAG"


def test_g5_g7_g8_reuse_existing_canonical_infrastructure_only():
    manifest = _load_manifest()

    # G5 three lanes
    g5 = manifest["g5_three_lane_governance"]
    assert g5["parallel_infrastructure_created"] is False
    assert len(g5["lanes"]) == 3
    assert sum(lane["capacity_share_pct"] for lane in g5["lanes"]) == 100
    assert g5["simultaneity_limits"]["production_direct_writes_allowed"] is False
    assert g5["simultaneity_limits"]["disjoint_scope_required"] is True
    for rel in g5["reused_canonical_infrastructure"]:
        assert (REPO_ROOT / rel).is_file(), f"G5 referenced canonical component missing: {rel}"

    # G7 10 non-compensatory M4 dimensions
    g7 = manifest["g7_m4_certification_criteria"]
    assert g7["non_compensatory"] is True
    assert g7["readonly_audit_never_equals_m4"] is True
    assert g7["code_integration_without_functional_validation_never_equals_m4"] is True
    assert len(g7["dimensions"]) == 10
    for dim in g7["dimensions"]:
        assert (REPO_ROOT / dim["canonical_verifier"]).is_file(), f"G7 verifier missing: {dim['canonical_verifier']}"

    # G8 8 permanent governance controls
    g8 = manifest["g8_permanent_governance"]
    assert g8["reuses_existing_infrastructure_only"] is True
    assert len(g8["controls"]) == 8
    for ctrl in g8["controls"]:
        assert (REPO_ROOT / ctrl["enforced_by"]).is_file(), f"G8 enforcer missing: {ctrl['enforced_by']}"


def test_program_progress_math_is_honest_and_exact():
    manifest = _load_manifest()
    prog = manifest["program_progress"]
    gates = prog["gates"]
    assert len(gates) == 9
    assert prog["gates_total"] == 9
    certified_count = sum(1 for g in gates if g["certified"])
    assert prog["new_gates_certified"] == certified_count
    assert prog["new_certified_percent"] == round((certified_count / 9.0) * 100.0, 1)
    assert prog["previous_certified_percent"] == 33.3
    assert prog["new_certified_percent"] == 77.8
    # G6 and G8 must NOT be falsely inflated to certified before functional/operational closure
    by_gate = {g["gate"]: g for g in gates}
    assert by_gate["G6"]["certified"] is False
    assert by_gate["G8"]["certified"] is False
