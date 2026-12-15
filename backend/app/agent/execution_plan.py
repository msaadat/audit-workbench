"""One plan shape for every run: what it is doing, step by step.

A run's plan used to be three shapes — ``plan.stages`` (the task projection),
``workflow.stages`` (the capability graph) and nothing at all for the steering
loop — and each surface picked one. This is the one the chat reads, projected
on read from the records that own the facts, never stored:

* **graph** — a workflow run's stages, deterministic and scheduler-owned.
  Stages already current are not steps: they collapse into ``reused``.
  A stage that expanded no units while its readiness said it could not run is
  ``blocked`` with that reason, not a success that changed nothing.
* **agent** — the steering loop's own steps, written with ``update_plan`` the
  way coding agents keep a to-do list. The model owns the wording and order;
  the ledger owns a step's status wherever the step bound work: a child run
  or action started while the step was in progress belongs to it, and the
  step is ``done`` only if what it bound committed. Work no step was in
  progress for is still shown, as an unplanned step, so a plan can never hide
  a run the request started.

Step statuses: ``pending``, ``running``, ``done``, ``skipped``, ``blocked``,
``failed``.
"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from ..workspaces import WorkspaceError
from . import store

#: What the model may say about a step.
MODEL_STATUSES = ("pending", "in_progress", "completed")
#: Steps one plan may hold, and how long a title may be.
MAX_STEPS = 12
MAX_TITLE_CHARS = 120
#: Refs carried on a step; the rest are counted.
MAX_STEP_REFS = 6

_STAGE_STATUS = {
    "queued": "pending",
    "running": "running",
    "succeeded": "done",
    "skipped": "skipped",
    "blocked": "blocked",
    "review_required": "blocked",
    "failed": "failed",
    "cancelled": "failed",
}
#: A stage still marked running in a run that is no longer running stopped
#: part-way: claiming it is in flight reports progress that is not happening.
_HALTED = {
    "failed": "failed",
    "completed_with_failures": "failed",
    "cancelled": "failed",
    "interrupted": "blocked",
    "paused": "blocked",
}
_FAILED_RUNS = {"failed", "cancelled", "completed_with_failures"}


def project(workspace: Any, run: dict) -> dict | None:
    """The run's plan, or ``None`` when it has none worth showing."""

    if run.get("engine") == "agent":
        return _agent_plan(workspace, run)
    if (run.get("workflow") or {}).get("stages") is not None:
        return graph_plan(run)
    return None


def step_count(run: dict) -> dict | None:
    """How many steps the plan has, from the record alone.

    For the chat's folded turn line, which is drawn for every turn of every
    chat and so cannot afford ``project``'s reads of the child runs. Counts
    what was planned: a stage, or a step the agent wrote and did not drop.
    """

    if run.get("engine") == "agent":
        count = sum(1 for step in (run.get("agent_plan") or {}).get("steps") or [] if not step.get("removed"))
        return {"source": "agent", "count": count} if count else None
    stages = (run.get("workflow") or {}).get("stages")
    return {"source": "graph", "count": len(stages)} if stages else None


# --------------------------------------------------------------------------- #
# The capability graph
# --------------------------------------------------------------------------- #
def graph_plan(run: dict) -> dict:
    workflow = run.get("workflow") or {}
    run_status = str(run.get("status") or "")
    stages = list(workflow.get("stages") or [])
    by_capability = {
        str(stage.get("capability") or ""): stage
        for stage in stages
        if stage.get("capability")
    }
    steps = [
        _stage_step(stage, run_status, run.get("error"), by_capability=by_capability)
        for stage in stages
    ]
    reused = [str(item) for item in workflow.get("reused_capabilities") or []]
    return {
        "source": "graph",
        "summary": _run_title(run),
        "steps": steps,
        "reused": reused,
        "reused_summary": (
            f"{len(reused)} prerequisite{'' if len(reused) == 1 else 's'} already up to date"
            if reused else ""
        ),
    }


def _parent_stages_being_created_first_time(
    refs: list[str], by_capability: Mapping[str, dict] | None
) -> bool:
    """Whether every referenced parent stage is creating missing work for the first time.

    A downstream stage whose readiness is vacuously ``satisfied`` before any
    upstream records exist (for example ``analysis.inputs_ready`` when no
    analysis definitions exist yet) gets scheduled as ``parent_rescheduled``.
    When none of its referenced parents existed before this run, describing it
    as "being redone because … are being rewritten" contradicts reality.
    """
    if not refs or not by_capability:
        return False
    matched = [by_capability[ref] for ref in refs if ref in by_capability]
    if len(matched) != len(refs):
        return False
    return all(
        stage.get("scheduled_because") == "not_satisfied"
        and (stage.get("readiness_before") or {}).get("state") == "missing"
        for stage in matched
    )


