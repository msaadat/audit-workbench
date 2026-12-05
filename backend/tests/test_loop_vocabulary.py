"""Framework step 6a: the steering loop's vocabulary reaches beyond the RCM.

The loop is told which refs an outcome accepts (derived from the registry, not
written out), links a test to any criterion, names the register a gap
assessment fills, and runs a skill the way the skill's own record says to.
"""

from __future__ import annotations

import pytest

from app import data_tests, documents, requirement_registers as registers, skills
from app.agent import actions, loop_tools
from app.agent.capabilities import documents as document_capabilities
from app.workspaces import WorkspaceError

from test_agent_actions import _configured_loop, _finish_turn, _loop_action_turn, _start_loop
from test_criteria import _linked_test
from test_requirement_registers import POLICY
from test_skills import CHECKLIST_MD, CHECKLIST_SCHEMA, _answer
from conftest import wait_run


def test_the_loop_is_offered_every_ref_an_outcome_accepts():
    forms = loop_tools.accepted_ref_forms()

    assert {"rcm:<id>", "requirement_register:<id>", "skill:<name>", "table:<name>",
            "document:<id>"} <= set(forms)
    by_name = {schema["function"]["name"]: schema for schema in loop_tools.tool_schemas()}
    # One tool previews and runs: plan_outcomes became run_outcomes(plan_only).
    assert "plan_outcomes" not in by_name
    run_outcomes = by_name["run_outcomes"]["function"]["parameters"]["properties"]
    assert run_outcomes["plan_only"]["type"] == "boolean"
    assert all(form in run_outcomes["target_refs"]["description"] for form in forms)
    # The RCM-only link is gone; the link names any criterion.
    callable_actions = loop_tools.callable_action_names()
    assert "link_test_to_criterion" in callable_actions
    assert "link_test_to_rcm_row" not in callable_actions


def _data_test(ws) -> dict:
    """An exploratory test, linked to nothing yet."""
    return _linked_test(ws, "", title="Two approvers above 4,000")


def test_the_loop_links_a_test_to_a_register_item_and_back_to_a_row(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    row = ws.add_rcm({"process": "Pay", "risk": "Unapproved payments", "control": "Two approvers"})
    test = _data_test(ws.reload())
    requirement = f"requirement:{register['id']}/4.1"
    target = {"kind": "datatest", "id": test["id"]}
    _configured_loop(
        monkeypatch,
        _loop_action_turn("run_action", {
            "action_type": "link_test_to_criterion", "target": target,
            "args": {"criterion_ref": requirement},
        }),
        _finish_turn("Linked it to the requirement."),
    )

    run = wait_run(ws, _start_loop(ws, "link the test to 4.1")["id"])

    assert run["status"] == "completed"
    (action,) = run["actions"]
    assert action["status"] == "succeeded"
    stored = data_tests._record(ws.reload(), test["id"])
    assert stored["criterion_ref"] == requirement and not stored.get("rcm_id")
    assert requirement in action["receipt"]["result_refs"]

    # A row is stored as rcm_id, as it always was; an empty ref unlinks.
    definition = actions.REGISTRY.get("link_test_to_criterion")
    assert definition.target_kinds == ("datatest", "doctest")
    data_tests.update(ws.reload(), test["id"], {"criterion_ref": f"rcm:{row['id']}"})
    relinked = data_tests._record(ws.reload(), test["id"])
    assert relinked["rcm_id"] == row["id"] and "criterion_ref" not in relinked
    data_tests.update(ws.reload(), test["id"], {"criterion_ref": ""})
    unlinked = data_tests._record(ws.reload(), test["id"])
    assert not unlinked.get("rcm_id") and "criterion_ref" not in unlinked


def test_a_link_to_a_criterion_that_is_not_there_fails_back_to_the_loop(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    test = _data_test(ws)
    _configured_loop(
        monkeypatch,
        _loop_action_turn("run_action", {
            "action_type": "link_test_to_criterion",
            "target": {"kind": "datatest", "id": test["id"]},
            "args": {"criterion_ref": "requirement:REG-missing/1"},
        }),
        _finish_turn("Could not link it."),
    )

    run = wait_run(ws, _start_loop(ws, "link the test")["id"])

    assert run["status"] == "completed"
    # Refused before anything was written, by the criterion's own label.
    (action,) = run["actions"]
    assert action["status"] == "failed"
    assert action["error"] == "Requirement 'REG-missing/1' not found."
    assert not data_tests._record(ws.reload(), test["id"]).get("criterion_ref")


def _policies(ws) -> tuple[str, str]:
    first = documents.add_document(ws, "payments.txt", b"Payments need two approvers.")
    second = documents.add_document(ws, "vendors.txt", b"Vendors are screened yearly.")
    return str(first["id"]), str(second["id"])


def test_a_gap_assessment_fills_the_register_its_ref_names(workspace_with_data):
    ws = workspace_with_data
    payments, vendors = _policies(ws)
    ws = ws.reload()
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    scope = {"target_refs": [f"requirement_register:{register['id']}", f"document:{payments}"]}

    # Named by ref, the register is read; until its column exists that is what is owed.
    found, column, targets, error = document_capabilities.resolve_requirement_mapping_scope(ws, scope)
    assert found["id"] == register["id"] and column is None and targets == [payments]
    assert "no coverage column" in error
    registers.gap_column(ws, register["id"], [payments])
    found, column, targets, error = document_capabilities.resolve_requirement_mapping_scope(
        ws.reload(), scope
    )
    assert error is None and found["id"] == register["id"] and column is not None

    # Two registers in one request is two assessments.
    other = registers.create(ws.reload(), title="Vendor policy", items=POLICY)
    both = {"target_refs": [*scope["target_refs"], f"requirement_register:{other['id']}"]}
    *_rest, error = document_capabilities.resolve_requirement_mapping_scope(ws.reload(), both)
    assert error == "Name one requirement register per gap assessment."


def test_the_loop_runs_a_skill_as_its_record_says(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    document = documents.add_document(ws, "policy.txt", b"Payments above 50,000 require two signatures.")
    ws = ws.reload()
    skill = skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    run_with = actions.artifact_snapshot(ws, "skill", skill["name"])["run_with"]
    refs = [f"skill:{skill['name']}", f"document:{document['id']}"]
    fake = _configured_loop(
        monkeypatch,
        _loop_action_turn("run_outcomes", {
            "requested_outcomes": run_with["requested_outcomes"],
            "target_refs": refs,
            "instruction": "Only the signature rules.",
        }),
        _finish_turn("Drafted the checklist."),
    )
    fake.overrides["agent:skill"] = _answer(str(document["id"]))

    run = wait_run(ws, _start_loop(ws, "draft a checklist from the policy")["id"], timeout=90)

    assert run["status"] == "completed", run.get("summary_markdown")
    (filed,) = ws.reload().files
    assert filed["skill"]["name"] == skill["name"]
    # The auditor's words reached the skill's one model call.
    (call,) = [call for call in fake.calls if call["tag"] == "agent:skill"]
    assert "Only the signature rules." in str(call["messages"])
    assert set(filed["provenance"]["derived_from"]) == set(refs)
