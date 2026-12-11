"""Framework chunk 4d, first slice: the requirement register.

One form for every list of requirements an engagement answers — requirements
on the left, the auditor's columns on the right — stored as a native file and
read by everything downstream as a source of criteria.
"""

from __future__ import annotations

import io

import polars as pl
import pytest

from app import (
    artifact_hashes,
    criteria,
    data_tests,
    engagement_files,
    findings,
    rcm_execution,
    requirement_registers as registers,
    workspaces,
)
from app.agent import artifact_index

from test_criteria import _linked_test

POLICY = [
    {"id": "4.1", "requirement": "Payments above 4,000 need two approvers.", "section": "Payments"},
    {"id": "4.2", "requirement": "Vendors are re-screened every year.", "section": "Vendors",
     "timing": "annually"},
    {"id": "4.3", "requirement": "Petty cash is counted daily.", "section": "Cash"},
]


def _register(ws, **kwargs):
    return registers.create(ws, title="Treasury policy", items=POLICY, **kwargs)


def test_a_register_is_a_native_file_that_survives_a_reload(workspace_with_data):
    ws = workspace_with_data
    record = _register(ws, description="Board-approved, 2026")

    reloaded = workspaces.load_workspace(ws.id)
    (stored,) = registers.registers(reloaded)
    assert stored["id"] == record["id"] and stored["path"] == "Files/Requirement registers/Treasury policy.json"
    assert [item["id"] for item in registers.items(stored)] == ["4.1", "4.2", "4.3"]
    assert registers.items(stored)[1]["timing"] == "annually"
    # A blank register is answered by one Response column until the auditor adds more.
    assert [(c["id"], c["type"], c["scale"]) for c in registers.columns(stored)] == [
        ("response", "result", "response"),
    ]
    assert (ws.root / stored["path"]).is_file()
    assert engagement_files.file_of("requirement_register", record["id"]) == (
        f"requirement_register.{record['id']}", "requirement_register", record["id"],
    )


def test_items_are_numbered_when_the_given_ids_cannot_identify_them(workspace_with_data):
    record = registers.create(
        workspace_with_data, title="Duplicated ids",
        items=[{"id": "1", "requirement": "A"}, {"id": "1", "requirement": "B"}],
    )
    assert [item["id"] for item in registers.items(record)] == ["R-1", "R-2"]
    with pytest.raises(workspaces.WorkspaceError, match="needs its text"):
        registers.create(workspace_with_data, title="Empty", items=[{"id": "x"}])


def test_columns_are_added_and_cells_answer_on_their_scale(workspace_with_data):
    ws = workspace_with_data
    record = _register(ws)
    rid = record["id"]
    walk = registers.add_column(ws, rid, {"title": "Walkthrough", "type": "result", "scale": "response"})
    design = registers.add_column(ws, rid, {"title": "Design coverage", "type": "result", "scale": "coverage"})
    comment = registers.add_column(ws, rid, {"title": "Comment", "type": "text"})
    assert walk["id"] == "walkthrough" and design["id"] == "design_coverage"

    cell = registers.set_cell(ws, rid, "4.1", "walkthrough", {"value": "Partially compliant", "note": "One approver on 3 of 25"})
    assert cell["value"] == "partly" and cell["state"] == "partly_met" and cell["by"] == "auditor"
    registers.set_cell(ws, rid, "4.1", "design_coverage", {"value": "covered"})
    registers.set_cell(ws, rid, "4.1", "comment", {"value": "Sampled 25"})
    # Keys left out keep what the cell held.
    kept = registers.set_cell(ws, rid, "4.1", "walkthrough", {"support": ["document:DOC-1"]})
    assert kept["value"] == "partly" and kept["note"] == "One approver on 3 of 25"
    with pytest.raises(workspaces.WorkspaceError, match="not a value of column 'Walkthrough'"):
        registers.set_cell(ws, rid, "4.2", "walkthrough", {"value": "maybe"})
    # Clearing every part of a cell removes it.
    assert registers.set_cell(ws, rid, "4.1", "comment", {"value": ""}) is None

    item = registers.get_item(registers.get(ws, rid), "4.1")
    assert set(item["cells"]) == {"walkthrough", "design_coverage"}
    # The worst answered result column is the answer.
    assert registers.answer_state(item) == "partly_met" and registers.answer_label(item) == "partly"

    registers.remove_column(ws, rid, "walkthrough")
    assert set(registers.get_item(registers.get(ws, rid), "4.1")["cells"]) == {"design_coverage"}
    assert comment["type"] == "text" and comment["scale"] is None and design["scale"] == "coverage"