def _stage_step(
    stage: dict,
    run_status: str,
    run_error: object,
    *,
    by_capability: Mapping[str, dict] | None = None,
) -> dict:
    status = _STAGE_STATUS.get(str(stage.get("status") or ""), "pending")
    if status == "running" and run_status in _HALTED:
        status = _HALTED[run_status]
    units = [_unit(unit, run_status, run_error) for unit in stage.get("units") or []]
    # Pipeline stages run their units sorted by id; the list follows suit.
    units.sort(key=lambda unit: unit["id"])
    readiness = stage.get("readiness_before") or {}
    reasons = [str(item) for item in readiness.get("reasons") or []]
    reason = ""
    if not units and status == "done" and readiness.get("state") not in (None, "satisfied"):
        # It ran and expanded nothing although readiness said it was not
        # satisfied: it could not do its work, which is not "done".
        status = "blocked"
        reason = reasons[0] if reasons else "Nothing it could run."
    elif not stage.get("started_at") or status in {"blocked", "failed"}:
        # Readiness is what the scheduler saw before the stage began; on a
        # stage that already ran it is stale, unless it is why it stopped.
        reason = reasons[0] if reasons else ""
    settled = sum(1 for unit in units if unit["status"] in {"succeeded", "skipped"})
    refs = list(
        dict.fromkeys(
            str(ref)
            for unit in stage.get("units") or []
            if unit.get("status") == "succeeded"
            for ref in unit.get("result_refs") or []
        )
    )
    step = {
        "id": str(stage.get("id") or stage.get("capability") or ""),
        "title": str(stage.get("title") or stage.get("capability") or ""),
        "status": status,
        "capability": stage.get("capability"),
        # A single unit counting "1/1" is noise; fan-out is worth a count.
        "detail": f"{settled}/{len(units)}" if len(units) > 1 else "",
        "reason": reason,
        "started_at": stage.get("started_at"),
        "duration_ms": _duration(stage.get("started_at"), stage.get("finished_at")),
        "artifacts": refs[:MAX_STEP_REFS],
        "units": units,
    }
    blocking_on = [str(item) for item in readiness.get("blocking_on") or []]
    if blocking_on and status == "pending":
        step["waiting_on"] = blocking_on
    scheduled_because = stage.get("scheduled_because")
    scheduled_refs = [str(item) for item in stage.get("scheduled_because_refs") or []]
    if scheduled_because == "parent_rescheduled" and _parent_stages_being_created_first_time(
        scheduled_refs, by_capability
    ):
        if status == "pending" and scheduled_refs and not step.get("waiting_on"):
            step["waiting_on"] = scheduled_refs
    elif scheduled_because in {"named", "parent_rescheduled"}:
        step["scheduled_because"] = scheduled_because
        step["scheduled_because_refs"] = scheduled_refs
    return step


def _unit(unit: dict, run_status: str, run_error: object) -> dict:
    status = str(unit.get("status") or "queued")
    error = unit.get("error")
    if status == "running" and run_status in {"failed", "completed_with_failures"}:
        status, error = "failed", error or run_error
    elif status == "running" and run_status == "cancelled":
        status = "cancelled"
    return {
        "id": str(unit.get("id") or ""),
        "title": str(unit.get("title") or unit.get("id") or ""),
        "status": status,
        "attempts": unit.get("attempts"),
        "error": error,
    }


# --------------------------------------------------------------------------- #
# The agent's own steps
# --------------------------------------------------------------------------- #
def write_steps(run: dict, steps: list[dict], *, now: str) -> list[dict]:
    """Replace the loop's plan with ``steps``, keeping what carries over.

    A step keeps its id and its in-progress windows across rewrites when its
    title is unchanged, so binding by time survives the model re-sending the
    whole list. A step dropped after it was started is kept, marked removed:
    work it bound must still be shown under the step that started it.
    """

    cleaned = _validated(steps)
    plan = run.setdefault("agent_plan", {"steps": [], "next_id": 1})
    previous = {_key(step["title"]): step for step in plan.get("steps") or [] if not step.get("removed")}
    kept: list[dict] = []
    for item in cleaned:
        step = previous.pop(_key(item["title"]), None)
        if step is None:
            step = {"id": f"step-{plan.get('next_id', 1)}", "title": item["title"], "windows": []}
            plan["next_id"] = int(plan.get("next_id", 1)) + 1
        step["title"] = item["title"]
        _set_status(step, item["status"], now)
        kept.append(step)
    for step in previous.values():
        if step.get("windows"):
            _set_status(step, "pending", now)
            kept.append({**step, "removed": True})
    plan["steps"] = kept
    plan["updated_at"] = now
    return [{"title": step["title"], "status": step["status"]} for step in kept if not step.get("removed")]


