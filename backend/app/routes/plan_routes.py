"""Annual audit plan & risk assessment API routes (``/api/plan/{workspace_id}/...``).

Every route requires a workspace of kind ``audit_plan`` through
:func:`workspaces.load_workspace`. Audit engagement workspaces are refused the
same way an unknown workspace is refused.
"""

from __future__ import annotations

import asyncio
import io
import re

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse

from .. import uploads, workspaces
from ..agent import runner as agent_runner, store as agent_store
from ..agent.workflows import risk_assessment as risk_workflow
from ..audit_plan import engagements, engine, excel_io, methodology as meth_mod, store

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


# ------------------------------------------------------------ top-down drivers
@router.post("/assessments/{year}/drivers")
def add_driver(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.add_driver(ws, year, payload, actor=_actor_id(request))


@router.patch("/assessments/{year}/drivers/{driver_id}")
def update_driver(
    workspace_id: str,
    year: int,
    driver_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.update_driver(ws, year, driver_id, payload, actor=_actor_id(request))


@router.delete("/assessments/{year}/drivers/{driver_id}")
def delete_driver(
    workspace_id: str,
    year: int,
    driver_id: str,
    reason: str = Query(default=""),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return store.delete_driver(ws, year, driver_id, reason=reason, actor=_actor_id(request))


# --------------------------------------------------- model-assisted revisions
def _revision_view(run: dict) -> dict:
    info = dict(run.get("risk_revision") or {})
    context = dict(run.get("context") or {})
    approvals = list(run.get("approvals") or [])
    pending_approval = next(
        (a for a in approvals if a.get("status") == "pending"), None
    )
    return {
        "run_id": run["id"],
        "status": run.get("status"),
        "mode": run.get("mode"),
        "year": info.get("year") if info.get("year") is not None else context.get("year"),
        "instruction": info.get("instruction") or context.get("instruction") or (run.get("command") or {}).get("text") or "",
        "document_ids": list(info.get("document_ids") or context.get("document_ids") or []),
        "created_at": run.get("created_at") or run.get("started"),
        "finished_at": run.get("finished"),
        "error": run.get("error"),
        "warnings": list(run.get("warnings") or []),
        "summary_markdown": run.get("summary_markdown") or "",
        "preview": info.get("preview"),
        "committed": info.get("committed"),
        "pending_approval": pending_approval,
    }


@router.post("/assessments/{year}/revisions")
async def start_revision(
    workspace_id: str,
    year: int,
    payload: dict = Body(...),
):
    """Start a bounded model revision run through ``risk_assessment_workflow_v1``."""
    ws = _ws(workspace_id)
    instruction = str(payload.get("instruction") or "").strip()
    if not instruction:
        raise workspaces.WorkspaceError("Provide an instruction describing what changed this year.")
    # Validate year, lock status, and attached docs synchronously before starting run
    raw = store._load_raw(ws, year)
    store._require_unlocked(raw, "propose a model revision")
    if not any(u.get("in_scope", True) for u in raw.get("units") or []):
        raise workspaces.WorkspaceError(f"Assessment {year} has no in-scope units to evaluate.")

    doc_ids = [str(d).strip() for d in (payload.get("document_ids") or []) if str(d).strip()]
    known_docs = {str(d.get("id")) for d in ws.documents}
    for doc_id in doc_ids:
        if doc_id not in known_docs:
            raise workspaces.WorkspaceError(f"Attached document '{doc_id}' not found in workspace.")

    mode = str(payload.get("mode") or "permission").strip().lower()
    if mode not in ("permission", "auto"):
        raise workspaces.WorkspaceError("Revision mode must be 'permission' or 'auto'.")

    target_refs = [f"audit_plan:assessment.{int(year)}", *(f"document:{d}" for d in doc_ids)]
    try:
        run = await asyncio.to_thread(
            agent_runner.start_command_run,
            ws,
            mode,
            {
                "source": "tab_button",
                "text": instruction,
                "goal_template": "risk_revision",
                "target_refs": target_refs,
                "generation_mode": "force",
            },
            None,
            {
                "year": int(year),
                "instruction": instruction,
                "document_ids": doc_ids,
            },
        )
    except agent_runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error
    return _revision_view(run)


@router.get("/assessments/{year}/revisions")
def list_revisions(workspace_id: str, year: int):
    ws = _ws(workspace_id)
    store._load_raw(ws, year)
    agent_runner.recover_workspace(ws)
    items: list[dict] = []
    for summary in agent_store.list_runs(ws):
        try:
            full = agent_store.load_run(ws, summary["id"])
        except Exception:
            continue
        wf = (full.get("workflow") or {}).get("definition")
        if wf != risk_workflow.WORKFLOW_ID:
            continue
        view = _revision_view(full)
        if view["year"] == int(year):
            items.append(view)
    return {"revisions": items}


@router.get("/assessments/{year}/revisions/{run_id}")
def get_revision(workspace_id: str, year: int, run_id: str):
    ws = _ws(workspace_id)
    store._load_raw(ws, year)
    agent_runner.recover_workspace(ws)
    run = agent_store.load_run(ws, run_id)
    if (run.get("workflow") or {}).get("definition") != risk_workflow.WORKFLOW_ID:
        raise workspaces.WorkspaceError(f"Revision run '{run_id}' not found.")
    return _revision_view(run)


@router.post("/assessments/{year}/revisions/{run_id}/decide")
async def decide_revision(
    workspace_id: str,
    year: int,
    run_id: str,
    payload: dict = Body(...),
):
    """Accept or reject proposed drivers and unit changes on a paused revision run."""
    ws = _ws(workspace_id)
    store._load_raw(ws, year)
    agent_runner.recover_workspace(ws)
    run = agent_store.load_run(ws, run_id)
    if (run.get("workflow") or {}).get("definition") != risk_workflow.WORKFLOW_ID:
        raise workspaces.WorkspaceError(f"Revision run '{run_id}' not found.")
    pending = next(
        (a for a in (run.get("approvals") or []) if a.get("status") == "pending"),
        None,
    )
    if pending is None:
        raise workspaces.WorkspaceError("This revision run has no pending proposal to review.")

    raw_decisions = payload.get("decisions")
    if raw_decisions is None:
        accepted_ids = {str(i) for i in (payload.get("accepted_item_ids") or [])}
        decisions = [
            {
                "item_id": item["id"],
                "action": "approve" if str(item["id"]) in accepted_ids else "reject",
            }
            for item in pending.get("items") or []
        ]
    else:
        decisions = [
            {
                "item_id": str(d.get("item_id") or d.get("id") or ""),
                "action": str(d.get("action") or d.get("decision") or "reject"),
                **({"spec": d["spec"]} if d.get("spec") is not None else {}),
            }
            for d in raw_decisions
            if isinstance(d, dict)
        ]

    has_live_handle = agent_runner.get_handle(run_id) is not None
    updated = agent_runner.resolve_approval(ws, run_id, pending["id"], decisions)
    if not has_live_handle and updated.get("status") not in agent_store.TERMINAL_STATUSES:
        updated = await asyncio.to_thread(agent_runner.resume_run, ws, run_id)
    return _revision_view(updated)


# ------------------------------------ Phase 5: engagements & plan dashboard
@router.get("/available-engagements")
def list_available_engagements(workspace_id: str):
    """List accessible audit engagement workspaces that can be linked to plan lines."""
    _ws(workspace_id)
    items = workspaces.list_workspaces(kind=workspaces.DEFAULT_WORKSPACE_KIND)
    return {
        "engagements": [
            {
                "id": item["id"],
                "name": item["name"],
                "description": item.get("description") or "",
                "created": item.get("created") or "",
            }
            for item in items
        ]
    }


@router.get("/assessments/{year}/dashboard")
def get_plan_dashboard(workspace_id: str, year: int):
    ws = _ws(workspace_id)
    return engagements.get_dashboard(ws, year)


@router.post("/assessments/{year}/plan/lines/{line_id}/start-engagement")
def start_plan_engagement(
    workspace_id: str,
    year: int,
    line_id: str,
    payload: dict = Body(default={}),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return engagements.start_engagement(
        ws,
        year,
        line_id,
        name=(payload or {}).get("name"),
        description=(payload or {}).get("description"),
        occurrence_id=(payload or {}).get("occurrence_id"),
        actor=_actor_id(request) or "person",
    )


@router.post("/assessments/{year}/plan/lines/{line_id}/link-engagement")
def link_plan_engagement(
    workspace_id: str,
    year: int,
    line_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    target_ws_id = str((payload or {}).get("workspace_id") or "").strip()
    if not target_ws_id:
        raise workspaces.WorkspaceError("workspace_id is required to link an engagement.")
    return engagements.link_engagement(
        ws,
        year,
        line_id,
        workspace_id=target_ws_id,
        occurrence_id=(payload or {}).get("occurrence_id"),
        actor=_actor_id(request) or "person",
    )


@router.delete("/assessments/{year}/plan/lines/{line_id}/link-engagement")
def unlink_plan_engagement(
    workspace_id: str,
    year: int,
    line_id: str,
    occurrence_id: str | None = Query(default=None),
    reason: str = Query(default=""),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return engagements.unlink_engagement(
        ws,
        year,
        line_id,
        occurrence_id=occurrence_id,
        reason=reason,
        actor=_actor_id(request) or "person",
    )


@router.post("/assessments/{year}/plan/lines/{line_id}/complete-outside")
def complete_plan_line_outside(
    workspace_id: str,
    year: int,
    line_id: str,
    payload: dict = Body(...),
    request: Request = None,
):
    ws = _ws(workspace_id)
    return engagements.complete_outside_app(
        ws,
        year,
        line_id,
        opinion=str((payload or {}).get("opinion") or ""),
        reason=str((payload or {}).get("reason") or ""),
        occurrence_id=(payload or {}).get("occurrence_id"),
        actor=_actor_id(request) or "person",
    )
