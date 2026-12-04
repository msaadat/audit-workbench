"""Framework step 4a: the generic file layer. Every kind joins the file model
in a declared way, and every work product the index lists belongs to exactly
one file — the same completeness ``test_artifact_kinds`` holds for folders."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import artifact_hashes, artifact_kinds, documents, engagement_files, findings
from app.agent import action_tools, artifact_index
from app.main import create_app
from conftest import stamp_planning_cycle


def _populated(ws):
    ws.update_planning(
        {
            "context": {"objective": "Assess payments", "scope": "Accounts payable"},
            "apm_markdown": "# Memo\n\n## Scope\n\nPayments.",
        }
    )
    row = ws.add_rcm({"process": "Payments", "risk": "Duplicate payment", "control": "Check"})
    stamp_planning_cycle(ws)
    findings.add(ws, {"title": "Late approvals"})
    document = documents.add_document(ws, "policy.txt", b"Approvals above 50,000 need two signatures.")
    return ws.reload(), row, document


def test_every_kind_declares_how_it_joins_the_file_model():
    assert set(artifact_kinds.FILE_MODES) == set(artifact_kinds.KIND_BY_NAME)
    for name, mode in artifact_kinds.FILE_MODES.items():
        if mode.mode == "member":
            assert artifact_kinds.file_mode(str(mode.of)).mode in ("native", "projected"), name


def test_every_listed_record_belongs_to_exactly_one_file(workspace_with_data):
    ws, _row, _document = _populated(workspace_with_data)
    entries = artifact_index.build(ws)["entries"]
    files = [entry["file"] for entry in entries if "file" in entry]

    owners: dict[str, list[str]] = {}
    for file in files:
        for ref in file["members"]:
            owners.setdefault(ref, []).append(file["id"])
    for entry in entries:
        kind = entry["kind"]
        mode = artifact_kinds.file_mode(kind).mode
        if kind == "file" or mode == "internal":
            assert entry["ref"] not in owners
            continue
        assert len(owners.get(entry["ref"], [])) == 1, entry["ref"]


def test_the_rcm_file_is_its_cycle_rulesets_and_rows(workspace_with_data):
    ws, row, _document = _populated(workspace_with_data)
    (rcm,) = [file for file in engagement_files.list_files(ws) if file["id"] == "rcm.default"]

    assert rcm["mode"] == "projected" and rcm["grain"] == "bundle"
    assert f"rcm:{row['id']}" in rcm["members"]
    assert "planning:cycle" in rcm["members"]
    memo = [file for file in engagement_files.list_files(ws) if file["id"] == "planning.apm"]
    assert memo and memo[0]["members"] == ["planning:apm"]


def test_documents_and_tables_are_files_of_their_own(workspace_with_data):
    ws, _row, document = _populated(workspace_with_data)
    ids = {file["id"] for file in engagement_files.list_files(ws)}

    assert f"document.{document['id']}" in ids
    assert {f"table.{name}" for name in ws.table_names()} <= ids
    assert "finding.default" in ids


def test_a_file_moves_exactly_when_one_of_its_records_does(workspace_with_data):
    ws, row, _document = _populated(workspace_with_data)
    before = artifact_hashes.parent_hashes(ws, ["file:rcm.default", "file:finding.default"])

    ws.update_rcm(row["id"], {"control": "Two-person duplicate review"})
    after = artifact_hashes.parent_hashes(ws.reload(), ["file:rcm.default", "file:finding.default"])

    assert after["file:rcm.default"] != before["file:rcm.default"]
    assert after["file:finding.default"] == before["file:finding.default"]


def test_a_projected_file_is_stale_when_a_member_is(workspace_with_data):
    ws, row, _document = _populated(workspace_with_data)
    cycle = artifact_hashes.parent_hashes(ws, ["planning:cycle"])
    ws.update_rcm(row["id"], {"workflow_parents": cycle}, agent=True)
    session = action_tools.ActionToolSession(ws.reload(), [])
    assert session.dispatch("get_artifact", {"ref": "file:rcm.default"})["currency"]["state"] == "current"

    stamp_planning_cycle(ws.reload(), steps=["Payments", "Payment release"])
    session = action_tools.ActionToolSession(ws.reload(), [])

    read = session.dispatch("get_artifact", {"ref": "file:rcm.default"})
    assert read["currency"]["state"] == "stale"
    assert read["currency"]["stale_members"] == [f"rcm:{row['id']}"]
    listed = session.dispatch("list_artifacts", {"kinds": ["file"]})["artifacts"]
    assert next(item for item in listed if item["ref"] == "file:rcm.default")["currency"] == "stale"


def test_native_and_projected_files_share_one_listing(workspace_with_data):
    from app import free_files

    ws, _row, _document = _populated(workspace_with_data)
    native = free_files.add(ws, free_files.build(title="Notes", content={"text": "x"}))
    client = TestClient(create_app())

    listed = client.get(f"/api/workspaces/{ws.id}/files").json()["items"]
    modes = {item["id"]: item["mode"] for item in listed}
    assert modes[native["id"]] == "native"
    assert modes["rcm.default"] == "projected"

    read = client.get(f"/api/workspaces/{ws.id}/files/rcm.default").json()
    assert read["members"] and read["member_count"] == len(read["members"])
    native_read = client.get(f"/api/workspaces/{ws.id}/files/{native['id']}").json()
    assert native_read["title"] == "Notes" and native_read["mode"] == "native"
    # A projected file is its kind's storage: it is renamed and removed there.
    assert client.delete(f"/api/workspaces/{ws.id}/files/rcm.default").status_code >= 400


def test_an_unknown_file_is_named(workspace_with_data):
    with pytest.raises(Exception, match="File 'nothing.default' not found"):
        engagement_files.get_file(workspace_with_data, "nothing.default")
