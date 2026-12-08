"""Annual audit plan & risk assessment API routes (``/api/plan/{workspace_id}/...``).

Every route requires a workspace of kind ``audit_plan`` through
:func:`workspaces.load_workspace`. Audit engagement workspaces are refused the
same way an unknown workspace is refused.
"""

from __future__ import annotations

import io
import re

from fastapi import APIRouter, Body, File, Form, Query, Request, UploadFile
from fastapi.responses import StreamingResponse

from .. import uploads, workspaces
from ..audit_plan import engine, excel_io, methodology as meth_mod, store

WORKSPACE_KIND = workspaces.AUDIT_PLAN_WORKSPACE_KIND
router = APIRouter(prefix="/api/plan/{workspace_id}", tags=["audit-plan"])

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _ws(workspace_id: str) -> workspaces.Workspace:
    return workspaces.load_workspace(workspace_id, expected_kind=WORKSPACE_KIND)


def _actor_id(request: Request | None) -> str | None:
    if request is None:
        return None
    principal = getattr(request.state, "principal", None)
    return str(getattr(principal, "user_id", "") or "") or None


def _xlsx_response(data: bytes, filename: str) -> StreamingResponse:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename) or "audit_plan.xlsx"
    return StreamingResponse(
        io.BytesIO(data),
        media_type=_XLSX,
        headers={"Content-Disposition": f'attachment; filename="{safe}"'},
    )


# ------------------------------------------------------------------ methodology
@router.get("/methodology")
def get_methodology(workspace_id: str):
    ws = _ws(workspace_id)
    current = meth_mod.load_methodology(ws)
    return {
        **meth_mod.methodology_response(current),
        "versions": meth_mod.list_methodology_versions(ws),
    }


@router.put("/methodology")
def put_methodology(
    workspace_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    saved = meth_mod.save_methodology(ws, payload, actor=_actor_id(request))
    return {
        **meth_mod.methodology_response(saved),
        "versions": meth_mod.list_methodology_versions(ws),
    }


@router.post("/methodology/validate")
def validate_methodology(workspace_id: str, payload: dict = Body(...)):
    """Validate an unsaved methodology draft and return effective weights."""
    _ws(workspace_id)
    normalized, errors = meth_mod.validate_methodology(payload)
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "normalized": normalized if not errors else None,
        "effective_weights": meth_mod.effective_weights(normalized) if not errors else [],
    }


@router.post("/methodology/preview")
def preview_methodology_row(workspace_id: str, payload: dict = Body(...)):
    """Run one worked-example row against a draft or saved methodology."""
    ws = _ws(workspace_id)
    raw_meth = payload.get("methodology")
    if raw_meth is not None:
        meth = meth_mod.require_valid_methodology(raw_meth)
    else:
        meth = meth_mod.load_methodology(ws)
        if meth is None:
            raise workspaces.WorkspaceError("No methodology configured yet.")
    row = engine.preview_unit(
        meth,
        factors=dict(payload.get("factors") or {}),
        plan_year=int(payload.get("plan_year") or 2026),
        last_audit_year=payload.get("last_audit_year"),
        override=payload.get("override"),
        override_justification=str(payload.get("override_justification") or ""),
    )
    return {"unit": row, "effective_weights": meth_mod.effective_weights(meth)}


@router.get("/methodology/versions")
def list_methodology_versions(workspace_id: str):
    ws = _ws(workspace_id)
    return {"versions": meth_mod.list_methodology_versions(ws)}


@router.get("/methodology/versions/{version}")
def get_methodology_version(workspace_id: str, version: int):
    ws = _ws(workspace_id)
    record = meth_mod.load_methodology_version(ws, version)
    return meth_mod.methodology_response(record)


@router.get("/methodology/export")
def export_methodology(workspace_id: str, version: int | None = Query(default=None)):
    ws = _ws(workspace_id)
    meth = (
        meth_mod.load_methodology_version(ws, version)
        if version is not None
        else meth_mod.load_methodology(ws)
    )
    if meth is None:
        raise workspaces.WorkspaceError("No methodology configured to export.")
    data = excel_io.export_methodology_xlsx(meth)
    return _xlsx_response(data, f"{ws.dir_name}_methodology_v{meth.get('version', 1)}.xlsx")


