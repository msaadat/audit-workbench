"""The full folder UI (framework step 7): folders under Files a person makes,
moving a free file between them, creating a Markdown file in one, and
uploading Markdown, text or JSON into one.

Where a file is filed is not what it says: a move takes its content file to
the new folder and leaves its hash, its sign-off and what was derived from it
as they were. The default folder is never renamed or removed,
and a folder is removed only once it is empty.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import artifact_hashes, engagement_files, free_files, sign_off
from app.main import create_app
from app.workspaces import WorkspaceError, clear_artifact_cache


def _client_base(ws):
    return TestClient(create_app()), f"/api/workspaces/{ws.id}/files"


def _files_folder(tree: dict) -> dict:
    return next(folder for folder in tree["folders"] if folder["id"] == "files")


def test_a_new_workspace_has_one_default_folder(workspace_with_data):
    files = _files_folder(engagement_files.tree(workspace_with_data))
    assert [(node["label"], node["editable"]) for node in files["folders"]] == [
        ("Working files", False),
    ]
    assert files["path"] == ""


def test_legacy_outputs_share_the_default_without_rewriting_content(workspace_with_data):
    ws = workspace_with_data
    output = free_files.build(title="Totals", content={"total": 42}, skill={"name": "totals"})
    output["path"] = "Files/Skill outputs/Totals.json"
    free_files.add(ws, output)
    free_files.sign_off(ws, output["id"])
    note = free_files.build(title="Notes", content="Reviewed", content_type="markdown")
    note.update(folder="Skill outputs/Review", path="Files/Skill outputs/Review/Notes.md")
    ws.file_folders = ["Skill outputs/Review", "Skill outputs/Empty"]
    free_files.add(ws, note)
    clear_artifact_cache(ws.root)

    ws = ws.reload()
    revision = ws.revision
    (working,) = _files_folder(engagement_files.tree(ws))["folders"]
    assert working["label"] == "Working files"
    assert [child["label"] for child in working["folders"]] == ["Empty", "Review"]
    assert working["folders"][1]["items"][0]["id"] == note["id"]
    assert working["items"][0]["sign_off"] == "signed"
    assert free_files.search(ws, "total")["results"][0]["folder"] == "Working files"
    assert ws.reload().revision == revision
    free_files.create(ws, title="Walkthrough")
    assert free_files.get(ws.reload(), output["id"])["path"] == output["path"]
    assert (ws.root / output["path"]).exists()
    moved = free_files.move(ws, output["id"], "Working files/Review")
    assert moved["path"] == "Files/Working files/Review/Totals.json"
    assert sign_off.of(ws, f"file:{output['id']}")["state"] == "signed"


def test_a_person_makes_nested_folders_and_an_empty_one_outlives_the_reload(workspace_with_data):
    ws = workspace_with_data
    assert free_files.create_folder(ws, " Follow-ups ") == "Follow-ups"
    assert free_files.create_folder(ws, "Follow-ups/Sales") == "Follow-ups/Sales"
    ws = ws.reload()
    assert {"Follow-ups", "Follow-ups/Sales"} <= set(free_files.folders(ws))

    files = _files_folder(engagement_files.tree(ws))
    follow = next(node for node in files["folders"] if node["label"] == "Follow-ups")
    assert follow["editable"] and follow["path"] == "Follow-ups"
    assert [child["path"] for child in follow["folders"]] == ["Follow-ups/Sales"]


@pytest.mark.parametrize(
    "name",
    ["", "..", ".versions", "a:b", "x" * 81, "a/b/c/d/e", "Analysis", "Risk and control matrices/x"],
)
def test_a_folder_name_the_file_system_or_the_app_cannot_take_is_refused(workspace_with_data, name):
    with pytest.raises(WorkspaceError):
        free_files.create_folder(workspace_with_data, name)


def test_a_folder_that_exists_in_any_case_is_not_made_twice(workspace_with_data):
    ws = workspace_with_data
    free_files.create_folder(ws, "Follow-ups")
    with pytest.raises(WorkspaceError, match="already"):
        free_files.create_folder(ws, "follow-ups")
    with pytest.raises(WorkspaceError, match="already"):
        free_files.create_folder(ws, "working files")


def test_moving_a_file_moves_its_content_and_changes_nothing_it_says(workspace_with_data):
    ws = workspace_with_data
    note = free_files.create(ws, title="Open items", content="# Open items\n")
    assert note["path"] == "Files/Working files/Open items.md"
    free_files.sign_off(ws, note["id"])
    before = artifact_hashes.parent_hashes(ws, [f"file:{note['id']}"])
    free_files.create_folder(ws, "Follow-ups/Sales")

    moved = free_files.move(ws.reload(), note["id"], "follow-ups/sales")
    assert moved["folder"] == "Follow-ups/Sales"
    assert moved["path"] == "Files/Follow-ups/Sales/Open items.md"
    assert (ws.root / moved["path"]).read_text() == "# Open items\n"
    assert not (ws.root / "Files/Working files/Open items.md").exists()

    ws = ws.reload()
    assert artifact_hashes.parent_hashes(ws, [f"file:{note['id']}"]) == before
    assert sign_off.of(ws, f"file:{note['id']}")["state"] == "signed"
    assert free_files.summary(free_files.get(ws, note["id"]))["folder"] == "Follow-ups/Sales"

    # Back to where Markdown lands: no folder of its own is recorded.
    back = free_files.move(ws, note["id"], "Working files")
    assert "folder" not in back and back["path"] == "Files/Working files/Open items.md"


def test_a_move_to_a_folder_that_does_not_exist_is_refused(workspace_with_data):
    ws = workspace_with_data
    note = free_files.create(ws, title="Open items")
    with pytest.raises(WorkspaceError, match="create it first"):
        free_files.move(ws, note["id"], "Nowhere")


def test_renaming_a_folder_takes_its_files_and_folders_with_it(workspace_with_data):
    ws = workspace_with_data
    free_files.create_folder(ws, "Follow-ups/Sales")
    note = free_files.create(ws, title="Open items", folder="Follow-ups/Sales", content="x")
    assert note["path"] == "Files/Follow-ups/Sales/Open items.md"

    assert free_files.rename_folder(ws.reload(), "Follow-ups", "Queries") == "Queries"
    ws = ws.reload()
    record = free_files.get(ws, note["id"])
    assert record["folder"] == "Queries/Sales"
    assert (ws.root / "Files/Queries/Sales/Open items.md").read_text() == "x"
    assert "Follow-ups" not in free_files.folders(ws)
    assert {"Queries", "Queries/Sales"} <= set(free_files.folders(ws))

    with pytest.raises(WorkspaceError, match="into itself"):
        free_files.rename_folder(ws, "Queries", "Queries/Inner")
    with pytest.raises(WorkspaceError, match="not renamed"):
        free_files.rename_folder(ws, "Working files", "Notes")


def test_a_folder_is_removed_only_when_empty_and_never_a_default(workspace_with_data):
    ws = workspace_with_data
    free_files.create_folder(ws, "Follow-ups/Sales")
    note = free_files.create(ws, title="Open items", folder="Follow-ups/Sales")
    with pytest.raises(WorkspaceError, match="holds 1 file"):
        free_files.remove_folder(ws, "Follow-ups")
    free_files.remove(ws, note["id"])
    free_files.remove_folder(ws.reload(), "Follow-ups")
    assert not any(value.startswith("Follow-ups") for value in free_files.folders(ws.reload()))
    with pytest.raises(WorkspaceError, match="not removed"):
        free_files.remove_folder(ws, "Working files")


def test_the_routes_create_upload_move_and_list_folders(workspace_with_data):
    ws = workspace_with_data
    client, base = _client_base(ws)

    assert client.post(f"{base}/folders", json={"path": "Queries"}).json() == {"path": "Queries"}
    made = client.post(f"{base}", json={"title": "Client queries", "folder": "Queries"})
    assert made.status_code == 200, made.text
    assert made.json()["path"] == "Files/Queries/Client queries.md"
    assert made.json()["provenance"]["produced_by"]["by"] == "person"

    uploaded = client.post(
        f"{base}/upload",
        files={"file": ("Tracker.json", b'{"open": 3}', "application/json")},
        data={"folder": "Queries"},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["content"] == {"open": 3}
    assert uploaded.json()["content_type"] == "json"
    text = client.post(
        f"{base}/upload", files={"file": ("notes.txt", "Call the CFO\n".encode(), "text/plain")},
    )
    assert text.json()["content_type"] == "markdown"
    assert text.json()["path"] == "Files/Working files/notes.md"

    refused = client.post(f"{base}/upload", files={"file": ("ledger.csv", b"a,b\n1,2\n", "text/csv")})
    assert refused.status_code == 400 and "Inputs" in refused.json()["detail"]

    moved = client.post(f"{base}/{text.json()['id']}/move", json={"folder": "Queries"})
    assert moved.status_code == 200 and moved.json()["folder"] == "Queries"

    tree = client.get(f"{base}/tree").json()
    queries = next(node for node in _files_folder(tree)["folders"] if node["label"] == "Queries")
    assert queries["count"] == 3 and queries["editable"]

    assert client.patch(f"{base}/folders", json={"path": "Queries", "to": "Client"}).status_code == 200
    held = client.delete(f"{base}/folders", params={"path": "Client"})
    assert held.status_code == 400 and "holds 3 files" in held.json()["detail"]

    # A projected file is not moved from here.
    assert client.post(f"{base}/rcm.default/move", json={"folder": "Client"}).status_code == 409


def test_working_file_search_is_literal_and_returns_only_matching_excerpts(workspace_with_data):
    ws = workspace_with_data
    client, base = _client_base(ws)
    note = free_files.create(ws, title="Memo", content="x" * 500 + "Vendor [123]" + "y" * 500)
    free_files.upload(ws, filename="Team.json", data=b'{"key":"vendor [123]"}')
    free_files.create(ws, title="Vendor [123]", content="Vendor 1")
    before = ws.reload().revision
    response = client.post(f"{base}/search", json={"query": "  vendor [123] "})
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result["trimmed"]
    assert {hit["title"] for hit in result["results"]} == {"Memo", "Team"}
    hit = next(hit for hit in result["results"] if hit["id"] == note["id"])
    assert {match["folder"] for match in result["results"]} == {"Working files"}
    assert "Vendor [123]" in hit["excerpt"] and len(hit["excerpt"]) < 200
    assert ws.reload().revision == before


def test_working_file_search_reports_truncation(workspace_with_data):
    ws = workspace_with_data
    for i in range(11):
        free_files.create(ws, title=f"Note {i}", content="sample")
    page = free_files.search(ws, "sample")
    assert len(page["results"]) == 10 and page["trimmed"]
    assert free_files.search(ws, "absent") == {"results": [], "trimmed": False}
    with pytest.raises(WorkspaceError):
        free_files.search(ws, " ")


def test_working_file_search_ignores_null_content_and_table_wrapper_keys(workspace_with_data):
    ws = workspace_with_data
    null_json = free_files.build(title="Empty JSON", content=None, content_type="json")
    free_files.add(ws, null_json)
    table = free_files.build(
        title="Exceptions",
        content={
            "columns": ["invoice_id", "vendor"],
            "dtypes": ["Utf8", "Utf8"],
            "rows": [["INV-99", "Acme Corp"]],
            "row_count": 1,
            "rows_withheld": 0,
        },
        content_type="table",
    )
    free_files.add(ws, table)
    # Simulate a legacy markdown record with missing content in memory.
    ws.files.append({"id": "FILE-LEGACY", "title": "Blank", "content_type": "markdown", "content": None})

    assert free_files.search(ws, "none")["results"] == []
    assert free_files.search(ws, "null")["results"] == []
    assert free_files.search(ws, "rows_withheld")["results"] == []
    assert free_files.search(ws, "dtypes")["results"] == []
    hits = free_files.search(ws, "Acme")["results"]
    assert len(hits) == 1 and hits[0]["id"] == table["id"]
    assert "Acme Corp" in hits[0]["excerpt"] and "dtypes" not in hits[0]["excerpt"]
