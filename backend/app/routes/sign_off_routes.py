"""Sign-off (framework 1e): read any record's or file's, and the one write
route that signs a record off or withdraws it; see ``app/sign_off.py``."""

from __future__ import annotations

from fastapi import APIRouter, Body

from .. import sign_off, workspaces

WORKSPACE_KIND = "any"
router = APIRouter(prefix="/api/workspaces/{workspace_id}/sign-off", tags=["sign-off"])


def _ws(workspace_id: str):
    return workspaces.load_workspace(workspace_id)


def _ref(payload: dict) -> str:
    ref = str((payload or {}).get("ref") or "").strip()
    if not ref:
        raise workspaces.WorkspaceError("Name what is signed off, as ref.")
    return ref


@router.get("")
def read_sign_off(workspace_id: str, ref: str):
    """One record's sign-off, or one file's (its records counted by state)."""

    return sign_off.of(_ws(workspace_id), ref)


@router.get("/queue")
def review_queue(workspace_id: str):
    """Everything a person still owes a sign-off, grouped by act."""

    return sign_off.queue(_ws(workspace_id))


@router.post("")
def sign(workspace_id: str, payload: dict = Body(default={})):
    """A person signs one record off as it now reads: the kind's own act.

    With ``sha1`` — the content hash the person read — refused with 409 when
    the record has changed since.
    """

    return sign_off.sign(
        _ws(workspace_id), _ref(payload), sha1=str((payload or {}).get("sha1") or "") or None
    )


@router.post("/batch")
def sign_batch(workspace_id: str, payload: dict = Body(default={})):
    """A person signs off a group of records at once, each via its own act."""

    items = (payload or {}).get("items")
    if not isinstance(items, list):
        raise workspaces.WorkspaceError("Provide items as a list of {ref, sha1?} objects.")
    return sign_off.sign_many(_ws(workspace_id), items)


@router.post("/withdraw")
def withdraw(workspace_id: str, payload: dict = Body(default={})):
    return sign_off.withdraw(_ws(workspace_id), _ref(payload))
