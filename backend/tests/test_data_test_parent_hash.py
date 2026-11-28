"""Reading a Data Test must not change the hash its run is guarded on.

The steering loop reads the workspace through one object and hands the same
object to the actions it calls. ``get_audit_progress`` computes readiness, and
readiness runs the RCM roll-up and the redundancy scan, both of which used to
write onto the test records in memory. Every ``run_data_test`` the loop then
attempted conflicted with the unchanged file on disk.
"""

from app import data_test_redundancy, data_tests
from app.artifact_hashes import parent_hashes
from app.assistant_tools import ReadToolSession
from app.workspaces import Workspace


def _linked_test(ws):
    row = ws.add_rcm({"process": "Payments", "risk": "Duplicate invoices are paid"})
    return data_tests.create(ws, {
        "title": "Duplicate invoices", "objective": "Find duplicate invoice numbers",
        "rcm_id": row["id"], "engine": "analytics", "table_refs": ["transactions"],
        "spec": {"test_id": "duplicates", "params": {"columns": ["invoice_no"]}},
    })


def test_a_test_runs_on_the_workspace_object_the_progress_read_used(workspace_with_data):
    test = _linked_test(workspace_with_data)
    ws = workspace_with_data.reload()
    ref = f"datatest:{test['id']}"
    on_disk = parent_hashes(Workspace(ws.root), [ref])[ref]

    ReadToolSession(ws).dispatch("get_audit_progress", {})

    assert parent_hashes(ws, [ref])[ref] == on_disk
    result = data_tests.run(ws, test["id"])
    assert result["exception_count"] > 0


def test_a_scan_that_does_not_persist_leaves_the_records_alone(workspace_with_data):
    test = _linked_test(workspace_with_data)
    ws = workspace_with_data.reload()
    before = [dict(item) for item in ws.data_tests]

    outcome = data_test_redundancy.annotate(ws, persist=False)

    assert outcome["persisted"] is False
    assert test["id"] in outcome["marks"]
    assert [dict(item) for item in ws.data_tests] == before
