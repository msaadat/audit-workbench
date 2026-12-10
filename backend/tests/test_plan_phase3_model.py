"""Phase 3 tests: top-down drivers CRUD, ``risk.universe`` context preset with
``allow_universe_records`` and lexical narrowing, ``risk.revision`` worker
validation, ``risk_assessment_workflow_v1`` UnitPipeline + approval review +
atomic executor commit, crash-resume without re-billing, and stale-proposal
conflict protection (§4.4, §5.2–5.3, §10).
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app import documents, main, workspaces
from app.agent import routing, runner, store as agent_store
from app.agent.capabilities import RISK_ASSESSMENT_REGISTRY
from app.agent.context import ContextPrivacy, ContextResolver, PRESETS
from app.agent.context.model import ContextBudget, ContextSpec
from app.agent.context.risk_scope import omitted_units, risk_universe_scope
from app.agent.workers import WORKERS, WorkerRequest, WorkerResponseValidationError
from app.agent.workers.risk_revision import (
    RISK_REVISION_WORKER_ID,
    validate_risk_revision,
)
from app.audit_plan import methodology as meth_mod, store as plan_store
from app.audit_plan.revision_preview import project_revision_proposal
from tests.test_plan_engine import _ir_cr_factors
from tests.test_plan_methodology import weighted_sum_methodology


def _build_plan_workspace() -> tuple[workspaces.Workspace, str]:
    ws = workspaces.create_workspace("FM Plan Phase 3", kind="audit_plan")
    meth_mod.save_methodology(ws, weighted_sum_methodology())
    plan_store.create_assessment(ws, 2026, as_of="2025-12-15")
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_epd",
            "business_group": "Operations",
            "name": "Engineering & Projects",
            "engagement": "Engineering & Projects",
            "description": "Manages branch construction, renovations and capital projects.",
        },
    )
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_proc",
            "business_group": "Operations",
            "name": "General Procurement",
            "engagement": "General Procurement",
            "description": "Vendor selection and purchasing for branches and head office.",
        },
    )
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_treasury",
            "business_group": "Treasury",
            "name": "Money Market",
            "engagement": "Money Market",
            "description": "Interbank borrowing and liquidity management.",
        },
    )
    for uid in ("u_epd", "u_proc", "u_treasury"):
        plan_store.add_history_entry(ws, 2026, {"unit_id": uid, "year": 2025, "opinion": "Fair"})
    # Initial scores: u_epd IR=60, CR=10 -> score 50 (M, last 2025 -> NOT due);
    # u_proc IR=58, CR=10 -> score 48 (M, last 2025 -> NOT due);
    # u_treasury IR=40, CR=8 -> score 34 (M, last 2025 -> NOT due)
    plan_store.update_scores(
        ws,
        2026,
        [
            {"unit_id": "u_epd", "factors": _ir_cr_factors(60, 10), "rationale": "Steady project volume"},
            {"unit_id": "u_proc", "factors": _ir_cr_factors(58, 10), "rationale": "Normal procurement"},
            {"unit_id": "u_treasury", "factors": _ir_cr_factors(40, 8), "rationale": "Stable liquidity"},
        ],
    )
    doc = documents.add_document(
        ws,
        "strategy_2026.txt",
        b"2026 Strategy: Branch network grew from 1,482 to 1,818 (+22.7%). Major pressure on Engineering & Projects and Procurement.",
    )
    return ws.reload(), doc["id"]


# ----------------------------------------------------------- top-down drivers
def test_top_down_drivers_crud_and_lock_enforcement():
    client = TestClient(main.create_app())
    ws, doc_id = _build_plan_workspace()

    created = client.post(
        f"/api/plan/{ws.id}/assessments/2026/drivers",
        json={
            "area": "Bank strategy",
            "risk_factors": "Branch network expanded by ~23%.",
            "assessment": "Prioritize Engineering & Projects and Procurement in 2026.",
            "indicators": [{"metric": "Branches", "prior": "1,482", "current": "1,818", "note": "+22.7%"}],
            "impacted_units": [{"unit_id": "u_epd", "impact": "Higher branch buildout volume", "direction": "up"}],
            "sources": [doc_id],
        },
    )
    assert created.status_code == 200
    drivers = created.json()["drivers"]
    assert len(drivers) == 1
    drv_id = drivers[0]["id"]
    assert drivers[0]["indicators"][0]["current"] == "1,818"
    assert drivers[0]["sources"] == [doc_id]
    # Which way the unit's risk moved; an alias is stored as its word.
    assert drivers[0]["impacted_units"][0]["direction"] == "increased"
    assert (
        client.post(
            f"/api/plan/{ws.id}/assessments/2026/drivers",
            json={"area": "Bad", "impacted_units": [{"unit_id": "u_epd", "direction": "sideways"}]},
        ).status_code
        == 400
    )

    # Unknown unit or document is refused
    assert (
        client.post(
            f"/api/plan/{ws.id}/assessments/2026/drivers",
            json={"area": "Bad", "impacted_units": [{"unit_id": "nope", "impact": "x"}]},
        ).status_code
        == 400
    )

    # Update driver
    updated = client.patch(
        f"/api/plan/{ws.id}/assessments/2026/drivers/{drv_id}",
        json={"assessment": "Expanded priority review across both functions."},
    )
    assert updated.status_code == 200
    assert "Expanded priority" in updated.json()["drivers"][0]["assessment"]

    # Lock blocks driver edits
    assert client.post(f"/api/plan/{ws.id}/assessments/2026/lock").status_code == 200
    assert (
        client.delete(f"/api/plan/{ws.id}/assessments/2026/drivers/{drv_id}").status_code
        == 400
    )
    assert (
        client.post(
            f"/api/plan/{ws.id}/assessments/2026/unlock",
            json={"reason": "Adjust driver"},
        ).status_code
        == 200
    )
    deleted = client.delete(f"/api/plan/{ws.id}/assessments/2026/drivers/{drv_id}")
    assert deleted.status_code == 200
    assert deleted.json()["drivers"] == []


# -------------------------------------------- context privacy & lexical narrowing
def test_risk_universe_preset_privacy_and_lexical_narrowing():
    assert ContextPrivacy().allow_universe_records is False
    preset = PRESETS.get("risk.universe")
    assert preset.spec.privacy.allow_universe_records is True
    assert preset.spec.privacy.allow_table_rows is False

    ws, doc_id = _build_plan_workspace()
    scope, in_scope = risk_universe_scope(
        ws,
        year=2026,
        instruction="Branch network construction expansion impacts Engineering & Projects.",
        document_ids=[doc_id],
    )
    resolver = ContextResolver()
    manifest, bundle = resolver.resolve(
        ws,
        {"id": "risk.revised", "context_spec": preset.spec},
        {"id": "u1", "kind": "risk_revision"},
        scope,
    )
    assert omitted_units(in_scope, manifest) == []
    assert any(i.source_id == "documents" for i in bundle.items)

    # Narrow universe budget to 1 unit: lexical selector keeps the branch/Engineering unit
    # and reports the other two in omitted_units!
    from app.agent.context.model import AutoSelect

    tight_sources = tuple(
        type(src)(
            id=src.id,
            source_type=src.source_type,
            required=src.required,
            selector=(
                AutoSelect(
                    selector_id=src.selector.selector_id,
                    item_limit=1,
                    configuration=dict(src.selector.configuration),
                )
                if src.id == "universe"
                else src.selector
            ),
            representations=src.representations,
            budget=ContextBudget(max_items=1, max_characters=60_000) if src.id == "universe" else src.budget,
            contiguous=src.contiguous,
        )
        for src in preset.spec.sources
    )
    tight_spec = ContextSpec(
        sources=tight_sources,
        budget=preset.spec.budget,
        privacy=preset.spec.privacy,
    )
    tight_manifest, _ = resolver.resolve(
        ws,
        {"id": "risk.revised", "context_spec": tight_spec},
        {"id": "u1", "kind": "risk_revision"},
        scope,
    )
    selected_units = [
        sel.source_ref for sel in tight_manifest.selections if sel.source_id == "universe"
    ]
    assert selected_units == ["unit:u_epd"]
    not_seen = omitted_units(in_scope, tight_manifest)
    assert {u["unit_id"] for u in not_seen} == {"u_proc", "u_treasury"}


# -------------------------------------------- worker deterministic validation
def test_risk_revision_worker_semantic_validation_catches_invalid_proposals():
    ws, doc_id = _build_plan_workspace()
    preset = PRESETS.get("risk.universe")
    scope, _ = risk_universe_scope(
        ws, year=2026, instruction="Branch expansion", document_ids=[doc_id]
    )
    _, bundle = ContextResolver().resolve(
        ws,
        {"id": "risk.revised", "context_spec": preset.spec},
        {"id": "risk:2026:test", "kind": "risk_revision"},
        scope,
    )
    req = WorkerRequest(
        worker_id=RISK_REVISION_WORKER_ID,
        capability_id="risk.revised",
        unit_id="risk:2026:test",
        context=bundle,
        unit_input={"year": 2026},
    )

    # Look up u_epd's exact current scores
    epd = next(u for u in plan_store.get_assessment(ws, 2026)["units"] if u["id"] == "u_epd")
    cur_op = epd["factors"]["operational"]

    # Valid proposal passes
    valid = {
        "summary": "Raise operational risk on EPD.",
        "drivers": [
            {
                "ref": "driver_0",
                "action": "add",
                "area": "Bank strategy",
                "risk_factors": "20% branch expansion",
                "assessment": "Focus on EPD",
                "impacted_units": [{"unit_id": "u_epd", "impact": "Construction workload"}],
                "sources": [doc_id],
            }
        ],
        "unit_changes": [
            {
                "unit_id": "u_epd",
                "driver_ref": "driver_0",
                "factor_changes": [
                    {"factor": "operational", "from": cur_op, "to": 10, "reason": "Branch expansion strain"}
                ],
                "rationale": "Elevated workload from branch expansion.",
            }
        ],
    }
    validate_risk_revision(valid, req)

    # 1. Unknown factor rejected
    bad_factor = json.loads(json.dumps(valid))
    bad_factor["unit_changes"][0]["factor_changes"][0]["factor"] = "nonexistent"
    with pytest.raises(WorkerResponseValidationError, match="unknown factor"):
        validate_risk_revision(bad_factor, req)

    # 2. Out-of-scale score rejected
    bad_scale = json.loads(json.dumps(valid))
    bad_scale["unit_changes"][0]["factor_changes"][0]["to"] = 15
    with pytest.raises(WorkerResponseValidationError, match="outside"):
        validate_risk_revision(bad_scale, req)

    # 3. Stale / mismatched `from` rejected
    bad_from = json.loads(json.dumps(valid))
    bad_from["unit_changes"][0]["factor_changes"][0]["from"] = 1
    with pytest.raises(WorkerResponseValidationError, match="does not match"):
        validate_risk_revision(bad_from, req)

    # 4. Missing reason rejected
    bad_reason = json.loads(json.dumps(valid))
    bad_reason["unit_changes"][0]["factor_changes"][0]["reason"] = ""
    with pytest.raises(WorkerResponseValidationError, match="reason"):
        validate_risk_revision(bad_reason, req)

    # 5. Unattached document rejected
    bad_doc = json.loads(json.dumps(valid))
    bad_doc["drivers"][0]["sources"] = ["doc_not_attached"]
    with pytest.raises(WorkerResponseValidationError, match="unattached document"):
        validate_risk_revision(bad_doc, req)

    # 6. A new driver citing nothing is refused (FM Audit's provisional driver)
    no_source = json.loads(json.dumps(valid))
    no_source["drivers"][0]["sources"] = []
    with pytest.raises(WorkerResponseValidationError, match="cites no attached document"):
        validate_risk_revision(no_source, req)

    # 7. Indicator figures must be found in the cited document
    stated = json.loads(json.dumps(valid))
    stated["drivers"][0]["indicators"] = [{"metric": "Branches", "prior": "1,482", "current": "1,818", "note": "+23%"}]
    validate_risk_revision(stated, req)
    invented = json.loads(json.dumps(valid))
    invented["drivers"][0]["indicators"] = [{"metric": "Branches", "prior": "1,482", "current": "1,950"}]
    with pytest.raises(WorkerResponseValidationError, match="1950"):
        validate_risk_revision(invented, req)


# ------------------------------------ end-to-end UnitPipeline + approval + crash
def _wait_for_status(client: TestClient, ws_id: str, year: int, run_id: str, targets: set[str], timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"/api/plan/{ws_id}/assessments/{year}/revisions/{run_id}").json()
        if data["status"] in targets:
            return data
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not reach {targets}; last status={data['status']} error={data.get('error')}")


def test_end_to_end_revision_pipeline_approval_partial_accept_and_no_rebill(monkeypatch):
    ws, doc_id = _build_plan_workspace()
    assess = plan_store.get_assessment(ws, 2026)
    epd = next(u for u in assess["units"] if u["id"] == "u_epd")
    proc = next(u for u in assess["units"] if u["id"] == "u_proc")

    # Raise EPD by +12 IR points (60 -> 72, CR=10 -> score 60 -> High -> becomes due in 2026!)
    # Also propose a change on Procurement that the auditor will REJECT.
    canned_proposal = {
        "summary": "Branch network expansion elevates Engineering & Projects and Procurement.",
        "drivers": [
            {
                "ref": "driver_0",
                "action": "add",
                "area": "Bank strategy",
                "risk_factors": "Branch network grew 22.7% (1,482 to 1,818).",
                "assessment": "Prioritize EPD in the 2026 plan.",
                "indicators": [{"metric": "Branches", "prior": "1,482", "current": "1,818", "note": "+22.7%"}],
                "impacted_units": [
                    {"unit_id": "u_epd", "impact": "Construction volume surged"},
                    {"unit_id": "u_proc", "impact": "Higher vendor onboarding"},
                ],
                "sources": [doc_id],
            }
        ],
        "unit_changes": [
            {
                "unit_id": "u_epd",
                "driver_ref": "driver_0",
                "factor_changes": [
                    {"factor": "materiality", "from": epd["factors"]["materiality"], "to": 10, "reason": "Capex surged with 336 new branches"},
                    {"factor": "operational", "from": epd["factors"]["operational"], "to": 10, "reason": "Execution strain across sites"},
                    {"factor": "change_people", "from": epd["factors"]["change_people"], "to": 10, "reason": "Rapid scaling"},
                ],
                "rationale": "Elevated due to 22.7% branch expansion.",
            },
            {
                "unit_id": "u_proc",
                "driver_ref": "driver_0",
                "factor_changes": [
                    {"factor": "operational", "from": proc["factors"]["operational"], "to": 9, "reason": "Higher procurement volume"},
                ],
                "rationale": "More vendor contracts.",
            },
        ],
    }

    calls = {"count": 0}

    def fake_chat_complete(messages, **kwargs):
        calls["count"] += 1
        return {
            "content": json.dumps(canned_proposal),
            "usage": {"prompt_tokens": 500, "completion_tokens": 250},
            "model": "mock-model",
            "provider": "mock",
        }

    monkeypatch.setattr("app.llm.chat", fake_chat_complete)

    client = TestClient(main.create_app())
    started = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions",
        json={
            "instruction": "Branch network grew by 22.7% from 1,482 to 1,818.",
            "document_ids": [doc_id],
            "mode": "permission",
        },
    )
    assert started.status_code == 200
    run_id = started.json()["run_id"]

    # Wait for the unit pipeline to reach awaiting_approval
    paused = _wait_for_status(client, ws.id, 2026, run_id, {"awaiting_approval", "failed"})
    assert paused["status"] == "awaiting_approval", paused.get("error")
    assert calls["count"] == 1

    # Verify before -> after projection shows u_epd moving M -> H and becoming due in 2026!
    preview = paused["preview"]
    assert preview is not None
    epd_prev = next(u for u in preview["unit_changes"] if u["unit_id"] == "u_epd")
    assert epd_prev["before"]["final_rating"] == "M"
    assert epd_prev["after"]["final_rating"] == "H"
    assert epd_prev["before"]["due"] is False
    assert epd_prev["after"]["due"] is True
    assert epd_prev["coverage_movement"] == "Becomes due in 2026"

    # Auditor accepts the driver + u_epd, and REJECTS u_proc
    pending_items = paused["pending_approval"]["items"]
    accepted_ids = [
        item["id"]
        for item in pending_items
        if item["spec"]["kind"] == "driver" or item["spec"].get("unit_id") == "u_epd"
    ]
    assert len(accepted_ids) == 2

    decided = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions/{run_id}/decide",
        json={"accepted_item_ids": accepted_ids},
    )
    assert decided.status_code == 200
    done = _wait_for_status(client, ws.id, 2026, run_id, {"completed", "completed_with_open_items", "failed"})
    assert done["status"] in {"completed", "completed_with_open_items"}, done.get("error")
    # Model was called exactly once
    assert calls["count"] == 1

    # Verify committed assessment state:
    # - Driver created with linked_changes
    # - u_epd moved to H and planned (due)
    # - u_proc remained UNCHANGED (rejected)
    final_assess = client.get(f"/api/plan/{ws.id}/assessments/2026").json()
    assert len(final_assess["drivers"]) == 1
    assert len(final_assess["drivers"][0]["linked_changes"]) >= 3
    by_id = {u["id"]: u for u in final_assess["units"]}
    assert by_id["u_epd"]["final_rating"] == "H"
    assert by_id["u_epd"]["due"] is True
    assert by_id["u_epd"]["coverage"] == "planned"
    assert by_id["u_proc"]["factors"]["operational"] == proc["factors"]["operational"]
    assert by_id["u_proc"]["final_rating"] == "M"

    # Change log records model source with instruction
    model_changes = client.get(
        f"/api/plan/{ws.id}/assessments/2026/changes",
        params={"source": "model"},
    ).json()["changes"]
    assert len(model_changes) >= 4
    assert all(c["actor"] == f"model:{run_id}" for c in model_changes)


def test_crash_resume_does_not_rebill_and_stale_parent_conflict(monkeypatch):
    """Crashing after the proposal sidecar is written resumes without re-billing,
    and editing a score manually while a proposal is pending triggers a parent-hash conflict."""
    from app.agent import store as agent_store
    from app.agent.runtime.interactions import InteractionTransitions

    ws, doc_id = _build_plan_workspace()
    assess = plan_store.get_assessment(ws, 2026)
    proc = next(u for u in assess["units"] if u["id"] == "u_proc")

    canned = {
        "summary": "Procurement volume up.",
        "drivers": [],
        "unit_changes": [
            {
                "unit_id": "u_proc",
                "factor_changes": [
                    {
                        "factor": "operational",
                        "from": proc["factors"]["operational"],
                        "to": 9,
                        "reason": "Higher procurement volume",
                    }
                ],
                "rationale": "Higher volume.",
            }
        ],
    }

    calls = {"count": 0}

    def fake_chat(messages, **kwargs):
        calls["count"] += 1
        return {
            "content": json.dumps(canned),
            "usage": {"prompt_tokens": 200, "completion_tokens": 120},
            "model": "mock-model",
            "provider": "mock",
        }

    monkeypatch.setattr("app.llm.chat", fake_chat)

    # Simulate a backend crash the first time the run pauses for approval
    orig_wait = InteractionTransitions._wait_for_approval
    crashed_once = {"done": False}

    def crash_on_first_wait(self, approval):
        if not crashed_once["done"]:
            crashed_once["done"] = True
            self._set_status("awaiting_approval")
            raise RuntimeError("Simulated backend crash during approval wait")
        return orig_wait(self, approval)

    monkeypatch.setattr(InteractionTransitions, "_wait_for_approval", crash_on_first_wait)

    client = TestClient(main.create_app())
    started = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions",
        json={"instruction": "Procurement volume increased.", "document_ids": [doc_id]},
    )
    assert started.status_code == 200
    run_id = started.json()["run_id"]
    _wait_for_status(client, ws.id, 2026, run_id, {"failed"})
    assert calls["count"] == 1
    assert runner.get_handle(run_id) is None

    # Restore run status to interrupted (as recover_workspace would after a real crash)
    # while keeping the persisted proposal sidecar and pending approval intact.
    reloaded = ws.reload()
    run_rec = agent_store.load_run(reloaded, run_id)
    run_rec["status"] = "interrupted"
    run_rec["error"] = None
    run_rec["finished"] = None
    for stage in (run_rec.get("workflow") or {}).get("stages") or []:
        if stage.get("status") == "failed":
            stage["status"] = "running"
        for unit in stage.get("units") or []:
            if unit.get("status") == "failed":
                unit["status"] = "running"
                unit["error"] = None
    agent_store.save_run(reloaded, run_rec)

    pending_id = run_rec["approvals"][0]["items"][0]["id"]
    decided = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions/{run_id}/decide",
        json={"accepted_item_ids": [pending_id]},
    )
    assert decided.status_code == 200
    done = _wait_for_status(client, ws.id, 2026, run_id, {"completed", "completed_with_open_items", "failed"})
    assert done["status"] in {"completed", "completed_with_open_items"}, done.get("error")
    # Zero re-billing on resume!
    assert calls["count"] == 1
    after_proc = next(
        u for u in client.get(f"/api/plan/{ws.id}/assessments/2026").json()["units"] if u["id"] == "u_proc"
    )
    assert after_proc["factors"]["operational"] == 9

    # Now test parent-hash conflict guard: start a new run, edit u_proc manually while
    # awaiting_approval, then accept -> executor must refuse to overwrite manual edit!
    canned2 = {
        "summary": "Drop procurement operational risk.",
        "drivers": [],
        "unit_changes": [
            {
                "unit_id": "u_proc",
                "factor_changes": [
                    {"factor": "operational", "from": 9, "to": 6, "reason": "Automated controls"}
                ],
            }
        ],
    }

    def fake_chat2(messages, **kwargs):
        return {
            "content": json.dumps(canned2),
            "usage": {"prompt_tokens": 200, "completion_tokens": 100},
            "model": "mock-model",
            "provider": "mock",
        }

    monkeypatch.setattr("app.llm.chat", fake_chat2)
    started2 = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions",
        json={"instruction": "Procurement controls improved."},
    )
    assert started2.status_code == 200
    run2_id = started2.json()["run_id"]
    paused2 = _wait_for_status(client, ws.id, 2026, run2_id, {"awaiting_approval", "failed"})
    assert paused2["status"] == "awaiting_approval", paused2.get("error")

    # Auditor manually edits u_proc while the proposal is pending!
    manual = client.patch(
        f"/api/plan/{ws.id}/assessments/2026/scores",
        json={"unit_id": "u_proc", "factors": {"operational": 10}, "reason": "Manual auditor escalation"},
    )
    assert manual.status_code == 200

    item2_id = paused2["pending_approval"]["items"][0]["id"]
    client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions/{run2_id}/decide",
        json={"accepted_item_ids": [item2_id]},
    )
    done2 = _wait_for_status(client, ws.id, 2026, run2_id, {"completed", "failed", "completed_with_failures"})
    assert done2["status"] in {"failed", "completed_with_failures"}
    # Auditor's manual edit (10) was NOT overwritten by the stale proposal (6)!
    protected_proc = next(
        u for u in client.get(f"/api/plan/{ws.id}/assessments/2026").json()["units"] if u["id"] == "u_proc"
    )
    assert protected_proc["factors"]["operational"] == 10


def test_routing_separates_risk_workflow_from_audit_workspaces():
    audit_ws = workspaces.create_workspace("Regular Audit")
    run_on_audit = agent_store.new_command_run(
        audit_ws,
        mode="permission",
        command={"source": "tab_button", "text": "Branch growth", "goal_template": "risk_revision"},
    )
    assert routing.resolve_route(audit_ws, run_on_audit) is None
    assert run_on_audit["route"]["route"] == routing.ROUTE_UNSUPPORTED

    plan_ws = workspaces.create_workspace("Plan Routing Check", kind="audit_plan")
    run_on_plan = agent_store.new_command_run(
        plan_ws,
        mode="permission",
        command={"source": "tab_button", "text": "Branch growth", "goal_template": "risk_revision"},
    )
    assert routing.resolve_route(plan_ws, run_on_plan) == agent_store.WORKFLOW_ENGINE
    assert run_on_plan["route"]["workflow_definition"] == "risk_assessment_workflow_v1"
