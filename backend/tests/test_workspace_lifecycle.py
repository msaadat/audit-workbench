"""Workspace lifecycle on the index page: edit details, duplicate, trash.

A rename changes the name in both places it is held (manifest and registry)
and leaves the folder alone. A duplicate is the engagement's content under a
new identity, without the source's history. Delete moves to a trash the owner
can restore from or purge; only a purge removes the folder.
"""

import pytest
from fastapi.testclient import TestClient

from app import registry, workspace_manifest, workspaces
from app.main import create_app
from app.workspaces import WorkspaceError


# ------------------------------------------------------------------ details
def test_rename_changes_manifest_and_listing_not_folder():
    ws = workspaces.create_workspace("Payables FY25")
    folder = ws.root

    workspaces.update_workspace_details(ws.id, {"name": "Payables FY26", "description": "Rolled"})

    reloaded = workspaces.load_workspace(ws.id)
    assert reloaded.name == "Payables FY26"
    assert reloaded.description == "Rolled"
    assert reloaded.root == folder
    assert registry.find(ws.uid)["name"] == "Payables FY26"
    [listed] = workspaces.list_workspaces()
    assert listed["name"] == "Payables FY26"


def test_rename_refuses_a_name_another_workspace_uses():
    workspaces.create_workspace("Treasury")
    ws = workspaces.create_workspace("Payroll")
    with pytest.raises(WorkspaceError, match="already exists"):
        workspaces.update_workspace_details(ws.id, {"name": "treasury"})
    with pytest.raises(WorkspaceError, match="required"):
        workspaces.update_workspace_details(ws.id, {"name": "  "})
    # Its own name, recased, is not a collision.
    workspaces.update_workspace_details(ws.id, {"name": "PAYROLL"})
    assert workspaces.load_workspace(ws.id).name == "PAYROLL"


def test_unknown_detail_fields_are_refused():
    ws = workspaces.create_workspace("Fields")
    with pytest.raises(WorkspaceError, match="Unknown workspace field"):
        workspaces.update_workspace_details(ws.id, {"owner_id": "someone"})


def test_entity_and_period_are_planning_context_and_listed():
    ws = workspaces.create_workspace("Brief")
    workspaces.update_workspace_details(ws.id, {"entity": "Acme Ltd", "period": "FY2026"})

    context = workspaces.load_workspace(ws.id).planning["context"]
    assert (context["entity"], context["period"]) == ("Acme Ltd", "FY2026")
    [listed] = workspaces.list_workspaces()
    assert (listed["entity"], listed["period"]) == ("Acme Ltd", "FY2026")

    # A detail can be cleared, which the creation brief cannot do.
    workspaces.update_workspace_details(ws.id, {"period": ""})
    assert workspaces.list_workspaces()[0]["period"] == ""


def test_details_edit_is_one_revision():
    ws = workspaces.create_workspace("One save")
    before = ws.revision
    workspaces.update_workspace_details(
        ws.id, {"name": "One save, renamed", "entity": "Acme", "period": "FY26"}
    )
    assert workspaces.read_revision(ws.id) == before + 1


def test_modified_is_recorded_on_save():
    ws = workspaces.create_workspace("Stamped")
    [listed] = workspaces.list_workspaces()
    assert listed["modified"]
    ws.description = "edited"
    ws.save()
    assert workspaces.load_workspace(ws.id).modified >= listed["modified"]


# ---------------------------------------------------------------- duplicate
def test_duplicate_copies_content_under_a_new_identity(workspace_with_data):
    source = workspace_with_data
    (source.root / "AgentRuns" / "run_1").mkdir(parents=True)
    (source.root / "AgentRuns" / "run_1" / "run.json").write_text("{}", encoding="utf-8")
    (source.root / "AssistantChats").mkdir(exist_ok=True)

    copy = workspaces.duplicate_workspace(source.id, "Test Engagement (copy)")

    assert copy.uid != source.uid and copy.root != source.root
    assert copy.name == "Test Engagement (copy)"
    assert copy.revision == 0
    assert [t["name"] for t in copy.tables] == [t["name"] for t in source.tables]
    assert copy.get_frame("transactions").height == source.get_frame("transactions").height
    # History stays with the source.
    assert not (copy.root / "AgentRuns").exists()
    assert not (copy.root / "AssistantChats").exists()
    assert not (copy.root / "telemetry.db").exists()
    # Both are listed, and the source is untouched.
    assert {w["id"] for w in workspaces.list_workspaces()} == {source.uid, copy.uid}
    assert workspaces.load_workspace(source.id).name == "Test Engagement"
    assert (source.root / "AgentRuns" / "run_1" / "run.json").is_file()


