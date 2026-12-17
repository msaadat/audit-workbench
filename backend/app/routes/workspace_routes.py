"""Workspace CRUD: create/list/delete workspaces, upload tables, define joins."""

from __future__ import annotations

from fastapi import APIRouter, Body, File, Query, UploadFile

from .. import uploads, workspaces

WORKSPACE_KIND = "any"
router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])
# Outside ``/api/workspaces/{id}``: a trashed workspace has no live revision,
# and the revision middleware reads one for every path under that prefix.
trash_router = APIRouter(prefix="/api/workspace-trash", tags=["workspaces"])


@trash_router.get("")
def list_trash():
    return workspaces.list_trashed_workspaces()


@trash_router.post("/{workspace_id}/restore")
def restore_workspace(workspace_id: str):
    return workspaces.restore_workspace(workspace_id).identity()


@trash_router.delete("/{workspace_id}")
def purge_workspace(workspace_id: str):
    workspaces.purge_workspace(workspace_id)
    return {"ok": True}


def _audit_ws(workspace_id: str):
    return workspaces.load_workspace(
        workspace_id, expected_kind=workspaces.DEFAULT_WORKSPACE_KIND
    )


@router.get("")
def list_workspaces(kind: str | None = Query(default=None)):
    return workspaces.list_workspaces(kind=kind)


@router.post("")
def create_workspace(payload: dict = Body(...)):
    ws = workspaces.create_workspace(
        payload.get("name", ""),
        payload.get("description", ""),
        kind=payload.get("kind") or workspaces.DEFAULT_WORKSPACE_KIND,
    )
    return ws.summary()


@router.get("/{workspace_id}")
def get_workspace(workspace_id: str):
    return workspaces.load_workspace(workspace_id).summary()


@router.patch("/{workspace_id}")
def update_workspace(workspace_id: str, payload: dict = Body(...)):
    """Rename, or change the description, entity or period."""
    return workspaces.update_workspace_details(workspace_id, payload).identity()


@router.post("/{workspace_id}/duplicate")
def duplicate_workspace(workspace_id: str, payload: dict = Body(...)):
    return workspaces.duplicate_workspace(workspace_id, payload.get("name", "")).identity()


@router.delete("/{workspace_id}")
def delete_workspace(workspace_id: str, permanent: bool = Query(default=False)):
    """Move to the trash; ``permanent`` deletes for good at once."""
    if permanent:
        workspaces.delete_workspace(workspace_id)
    else:
        workspaces.trash_workspace(workspace_id)
    return {"ok": True}


@router.post("/{workspace_id}/tables")
async def upload_tables(workspace_id: str, files: list[UploadFile] = File(...)):
    ws = _audit_ws(workspace_id)
    added = []
    for file in files:
        content = await uploads.read_upload(file)
        uploads.check_quota(ws.owner_id, len(content))
        added.append(ws.add_table(file.filename or "upload.csv", content))
    return {"added": added, "workspace": ws.summary()}


@router.put("/{workspace_id}/tables/{table_name}")
async def replace_table(
    workspace_id: str, table_name: str, file: UploadFile = File(...)
):
    ws = _audit_ws(workspace_id)
    content = await uploads.read_upload(file)
    uploads.check_quota(ws.owner_id, len(content))
    result = ws.replace_table(table_name, file.filename or "upload.csv", content)
    return {"replaced": result, "workspace": ws.summary()}


@router.patch("/{workspace_id}/tables/{table_name}")
def rename_table(workspace_id: str, table_name: str, payload: dict = Body(...)):
    ws = _audit_ws(workspace_id)
    result = ws.rename_table(table_name, payload.get("name", ""))
    return {"renamed": result, "workspace": ws.summary()}


@router.delete("/{workspace_id}/tables/{table_name}")
def delete_table(workspace_id: str, table_name: str):
    ws = _audit_ws(workspace_id)
    ws.remove_table(table_name)
    return ws.summary()


@router.post("/{workspace_id}/joins")
def add_join(workspace_id: str, payload: dict = Body(...)):
    ws = _audit_ws(workspace_id)
    ws.add_join(payload)
    return ws.summary()


@router.delete("/{workspace_id}/joins/{join_name}")
def delete_join(workspace_id: str, join_name: str):
    ws = _audit_ws(workspace_id)
    ws.remove_join(join_name)
    return ws.summary()