@router.post("/methodology/import/preview")
async def preview_methodology_import(
    workspace_id: str, file: UploadFile = File(...)
):
    ws = _ws(workspace_id)
    content = await uploads.read_upload(file)
    return excel_io.preview_import(ws, content, methodology_only=True)


@router.post("/methodology/import/commit")
async def commit_methodology_import(
    workspace_id: str,
    file: UploadFile = File(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    content = await uploads.read_upload(file)
    return excel_io.commit_import(
        ws, content, methodology_only=True, actor=_actor_id(request)
    )


# ------------------------------------------------------------------ assessments
@router.get("/assessments")
def list_assessments(workspace_id: str):
    ws = _ws(workspace_id)
    return {"assessments": store.list_assessments(ws)}


@router.post("/assessments")
def create_assessment(
    workspace_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.create_assessment(
        ws,
        year=payload.get("year"),
        as_of=str(payload.get("as_of") or ""),
        carry_forward_from=payload.get("carry_forward_from"),
        completion_outcomes=payload.get("completion_outcomes"),
        methodology_version=payload.get("methodology_version"),
        actor=_actor_id(request),
    )


@router.get("/assessments/{year}")
def get_assessment(
    workspace_id: str,
    year: int,
    scenario_id: str | None = Query(default=None),
):
    ws = _ws(workspace_id)
    return store.get_assessment(ws, year, scenario_id=scenario_id)


@router.post("/assessments/{year}/lock")
def lock_assessment(workspace_id: str, year: int, request: Request = None):
    ws = _ws(workspace_id)
    return store.lock_assessment(ws, year, actor=_actor_id(request))


@router.post("/assessments/{year}/unlock")
def unlock_assessment(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.unlock_assessment(
        ws, year, reason=str(payload.get("reason") or ""), actor=_actor_id(request)
    )


@router.post("/assessments/{year}/methodology-upgrade/preview")
def preview_methodology_upgrade(
    workspace_id: str,
    year: int,
    payload: dict = Body(default={}),
):
    ws = _ws(workspace_id)
    return store.preview_methodology_upgrade(
        ws, year, target_version=(payload or {}).get("target_version")
    )


@router.post("/assessments/{year}/methodology-upgrade/apply")
def apply_methodology_upgrade(
    workspace_id: str,
    year: int,
    payload: dict = Body(default={}),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.apply_methodology_upgrade(
        ws,
        year,
        target_version=(payload or {}).get("target_version"),
        reason=str((payload or {}).get("reason") or ""),
        actor=_actor_id(request),
    )


# --------------------------------------------------------------- units & scores
@router.post("/assessments/{year}/units")
def add_unit(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.add_unit(ws, year, payload, actor=_actor_id(request))


@router.patch("/assessments/{year}/units/{unit_id}")
def update_unit(
    workspace_id: str,
    year: int,
    unit_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.update_unit(ws, year, unit_id, payload, actor=_actor_id(request))


@router.delete("/assessments/{year}/units/{unit_id}")
def delete_unit(
    workspace_id: str,
    year: int,
    unit_id: str,
    reason: str = Query(default=""),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.delete_unit(ws, year, unit_id, reason=reason, actor=_actor_id(request))


@router.patch("/assessments/{year}/scores")
def update_scores(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    updates = payload.get("updates")
    if updates is None and "unit_id" in payload:
        updates = [payload]
    return store.update_scores(ws, year, updates or [], actor=_actor_id(request))


# --------------------------------------------------------------- audit history
@router.post("/assessments/{year}/history")
def add_history_entry(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.add_history_entry(ws, year, payload, actor=_actor_id(request))


@router.delete("/assessments/{year}/history/{entry_id}")
def delete_history_entry(
    workspace_id: str,
    year: int,
    entry_id: str,
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.delete_history_entry(ws, year, entry_id, actor=_actor_id(request))


# ------------------------------------------- plan lines, deferrals & scenarios
@router.get("/assessments/{year}/plan")
def get_plan(
    workspace_id: str,
    year: int,
    scenario_id: str | None = Query(default=None),
):
    ws = _ws(workspace_id)
    data = store.get_assessment(ws, year, scenario_id=scenario_id)
    return {
        "year": data["year"],
        "locked": data["locked"],
        "plan_lines": data["plan_lines"],
        "deferrals": data["deferrals"],
        "approved_plan_snapshot": data["approved_plan_snapshot"],
        "amendments": data["amendments"],
        "summary": data["summary"],
        "active_scenario_id": data["active_scenario_id"],
        "cycle_years": data["cycle_years"],
    }


@router.post("/assessments/{year}/plan/lines")
def add_plan_line(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.add_plan_line(ws, year, payload, actor=_actor_id(request))


@router.patch("/assessments/{year}/plan/lines/{line_id}")
def update_plan_line(
    workspace_id: str,
    year: int,
    line_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.update_plan_line(ws, year, line_id, payload, actor=_actor_id(request))


@router.post("/assessments/{year}/plan/lines/{line_id}/cancel")
def cancel_plan_line(
    workspace_id: str,
    year: int,
    line_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.cancel_plan_line(
        ws, year, line_id, reason=str(payload.get("reason") or ""), actor=_actor_id(request)
    )


@router.post("/assessments/{year}/plan/lines/{line_id}/occurrences/{occurrence_id}/cancel")
def cancel_occurrence(
    workspace_id: str,
    year: int,
    line_id: str,
    occurrence_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.cancel_occurrence(
        ws,
        year,
        line_id,
        occurrence_id,
        reason=str(payload.get("reason") or ""),
        actor=_actor_id(request),
    )


@router.post("/assessments/{year}/plan/defer")
def add_deferral(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.add_deferral(ws, year, payload, actor=_actor_id(request))


@router.delete("/assessments/{year}/plan/defer/{deferral_id}")
def remove_deferral(
    workspace_id: str,
    year: int,
    deferral_id: str,
    reason: str = Query(default=""),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.remove_deferral(
        ws, year, deferral_id, reason=reason, actor=_actor_id(request)
    )


@router.get("/assessments/{year}/scenarios")
def compare_scenarios(workspace_id: str, year: int):
    ws = _ws(workspace_id)
    return {"scenarios": store.compare_assessment_scenarios(ws, year)}


@router.put("/assessments/{year}/scenarios/{scenario_id}/activate")
def activate_scenario(
    workspace_id: str,
    year: int,
    scenario_id: str,
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.activate_scenario(ws, year, scenario_id, actor=_actor_id(request))


# ------------------------------------------------------------------ change log
@router.get("/assessments/{year}/changes")
def list_changes(
    workspace_id: str,
    year: int,
    source: str | None = Query(default=None),
    entity_id: str | None = Query(default=None),
):
    ws = _ws(workspace_id)
    return {
        "changes": store.list_changes(ws, year, source=source, entity_id=entity_id),
    }


# ---------------------------------------------------------- full import / export
@router.get("/template")
def download_template(
    workspace_id: str,
    year: int | None = Query(default=None),
):
    """Download a blank ``.xlsx`` import template matching the workspace's methodology
    (or a starter template if no methodology is saved yet)."""
    ws = _ws(workspace_id)
    data = excel_io.export_template_xlsx(ws, year=year)
    return _xlsx_response(data, f"{ws.dir_name}_import_template.xlsx")


@router.post("/import/preview")
async def preview_full_import(
    workspace_id: str,
    file: UploadFile = File(...),
    target_year: int | None = Form(default=None),
):
    ws = _ws(workspace_id)
    content = await uploads.read_upload(file)
    return excel_io.preview_import(ws, content, target_year=target_year)


@router.post("/import/commit")
async def commit_full_import(
    workspace_id: str,
    file: UploadFile = File(...),
    target_year: int | None = Form(default=None),
    request: Request = None,
):
    ws = _ws(workspace_id)
    content = await uploads.read_upload(file)
    return excel_io.commit_import(
        ws, content, target_year=target_year, actor=_actor_id(request)
    )


@router.get("/assessments/{year}/export")
def export_assessment(workspace_id: str, year: int):
    ws = _ws(workspace_id)
    data = excel_io.export_assessment_xlsx(ws, year)
    return _xlsx_response(data, f"{ws.dir_name}_{year}.xlsx")