def test_duplicate_does_not_carry_the_legacy_slug(workspace_with_data):
    workspace_manifest.update(workspace_with_data.root, legacy_slug="old-slug")
    copy = workspaces.duplicate_workspace(workspace_with_data.id, "Copied")
    assert copy.legacy_slug == ""


def test_duplicate_refuses_a_name_in_use(workspace_with_data):
    with pytest.raises(WorkspaceError, match="already exists"):
        workspaces.duplicate_workspace(workspace_with_data.id, "test engagement")


# -------------------------------------------------------------------- trash
def test_trash_hides_restore_returns_purge_removes():
    ws = workspaces.create_workspace("Doomed")
    root = ws.root

    workspaces.trash_workspace(ws.id)
    assert workspaces.list_workspaces() == []
    assert root.is_dir()
    with pytest.raises(WorkspaceError):
        workspaces.load_workspace(ws.id)
    [trashed] = workspaces.list_trashed_workspaces()
    assert trashed["id"] == ws.uid and trashed["name"] == "Doomed" and trashed["deleted_at"]

    workspaces.restore_workspace(ws.id)
    assert [w["id"] for w in workspaces.list_workspaces()] == [ws.uid]
    assert workspaces.list_trashed_workspaces() == []
    assert not workspace_manifest.read(root).get("trashed_at")

    workspaces.trash_workspace(ws.id)
    workspaces.purge_workspace(ws.id)
    assert not root.exists()
    assert workspaces.list_trashed_workspaces() == []
    assert registry.find_trashed(ws.uid) is None


def test_a_trashed_name_is_free_and_takes_a_new_folder():
    first = workspaces.create_workspace("Reused")
    workspaces.trash_workspace(first.id)

    second = workspaces.create_workspace("Reused")
    assert second.root != first.root
    assert second.dir_name == "reused-2"
    # Restoring the first leaves both, each in its own folder.
    workspaces.restore_workspace(first.id)
    assert {w["id"] for w in workspaces.list_workspaces()} == {first.uid, second.uid}


def test_only_trashed_workspaces_can_be_restored_or_purged():
    ws = workspaces.create_workspace("Live")
    with pytest.raises(WorkspaceError, match="not in the trash"):
        workspaces.restore_workspace(ws.id)
    with pytest.raises(WorkspaceError, match="not in the trash"):
        workspaces.purge_workspace(ws.id)


def test_a_rebuilt_registry_keeps_the_trash():
    ws = workspaces.create_workspace("Stays trashed")
    workspaces.trash_workspace(ws.id)
    registry.unregister(ws.uid)

    registry.reconcile()
    assert registry.find(ws.uid) is None
    assert registry.find_trashed(ws.uid) is not None


# --------------------------------------------------------------------- API
def test_api_lifecycle():
    client = TestClient(create_app())
    created = client.post("/api/workspaces", json={"name": "Api"}).json()

    renamed = client.patch(f"/api/workspaces/{created['id']}", json={"name": "Api renamed"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Api renamed"

    copied = client.post(f"/api/workspaces/{created['id']}/duplicate", json={"name": "Api copy"})
    assert copied.status_code == 200, copied.text
    copy_id = copied.json()["id"]

    assert client.delete(f"/api/workspaces/{created['id']}").status_code == 200
    assert [w["id"] for w in client.get("/api/workspaces").json()] == [copy_id]
    assert [w["id"] for w in client.get("/api/workspace-trash").json()] == [created["id"]]

    restored = client.post(f"/api/workspace-trash/{created['id']}/restore")
    assert restored.status_code == 200, restored.text
    assert len(client.get("/api/workspaces").json()) == 2

    assert client.delete(f"/api/workspaces/{copy_id}?permanent=true").status_code == 200
    assert client.get("/api/workspace-trash").json() == []
    client.delete(f"/api/workspaces/{created['id']}")
    assert client.delete(f"/api/workspace-trash/{created['id']}").status_code == 200
    assert client.get("/api/workspaces").json() == []
    assert client.get("/api/workspace-trash").json() == []