def test_a_model_reads_a_register_gaps_first_with_counts(workspace_with_data):
    """The whole record cut at a character count showed column definitions and
    no verdicts; the view states the counts and puts the gaps first."""

    from app.agent.action_tools import ActionToolSession

    ws = workspace_with_data
    rid = registers.create(ws, title="Treasury policy", items=[
        *POLICY,
        {"id": "4.4", "requirement": "Cheques are signed by two officers.", "section": "Cash"},
    ])["id"]
    registers.add_column(ws, rid, {"title": "Design coverage", "type": "result", "scale": "coverage"})
    registers.set_cell(ws, rid, "4.1", "design_coverage", {"value": "covered"})
    registers.set_cell(ws, rid, "4.2", "design_coverage", {"value": "partly covered", "note": "No yearly cycle stated."})
    registers.set_cell(ws, rid, "4.3", "design_coverage", {"value": "not found", "note": "Silent on petty cash."})

    record = ActionToolSession(ws, [], include_operations=False).dispatch(
        "get_artifact", {"ref": f"requirement_register:{rid}"}
    )["record"]

    column = next(item for item in record["columns"] if item["id"] == "design_coverage")
    assert column["counts"] == {"covered": 1, "partly_covered": 1, "not_found": 1}
    assert column["unanswered"] == 1
    assert [item["id"] for item in record["items"]] == ["4.3", "4.2", "4.1", "4.4"]
    assert record["items"][0]["cells"]["design_coverage"] == {
        "value": "not_found", "why": "Silent on petty cash.", "by": "auditor",
    }
    assert record["items"][0]["ref"] == f"requirement:{rid}/4.3"

    # Narrowed to one value, written as a person would, and paged.
    narrowed = registers.model_view(
        registers.get(ws, rid), column="design_coverage", value="Partly covered",
    )
    assert [item["id"] for item in narrowed["items"]] == ["4.2"]
    paged = registers.model_view(registers.get(ws, rid), budget=1)
    assert paged["items_shown"] == 1 and paged["items_withheld"] == 3
    assert paged["next_offset"] == 1
    assert registers.model_view(registers.get(ws, rid), offset=3)["items"][0]["id"] == "4.4"
    with pytest.raises(workspaces.WorkspaceError, match="Its columns: .*design_coverage"):
        registers.model_view(registers.get(ws, rid), column="coverage")


def test_a_gap_assessment_reason_is_read_from_where_it_is_written():
    """The assessment writes its reason into ``detail``; reading only the note
    gave the matrix's drafting (planning_summary) no gap text at all."""

    assessed = {"value": "partly_covered", "state": "partly_met", "by": "model",
                "detail": {"gap": "No deadline stated.", "rationale": "Mostly covered."}}
    assert registers.cell_reason(assessed) == "No deadline stated."
    assert registers.cell_reason({**assessed, "note": "Auditor: see 4.2"}) == "Auditor: see 4.2"
    covered = {"value": "covered", "detail": {"gap": "", "rationale": "Stated in 5.3."}}
    assert registers.cell_reason(covered) == "Stated in 5.3."
    assert registers.cell_reason(covered, gaps_only=True) == ""


@pytest.mark.parametrize(
    ("states", "answer"),
    [
        ([], None),
        (["met", "not_applicable"], "met"),
        (["not_applicable", "not_applicable"], "not_applicable"),
        (["met", "partly_met"], "partly_met"),
        (["partly_met", "not_met", "met"], "not_met"),
    ],
)
def test_an_answer_is_the_worst_answered_cell_and_na_only_when_all_are(states, answer):
    item = {"cells": {f"c{index}": {"value": "x", "state": state} for index, state in enumerate(states)}}
    assert registers.answer_state(item) == answer


def test_each_requirement_is_a_criterion(workspace_with_data):
    ws = workspace_with_data
    record = _register(ws)
    rid = record["id"]

    by_ref = criteria.by_ref(ws, kinds=("requirement",))
    assert set(by_ref) == {f"requirement:{rid}/4.1", f"requirement:{rid}/4.2", f"requirement:{rid}/4.3"}
    item = by_ref[f"requirement:{rid}/4.2"]
    assert item.criterion == "Vendors are re-screened every year."
    assert item.file_id == f"requirement_register.{rid}" and item.group == "Vendors"
    assert item.result.state == "no_conclusion"
    assert criteria.parse(item.ref) == ("requirement", f"{rid}/4.2")
    assert criteria.label(item.ref) == f"Requirement '{rid}/4.2'"

    registers.set_cell(ws, rid, "4.2", "response", {"value": "no"})
    answered = criteria.resolve(ws, f"requirement:{rid}/4.2")
    assert answered.result.state == "not_met" and answered.result.label == "no"

    # A finding can cite a requirement; a reference to nothing cannot be saved.
    finding = findings.add(ws, {
        "title": "Vendors not re-screened", "criteria_refs": [f"requirement:{rid}/4.2"],
    })
    assert finding["criteria_refs"] == [f"requirement:{rid}/4.2"] and finding["rcm_refs"] == []


