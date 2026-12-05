"""Several risk and control matrices (framework 4f, slice 1).

The default matrix needs no record: a row without ``file_id`` is in it. Another
matrix is a native file whose rows carry its id. Each is its own criteria file,
and drafting never reaches past the default one.
"""

from __future__ import annotations

import io

import httpx2 as httpx
import polars as pl
import pytest

from app import criteria, engagement_files, rcm_files, workspaces
from app.agent import file_graph, workflow
from app.agent import capabilities as audit_capabilities
from app.agent.executors import planning as planning_executor
from app.main import create_app


def _engagement():
    ws = workspaces.create_workspace("Two matrices")
    drafted = ws.add_rcm({"process": "Accounts payable", "risk": "Duplicate payments"})
    matrix = rcm_files.create(ws, title="Payroll matrix")
    imported = ws.add_rcm(
        {"process": "Payroll", "risk": "Ghost employees on the payroll", "file_id": matrix["id"]}
    )
    return ws, matrix, drafted, imported


def test_a_matrix_is_a_native_file_its_rows_name():
    ws, matrix, drafted, imported = _engagement()

    reloaded = workspaces.load_workspace(ws.id)
    assert [row.get("file_id") for row in reloaded.rcm] == [None, matrix["id"]]
    assert [(entry["id"], entry["rows"]) for entry in rcm_files.instances(reloaded)] == [
        ("default", 1),
        (matrix["id"], 1),
    ]
    assert (reloaded.root / "Files" / "Risk and control matrices").is_dir()
    # Listed as two files, each with its own rows.
    files = {item["id"]: item for item in engagement_files.list_files(reloaded)}
    assert files["rcm.default"]["members"] == [f"rcm:{drafted['id']}"]
    assert files[f"rcm.{matrix['id']}"]["members"] == [f"rcm:{imported['id']}"]
    assert files[f"rcm.{matrix['id']}"]["title"] == "Payroll matrix"


def test_each_matrix_is_its_own_criteria_file():
    ws, matrix, drafted, imported = _engagement()

    by_ref = criteria.by_ref(ws, procedures=False)
    assert by_ref[f"rcm:{drafted['id']}"].file_id == "rcm.default"
    assert by_ref[f"rcm:{imported['id']}"].file_id == f"rcm.{matrix['id']}"
    assert criteria.sources(ws) == ["rcm.default", f"rcm.{matrix['id']}"]

    criteria.set_sources(ws, [f"rcm.{matrix['id']}"])
    assert [item.ref for item in criteria.items(ws, procedures=False, files=criteria.sources(ws))] == [
        f"rcm:{imported['id']}"
    ]
    # Declaring only the second matrix still uses the RCM kind: nothing excluded.
    assert "planning.rcm_ready" not in file_graph.excluded_outcomes(ws)


def test_drafting_reads_and_matches_the_default_matrix_only():
    ws, matrix, drafted, imported = _engagement()

    assert rcm_files.drafted_rows(ws) == [drafted]
    # A draft restating the imported risk does not revise the imported row.
    spec = {"process": "Payroll", "risk": "Ghost employees on the payroll"}
    match, _ = planning_executor.match_rcm_revision(
        ws, spec, planning_executor.rcm_semantic_id(spec)
    )
    assert match is None
    readiness = audit_capabilities.REGISTRY.get("planning.rcm_ready").readiness(
        ws, {"target_refs": ["workspace:current"]}
    )
    assert readiness.details.get("artifact_count") == 1
    # Asking for the second matrix by file runs nothing, and says why.
    plan = file_graph.plan(ws, [f"rcm.{matrix['id']}"])
    assert plan.outcomes == ()
    assert "nothing in a workflow drafts it" in plan.notes[0]


def test_rows_move_and_a_matrix_goes_only_once_empty():
    ws, matrix, drafted, imported = _engagement()

    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.delete(ws, matrix["id"])
    rcm_files.move(ws, [imported["id"]], "default")
    assert rcm_files.instance_of(workspaces.load_workspace(ws.id).rcm[1]) == "default"
    rcm_files.delete(ws, matrix["id"])
    assert [entry["id"] for entry in rcm_files.instances(workspaces.load_workspace(ws.id))] == ["default"]
    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.delete(ws, "default")
    with pytest.raises(workspaces.WorkspaceError):
        ws.add_rcm({"risk": "Orphan", "file_id": "MTX-NOPE"})


