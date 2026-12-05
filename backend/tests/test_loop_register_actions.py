"""Framework step 6b: the steering loop writes registers and matrices.

Every write goes through ``run_action`` — the same ledger, precondition,
receipt and undo as any registered action — and is stamped as the run's, not
as a person's. The loop answers a register's own columns, never a cell the
auditor answered and never the column a gap assessment fills.
"""

from __future__ import annotations

import re

from app import criteria, rcm_files, requirement_registers as registers
from app.agent import loop_tools

from test_agent_actions import _configured_loop, _finish_turn, _loop_action_turn, _start_loop
from test_requirement_registers import POLICY
from conftest import wait_run


def _drive(monkeypatch, ws, *turns, text="do it") -> dict:
    _configured_loop(monkeypatch, *turns, _finish_turn("Done."))
    return wait_run(ws, _start_loop(ws, text)["id"])


def _action(name: str, args: dict, target: dict | None = None) -> dict:
    payload = {"action_type": name, "args": args}
    if target is not None:
        payload["target"] = target
    return _loop_action_turn("run_action", payload)


def _register_target(register_id: str) -> dict:
    return {"kind": "requirement_register", "id": register_id}


def _by_run(record: dict, run: dict) -> bool:
    stamp = record.get("provenance") or {}
    edits = [stamp.get("produced_by") or {}, *(stamp.get("edited_by") or [])] if isinstance(
        stamp.get("edited_by"), list
    ) else [stamp.get("produced_by") or {}, stamp.get("edited_by") or {}]
    return any(entry.get("by") == "agent" and entry.get("run_id") == run["id"] for entry in edits)


def test_every_new_action_is_offered_through_run_action():
    offered = loop_tools.callable_action_names()
    new = {
        "create_requirement_register", "add_requirement_items", "edit_requirement_item",
        "remove_requirement_item", "add_register_column", "set_register_cell",
        "create_rcm_matrix", "edit_rcm_matrix", "move_rcm_rows", "set_criteria_sources",
    }
    assert new <= offered
    # Through describe_action and run_action, not as top-level tools.
    top_level = {schema["function"]["name"] for schema in loop_tools.tool_schemas()}
    assert not new & top_level