def test_tests_decide_a_requirement_only_until_someone_answers_it(workspace_with_data):
    ws = workspace_with_data
    record = _register(ws)
    rid = record["id"]
    test = _linked_test(ws, f"requirement:{rid}/4.1", title="Two approvers")
    assert test["criterion_ref"] == f"requirement:{rid}/4.1" and test["rcm_id"] is None
    data_tests.run_all(ws)

    rolled = rcm_execution.rollup(ws)
    (entry,) = [row for row in rolled["rows"] if row["criterion_ref"] == f"requirement:{rid}/4.1"]
    assert entry["rcm_id"] is None and entry["source"] == "tests" and entry["tests"] == 1
    reloaded = workspaces.load_workspace(ws.id)
    stored = registers.get_item(registers.get(reloaded, rid), "4.1")
    assert stored["execution_rollup"]["tests"] == 1 and stored["execution_rollup"]["exceptions"] > 0
    from_tests = criteria.resolve(reloaded, f"requirement:{rid}/4.1").result
    assert from_tests.state == stored["execution_rollup"]["tests_state"] and from_tests.procedures == 1
    # An untested requirement carries no roll-up: the import is not rewritten.
    assert "execution_rollup" not in registers.get_item(registers.get(reloaded, rid), "4.2")

    raised = next(item for item in reloaded.observations if item["test_id"] == test["id"])
    assert raised["criterion_ref"] == f"requirement:{rid}/4.1"

    # The auditor's answer wins over the tests.
    registers.set_cell(reloaded, rid, "4.1", "response", {"value": "yes"})
    answered = criteria.resolve(reloaded, f"requirement:{rid}/4.1").result
    assert answered.state == "met" and answered.procedures == 1

    # A tested requirement cannot be removed from under its test.
    with pytest.raises(workspaces.WorkspaceError, match="unlink those tests first"):
        registers.remove_item(reloaded, rid, "4.1")
    with pytest.raises(workspaces.WorkspaceError, match="unlink those tests first"):
        registers.delete(reloaded, rid)
    registers.remove_item(reloaded, rid, "4.3")
    assert [item["id"] for item in registers.items(registers.get(reloaded, rid))] == ["4.1", "4.2"]


def test_the_roll_up_hash_ignores_derived_state_but_not_answers(workspace_with_data):
    ws = workspace_with_data
    record = _register(ws)
    rid = record["id"]
    ref = f"requirement_register:{rid}"

    def digest():
        return artifact_hashes.parent_hashes(ws, [ref])[ref]

    before = digest()
    registers.get_item(registers.get(ws, rid), "4.1")["execution_rollup"] = {"tests": 1}
    assert digest() == before
    registers.set_cell(ws, rid, "4.1", "response", {"value": "yes"})
    assert digest() != before


def test_the_index_lists_a_register_as_a_file(workspace_with_data):
    ws = workspace_with_data
    record = _register(ws)
    registers.set_cell(ws, record["id"], "4.1", "response", {"value": "yes"})
    entries = artifact_index.build(ws)["entries"]
    (entry,) = [value for value in entries if value["kind"] == "requirement_register"]
    assert entry["id"] == record["id"] and entry["status"] == "1 of 3 answered"
    assert any(
        value["kind"] == "file" and value["id"] == f"requirement_register.{record['id']}"
        for value in entries
    )


def _workbook(frame: pl.DataFrame) -> bytes:
    buffer = io.BytesIO()
    frame.write_excel(buffer)
    return buffer.getvalue()


