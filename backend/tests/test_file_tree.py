"""Framework 1g: the folder view.

Every file sits in the folder its kind declares — inputs, then what was made
of them stage by stage, then the auditor's own files and skills. A bundle is
one item, never its records; a document pack holds the vouchers it was cut
into. Each item names its viewer, or none for the generic one, and the state
of its sign-off.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import artifact_kinds, documents, engagement_files, findings, free_files, sign_off
from app.main import create_app


def _populated(ws):
    first = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments", "control": "Check"})
    ws.add_rcm({"process": "Payables", "risk": "Unapproved vendors", "control": "Master file review"})
    findings.add(ws, {"title": "Late approvals"})
    pack = documents.add_document(ws, "vouchers.txt", b"Voucher 1. Voucher 2.", category="evidence")
    segment = documents.add_document(ws, "voucher-1.txt", b"Voucher 1.", category="evidence")
    ws = ws.reload()
    next(item for item in ws.documents if item["id"] == segment["id"])["parent_id"] = pack["id"]
    ws.save()
    free_files.add(ws, free_files.build(title="Request list", content="# Requests\n", content_type="markdown"))
    free_files.add(ws, free_files.build(title="Customer count", content={"count": 3}))
    return ws.reload(), first, pack, segment


def _folder(tree: dict, folder_id: str) -> dict:
    return next(folder for folder in tree["folders"] if folder["id"] == folder_id)


def test_every_file_kind_names_a_folder_and_no_other_kind_does():
    folders = dict(artifact_kinds.FOLDERS)
    for name, mode in artifact_kinds.FILE_MODES.items():
        if mode.mode in ("native", "projected"):
            assert mode.folder in folders, name
        else:
            assert not mode.folder, name


def test_the_tree_puts_each_file_in_its_kinds_folder(workspace_with_data):
    ws, first, pack, segment = _populated(workspace_with_data)
    response = TestClient(create_app()).get(f"/api/workspaces/{ws.id}/files/tree")
    assert response.status_code == 200, response.text
    tree = response.json()

    assert [folder["id"] for folder in tree["folders"]] == [key for key, _ in artifact_kinds.FOLDERS]
    assert tree["count"] == len(engagement_files.list_files(ws))

    inputs = _folder(tree, "inputs")
    assert {item["kind"] for item in inputs["items"]} == {"document", "table"}
    # The pack is one item holding the voucher cut from it.
    (listed_pack,) = [item for item in inputs["items"] if item["kind"] == "document"]
    assert listed_pack["id"] == f"document.{pack['id']}"
    assert [child["id"] for child in listed_pack["children"]] == [f"document.{segment['id']}"]
    assert listed_pack["viewer"] == "documents"

    # The matrix is one item, not its rows, and says what awaits review.
    (matrix,) = [item for item in _folder(tree, "planning")["items"] if item["kind"] == "rcm"]
    assert matrix["id"] == "rcm.default" and matrix["member_count"] >= 2
    assert matrix["sign_off"] == "open"
    # The matrix is reviewed as a whole: one row reviewed leaves it open.
    sign_off.sign(ws, f"rcm:{first['id']}")
    reread = engagement_files.tree(ws.reload())
    (matrix,) = [item for item in _folder(reread, "planning")["items"] if item["kind"] == "rcm"]
    assert matrix["sign_off"] == "open"
    sign_off.sign(ws.reload(), "rcm_matrix:default")
    reread = engagement_files.tree(ws.reload())
    (matrix,) = [item for item in _folder(reread, "planning")["items"] if item["kind"] == "rcm"]
    assert matrix["sign_off"] == "signed"

    (register,) = _folder(tree, "reporting")["items"]
    assert register["id"] == "finding.default" and register["viewer"] == "findings"

    # The auditor's files sit where they are stored, and open in the generic viewer.
    files = _folder(tree, "files")
    assert files["items"] == [] and files["count"] == 2
    # In name order, as any folder's folders are.
    outputs, working = files["folders"]
    assert (outputs["label"], working["label"]) == ("Skill outputs", "Working files")
    assert [item["title"] for item in working["items"]] == ["Request list"]
    assert [item["title"] for item in outputs["items"]] == ["Customer count"]
    assert working["items"][0]["viewer"] is None
    assert working["items"][0]["sign_off"] == "open"


@pytest.mark.parametrize("folder_id", ["analysis", "fieldwork", "skills"])
def test_an_empty_folder_is_still_drawn(workspace_with_data, folder_id):
    tree = engagement_files.tree(workspace_with_data)
    folder = _folder(tree, folder_id)
    assert folder["items"] == [] and folder["count"] == 0


def test_a_file_no_page_shows_names_its_records(workspace_with_data):
    ws, _first, _pack, _segment = _populated(workspace_with_data)
    read = TestClient(create_app()).get(f"/api/workspaces/{ws.id}/files/rcm.default").json()
    rows = [entry for entry in read["member_entries"] if entry["kind"] == "rcm"]
    assert len(rows) == 2
    # Named as the index names them, never by the bare ref.
    assert all(entry["title"] != entry["ref"] for entry in rows)
    assert any("Duplicate payments" in entry["title"] for entry in rows)
    assert all(entry["ref"] in read["members"] for entry in read["member_entries"])


def test_the_memorandum_is_listed_as_empty_until_one_is_written(workspace_with_data):
    ws = workspace_with_data
    client = TestClient(create_app())

    def memorandum() -> dict:
        tree = client.get(f"/api/workspaces/{ws.id}/files/tree").json()
        return next(item for item in _folder(tree, "planning")["items"] if item["id"] == "planning.apm")

    # A brief is planning context, not a memorandum.
    client.post(f"/api/workspaces/{ws.id}/engagement/brief", json={"entity": "Acme"})
    assert memorandum()["empty"] is True

    client.patch(f"/api/workspaces/{ws.id}/planning", json={"apm_markdown": "# Memorandum\n\n## Scope\n"})
    assert memorandum()["empty"] is False
