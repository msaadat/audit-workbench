"""Make a file current (framework 4e): a request that names files.

The scheduler plans from the file back, and a file made outside the graph —
imported, or written by hand — meets its need however it was made: it is
neither redrafted nor walked through to what it would have been made from.
A declared criteria source keeps the producers of other criteria kinds out.
"""

from __future__ import annotations

import httpx2 as httpx
import pytest

from app import criteria, requirement_registers as registers, report, workspaces
from app.agent import file_graph, routing, store, workflow
from app.agent import capabilities as audit_capabilities
from app.main import create_app


def _imported_matrix() -> workspaces.Workspace:
    ws = workspaces.create_workspace("Imported matrix")
    ws.add_table("transactions.csv", b"invoice,amount\n1001,100\n1001,100\n1002,50\n")
    # Added directly, as a workbook import does: the row records no parents.
    ws.add_rcm(
        {
            "process": "Accounts payable",
            "risk": "Duplicate payments",
            "control": "Invoice duplicate check",
            "risk_rating": "high",
        }
    )
    return ws


def _materialize(ws, file_ids):
    plan = file_graph.plan(ws, file_ids)
    scope = {"target_refs": ["workspace:current"], **plan.context}
    return plan, workflow.materialize(
        audit_capabilities.REGISTRY, ws, list(plan.outcomes), scope
    )


def _scheduled(result) -> list[str]:
    return [stage["capability"] for stage in result.stages]


def test_a_named_file_resolves_to_the_outcomes_that_write_it():
    ws = _imported_matrix()

    assert file_graph.plan(ws, ["file:report.default"]).outcomes == ("report.working_draft",)
    assert file_graph.plan(ws, ["planning.apm"]).outcomes == ("planning.apm_ready",)
    assert file_graph.plan(ws, ["rcm.default"]).outcomes == ("planning.rcm_ready",)
    plan = file_graph.plan(ws, ["report.default", "table.transactions"])
    assert plan.context["current_files"] == ["report.default", "table.transactions"]
    assert plan.outcomes == ("report.working_draft",)
    assert "brought in" in plan.notes[0]
    with pytest.raises(workspaces.WorkspaceError):
        file_graph.plan(ws, ["nothing.here"])


def test_an_imported_matrix_is_kept_and_not_walked_through():
    ws = _imported_matrix()

    _, by_file = _materialize(ws, ["report.default"])
    plain = workflow.materialize(
        audit_capabilities.REGISTRY,
        ws,
        ["report.working_draft"],
        {"target_refs": ["workspace:current"]},
    )

    # Asked for by outcome, the drafted memorandum and cycle reschedule the
    # imported matrix, and its rows would be redrafted.
    assert "planning.rcm_ready" in _scheduled(plain)
    # Asked for by file, the matrix meets the need for criteria as it stands.
    assert "planning.rcm_ready" not in _scheduled(by_file)
    assert "planning.rcm_ready" in by_file.reused
    # What still is a need is scheduled: the tests the row lacks, and the
    # memorandum the report reads.
    assert {"tests.specified", "planning.apm_ready", "report.working_draft"} <= set(
        _scheduled(by_file)
    )


def test_a_current_imported_file_asked_for_runs_nothing():
    ws = _imported_matrix()

    _, result = _materialize(ws, ["rcm.default"])

    assert result.stages == []
    # Not walked into: what a drafted matrix would have been made from.
    assert result.resolved == ["planning.rcm_ready"]


def test_a_declared_checklist_engagement_never_drafts_a_matrix():
    ws = workspaces.create_workspace("Checklist engagement")
    ws.add_table("transactions.csv", b"invoice,amount\n1001,100\n")
    record = registers.create(
        ws, title="Policy checklist", items=[{"id": "1", "requirement": "Two approvers."}]
    )
    # Undeclared, nothing is excluded: the engagement may be part-way to a
    # matrix it has not drafted yet.
    assert file_graph.excluded_outcomes(ws) == frozenset()

    payload = criteria.set_sources(ws, [f"requirement_register.{record['id']}"])
    assert payload["declared"] is True
    assert [entry["used"] for entry in payload["files"]] == [False, True]

    plan, result = _materialize(ws, ["report.default"])

    assert {"planning.rcm_ready", "planning.cycle_ready", "tests.cycle_ruleset_approved"} <= set(
        plan.context["excluded_outcomes"]
    )
    scheduled = set(_scheduled(result))
    assert not scheduled & {"planning.rcm_ready", "planning.cycle_ready"}
    assert "report.working_draft" in scheduled
    assert {
        item["capability"] for item in result.reused_details if item.get("excluded")
    } >= {"planning.rcm_ready"}


