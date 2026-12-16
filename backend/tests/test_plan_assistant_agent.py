"""Tests for Annual Audit Plan assistant drawer, read tools, plan action catalog,
steering loop (`AgentLoop`), and strict workspace-kind isolation.
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app import assistant, assistant_chats, assistant_tools, workspaces
from app.agent import (
    action_execution,
    actions,
    commands,
    ledger,
    loop_tools,
    operations,
    routing,
    runner,
    store as agent_store,
)
from app.audit_plan import assistant_read, methodology as meth_mod, store as plan_store
from app.workspaces import WorkspaceError
from app.main import app


SAMPLE_METHODOLOGY = {
    "name": "Standard Bank Risk Model",
    "groups": [
        {"id": "IR", "name": "Inherent Risk", "aggregation": "sum"},
        {"id": "CR", "name": "Control Risk", "aggregation": "sum"},
    ],
    "factors": [
        {"id": "financial", "group": "IR", "name": "Financial Impact", "scale_min": 1, "scale_max": 10},
        {"id": "operational", "group": "IR", "name": "Operational Risk", "scale_min": 1, "scale_max": 10},
        {"id": "control_env", "group": "CR", "name": "Control Environment", "scale_min": 1, "scale_max": 10},
    ],
    "score_formula": "round(IR * 0.8 + CR * 0.2)",
    "rating_rule": "bands",
    "ratings": [
        {"id": "H", "label": "High", "min_score": 14, "cycle_years": 1, "colour": "#DC2626"},
        {"id": "M", "label": "Medium", "min_score": 8, "cycle_years": 3, "colour": "#D97706"},
        {"id": "L", "label": "Low", "min_score": 0, "cycle_years": 5, "colour": "#16A34A"},
    ],
    "override": {"allowed": True, "justification_required": True, "direction": "any"},
    "coverage": {"never_audited": "due", "engagement_rating": "highest", "engagement_due": "any_unit_due"},
    "opinions": ["Satisfactory", "Fair", "Unsatisfactory"],
    "plan_line_types": ["Risk-based", "Regulatory", "Ad-hoc"],
    "coverage_scenarios": [
        {"id": "tight", "name": "Tightened (1/2/3)", "cycle_years": {"H": 1, "M": 2, "L": 3}},
    ],
}


def _seed_plan_workspace(name: str = "Plan Agent WS") -> workspaces.Workspace:
    ws = workspaces.create_workspace(name, kind="audit_plan")
    meth_mod.save_methodology(ws, SAMPLE_METHODOLOGY, actor="tester")
    plan_store.create_assessment(ws, year=2026, as_of="2025-12-15", actor="tester")
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_treasury",
            "business_group": "Treasury",
            "name": "FX Trading",
            "engagement": "Treasury Audit",
        },
        actor="tester",
    )
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_proc",
            "business_group": "Shared Services",
            "name": "General Procurement",
            "engagement": "Procurement Audit",
        },
        actor="tester",
    )
    plan_store.update_scores(
        ws,
        2026,
        [
            {
                "unit_id": "u_treasury",
                "factors": {"financial": 9, "operational": 8, "control_env": 6},
                "rationale": "High FX volume",
                "reason": "Initial scoring",
            },
            {
                "unit_id": "u_proc",
                "factors": {"financial": 5, "operational": 5, "control_env": 4},
                "rationale": "Routine spend",
                "reason": "Initial scoring",
            },
        ],
        actor="tester",
    )
    return ws.reload()


# ------------------------------------------------ workspace-kind isolation
def test_strict_workspace_kind_isolation_for_tools_commands_actions_and_routing():
    # Read tools
    plan_read_names = {s["function"]["name"] for s in assistant_tools.loop_tool_schemas(workspace_kind="audit_plan")}
    audit_read_names = {s["function"]["name"] for s in assistant_tools.loop_tool_schemas(workspace_kind="audit")}
    assert "list_plan_units" in plan_read_names
    assert "get_plan_dashboard" in plan_read_names
    assert "search_documents" in plan_read_names
    assert "get_audit_progress" not in plan_read_names
    assert "run_python" not in plan_read_names
    assert "list_plan_units" not in audit_read_names

    # Loop tools & actions
    plan_actions = loop_tools.callable_action_names(workspace_kind="audit_plan")
    audit_actions = loop_tools.callable_action_names(workspace_kind="audit")
    assert "update_unit_scores" in plan_actions
    assert "add_plan_unit" in plan_actions
    assert "start_plan_engagement" in plan_actions
    assert "edit_finding" not in plan_actions
    assert "update_unit_scores" not in audit_actions
    # Saving to Documents is the one action both kinds share.
    assert plan_actions & audit_actions == {"save_to_documents"}

    # Approving a year is the auditor's act: no action locks or unlocks one.
    registered = {d.type for d in actions.REGISTRY.all()}
    assert "lock_assessment_year" not in registered
    assert "unlock_assessment_year" not in registered

    # The artifact index offers an audit loop no plan action to create with,
    # and a plan loop no audit one.
    audit_creating = {item["action"] for item in operations.creating_actions()}
    plan_creating = {item["action"] for item in operations.creating_actions(workspace_kind="audit_plan")}
    assert "add_plan_unit" not in audit_creating
    assert "add_plan_unit" in plan_creating
    assert plan_creating <= plan_actions

    # Top-level action tools (audit has edit_document_text, plan has none)
    assert loop_tools.action_tools(workspace_kind="audit_plan") == []
    assert "assess_change" not in {s["function"]["name"] for s in loop_tools.tool_schemas(workspace_kind="audit_plan")}

    # Slash commands
    plan_cmd_ids = {c.id for c in commands.for_workspace_kind("audit_plan")}
    audit_cmd_ids = {c.id for c in commands.for_workspace_kind("audit")}
    assert plan_cmd_ids == {"status", "revise_risk", "analyze_documents"}
    assert "revise_risk" not in audit_cmd_ids

    # Routing: the Plan loop can read documents and revise risk, but cannot draft an APM
    plan_ws = workspaces.create_workspace("Routing Plan", kind="audit_plan")
    loop_run = agent_store.new_command_run(
        plan_ws,
        mode="permission",
        command={"source": "loop", "text": "Add a unit called Cyber Security"},
    )
    assert routing.resolve_route(plan_ws, loop_run) == agent_store.AGENT_ENGINE

    audit_wf_run = agent_store.new_command_run(
        plan_ws,
        mode="permission",
        command={"source": "tab_button", "text": "Draft APM", "goal_template": "apm_only"},
    )
    assert routing.resolve_route(plan_ws, audit_wf_run) is None
    assert audit_wf_run["route"]["route"] == routing.ROUTE_UNSUPPORTED


# -------------------------------------------- read tools & workspace manifest
def test_plan_read_tools_and_manifest():
    ws = _seed_plan_workspace("Plan Read WS")
    manifest = assistant.workspace_manifest(ws)
    assert manifest["workspace"]["kind"] == "audit_plan"
    assert manifest["plan"]["has_methodology"] is True
    assert manifest["plan"]["latest_year"] == 2026
    assert manifest["plan"]["in_scope_units"] == 2

    session = assistant_tools.ReadToolSession(ws)
    meth_res = session.dispatch("get_plan_methodology", {})
    assert meth_res["has_methodology"] is True
    assert len(meth_res["methodology"]["factors"]) == 3

    summary_res = session.dispatch("get_assessment_summary", {"year": 2026})
    assert summary_res["year"] == 2026
    assert summary_res["summary"]["in_scope_units"] == 2

    units_res = session.dispatch("list_plan_units", {"rating": "H"})
    assert units_res["total"] == 1
    assert units_res["units"][0]["id"] == "u_treasury"

    detail_res = session.dispatch("get_unit_details", {"unit_id": "FX Trading"})
    assert detail_res["unit"]["id"] == "u_treasury"
    assert detail_res["unit"]["factors"]["financial"] == 9

    drivers_res = session.dispatch("list_top_down_drivers", {})
    assert drivers_res["drivers"] == []

    dash_res = session.dispatch("get_plan_dashboard", {})
    assert dash_res["year"] == 2026
    assert dash_res["headline"]["planned_lines"] >= 1

    changes_res = session.dispatch("list_plan_changes", {})
    assert changes_res["total"] >= 2

    # Audit read tool is rejected inside audit_plan
    with pytest.raises(LookupError):
        session.dispatch("get_audit_progress", {})


# -------------------------------------------- chat status, mentions, capabilities
def test_plan_chat_status_mentions_and_capabilities():
    ws = _seed_plan_workspace("Plan Chat WS")
    chat = assistant_chats.create_chat(ws)
    assert {c["id"] for c in chat["capabilities"]["commands"]} == {"status", "revise_risk", "analyze_documents"}
    assert chat["guided_workflows"] == []
    assert isinstance(chat["suggestions"], list)

    mentions = assistant_chats.mention_candidates(ws, query="FX")
    assert any(item["ref"] == "unit:u_treasury" for item in mentions)

    reply = assistant_chats.send_message(
        ws,
        chat["id"],
        {"content": "/status", "request_id": "req_plan_status_001"},
    )
    assert reply["outcome"]["kind"] == "status"
    assistant_msgs = [m for m in reply["chat"]["messages"] if m["role"] == "assistant"]
    text = assistant_msgs[-1]["content"]
    assert "Audit plan status" in text
    # The figures, not only the year: each was once read from a key that does
    # not exist and printed as zero or "none".
    assert "Inherent Risk (2), Control Risk (1)" in text
    assert "2 in-scope unit(s), 2 rated (High 1, Medium 1)" in text
    assert "2 planned engagement(s) — 0 completed, 0 in progress, 2 not started" in text


# -------------------------------------------- plan action catalog execution
def test_plan_action_catalog_full_workflow_no_approval():
    ws = _seed_plan_workspace("Plan Actions WS")
    dummy_run = {"id": "run_plan_test", "mode": "permission"}

    def exec_plan_action(action_type: str, args: dict) -> dict:
        defn = actions.REGISTRY.get(action_type)
        assert defn.workspace_kinds == ("audit_plan",)
        assert defn.requires_approval is False
        assert actions.approval_required(defn, dummy_run, {"type": action_type, "args": args}) is False
        action = {"id": f"act_{action_type}", "type": action_type, "definition_version": 1, "args": args, "target": {}}
        actions.validate_action(action)
        return defn.executor(ws.reload(), action, dummy_run)

    # 1. Add unit with initial scores
    r_add = exec_plan_action(
        "add_plan_unit",
        {
            "year": 2026,
            "name": "Cyber Security",
            "business_group": "IT",
            "factors": {"financial": 8, "operational": 9, "control_env": 7},
            "rationale": "Rising threat landscape",
            "reason": "Added by agent",
        },
    )
    cyber_id = r_add["result"]["unit_id"]
    from app import documents

    # A driver the agent writes cites the evidence it stands on.
    threat_doc = documents.add_document(ws.reload(), "threat-report.md", b"# Threat report\n\nRansomware incidents rose 40% in 2026.\n")
    assert cyber_id
    assert r_add["result"]["final_rating"] == "H"

    # 2. Update unit scores (batch + override)
    r_score = exec_plan_action(
        "update_unit_scores",
        {
            "year": 2026,
            "updates": [
                {
                    "unit_id": "u_proc",
                    "factors": {"operational": 9},
                    "override": "H",
                    "override_justification": "Board focus area",
                    "reason": "Escalated by agent",
                }
            ],
        },
    )
    assert r_score["result"]["updated_count"] == 1
    assert r_score["result"]["units"][0]["final_rating"] == "H"

    # 3. Add top-down driver
    r_drv = exec_plan_action(
        "add_top_down_driver",
        {
            "year": 2026,
            "area": "Cyber Resilience",
            "risk_factors": "Ransomware trend",
            "assessment": "Increase IT audit frequency",
            "impacted_units": [cyber_id],
            "sources": [threat_doc["id"]],
        },
    )
    assert r_drv["result"]["driver_id"]

    # 4. Add audit history
    r_hist = exec_plan_action(
        "add_audit_history",
        {"year": 2026, "unit_id": "u_treasury", "audit_year": 2024, "opinion": "Fair"},
    )
    assert r_hist["result"]["last_audit_year"] == 2024

    # 5. Switch coverage scenario
    r_sc = exec_plan_action("switch_coverage_scenario", {"year": 2026, "scenario_id": "tight"})
    assert r_sc["result"]["active_scenario_id"] == "tight"

    # 6. Add manual plan line & start engagement & complete another outside
    r_line = exec_plan_action(
        "add_plan_line",
        {
            "year": 2026,
            "title": "Regulatory Cyber Review",
            "origin": "other",
            "type": "Regulatory",
            "unit_ids": [cyber_id],
            "reason": "Regulator mandate",
        },
    )
    line_id = r_line["result"]["line_id"]
    assert line_id

    r_start = exec_plan_action("start_plan_engagement", {"year": 2026, "line_id": line_id})
    assert r_start["result"]["engagement_workspace_id"]
    assert r_start["result"]["extract_basis_sha1"]

    r_line2 = exec_plan_action(
        "add_plan_line",
        {
            "year": 2026,
            "title": "External Co-Sourced Review",
            "origin": "other",
            "type": "Ad-hoc",
            "unit_ids": ["u_proc"],
            "reason": "Co-sourced",
        },
    )
    r_done = exec_plan_action(
        "complete_plan_line_outside",
        {"year": 2026, "line_id": r_line2["result"]["line_id"], "opinion": "Satisfactory", "reason": "Completed by vendor"},
    )
    assert r_done["result"]["completed_outside_app"] is True

    # 7. Every change above is logged as the assistant's, not a person's.
    sources = {c["source"] for c in plan_store.list_changes(ws.reload(), 2026) if c["actor"] == "agent"}
    assert sources == {"model"}

    # 8. Carry forward into 2027
    r_next = exec_plan_action("create_assessment_year", {"year": 2027, "carry_forward_from": 2026})
    assert r_next["result"]["year"] == 2027
    assert r_next["result"]["unit_count"] == 3


# ----------------------------------------- end-to-end AgentLoop in audit_plan
def test_agent_loop_runs_plan_actions_end_to_end(monkeypatch):
    ws = _seed_plan_workspace("Plan Loop E2E")

    monkeypatch.setattr(
        "app.llm.agent_status",
        lambda: {"configured": True, "provider": "mock", "model": "mock-agent"},
    )

    turns = iter([
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "list_plan_units", "arguments": json.dumps({"year": 2026})},
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 30},
            "model": "mock-agent",
            "provider": "mock",
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {
                        "name": "run_action",
                        "arguments": json.dumps({
                            "action_type": "update_unit_scores",
                            "args": {
                                "year": 2026,
                                "unit_id": "u_proc",
                                "factors": {"operational": 9},
                                "reason": "Supply chain disruption",
                            },
                        }),
                    },
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 40},
            "model": "mock-agent",
            "provider": "mock",
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_3",
                    "type": "function",
                    "function": {
                        "name": "finish",
                        "arguments": json.dumps({
                            "summary": "Raised General Procurement operational risk to 9 due to supply chain disruption."
                        }),
                    },
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            "model": "mock-agent",
            "provider": "mock",
        },
    ])

    def fake_chat_messages(messages, tools=None, **kwargs):
        # Verify strict prompt & tool isolation on every loop turn!
        assert messages[0]["content"].startswith("[agent:plan_loop]")
        tool_names = {t["function"]["name"] for t in (tools or [])}
        assert "list_plan_units" in tool_names
        assert "run_action" in tool_names
        assert "get_audit_progress" not in tool_names
        assert "assess_change" not in tool_names
        return next(turns)

    monkeypatch.setattr("app.llm.chat", fake_chat_messages)

    run = runner.start_command_run(
        ws,
        mode="permission",
        command={"source": "loop", "text": "Raise General Procurement operational risk to 9."},
    )
    deadline = time.time() + 10.0
    final = run
    while time.time() < deadline:
        final = agent_store.load_run(ws, run["id"])
        if final.get("status") in agent_store.TERMINAL_STATUSES:
            break
        time.sleep(0.05)

    assert final["status"] == "completed", final.get("error")
    assess = plan_store.get_assessment(ws.reload(), 2026)
    proc = next(u for u in assess["units"] if u["id"] == "u_proc")
    assert proc["factors"]["operational"] == 9
    changes = plan_store.list_changes(ws.reload(), 2026, entity_id="u_proc")
    assert any(c["field"] == "factor.operational" and c["to_value"] == 9 for c in changes)


def test_plan_workspace_capabilities_api_endpoint():
    client = TestClient(app)
    res = client.get("/api/assistant/capabilities?workspace_kind=audit_plan")
    assert res.status_code == 200
    cmd_ids = {c["id"] for c in res.json()["commands"]}
    assert cmd_ids == {"status", "revise_risk", "analyze_documents"}


def _exec(ws, action_type: str, args: dict) -> dict:
    defn = actions.REGISTRY.get(action_type)
    action = {"id": f"act_{action_type}", "type": action_type, "definition_version": 1, "args": args, "target": {}}
    actions.validate_action(action)
    return defn.executor(ws.reload(), action, {"id": "run_plan_test", "mode": "permission"})


def test_save_plan_methodology_changes_only_the_named_fields():
    ws = _seed_plan_workspace("Plan Methodology Action")
    before = meth_mod.load_methodology(ws)
    ratings = [dict(r) for r in before["ratings"]]
    ratings[0]["min_score"] = 15

    result = _exec(ws, "save_plan_methodology", {"ratings": ratings})["result"]

    after = meth_mod.load_methodology(ws.reload())
    assert result["new_version"] is True
    assert result["changed_fields"] == ["ratings"]
    assert result["groups"] == ["IR", "CR"]
    assert result["ratings"] == ["H", "M", "L"]
    assert after["ratings"][0]["min_score"] == 15
    # Everything not named survives: the store saves a whole definition.
    for key in ("groups", "factors", "opinions", "coverage_scenarios", "plan_line_types", "score_formula"):
        assert after[key] == before[key], key

    # The old schema's names are refused by name rather than silently dropped.
    with pytest.raises(WorkspaceError, match="Unknown methodology field"):
        _exec(ws, "save_plan_methodology", {"methodology": {"rating_bands": []}})
    with pytest.raises(WorkspaceError, match="at least one"):
        _exec(ws, "save_plan_methodology", {})


def test_plan_actions_cannot_be_undone_are_destructive():
    for name in ("cancel_plan_line", "cancel_plan_occurrence", "delete_plan_unit"):
        assert actions.REGISTRY.get(name).risk == "destructive", name


def test_the_ledger_refuses_an_action_of_another_workspace_kind():
    plan_ws = _seed_plan_workspace("Plan Ledger Refusal")
    run = agent_store.new_command_run(plan_ws, "auto", {"source": "chat", "text": "edit planning"})
    action = ledger.append_actions(run, [{
        "id": "apm", "type": "edit_apm", "args": {"apm_markdown": "# Plan"},
    }])[0]
    command = action_execution.ActionExecution(plan_ws, run, runner.RunHandle(plan_ws.id, run["id"]))
    with pytest.raises(WorkspaceError, match="not available in audit_plan workspaces"):
        command._resolve_and_gate(action)


def test_plan_reads_are_bounded_and_report_totals():
    ws = _seed_plan_workspace("Plan Read Caps")
    for idx in range(assistant_read.MAX_DRIVERS + 3):
        plan_store.add_driver(ws, 2026, {"area": f"Driver {idx}"}, actor="tester")
    session = assistant_tools.ReadToolSession(ws.reload())

    drivers = session.dispatch("list_top_down_drivers", {})
    assert len(drivers["drivers"]) == assistant_read.MAX_DRIVERS
    assert drivers["total"] == assistant_read.MAX_DRIVERS + 3
    assert drivers["truncated"] is True

    dash = session.dispatch("get_plan_dashboard", {})
    assert dash["plan_lines_count"]["total"] == len(dash["plan_lines"])
    line_id = dash["plan_lines"][0]["id"]
    one = session.dispatch("get_plan_dashboard", {"line_id": line_id})
    assert [line["id"] for line in one["plan_lines"]] == [line_id]

    detail = session.dispatch("get_unit_details", {"unit_id": "u_treasury"})
    assert detail["changes_count"]["total"] >= len(detail["recent_changes"])

    with pytest.raises(WorkspaceError, match="whole number"):
        session.dispatch("get_plan_methodology", {"version": "latest"})
