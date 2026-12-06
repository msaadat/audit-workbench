"""Framework 1c: what the remaining executors and computations stamp.

A pipeline executor stamps from its request. A deterministic computation —
the roll-up's observations, a working paper, the report, an evidence request,
a Data Test run — is reached both by a run's unit and by a person's request,
so it stamps whoever is acting: the unit the scheduler marked
(``artifact_provenance.acting``), else the person.
"""

from __future__ import annotations

import polars as pl

from app import artifact_provenance, data_tests, llm, rcm_execution, report, workspaces
from app.agent import runner
from conftest import FakeAgentLLM, wait_run
from test_workflow_v2 import FINDING_DRAFT


def _block(record: dict) -> dict:
    block = record.get("provenance")
    assert isinstance(block, dict) and block.get("schema") == artifact_provenance.STAMP_SCHEMA, record
    return block


def test_computed_names_the_acting_unit_else_the_person(workspace_with_data):
    ws = workspace_with_data
    table = ws.table_names()[0]

    by_person = artifact_provenance.computed(ws, computation="report", derived_from=[f"table:{table}"])
    assert by_person["produced_by"]["by"] == "person"
    assert by_person["produced_by"]["computation"] == "report"
    assert set(by_person["derived_from"]) == {f"table:{table}"}

    with artifact_provenance.acting(run_id="run_1", capability="report.working_draft", unit_id="report"):
        assert artifact_provenance.acting_unit() == {
            "run_id": "run_1", "capability": "report.working_draft", "unit_id": "report",
        }
        by_run = artifact_provenance.computed(
            ws, computation="report", derived_from=[f"table:{table}", "bogus:kind"]
        )
    assert artifact_provenance.acting_unit() is None
    assert by_run["produced_by"] == {
        "by": "agent", "run_id": "run_1", "capability": "report.working_draft",
        "unit_id": "report", "computation": "report",
    }
    # A ref no projection supports is left out rather than stamped with nothing.
    assert set(by_run["derived_from"]) == {f"table:{table}"}


def test_edited_records_the_acting_unit_else_the_person():
    record = {"provenance": artifact_provenance.authored_by_person(user_id="u1")}
    person = artifact_provenance.edited(record)
    assert person["edited_by"]["by"] == "person"
    with artifact_provenance.acting(run_id="run_2", capability="c", unit_id="u"):
        run = artifact_provenance.edited(record)
    assert run["edited_by"]["by"] == "agent" and run["edited_by"]["run_id"] == "run_2"
    # The original author stays the producer.
    assert run["produced_by"]["by"] == "person"