def test_the_declaration_survives_a_reload_and_rejects_a_file_it_does_not_hold():
    ws = workspaces.create_workspace("Declared sources")
    record = registers.create(
        ws, title="Policy checklist", items=[{"id": "1", "requirement": "Two approvers."}]
    )
    source = f"requirement_register.{record['id']}"
    criteria.set_sources(ws, [source])

    reloaded = workspaces.load_workspace(ws.id)
    assert reloaded.criteria_sources == [source]
    assert criteria.sources(reloaded) == [source]
    with pytest.raises(workspaces.WorkspaceError):
        criteria.set_sources(reloaded, ["requirement_register.REG-NOPE"])
    # An empty declaration is the default again.
    assert criteria.set_sources(reloaded, [])["declared"] is False


def test_the_report_reads_only_the_declared_criteria():
    ws = _imported_matrix()
    record = registers.create(
        ws, title="Policy checklist", items=[{"id": "1", "requirement": "Two approvers."}]
    )
    index = report.rcm_execution.document_test_index(ws)

    source = f"requirement_register.{record['id']}"
    assert {item.file_id for item in report._Criteria(ws, index).items} == {
        "rcm.default",
        source,
    }
    criteria.set_sources(ws, [source])
    assert {item.file_id for item in report._Criteria(ws, index).items} == {source}


def test_a_run_carries_the_files_into_its_scope():
    ws = _imported_matrix()
    plan = file_graph.plan(ws, ["report.default"])
    run = store.new_command_run(ws, "auto", file_graph.command(plan), context=plan.context)

    _, scope = routing.resolution_scope(
        ws,
        run,
        {
            "workflow_definition": plan.workflow,
            "requested_outcomes": list(plan.outcomes),
            "target_refs": ["workspace:current"],
        },
    )

    assert scope["current_files"] == ["report.default"]


@pytest.mark.anyio
async def test_the_preview_route_says_what_would_run_and_what_is_kept():
    ws = _imported_matrix()
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            f"/api/workspaces/{ws.id}/engagement/current",
            params={"files": ["report.default"]},
        )
        sources = await client.get(f"/api/workspaces/{ws.id}/engagement/criteria-sources")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcomes"] == ["report.working_draft"]
    assert "planning.rcm_ready" in {item["capability"] for item in body["reused"]}
    assert "tests.specified" in {stage["capability"] for stage in body["stages"]}
    assert sources.json()["sources"] == ["rcm.default"]


def test_the_loop_plans_and_runs_by_file():
    from app.agent import loop_tools

    ws = _imported_matrix()
    parent = store.new_command_run(ws, "auto", {"source": "loop", "text": "Bring the report up to date"})
    started: list[tuple[dict, dict]] = []

    class _Loop:
        def __init__(self):
            self.ws = ws
            self.run = parent

        def save(self):
            store.save_run(ws, parent)

        def child_run(self, command, context):
            started.append((command, context))
            child = store.new_command_run(ws, "auto", command, context=context)
            child["status"] = "completed"
            store.save_run(ws, child)
            return child

    tools = loop_tools.LoopTools(_Loop())
    preview = tools.plan_outcomes({"files": ["report.default"]})
    assert preview["requested_outcomes"] == ["report.working_draft"]
    assert "planning.rcm_ready" in preview["reused"]

    with pytest.raises(loop_tools.ToolError):
        tools.plan_outcomes({"files": ["report.default"], "requested_outcomes": ["report.working_draft"]})
    with pytest.raises(loop_tools.ToolError):
        tools.run_outcomes({"files": ["table.transactions"]})

    tools.run_outcomes({"files": ["report.default"]})
    command, context = started[0]
    assert command["requested_outcomes"] == ["report.working_draft"]
    assert context["current_files"] == ["report.default"]


def test_a_capability_is_placed_where_the_files_it_makes_are_made():
    from app import engagement, file_types

    produced = {kind for item in file_types.FILE_TYPES if item.produced_by for kind in [item.kind]}
    # Every produced kind has a phase, but the free files skills write.
    assert produced - set(engagement.PHASE_OF_KIND) == {"file"}
    # A register is criteria, so making one is planning wherever it runs.
    assert engagement.phase_of_capability("documents.requirements_registered") == "planning"
    assert engagement.phase_of_capability("documents.requirements_mapped") == "sources"
    # The controls audit is placed as it always was.
    assert [
        engagement.phase_of_capability(capability)
        for capability in ("planning.rcm_ready", "tests.specified", "fieldwork.executed",
                           "results.rolled_up", "findings.drafted", "report.working_draft")
    ] == ["planning", "planning", "fieldwork", "fieldwork", "writeup", "writeup"]
