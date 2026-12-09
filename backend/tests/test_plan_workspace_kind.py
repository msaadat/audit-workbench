"""Phase 1 architecture & workspace-kind tests (section 10):
- ``audit`` vs ``audit_plan`` workspace kinds in manifest and control-plane registry
- Cross-kind refusal through ``open_workspace`` and HTTP routers
- Every route module declares ``WORKSPACE_KIND``
- Audit agent routing refuses ``audit_plan`` workspaces
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db, main, registry, workspaces
from app.agent import routing, store as agent_store
from app.workspaces import WorkspaceError


ROUTES_DIR = Path(__file__).resolve().parents[1] / "app" / "routes"
VALID_ROUTER_KINDS = {"none", "any", "audit", "audit_plan"}


def test_every_route_module_declares_workspace_kind():
    """Architecture check (§10): a new router cannot forget its workspace kind."""
    route_files = sorted(
        p for p in ROUTES_DIR.glob("*.py") if p.name != "__init__.py"
    )
    assert len(route_files) >= 15
    missing = []
    invalid = {}
    for path in route_files:
        mod_name = f"app.routes.{path.stem}"
        module = importlib.import_module(mod_name)
        kind = getattr(module, "WORKSPACE_KIND", None)
        if kind is None:
            missing.append(path.name)
        elif kind not in VALID_ROUTER_KINDS:
            invalid[path.name] = kind
    assert missing == [], f"Routers missing WORKSPACE_KIND: {missing}"
    assert invalid == {}, f"Routers with invalid WORKSPACE_KIND: {invalid}"


def test_control_plane_workspaces_kind_column_and_default():
    conn = db.connect()
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(workspaces)")}
    assert "kind" in cols
    assert db.SCHEMA_VERSION >= 2

    audit_ws = workspaces.create_workspace("Procurement Audit")
    plan_ws = workspaces.create_workspace(
        "FM Annual Plan", kind=workspaces.AUDIT_PLAN_WORKSPACE_KIND
    )
    assert audit_ws.kind == "audit"
    assert plan_ws.kind == "audit_plan"
    assert (plan_ws.root / "Plan").is_dir()

    assert registry.find(audit_ws.uid)["kind"] == "audit"
    assert registry.find(plan_ws.uid)["kind"] == "audit_plan"

    # Reconcile rebuilds the kind column from disk manifests.
    registry.unregister(plan_ws.uid)
    assert registry.find(plan_ws.uid) is None
    registry.reconcile()
    assert registry.find(plan_ws.uid)["kind"] == "audit_plan"


def test_open_workspace_enforces_expected_kind():
    audit_ws = workspaces.create_workspace("Payroll Audit")
    plan_ws = workspaces.create_workspace("IT Audit Plan", kind="audit_plan")

    assert workspaces.load_workspace(audit_ws.id, expected_kind="audit").id == audit_ws.id
    assert workspaces.load_workspace(plan_ws.id, expected_kind="audit_plan").id == plan_ws.id

    # Cross-kind refusal reports "not found" (same as unknown workspace).
    with pytest.raises(WorkspaceError, match="not found"):
        workspaces.load_workspace(audit_ws.id, expected_kind="audit_plan")
    with pytest.raises(WorkspaceError, match="not found"):
        workspaces.load_workspace(plan_ws.id, expected_kind="audit")


def test_http_kind_separation_and_shared_routes():
    client = TestClient(main.create_app())

    r_audit = client.post("/api/workspaces", json={"name": "Treasury Audit"})
    assert r_audit.status_code == 200
    audit_id = r_audit.json()["id"]
    assert r_audit.json()["kind"] == "audit"

    r_plan = client.post(
        "/api/workspaces",
        json={"name": "FM Audit Plan", "kind": "audit_plan"},
    )
    assert r_plan.status_code == 200
    plan_id = r_plan.json()["id"]
    assert r_plan.json()["kind"] == "audit_plan"

    # Listing supports kind filtering and returns distinct card metadata.
    all_ws = client.get("/api/workspaces").json()
    assert {w["id"]: w["kind"] for w in all_ws} == {
        audit_id: "audit",
        plan_id: "audit_plan",
    }
    only_plans = client.get("/api/workspaces", params={"kind": "audit_plan"}).json()
    assert [w["id"] for w in only_plans] == [plan_id]
    assert only_plans[0]["plan_summary"]["has_methodology"] is False
    only_audits = client.get("/api/workspaces", params={"kind": "audit"}).json()
    assert [w["id"] for w in only_audits] == [audit_id]

    # /api/plan/... refuses audit workspaces.
    assert client.get(f"/api/plan/{audit_id}/methodology").status_code == 400
    assert client.get(f"/api/plan/{plan_id}/methodology").status_code == 200

    # Audit-only routes refuse audit_plan workspaces.
    for path in (
        f"/api/workspaces/{plan_id}/planning",
        f"/api/workspaces/{plan_id}/findings",
        f"/api/workspaces/{plan_id}/data-tests",
        f"/api/workspaces/{plan_id}/doc-tests",
        f"/api/workspaces/{plan_id}/analyses",
        f"/api/workspaces/{plan_id}/engagement/status",
        f"/api/workspaces/{plan_id}/rulesets",
        f"/api/workspaces/{plan_id}/registers",
        f"/api/workspaces/{plan_id}/skills",
        f"/api/workspaces/{plan_id}/folder-sources",
    ):
        resp = client.get(path)
        assert resp.status_code == 400, f"{path} should refuse audit_plan workspace"

    # Shared routes work on audit_plan workspaces.
    assert client.get(f"/api/workspaces/{plan_id}").status_code == 200
    assert client.get(f"/api/workspaces/{plan_id}/documents").status_code == 200
    assert client.get(f"/api/workspaces/{plan_id}/debug/overview").status_code == 200


def test_agent_routing_refuses_audit_workflows_on_audit_plan_workspace():
    plan_ws = workspaces.create_workspace("Ops Audit Plan", kind="audit_plan")
    wf_run = agent_store.new_command_run(
        plan_ws,
        mode="auto",
        command={"source": "tab_button", "text": "Draft the APM and RCM.", "goal_template": "planning"},
    )
    engine_name = routing.resolve_route(plan_ws, wf_run)
    assert engine_name is None
    assert wf_run["route"]["route"] == routing.ROUTE_UNSUPPORTED

    # Freeform steering loop runs are supported on audit_plan (scoped strictly to plan tools/actions).
    loop_run = agent_store.new_command_run(
        plan_ws,
        mode="auto",
        command={"source": "chat", "text": "Review the 2026 risk ratings."},
    )
    assert routing.resolve_route(plan_ws, loop_run) == agent_store.AGENT_ENGINE