def test_a_full_audit_stamps_what_its_computations_commit(monkeypatch):
    ws = workspaces.create_workspace("Stamping")
    ws.add_table(
        "transactions.csv",
        pl.DataFrame({"invoice": [1, 1, 2], "amount": [10.0, 10.0, 20.0]}).write_csv().encode(),
    )
    fake = FakeAgentLLM(
        {
            "agent:apm": {
                "apm_markdown": (
                    "# Audit Planning Memorandum\n\n"
                    "## Engagement\nAccounts payable.\n\n"
                    "## Introduction and background\nPayment processing.\n\n"
                    "## Process flow and understanding\nInvoices are approved and paid.\n\n"
                    "## Prior audit findings\nNo information available.\n\n"
                    "## Data analytics performed\nNo data analysis has been performed.\n\n"
                    "## Fraud risk and management override\nManagement override is presumed.\n\n"
                    "## Key risks and planned response\nTest duplicate invoices.\n\n"
                    "## Planning assumptions and matters reported\n- None."
                )
            },
            "agent:rcm": {
                "rows": [
                    {
                        "operation": "create",
                        "process": "Accounts payable",
                        "risk": "Duplicate invoices may be paid",
                        "risk_rating": "high",
                        "control_attributes": [
                            {
                                "key": "duplicate_invoice_prevention",
                                "assertion": "Operational",
                                "requirement": "Duplicate invoice validation operates before payment.",
                                "evidence_kind": "manual_inspection",
                            }
                        ],
                        "control": "Duplicate invoice validation",
                        "control_type": "preventive",
                    }
                ]
            },
            "agent:test_generate": {
                "tests": [
                    {
                        "source": "data",
                        "title": "Test duplicate invoices",
                        "objective": "Determine whether invoice identifiers repeat",
                        "steps": [
                            {
                                "label": "Identify duplicates",
                                "instruction": "Identify repeated invoice identifiers.",
                                "table_refs": ["transactions"],
                                "population": "transactions",
                                "code": "result = transactions.filter(transactions['invoice'].is_duplicated())",
                            }
                        ],
                    }
                ]
            },
            "agent:finding": {"finding": FINDING_DRAFT},
        }
    )
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "backend": "fake", "provider": "fake", "model": "fake"},
    )

    started = runner.start_command_run(
        ws,
        "auto",
        {"source": "goal_template", "text": "Do the full audit", "goal_template": "full_audit_working_draft"},
    )
    completed = wait_run(ws, started["id"])
    assert completed["status"] == "completed"
    current = workspaces.load_workspace(ws.id)

    def by_this_run(block: dict, computation: str) -> None:
        produced = block["produced_by"]
        assert produced["by"] == "agent", block
        assert produced["run_id"] == started["id"]
        assert produced["capability"] and produced["unit_id"]
        assert produced["computation"] == computation

    # The roll-up's observation, from the test that raised it.
    (observation,) = current.observations
    obs_block = _block(observation)
    by_this_run(obs_block, "rollup")
    test = current.data_tests[0]
    assert set(obs_block["derived_from"]) == {f"datatest:{test['id']}"}
    assert artifact_provenance.provenance("observation", observation)["source"] == "stamped"

    # The Data Test run, from the frames it read — not the test, whose
    # projection carries the run.
    run_block = _block(test["last_run"])
    by_this_run(run_block, "data_test_run")
    assert set(run_block["derived_from"]) == {"table:transactions"}

    # The report, from the memorandum and the findings it carries.
    report_block = _block(current.report)
    by_this_run(report_block, "report")
    (finding,) = [item for item in current.findings if not item.get("consolidation")]
    assert {"planning:apm", f"finding:{finding['id']}"} <= set(report_block["derived_from"])

    # A working paper, from its row.
    row = current.rcm[0]
    paper = rcm_execution_paper(current, row["id"])
    paper_block = _block(paper)
    by_this_run(paper_block, "working_paper")
    assert set(paper_block["derived_from"]) == {f"rcm:{row['id']}"}

    # A person's roll-up that changes nothing leaves the run's stamp alone.
    rcm_execution.rollup(current)
    reread = workspaces.load_workspace(ws.id)
    (again,) = reread.observations
    assert again["provenance"] == observation["provenance"]

    # A person regenerating the report stamps it as theirs.
    report.generate(reread, use_model=False)
    regenerated = workspaces.load_workspace(ws.id).report
    assert _block(regenerated)["produced_by"]["by"] == "person"
    assert _block(regenerated)["produced_by"]["computation"] == "report"


def test_a_persons_data_test_run_is_stamped_as_theirs(workspace_with_data):
    ws = workspace_with_data
    table = ws.table_names()[0]
    row = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments", "control": "Check"})
    created = data_tests.create(
        ws,
        {
            "title": "Duplicate invoice numbers",
            "objective": "Identify repeated invoice numbers.",
            "criteria": "Invoice identifiers must be unique.",
            "steps": [{"label": "Analyze the full population.", "instruction": "Analyze the full population."}],
            "rcm_id": row["id"],
            "engine": "analytics",
            "table_refs": [table],
            "spec": {"test_id": "duplicates", "params": {"columns": ["invoice_no"]}},
        },
    )
    data_tests.run(ws, created["id"])
    item = next(item for item in workspaces.load_workspace(ws.id).data_tests if item["id"] == created["id"])
    block = _block(item["last_run"])
    assert block["produced_by"]["by"] == "person"
    assert block["produced_by"]["computation"] == "data_test_run"
    assert f"table:{table}" in block["derived_from"]


def rcm_execution_paper(workspace, rcm_id: str) -> dict:
    from app import working_papers

    paper = working_papers.stored_rcm_paper(workspace, rcm_id)
    assert paper is not None
    return paper