@pytest.mark.anyio
async def test_a_workbook_is_imported_into_a_new_matrix():
    ws = workspaces.create_workspace("Imported matrix workbook")
    existing = ws.add_rcm({"process": "Accounts payable", "risk": "Duplicate payments"})
    buffer = io.BytesIO()
    pl.DataFrame(
        {
            "id": [existing["id"], ""],
            "process": ["Accounts payable", "Treasury"],
            "risk": ["Duplicate payments", "Unauthorised transfers"],
            "control": ["Duplicate check", "Dual signatories"],
        }
    ).write_excel(buffer)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(f"/api/workspaces/{ws.id}/rcm/files", json={"title": "Treasury"})
        assert created.status_code == 200, created.text
        matrix = created.json()["id"]
        imported = await client.post(
            f"/api/workspaces/{ws.id}/rcm/import",
            params={"matrix": matrix},
            files={"file": ("treasury.xlsx", buffer.getvalue())},
        )
        listing = await client.get(f"/api/workspaces/{ws.id}/rcm/files")
        rows = await client.get(f"/api/workspaces/{ws.id}/rcm", params={"file": matrix})

    assert imported.status_code == 200, imported.text
    assert (imported.json()["added"], imported.json()["updated"]) == (1, 1)
    assert [entry["rows"] for entry in listing.json()["items"]] == [1, 1]
    assert [row["risk"] for row in rows.json()["items"]] == ["Unauthorised transfers"]
    # The known row was updated where it stands, not moved.
    assert rcm_files.instance_of(workspaces.load_workspace(ws.id).rcm[0]) == "default"


def test_the_imported_matrix_is_left_alone_by_a_file_driven_report():
    ws, matrix, drafted, imported = _engagement()
    criteria.set_sources(ws, [f"rcm.{matrix['id']}"])

    plan = file_graph.plan(ws, ["report.default"])
    result = workflow.materialize(
        audit_capabilities.REGISTRY,
        ws,
        list(plan.outcomes),
        {"target_refs": ["workspace:current"], **plan.context},
    )
    assert "report.working_draft" in [stage["capability"] for stage in result.stages]


def test_a_matrix_holds_its_own_steps():
    ws, matrix, drafted, imported = _engagement()

    summary = rcm_files.set_cycle(
        ws, matrix["id"], {"name": "Payroll", "steps": [{"name": "Hire"}, {"name": "Payroll"}]}
    )
    assert [step["name"] for step in summary["cycle"]["steps"]] == ["Hire", "Payroll"]
    reloaded = workspaces.load_workspace(ws.id)
    stored = rcm_files.cycle(reloaded, matrix["id"])
    assert stored["created_by"] == "user"
    assert stored["provenance"]["produced_by"]["by"] == "person"
    # The default's cycle is the engagement's, untouched and not written here.
    assert rcm_files.cycle(reloaded, "default") == {}
    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.set_cycle(reloaded, "default", {"name": "X", "steps": [{"name": "A"}]})
    # Steps only: binding documents to a step is the designed cycle's.
    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.set_cycle(
            reloaded,
            matrix["id"],
            {"name": "Payroll", "steps": [{"name": "Hire", "populations": [{"table": "nope"}]}]},
        )


def test_an_imported_workbook_gives_an_empty_matrix_its_processes_as_stages():
    ws = workspaces.create_workspace("Stages from a workbook")
    matrix = rcm_files.create(ws, title="Payroll")
    rows = [
        {"process": "Hire", "risk": "Fictitious employee added"},
        {"process": "Pay", "risk": "Pay above the approved rate"},
        {"process": "Hire", "risk": "Hire without approval"},
    ]

    result = rcm_files.import_rows(ws, matrix["id"], rows)

    assert result["cycle_steps"] == 2
    shape = rcm_files.cycle(workspaces.load_workspace(ws.id), matrix["id"])
    assert (shape["name"], [step["name"] for step in shape["steps"]]) == ("Payroll", ["Hire", "Pay"])
    # A matrix that has stages keeps them; a later import adds rows only.
    again = rcm_files.import_rows(ws, matrix["id"], [{"process": "Leave", "risk": "Unrecorded leave"}])
    assert again["cycle_steps"] == 0
    assert len(rcm_files.cycle(ws, matrix["id"])["steps"]) == 2
    # A process longer than a step's name leaves the rows outside a cycle
    # rather than cutting the step short of the process its rows name.
    other = rcm_files.create(ws, title="Long names")
    assert rcm_files.import_rows(ws, other["id"], [{"process": "x" * 80, "risk": "Long"}])["cycle_steps"] == 0
    assert rcm_files.cycle(ws, other["id"]) == {}