def test_a_workbook_imports_requirements_and_answer_columns(workspace_with_data):
    ws = workspace_with_data
    frame = pl.DataFrame({
        "Ref": ["A1", "A2", "A3"],
        "Obligation": ["Keep a register of gifts.", "Report breaches within 72 hours.", "Train staff yearly."],
        "Chapter": ["Ethics", "Incidents", "People"],
        "Compliant?": ["Yes", "Partial", ""],
        "Compliant? — note": ["", "Two late reports", ""],
        "Design": ["covered", "not found", "partly covered"],
        "Reviewer": ["SA", "SA", "MK"],
    })
    record = registers.import_workbook(ws, _workbook(frame), "Gifts and incidents.xlsx")

    assert record["title"] == "Gifts and incidents"
    assert record["source"] == {"kind": "workbook", "filename": "Gifts and incidents.xlsx"}
    assert [(c["title"], c["type"], c["scale"]) for c in registers.columns(record)] == [
        ("Compliant?", "result", "response"),
        ("Design", "result", "coverage"),
        ("Reviewer", "text", None),
    ]
    first, second, third = registers.items(record)
    assert (first["id"], first["section"]) == ("A1", "Ethics")
    assert second["requirement"] == "Report breaches within 72 hours."
    assert second["cells"]["compliant"] == {**second["cells"]["compliant"], "value": "partly", "note": "Two late reports"}
    assert second["cells"]["design"]["state"] == "not_met"
    assert "compliant" not in third["cells"] and third["cells"]["reviewer"]["value"] == "MK"

    # Exported, the register reads back as the same register.
    again = registers.import_workbook(ws, registers.export_workbook(record), "round trip.xlsx")
    assert [registers.answer_state(item) for item in registers.items(again)] == [
        registers.answer_state(item) for item in registers.items(record)
    ]
    assert [item["id"] for item in registers.items(again)] == ["A1", "A2", "A3"]
    assert registers.get_item(again, "A2")["cells"]["compliant"]["note"] == "Two late reports"


def test_a_csv_without_named_headers_takes_its_longest_text_as_the_requirement(workspace_with_data):
    data = b"Clause,Wording,Done\n1,The board meets at least quarterly.,yes\n2,Minutes are signed.,no\n"
    record = registers.import_workbook(workspace_with_data, data, "board.csv")
    assert [item["requirement"] for item in registers.items(record)] == [
        "The board meets at least quarterly.", "Minutes are signed.",
    ]
    assert [item["citation"] for item in registers.items(record)] == ["1", "2"]
    with pytest.raises(workspaces.WorkspaceError, match=r"\.xlsx, \.csv or \.tsv"):
        registers.import_workbook(workspace_with_data, b"x", "notes.pdf")


def test_the_api_creates_answers_and_exports_a_register(workspace_with_data):
    from fastapi.testclient import TestClient

    from app.main import create_app

    ws = workspace_with_data
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}/registers"

    created = client.post(base, json={"title": "Treasury policy", "items": POLICY}).json()
    rid = created["id"]
    assert created["items"] == 3 and created["content"]["items"][0]["ref"] == f"requirement:{rid}/4.1"
    assert [value["value"] for value in created["scales"]["coverage"]] == [
        "covered", "partly_covered", "not_found", "n/a",
    ]

    client.post(f"{base}/{rid}/columns", json={"title": "Comment", "type": "text"})
    # Only a gap assessment makes a column it fills; a client cannot claim one.
    claimed = client.post(f"{base}/{rid}/columns", json={
        "title": "Coverage", "type": "result", "scale": "coverage",
        "assessment": {"kind": "gap", "target_document_ids": ["DOC-1"]},
    }).json()
    assert [column.get("assessment") for column in claimed["content"]["columns"]] == [None, None, None]
    assert claimed["assessments"] == {}
    answered = client.put(f"{base}/{rid}/items/4.2/cells/response", json={"value": "No"}).json()
    item = answered["content"]["items"][1]
    assert item["cells"]["response"]["value"] == "no"
    assert item["result"] == {**item["result"], "state": "not_met", "source": "answers"}
    bad = client.put(f"{base}/{rid}/items/4.2/cells/response", json={"value": "perhaps"})
    assert bad.status_code == 400

    added = client.post(f"{base}/{rid}/items", json={"requirement": "Bank accounts are reconciled monthly."}).json()
    assert added["content"]["items"][-1]["id"] == "R-4"
    assert [value["id"] for value in client.get(base).json()["items"]] == [rid]

    exported = client.get(f"{base}/{rid}/export")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("application/vnd.openxmlformats")
    imported = client.post(
        f"{base}/import", files={"file": ("copy.xlsx", exported.content)}, data={"title": "Copy"},
    ).json()
    assert imported["title"] == "Copy" and imported["items"] == 4
    assert client.delete(f"{base}/{imported['id']}").json() == {"deleted": imported["id"]}
    assert client.get(f"{base}/{imported['id']}").status_code == 400