def test_the_loop_creates_a_register_and_fills_it(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    run = _drive(
        monkeypatch, ws,
        _action("create_requirement_register", {
            "title": "Payments checklist", "items": POLICY[:2],
        }),
        text="make a checklist from the payments policy",
    )

    assert run["status"] == "completed", run.get("summary_markdown")
    (created,) = run["actions"]
    assert created["status"] == "succeeded", created.get("error")
    (record,) = registers.registers(ws.reload())
    assert record["title"] == "Payments checklist"
    assert [item["id"] for item in registers.items(record)] == ["4.1", "4.2"]
    assert f"requirement_register:{record['id']}" in created["receipt"]["result_refs"]
    # The agent made it; no person did.
    produced = record["provenance"]["produced_by"]
    assert produced == {"by": "agent", "run_id": run["id"], "action": "create_requirement_register"}


def test_a_register_column_may_be_named_by_its_title(monkeypatch, workspace_with_data):
    """The 6d spike's register crashed on a column given as a plain title."""

    ws = workspace_with_data
    run = _drive(
        monkeypatch, ws,
        _action("create_requirement_register", {
            "title": "Claims policy", "items": POLICY[:1],
            "columns": ["Response", {"title": "Tested by", "type": "text"}],
        }),
    )

    assert run["status"] == "completed", run.get("summary_markdown")
    (created,) = run["actions"]
    assert created["status"] == "succeeded", created.get("error")
    (record,) = registers.registers(ws.reload())
    titles = [column["title"] for column in registers.columns(record)]
    assert titles[-2:] == ["Response", "Tested by"]


def test_the_loop_adds_edits_and_removes_requirements(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    target = _register_target(register["id"])
    run = _drive(
        monkeypatch, ws,
        _action("add_requirement_items", {"items": [
            {"id": "4.4", "requirement": "Bank reconciliations are reviewed monthly."},
            {"id": "4.5", "requirement": "Signatories are reviewed yearly.", "timing": "annually"},
        ]}, target),
        _action("edit_requirement_item", {"item_id": "4.1", "changes": {"threshold": "4,000"}}, target),
        _action("remove_requirement_item", {"item_id": "4.3"}, target),
    )

    assert run["status"] == "completed", run.get("summary_markdown")
    assert [action["status"] for action in run["actions"]] == ["succeeded"] * 3, [
        action.get("error") for action in run["actions"]
    ]
    record = registers.get(ws.reload(), register["id"])
    assert [item["id"] for item in registers.items(record)] == ["4.1", "4.2", "4.4", "4.5"]
    assert registers.get_item(record, "4.1")["threshold"] == "4,000"
    added = run["actions"][0]["receipt"]
    assert registers.ref(register["id"], "4.4") in added["result_refs"]
    # The person's authorship survives; the edits are the run's.
    stamp = record["provenance"]
    assert stamp["produced_by"]["by"] == "person"
    assert _by_run(record, run)


def test_adding_requirements_is_all_or_nothing(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    run = _drive(
        monkeypatch, ws,
        _action("add_requirement_items", {"items": [
            {"id": "4.4", "requirement": "Bank reconciliations are reviewed monthly."},
            {"id": "4.1", "requirement": "A duplicate id."},
        ]}, _register_target(register["id"])),
    )

    (action,) = run["actions"]
    assert action["status"] == "failed"
    record = registers.get(ws.reload(), register["id"])
    assert [item["id"] for item in registers.items(record)] == ["4.1", "4.2", "4.3"]


def test_an_unknown_requirement_field_is_refused(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    run = _drive(
        monkeypatch, ws,
        _action("edit_requirement_item", {"item_id": "4.1", "changes": {"owner": "CFO"}},
                _register_target(register["id"])),
    )

    (action,) = run["actions"]
    assert action["status"] == "failed"
    assert "requirement" in action["error"] and "evidence_expected" in action["error"]


def test_the_loop_answers_a_column_but_never_the_auditors_cells(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    target = _register_target(register["id"])
    (response,) = registers.columns(register)
    registers.set_cell(ws, register["id"], "4.2", response["id"], {"value": "no"}, by="auditor")
    run = _drive(
        monkeypatch, ws,
        _action("add_register_column", {"title": "Evidence seen", "type": "text"}, target),
        # By title, as the page shows it.
        _action("set_register_cell", {
            "item_id": "4.1", "column": response["title"], "value": "yes",
            "note": "Two approvers on every sampled payment.",
        }, target),
        _action("set_register_cell", {"item_id": "4.2", "column": response["id"], "value": "yes"}, target),
        _action("set_register_cell", {"item_id": "4.1", "column": "Owner", "value": "x"}, target),
    )

    statuses = [action["status"] for action in run["actions"]]
    assert statuses == ["succeeded", "succeeded", "failed", "failed"], [
        action.get("error") for action in run["actions"]
    ]
    refused, missing = run["actions"][2:]
    assert "auditor answered" in refused["error"]
    assert "has no column 'Owner'" in missing["error"]
    record = registers.get(ws.reload(), register["id"])
    assert [column["title"] for column in registers.columns(record)][-1] == "Evidence seen"
    answered = registers.get_item(record, "4.1")["cells"][response["id"]]
    assert answered["value"] == "yes" and answered["by"] == "model"
    assert answered["note"] == "Two approvers on every sampled payment."
    kept = registers.get_item(record, "4.2")["cells"][response["id"]]
    assert kept["value"] == "no" and kept["by"] == "auditor"


def test_a_gap_assessment_column_is_left_to_the_assessment(monkeypatch, workspace_with_data):
    from app import documents

    ws = workspace_with_data
    document = documents.add_document(ws, "payments.txt", b"Payments need two approvers.")
    ws = ws.reload()
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    gap = registers.gap_column(ws, register["id"], [str(document["id"])])
    run = _drive(
        monkeypatch, ws,
        _action("set_register_cell", {"item_id": "4.1", "column": gap["id"], "value": "covered"},
                _register_target(register["id"])),
    )

    (action,) = run["actions"]
    assert action["status"] == "failed"
    assert "documents.requirements_mapped" in action["error"]


def test_a_register_edit_is_undone(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    before = registers.items(registers.get(ws, register["id"]))
    calls = {"count": 0}

    def script(seen: str) -> dict:
        calls["count"] += 1
        if calls["count"] == 1:
            return _action("edit_requirement_item", {
                "item_id": "4.1", "changes": {"requirement": "Payments need one approver."},
            }, _register_target(register["id"]))
        if calls["count"] == 2:
            action_id = re.search(r'"action_id":\s*"([^"]+)"', seen).group(1)
            return _action("undo_action", {"action_id": action_id})
        return _finish_turn("Changed it and put it back.")

    fake = _configured_loop(monkeypatch)
    fake.overrides["agent:loop"] = script
    run = wait_run(ws, _start_loop(ws, "reword 4.1, then undo it")["id"])

    assert [action["status"] for action in run["actions"]] == ["succeeded", "succeeded"], [
        action.get("error") for action in run["actions"]
    ]
    restored = registers.items(registers.get(ws.reload(), register["id"]))
    assert restored == before


def test_the_loop_creates_a_drafted_matrix_and_moves_rows_into_it(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    table = ws.tables[0]["name"]
    kept = ws.add_rcm({"process": "Pay", "risk": "Unapproved payments", "control": "Two approvers"})
    moving = ws.add_rcm({"process": "Payroll", "risk": "Ghost employees", "control": "HR check"})
    run = _drive(
        monkeypatch, ws,
        _action("create_rcm_matrix", {
            "title": "Payroll", "description": "Payroll joiners and leavers",
            "drafted": True, "scope": {"tables": [table]},
        }),
        text="start a payroll matrix",
    )

    assert run["status"] == "completed", run.get("summary_markdown")
    (created,) = run["actions"]
    assert created["status"] == "succeeded", created.get("error")
    ws = ws.reload()
    (matrix,) = rcm_files.records(ws)
    assert created["receipt"]["result"]["id"] == matrix["id"]
    assert f"file:{rcm_files.file_id(matrix['id'])}" in created["receipt"]["result_refs"]
    assert rcm_files.is_drafted(ws, matrix["id"])
    assert rcm_files.scope(ws, matrix["id"])["tables"] == [table]
    assert matrix["provenance"]["produced_by"]["by"] == "agent"

    run = _drive(
        monkeypatch, ws,
        _action("move_rcm_rows", {"row_ids": [moving["id"]], "matrix": matrix["id"]}),
        _action("edit_rcm_matrix", {"matrix": matrix["id"], "title": "Payroll and HR"}),
        _action("create_rcm_row", {
            "process": "Payroll", "risk": "Unauthorised rate changes",
            "control": "Rate changes approved", "file_id": matrix["id"],
        }),
        text="move the payroll row there",
    )

    assert [action["status"] for action in run["actions"]] == ["succeeded"] * 3, [
        action.get("error") for action in run["actions"]
    ]
    ws = ws.reload()
    held = {row["id"] for row in rcm_files.rows(ws, matrix["id"])}
    assert moving["id"] in held and kept["id"] not in held and len(held) == 2
    moved = next(row for row in ws.rcm if row["id"] == moving["id"])
    assert _by_run(moved, run)
    assert rcm_files.title_of(ws, matrix["id"]) == "Payroll and HR"


def test_the_default_matrix_is_not_edited_by_the_loop(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    run = _drive(
        monkeypatch, ws,
        _action("edit_rcm_matrix", {"matrix": rcm_files.DEFAULT, "title": "Renamed"}),
    )

    (action,) = run["actions"]
    assert action["status"] == "failed"
    assert "planning page" in action["error"]


def test_the_loop_declares_the_criteria_sources(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Treasury policy", items=POLICY)
    file_id = f"{registers.KIND}.{register['id']}"
    run = _drive(
        monkeypatch, ws,
        _action("set_criteria_sources", {"sources": [file_id]}),
        _action("set_criteria_sources", {"sources": ["requirement_register.REG-nope"]}),
    )

    declared, refused = run["actions"]
    assert declared["status"] == "succeeded", declared.get("error")
    assert declared["receipt"]["result"] == {"sources": [file_id], "declared": True}
    assert f"file:{file_id}" in declared["receipt"]["result_refs"]
    assert refused["status"] == "failed"
    assert criteria.sources_payload(ws.reload())["sources"] == [file_id]
