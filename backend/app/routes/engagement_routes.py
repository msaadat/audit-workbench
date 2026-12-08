"""Starting an engagement: what the agent would do, and recording the brief."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, HTTPException, Query

from .. import (
    criteria,
    engagement,
    engagement_overview,
    engagement_progress,
    engagement_record,
    projection_cache,
    workspaces,
)
from ..agent import file_graph, runner

router = APIRouter(prefix="/api", tags=["engagement"])


@router.get("/engagement/plan")
def get_engagement_plan(
    template: str = Query(engagement.DEFAULT_TEMPLATE),
    mode: str = Query("auto"),
):
    """The outcomes, gates, destination, and measured cost of a goal template.

    Read-only and workspace-independent: this is what an auditor sees *before*
    a workspace exists.
    """
    return engagement.plan_preview(template, mode)


@router.get("/workspaces/{workspace_id}/engagement/record")
def get_engagement_record(workspace_id: str):
    """What this engagement filed, in the order each work product settled.

    A projection of runs and their milestones — no state of its own.

    Kept between requests while nothing under the workspace changes: the shell
    asks for it on open and after every commit, and drawing it is the most
    expensive read the workspace has.
    """
    ws = workspaces.load_workspace(workspace_id)
    return projection_cache.cached(
        ws.root, "engagement_record", lambda: engagement_record.record(ws)
    )


@router.get("/workspaces/{workspace_id}/engagement/overview")
def get_engagement_overview(workspace_id: str):
    """Where the engagement stands, heading by heading, for the binder's
    Overview. Kept between requests while nothing under the workspace changes.
    """
    ws = workspaces.load_workspace(workspace_id)
    return projection_cache.cached(
        ws.root, "engagement_overview", lambda: engagement_overview.overview(ws)
    )


@router.get("/workspaces/{workspace_id}/engagement/status")
def get_engagement_status(workspace_id: str):
    """Phase and section states, derived from committed workspace state.

    Read by the workspace shell and the console rail. It moved here from
    `/dashboard/status` when the dashboard was removed: the status never
    described the dashboard, only the engagement behind it.
    """
    ws = workspaces.load_workspace(workspace_id)
    return projection_cache.cached(
        ws.root,
        "engagement_status",
        lambda: engagement_progress.engagement_status_payload(ws),
    )


@router.post("/workspaces/{workspace_id}/engagement/brief")
def put_engagement_brief(workspace_id: str, brief: dict = Body(...)):
    """Record a brief as planning context.

    The brief contains optional engagement details only. Planning derives its
    objective and scope from the engagement material.
    """
    ws = workspaces.load_workspace(workspace_id)
    return engagement.apply_brief(ws, brief)


@router.get("/workspaces/{workspace_id}/engagement/current")
def preview_current(
    workspace_id: str,
    files: list[str] = Query(...),
    mode: str = Query("auto"),
    force: bool = Query(False),
):
    """What bringing these files up to date would run, and what it would leave
    as it stands. Reads only."""

    ws = workspaces.load_workspace(workspace_id)
    plan = file_graph.plan(ws, files)
    return file_graph.preview(ws, plan, mode=mode, force=force)


@router.post("/workspaces/{workspace_id}/engagement/current")
async def make_current(workspace_id: str, payload: dict = Body(...)):
    """Bring the files named up to date (framework 4e): a run planned from each
    file backwards, which stops at whatever already meets a need, however it
    was made."""

    ws = workspaces.load_workspace(workspace_id)
    plan = file_graph.plan(ws, list(payload.get("files") or []))
    if not plan.outcomes:
        raise workspaces.WorkspaceError(" ".join(plan.notes) or "Nothing brings these files up to date.")
    mode = str(payload.get("mode") or "auto")
    try:
        return await asyncio.to_thread(
            runner.start_command_run,
            ws,
            mode if mode in {"auto", "permission"} else "auto",
            file_graph.command(plan, force=bool(payload.get("force"))),
            context=dict(plan.context),
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error


@router.get("/workspaces/{workspace_id}/engagement/criteria-sources")
def get_criteria_sources(workspace_id: str):
    """The files this engagement's criteria come from, and every file that
    could be one."""

    return criteria.sources_payload(workspaces.load_workspace(workspace_id))


@router.put("/workspaces/{workspace_id}/engagement/criteria-sources")
def put_criteria_sources(workspace_id: str, payload: dict = Body(...)):
    """Declare which files hold the criteria: the report reads only these, and
    bringing the report up to date never drafts a file of another kind."""

    ws = workspaces.load_workspace(workspace_id)
    return criteria.set_sources(ws, list(payload.get("sources") or []))