def open_steps(run: dict) -> list[str]:
    """Titles of the loop's steps not yet completed."""

    return [
        step["title"]
        for step in (run.get("agent_plan") or {}).get("steps") or []
        if not step.get("removed") and step.get("status") != "completed"
    ]


def _validated(steps: object) -> list[dict]:
    if not isinstance(steps, list) or not steps:
        raise ValueError("Send the whole plan: a list of steps, each with a title and a status.")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"Keep the plan to {MAX_STEPS} steps or fewer: steps are outcomes, not tool calls.")
    cleaned: list[dict] = []
    seen: set[str] = set()
    for item in steps:
        if not isinstance(item, dict):
            raise TypeError("Each step is an object with a title and a status.")
        title = re.sub(r"\s+", " ", str(item.get("title") or item.get("step") or "")).strip()
        status = str(item.get("status") or "pending").strip()
        if not title:
            raise ValueError("Every step needs a title.")
        if status not in MODEL_STATUSES:
            raise ValueError(f"A step's status is one of {', '.join(MODEL_STATUSES)}.")
        title = title[:MAX_TITLE_CHARS]
        if _key(title) in seen:
            raise ValueError(f"'{title}' is in the plan twice.")
        seen.add(_key(title))
        cleaned.append({"title": title, "status": status})
    if sum(1 for item in cleaned if item["status"] == "in_progress") > 1:
        raise ValueError("Only one step is in progress at a time.")
    return cleaned


def _key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def _set_status(step: dict, status: str, now: str) -> None:
    windows = step.setdefault("windows", [])
    open_window = bool(windows) and windows[-1][1] is None
    if status == "in_progress" and not open_window:
        windows.append([now, None])
    elif status != "in_progress" and open_window:
        windows[-1][1] = now
    step["status"] = status


def _agent_plan(workspace: Any, run: dict) -> dict | None:
    steps = [step for step in (run.get("agent_plan") or {}).get("steps") or []]
    work = _bound_work(workspace, run)
    if not steps and not work:
        return None
    active = str(run.get("status") or "") not in store.TERMINAL_STATUSES
    bound: dict[str, list[dict]] = {}
    unplanned: list[dict] = []
    for item in work:
        owner = _owner(steps, item["at"])
        if owner is None:
            unplanned.append(item)
        else:
            bound.setdefault(owner["id"], []).append(item)
    projected: list[tuple[str, dict]] = []
    for step in steps:
        items = bound.get(step["id"], [])
        if step.get("removed") and not items:
            continue
        first = (step.get("windows") or [[None]])[0][0]
        projected.append((first or "", _agent_step(step, items, active)))
    for item in unplanned:
        projected.append((item["at"], _agent_step(None, [item], active)))
    # Unplanned work sits where it happened, between the steps around it.
    ordered = [step for _, step in sorted(projected, key=lambda pair: pair[0] or "~")] if unplanned else [
        step for _, step in projected
    ]
    return {
        "source": "agent",
        "summary": _run_title(run),
        "steps": ordered,
        "reused": [],
        "reused_summary": "",
    }


def _owner(steps: list[dict], at: str) -> dict | None:
    for step in steps:
        for start, end in step.get("windows") or []:
            if start and start <= at and (end is None or at < end):
                return step
    return None


def _bound_work(workspace: Any, run: dict) -> list[dict]:
    """Every child run and action the loop started, with when it started."""

    work: list[dict] = []
    for run_id in run.get("children") or []:
        try:
            child = store.load_run(workspace, str(run_id))
        except WorkspaceError:
            continue
        work.append({"kind": "run", "at": str(child.get("created") or ""), "run": child})
    for action in run.get("actions") or []:
        at = str(
            action.get("requested_at") or action.get("started_at")
            or action.get("prepared_at") or action.get("finished_at") or ""
        )
        work.append({"kind": "action", "at": at, "action": action})
    work.sort(key=lambda item: item["at"])
    return work


def _agent_step(step: dict | None, items: list[dict], active: bool) -> dict:
    """A loop step, with its status taken from the work it bound."""

    from .loop_tools import run_account

    model_status = str((step or {}).get("status") or "completed")
    runs = [item["run"] for item in items if item["kind"] == "run"]
    actions = [item["action"] for item in items if item["kind"] == "action"]
    title = str((step or {}).get("title") or _work_title(items[0]))
    refs: list[str] = []
    committed = 0
    open_work = False
    failures: list[str] = []
    nothing: list[str] = []
    for child in runs:
        status = str(child.get("status") or "")
        if status not in store.TERMINAL_STATUSES:
            open_work = True
            continue
        if status in _FAILED_RUNS:
            failures.append(str(child.get("error") or f"The run {status.replace('_', ' ')}."))
        account = run_account(child)
        for entry in account["committed"]:
            committed += int(entry.get("units") or 0)
            refs.extend(entry.get("refs") or [])
        if not account["committed"] and status not in _FAILED_RUNS:
            reasons = [reason for entry in account["nothing_to_do"] for reason in entry.get("reasons") or []]
            nothing.append(reasons[0] if reasons else "Nothing needed doing.")
    for action in actions:
        status = str(action.get("status") or "")
        if status in {"succeeded"}:
            committed += 1
            refs.extend(str(ref) for ref in action.get("result_refs") or [])
        elif status in {"failed", "cancelled"}:
            failures.append(str(action.get("error") or f"{action.get('type')} {status}."))
        elif status != "skipped":
            open_work = True
    reason = ""
    if not items:
        # Reading, researching, answering: nothing to check it against, so the
        # model's word stands, as in any coding agent's to-do list.
        status = {"pending": "pending", "in_progress": "running", "completed": "done"}[model_status]
        if not active and status == "running":
            status, reason = "skipped", "Left unfinished."
    elif open_work:
        status = "running" if active else "blocked"
    elif failures:
        status, reason = "failed", failures[0]
    elif not committed:
        status, reason = "blocked", nothing[0] if nothing else "Nothing was committed."
    elif model_status == "completed" or not active:
        status = "done"
    else:
        status = "running"
    windows = (step or {}).get("windows") or []
    closed = bool(windows) and windows[-1][1] is not None
    detail = ""
    if committed:
        detail = f"{committed} item{'' if committed == 1 else 's'} committed"
    refs = list(dict.fromkeys(refs))
    return {
        "id": str((step or {}).get("id") or f"unplanned:{_work_id(items[0])}"),
        "title": title,
        "status": status,
        "detail": detail,
        "reason": reason,
        "started_at": windows[0][0] if windows else (items[0]["at"] if items else None),
        "duration_ms": _duration(windows[0][0], windows[-1][1]) if closed else None,
        "child_run_id": runs[0]["id"] if runs else None,
        "artifacts": refs[:MAX_STEP_REFS],
        "runs": [
            {
                "run_id": child.get("id"),
                "title": _run_title(child),
                "status": child.get("status"),
                "steps": graph_plan(child)["steps"] if (child.get("workflow") or {}).get("stages") else [],
            }
            for child in runs
        ],
        "actions": [
            {
                "action_id": action.get("id"),
                "type": action.get("type"),
                "title": action.get("title") or str(action.get("type") or "").replace("_", " "),
                "status": action.get("status"),
                "error": action.get("error"),
            }
            for action in actions
        ],
        **({"unplanned": True} if step is None else {}),
        **({"removed": True} if (step or {}).get("removed") else {}),
    }


def _work_title(item: dict) -> str:
    if item["kind"] == "run":
        return _run_title(item["run"])
    action = item["action"]
    return str(action.get("title") or str(action.get("type") or "Action").replace("_", " ").capitalize())


def _work_id(item: dict) -> str:
    return str(item["run"].get("id") if item["kind"] == "run" else item["action"].get("id"))


def _run_title(run: dict) -> str:
    return str(
        (run.get("command") or {}).get("text")
        or (run.get("goal") or {}).get("objective")
        or run.get("kind")
        or "Run"
    )[:200]


def _duration(started: object, finished: object) -> int | None:
    if not started or not finished:
        return None
    from datetime import datetime

    try:
        start = datetime.fromisoformat(str(started))
        end = datetime.fromisoformat(str(finished))
    except ValueError:
        return None
    return max(0, int((end - start).total_seconds() * 1000))
