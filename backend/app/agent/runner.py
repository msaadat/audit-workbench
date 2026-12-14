"""Agent run process launch, active-handle registry, and control surface.

This module owns run *processes*, not run behavior. It creates a durable
record, enforces one live run per workspace and the process-wide cap, launches
one daemon thread per run, and exposes the control surface
(pause/resume/cancel/approve/respond/steer/retry/continue) through the
in-memory :class:`RunHandle` registry. Every transition is persisted through
:mod:`.store` so the frontend can replay events and a restarted backend can
resume an interrupted run.

Scheduling itself belongs to the engines. :func:`_execute` asks
:mod:`.routing` for the run's explicit engine and dispatches to exactly one of
them: the domain-neutral workflow scheduler, the action-graph scheduler, or
the retained folder-intake protocol runner. No engine is inferred from record
shape, and a record without a supported engine fails closed.
"""

from __future__ import annotations

import os
import re
import threading

from .. import debug_store, llm, stage_status
from ..workspaces import Workspace, WorkspaceError
from . import store
from .runtime import submit_approval_response, submit_interaction_response


class AgentBusyError(RuntimeError):
    """Another run is already active (per-workspace or global limit)."""


class RunHandle:
    """In-memory control state for one live run."""

    def __init__(self, workspace_id: str, run_id: str, owner_id: str = ""):
        self.workspace_id = workspace_id
        self.owner_id = owner_id
        self.run_id = run_id
        self.parent_run_id: str | None = None
        self.thread: threading.Thread | None = None
        self.starting = False
        self.cancel = threading.Event()
        self.cancel_context: dict = {}
        self.pause_requested = threading.Event()
        self.resume = threading.Event()
        self.approval_resolved = threading.Event()
        self.decisions: dict[str, list] = {}
        self.inbox: list[str] = []
        self.command_queue: list[dict] = []
        self.command_queued = threading.Event()
        self.interaction_resolved = threading.Event()
        self.interaction_responses: dict[str, dict] = {}
        self.lock = threading.Lock()

    @classmethod
    def child_of(cls, parent: "RunHandle", run_id: str) -> "RunHandle":
        """Control state for a child run driven on its parent's thread.

        The two halves are split on who the control is *for*. Stopping is for
        the request as a whole — cancelling or pausing the loop must stop the
        child it is waiting on — so those objects are shared. Answering is for
        one run — an approval or a clarification belongs to the child that
        asked, and a steering message belongs to the loop — so each handle owns
        its own inbox, queue, decisions and responses.
        """

        child = cls(parent.workspace_id, run_id, owner_id=parent.owner_id)
        child.parent_run_id = parent.run_id
        child.thread = parent.thread
        child.cancel = parent.cancel
        child.cancel_context = parent.cancel_context
        child.pause_requested = parent.pause_requested
        child.resume = parent.resume
        return child


_HANDLES: dict[str, RunHandle] = {}
_HANDLES_LOCK = threading.Lock()


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name) or default))
    except ValueError:
        return default


def _max_concurrent() -> int:
    """The process-wide ceiling: a resource limit, not a fairness rule."""
    return _int_env("AGENT_MAX_CONCURRENT", 4)


def _max_concurrent_per_user() -> int:
    """How many runs one auditor may have in flight.

    Defaults to one, which is the behaviour a single-user installation always
    had.  It is the per-user limit rather than the global one that expresses
    "wait for your run to finish" — before this, one auditor's run made every
    other auditor on the server wait too.
    """
    return _int_env("AGENT_MAX_CONCURRENT_PER_USER", 1)


def _admission_error(live: list["RunHandle"], owner_id: str) -> str | None:
    """Why this run cannot start now, or ``None`` if it may."""
    if len([h for h in live if h.owner_id == owner_id]) >= _max_concurrent_per_user():
        return (
            "You already have an agent run in progress. Wait for it to finish, "
            "or pause or cancel it first."
        )
    if len(live) >= _max_concurrent():
        return (
            "The server is running as many agent runs as it is configured to "
            "handle. Try again shortly."
        )
    return None


def _is_live(handle: RunHandle) -> bool:
    return bool(handle.starting or (handle.thread and handle.thread.is_alive()))


def _live_handles_locked() -> list[RunHandle]:
    live = [h for h in _HANDLES.values() if _is_live(h)]
    seen: set[int] = set()
    distinct = []
    for handle in live:
        key = id(handle.thread) if handle.thread is not None else id(handle)
        if key in seen:
            continue
        seen.add(key)
        distinct.append(handle)
    return distinct


def live_handles() -> list[RunHandle]:
    """One handle per live worker thread (or starting reservation).

    A child run driven in process by the steering loop registers its own handle
    on the loop's thread, so that it can be approved and answered by run id.
    Admission counts *threads*, though: the workspace still has one run in
    flight, and counting the child again would make the loop look like two.
    """

    with _HANDLES_LOCK:
        return _live_handles_locked()


def _reserve_handle(
    workspace: Workspace, run_id: str, *, busy_message: str
) -> RunHandle:
    """Atomically enforce per-workspace and process limits before routing/launch.

    ``resolve_route`` can take several seconds before ``_launch`` starts the
    worker thread. Holding a ``starting`` handle across that window closes the
    race where two concurrent requests both pass admission on the same workspace.
    """
    with _HANDLES_LOCK:
        live = _live_handles_locked()
        if any(h.workspace_id == workspace.id for h in live):
            raise AgentBusyError(busy_message)
        refusal = _admission_error(live, workspace.owner_id)
        if refusal:
            raise AgentBusyError(refusal)
        handle = RunHandle(workspace.id, run_id, owner_id=workspace.owner_id)
        handle.starting = True
        _HANDLES[run_id] = handle
        return handle


def _release_handle(run_id: str, handle: RunHandle) -> None:
    with _HANDLES_LOCK:
        if _HANDLES.get(run_id) is handle:
            _HANDLES.pop(run_id, None)


def get_handle(run_id: str) -> RunHandle | None:
    with _HANDLES_LOCK:
        handle = _HANDLES.get(run_id)
        if handle and _is_live(handle):
            return handle
    return None


def live_run_ids() -> set[str]:
    """Every run id with a live worker thread or starting reservation, child runs included.

    Not :func:`live_handles`, which keeps one handle per *thread* for
    admission: a steering-loop child shares its parent's thread, so the dedupe
    there dropped whichever of the two came second, and recovery then marked a
    running child interrupted on every run listing.
    """

    with _HANDLES_LOCK:
        return {
            run_id
            for run_id, handle in _HANDLES.items()
            if _is_live(handle)
        }


def recover_workspace(workspace: Workspace) -> list[str]:
    """Mark runs orphaned by a restart as interrupted (idempotent)."""
    return store.recover_orphans(workspace, live_run_ids())


# ------------------------------------------------------------ control surface
def start_run(
    workspace: Workspace,
    mode: str,
    context: dict | None = None,
    parent_run_id: str | None = None,
    kind: str = store.INTAKE_RUN_KIND,
    chat_id: str | None = None,
    source_message_id: str | None = None,
) -> dict:
    """Start the one retained protocol run: a staged folder-intake batch.

    Every other request is a command run. ``start_command_run`` classifies it
    once and routing selects the engine; there is no fixed-stage pipeline
    behind this entry point any more.
    """
    recover_workspace(workspace)
    if kind not in store.PROTOCOL_RUN_KINDS:
        raise WorkspaceError("Unknown agent run kind.")
    model_profiles = llm.model_profile_snapshot()
    run = store.new_run(
        workspace, mode, context, parent_run_id, kind=kind,
        chat_id=chat_id, source_message_id=source_message_id,
    )
    run["model_profiles"] = model_profiles
    run["model_profiles_snapshotted"] = True
    handle = _reserve_handle(
        workspace,
        run["id"],
        busy_message=(
            "An agent run is already active in this workspace. Wait for it, "
            "or pause/cancel it first."
        ),
    )
    try:
        store.save_run(workspace, run)
        store.append_event(workspace, run["id"], "run_status", {"status": "queued"})
        _launch(workspace, run["id"], handle=handle)
    except Exception:
        _release_handle(run["id"], handle)
        raise
    return run


def start_command_run(
    workspace: Workspace,
    mode: str,
    command: dict,
    parent_run_id: str | None = None,
    context: dict | None = None,
    pending_commands: list[dict] | None = None,
) -> dict:
    """Start the unified engagement command runner.

    Creates a schema-v2 run and classifies it exactly once, here, before the
    worker thread starts: `routing.resolve_route` persists one normalized route
    and the selected engine, promoting the record to schema-v3 when the route is
    a workflow. A command naming outcomes therefore reaches the UI with its full
    stage list already visible and without spending a model turn; a command that
    is a sentence reaches the steering loop, which decides on the thread with
    the workspace in front of it.
    """
    recover_workspace(workspace)
    if not llm.agent_status()["configured"]:
        raise llm.LLMError(
            "The agent's LLM is not configured. Set an API key for the "
            "assistant provider (or AGENT_PROVIDER/AGENT_MODEL) first."
        )
    command = dict(command)
    context = dict(context or {})
    if not command.get("planning_basis_run_id") and not context.get("planning_basis_run_id"):
        basis_run_id = str((workspace.planning or {}).get("agent_run_id") or "").strip()
        if basis_run_id:
            context["planning_basis_run_id"] = basis_run_id
    model_profiles = llm.model_profile_snapshot()
    run = store.new_command_run(
        workspace, mode, command, parent_run_id=parent_run_id, context=context
    )
    # A resumed run must use the exact provider/model identities selected at
    # creation even if local settings change while it is paused.
    run["model_profiles"] = model_profiles
    run["model_profiles_snapshotted"] = True
    if pending_commands:
        # Written before the thread starts: a live worker holds its record in
        # memory and saves over anything added beside it.
        run["pending_commands"] = [dict(item) for item in pending_commands]
    # One live run per workspace, a per-user limit, and a process-wide ceiling.
    # Reserved before resolve_route so concurrent requests queue behind this run
    # rather than launching a duplicate worker during routing.
    handle = _reserve_handle(
        workspace,
        run["id"],
        busy_message=(
            "An agent run is already active in this workspace. New chat commands "
            "are queued on that run."
        ),
    )
    try:
        store.save_run(workspace, run)
        from .routing import resolve_route

        resolve_route(workspace, run)
        store.append_event(workspace, run["id"], "run_status", {"status": "queued"})
        _launch(workspace, run["id"], handle=handle)
    except Exception:
        _release_handle(run["id"], handle)
        raise
    return run


def resume_run(workspace: Workspace, run_id: str) -> dict:
    run = store.load_run(workspace, run_id)
    handle = get_handle(run_id)
    if handle is not None:
        handle.pause_requested.clear()
        handle.resume.set()
        return run
    if run["status"] in store.TERMINAL_STATUSES:
        raise WorkspaceError("This run has finished; start a follow-up run instead.")
    recover_workspace(workspace)
    run = store.load_run(workspace, run_id)
    reserved = _reserve_handle(
        workspace,
        run_id,
        busy_message=(
            "An agent run is already active in this workspace. Wait for it, "
            "or pause/cancel it first."
        ),
    )
    try:
        _launch(workspace, run_id, handle=reserved)
    except Exception:
        _release_handle(run_id, reserved)
        raise
    return run


def _carried_target_refs(workflow_state: dict) -> list[str]:
    """Target refs a linked run must inherit, including a resolved table scope.

    A workflow scope resolved during the run — an analysis run's answered scope
    checkpoint, for example — is part of what "the same request" means, and the
    durable command only carries target refs, so scoped tables travel as
    ``table:<name>`` refs.
    """
    refs = [str(value) for value in workflow_state.get("target_refs") or []]
    refs.extend(
        f"table:{value}"
        for value in (workflow_state.get("scope") or {}).get("tables") or []
    )
    return list(dict.fromkeys(refs))


def retry_run(
    workspace: Workspace,
    run_id: str,
    *,
    target_refs: list[str] | None = None,
    instruction: str | None = None,
) -> dict:
    """Start a fresh linked attempt without rewriting the failed run ledger.

    ``target_refs`` narrows the retry to part of what the linked command
    covered; without it the retry carries the same refs it did, which is what
    Retry has always meant. ``instruction`` says what should be different this
    time and lands on the new run's context, from where routing copies it into
    scope and the five steerable presets resolve it as a declared source.

    An instruction deliberately defeats the rejection seed in
    ``unit_pipeline._linked_repair_seed``: that seed is only reused under an
    exact execution identity, and the manifest hash is part of it, so a retry
    carrying an instruction never loads the previous rejection. That is the
    right way round — the instruction *is* the seed, and it says something the
    validator's own errors could not.
    """
    previous = store.load_run(workspace, run_id)
    # A partly failed run is retryable too. Structural readiness keeps whatever
    # it already committed, so retrying reattempts only the unsettled work.
    if previous.get("status") not in ("failed", "completed_with_failures"):
        raise WorkspaceError("Only a failed run can be retried.")
    command, context = linked_retry_command(
        previous, target_refs=target_refs, instruction=instruction
    )
    return start_command_run(
        workspace,
        previous["mode"],
        command,
        parent_run_id=previous["id"],
        context=context,
    )


def linked_retry_command(
    previous: dict,
    *,
    target_refs: list[str] | None = None,
    instruction: str | None = None,
) -> tuple[dict, dict]:
    """The command and context a linked second attempt at ``previous`` carries.

    Shared by the auditor's Retry and by the loop's ``rerun_units``, which
    differ only in who decides the narrowing and who runs the result: one
    starts a top-level run, the other a child of the loop. What "the same
    request, again" means is written here, once.
    """

    # Command-ness, not engine: a run that failed while its route was still
    # pending has no engine yet and is still retryable as the same command.
    if not store.is_command_run(previous):
        raise WorkspaceError("This run type cannot be retried as a command.")
    original = previous.get("command") or {}
    previous_workflow = previous.get("workflow") or {}
    command = {
        "source": original.get("source") or "chat",
        "text": original.get("text") or "",
        "goal_template": original.get("goal_template"),
        "parent_command_id": original.get("id"),
        "chat_id": previous.get("chat_id") or original.get("chat_id"),
        "source_message_id": previous.get("source_message_id") or original.get("source_message_id"),
        "context_refs": list(original.get("context_refs") or []),
        "planning_basis_run_id": previous.get("planning_basis_run_id"),
        "requested_outcomes": list(previous_workflow.get("requested_outcomes") or []),
        "target_refs": [
            str(value) for value in target_refs if str(value or "").strip()
        ] if target_refs else _carried_target_refs(previous_workflow),
        # Structural readiness keeps successful siblings; carrying a prior
        # ``force`` mode into retry would unnecessarily repeat them.
        "generation_mode": "reuse_existing",
    }
    context = dict(previous.get("context") or {})
    text = str(instruction or "").strip()
    if text:
        context["instruction"] = text
    else:
        # A retry with nothing new to say does not inherit what the last attempt
        # was told: the instruction belongs to the ask that carried it.
        context.pop("instruction", None)
    return command, context


def continue_audit(workspace: Workspace, run_id: str) -> dict:
    """Start a linked workflow from a terminal run's deterministic open items."""
    previous = store.load_run(workspace, run_id)
    if previous.get("engine") != store.WORKFLOW_ENGINE:
        raise WorkspaceError("Only a workflow run can continue audit outcomes.")
    # Any terminal run that named remaining outcomes can be continued. Gating
    # this on one status used to close the resume path on exactly the runs that
    # needed it — a run that failed a single unit knew what was left and could
    # only be retried whole.
    if previous.get("status") not in store.TERMINAL_STATUSES:
        raise WorkspaceError("Only a finished run can be continued.")
    workflow_state = previous.get("workflow") or {}
    outcomes = list(workflow_state.get("next_outcomes") or [])
    if not outcomes:
        raise WorkspaceError("This run has no remaining workflow outcomes to continue.")
    return start_command_run(
        workspace,
        previous["mode"],
        {
            "source": "follow_up",
            "text": "Continue the open audit work from the linked run.",
            "requested_outcomes": outcomes,
            "target_refs": _carried_target_refs(workflow_state)
            or ["workspace:current"],
            "generation_mode": "reuse_existing",
            "parent_command_id": (previous.get("command") or {}).get("id"),
            "chat_id": previous.get("chat_id"),
            "source_message_id": previous.get("source_message_id"),
        },
        parent_run_id=run_id,
        context={"continued_from_run_id": run_id},
    )


def notify_evidence_available(
    workspace: Workspace,
    *,
    document_ids: list[str] | None = None,
    request_ids: list[str] | None = None,
    test_ids: list[str] | None = None,
    reason: str = "evidence_updated",
) -> dict:
    """Publish targeted evidence invalidation to affected workflow runs."""
    document_ids = list(dict.fromkeys(str(value) for value in document_ids or []))
    explicit_requests = {str(value) for value in request_ids or []}
    explicit_tests = {str(value) for value in test_ids or []}
    documents_by_id = {str(item.get("id")): item for item in workspace.documents}

    def normalized(value: object) -> str:
        return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())

    document_texts = [
        (
            document_id,
            normalized(
                f"{documents_by_id[document_id].get('source') or ''} "
                f"{documents_by_id[document_id].get('title') or ''} "
                f"{documents_by_id[document_id].get('category') or ''}"
            ),
        )
        for document_id in document_ids
        if document_id in documents_by_id
    ]
    affected = []
    for request in workspace.evidence_requests:
        request_id = str(request.get("id") or "")
        test_id = str(request.get("document_test_id") or "")
        identifier = normalized(request.get("transaction_identifier"))
        kinds = [normalized(value) for value in request.get("missing_document_types") or []]
        exact_matching_document_ids = [
            document_id
            for document_id, text in document_texts
            if identifier and identifier in text
        ]
        type_matching_document_ids = [
            document_id
            for document_id, text in document_texts
            if kinds and any(kind and kind in text for kind in kinds)
        ]
        matching_document_ids = list(
            dict.fromkeys([*exact_matching_document_ids, *type_matching_document_ids])
        )
        matches_document = bool(matching_document_ids)
        if request_id in explicit_requests or test_id in explicit_tests or matches_document:
            request["_matching_document_ids"] = matching_document_ids
            request["_exact_matching_document_ids"] = exact_matching_document_ids
            affected.append(request)
    # Exact transaction-identifier matches are safe to attach automatically;
    # category-only or multiple matches remain an auditor selection.
    from .. import doc_tests
    from .workflow import canonical_sha1

    availability_sha1 = canonical_sha1(
        [
            {
                key: item.get(key)
                for key in ("id", "sha1", "category", "title", "text_state")
            }
            for item in workspace.documents
        ]
    )
    availability_changed = False
    for request in affected:
        if request.get("evidence_availability_sha1") != availability_sha1:
            request["evidence_availability_sha1"] = availability_sha1
            request["updated"] = workspace._updated_now()
            availability_changed = True
    if availability_changed:
        workspace.save()

    for request in affected:
        identifier = normalized(request.get("transaction_identifier"))
        request.pop("_matching_document_ids", None)
        matches = list(request.pop("_exact_matching_document_ids", []))
        if not identifier or len(matches) != 1:
            continue
        test_id = str(request.get("document_test_id") or "")
        item_id = str(request.get("item_id") or "")
        if test_id and item_id and doc_tests.exists(workspace, test_id):
            doc_tests.attach_document(workspace, test_id, item_id, matches[0])
    blocked_units = sorted(
        {
            str(item.get("blocked_unit_id"))
            for item in affected
            if item.get("blocked_unit_id")
        }
    )
    payload = {
        "reason": reason,
        "document_ids": document_ids,
        "request_ids": sorted({str(item.get("id")) for item in affected}),
        "document_test_ids": sorted({str(item.get("document_test_id")) for item in affected if item.get("document_test_id")}),
        "blocked_unit_ids": blocked_units,
        "workspace_revision": workspace.revision,
    }
    live_ids = {handle.run_id for handle in live_handles() if handle.workspace_id == workspace.id}
    for summary in store.list_runs(workspace)[:50]:
        run_id = str(summary.get("id") or "")
        try:
            run = store.load_run(workspace, run_id)
        except WorkspaceError:
            continue
        known_units = {
            unit.get("id")
            for stage in (run.get("workflow") or {}).get("stages") or []
            for unit in stage.get("units") or []
        }
        if run_id in live_ids or known_units.intersection(blocked_units):
            store.append_event(workspace, run_id, "evidence_available", payload)
    return payload


def pause_run(workspace: Workspace, run_id: str) -> dict:
    run = store.load_run(workspace, run_id)
    handle = get_handle(run_id)
    if handle is None:
        raise WorkspaceError("This run is not currently executing.")
    handle.pause_requested.set()
    return run


def cancel_run(
    workspace: Workspace, run_id: str, *, reason: str = "",
    actor: str = "auditor", source: str = "api",
) -> dict:
    run = store.load_run(workspace, run_id)
    handle = get_handle(run_id)
    cancellation = {
        "actor": str(actor or "auditor"), "source": str(source or "api"),
        "reason": str(reason or "").strip() or None,
        "requested_at": store.utcnow(),
    }
    if handle is not None:
        handle.cancel_context = cancellation
        handle.cancel.set()
        handle.resume.set()  # unblock a paused/approval wait so it can die
        return run
    if run["status"] in store.TERMINAL_STATUSES:
        return run
    run["status"] = "cancelled"
    run["finished"] = store.utcnow()
    run["cancellation"] = {**cancellation, "cancelled_at": run["finished"]}
    if isinstance(run.get("command"), dict):
        from . import ledger

        for action in run.get("actions") or []:
            if action.get("status") in {
                "proposed", "ready", "awaiting_input", "awaiting_confirmation",
                "blocked",
            }:
                ledger.transition(action, "cancelled")
        ledger.project_action_plan(run)
        run["command"]["status"] = "cancelled"
    store.save_run(workspace, run)
    store.append_event(
        workspace, run_id, "run_status",
        {"status": "cancelled", "cancellation": run["cancellation"]},
    )
    return run


def resolve_approval(
    workspace: Workspace, run_id: str, approval_id: str, decisions: list
) -> dict:
    return submit_approval_response(
        workspace,
        run_id,
        approval_id,
        decisions,
        handle=get_handle(run_id),
    )


def resolve_interaction(
    workspace: Workspace, run_id: str, interaction_id: str, response: dict
) -> dict:
    return submit_interaction_response(
        workspace,
        run_id,
        interaction_id,
        response,
        handle=get_handle(run_id),
    )


def steer(
    workspace: Workspace,
    run_id: str,
    content: str,
    *,
    chat_id: str | None = None,
    source_message_id: str | None = None,
    context_refs: list[dict] | None = None,
    target_refs: list[str] | None = None,
    run_context: dict | None = None,
    goal_template: str | None = None,
    requested_outcomes: list[str] | None = None,
    generation_mode: str | None = None,
) -> dict:
    """A message to a run: steering while it's live, a persisted note while
    paused, or a linked follow-up run once it has finished.

    ``generation_mode`` travels with the command rather than being inferred
    from its text: a button that means "redraft this one" has said so already,
    and leaving it to the force-phrase table would make the button's behaviour
    depend on the sentence someone happened to write on it.
    """
    content = str(content or "").strip()
    if not content:
        raise WorkspaceError("Say what the agent should do.")
    run = store.load_run(workspace, run_id)

    if store.is_command_run(run) and run["status"] in store.TERMINAL_STATUSES:
        follow_up = start_command_run(
            workspace, run["mode"],
            {"source": "follow_up", "text": content, "goal_template": goal_template,
             "parent_command_id": (run.get("command") or {}).get("id"),
             "chat_id": chat_id, "source_message_id": source_message_id,
             "context_refs": list(context_refs or []),
             "target_refs": list(target_refs or []),
             "requested_outcomes": list(requested_outcomes or []),
             **({"generation_mode": generation_mode} if generation_mode else {})},
            parent_run_id=run_id,
            context=run_context,
        )
        return {"handled": "follow_up_run", "run": follow_up}

    # A live steering loop is the one command run a message can change course
    # rather than queue behind. It reads its inbox at the top of every turn, so
    # "skip that row" or "do this one again" reaches the thing that decides what
    # runs next instead of waiting for it to finish deciding.
    if (
        store.is_command_run(run)
        and run.get("engine") == store.AGENT_ENGINE
        and run["status"] not in store.TERMINAL_STATUSES
        and get_handle(run_id) is not None
    ):
        handle = get_handle(run_id)
        with handle.lock:
            handle.inbox.append(content)
        store.append_event(
            workspace,
            run_id,
            "message",
            {"message": {"role": "user", "content": content, "at": store.utcnow()}},
        )
        return {"handled": "steering", "run": run}

    # A child workflow running inline on a live steering loop's thread never
    # drains a command queue on exit; deliver non-interview messages to the
    # parent loop's inbox so steering reaches its next turn instead of vanishing.
    if (
        store.is_command_run(run)
        and run.get("engine") != store.AGENT_ENGINE
        and run["status"] not in store.TERMINAL_STATUSES
        and not (run.get("interview") or {}).get("pending_question")
        and run.get("parent_run_id")
    ):
        parent_id = str(run["parent_run_id"])
        parent_handle = get_handle(parent_id)
        if parent_handle is not None:
            try:
                parent = store.load_run(workspace, parent_id)
            except WorkspaceError:
                parent = None
            if (
                parent is not None
                and parent.get("engine") == store.AGENT_ENGINE
                and parent["status"] not in store.TERMINAL_STATUSES
            ):
                with parent_handle.lock:
                    parent_handle.inbox.append(content)
                store.append_event(
                    workspace,
                    parent_id,
                    "message",
                    {"message": {"role": "user", "content": content, "at": store.utcnow()}},
                )
                return {"handled": "steering", "run": parent}

    if store.is_command_run(run):
        command = {
            "id": f"cmd_{__import__('uuid').uuid4().hex[:12]}", "source": "follow_up",
            "text": content, "goal_template": goal_template, "submitted_at": store.utcnow(),
            "status": "queued", "parent_command_id": (run.get("command") or {}).get("id"),
            "chat_id": chat_id, "source_message_id": source_message_id,
            "context_refs": list(context_refs or []),
            "target_refs": list(target_refs or []),
            "requested_outcomes": list(requested_outcomes or []),
            "run_context": dict(run_context or {}),
            **({"generation_mode": generation_mode} if generation_mode else {}),
        }
        handle = get_handle(run_id)
        if handle is not None:
            with handle.lock:
                handle.command_queue.append(command)
                in_memory = len(handle.command_queue)
            handle.command_queued.set()
        else:
            in_memory = 0
            run.setdefault("pending_commands", []).append(command)
            store.save_run(workspace, run)
        store.append_event(workspace, run_id, "command_queued", {"command": command})
        # Both halves of the queue: a live handle holds new requests in memory
        # until an engine drains them, so counting the record alone put every
        # request "first in line".
        position = len(run.get("pending_commands") or []) + in_memory
        return {
            "handled": "queued_command", "run": run, "command": command,
            "position": max(1, position),
        }

    # The only non-command run left is folder intake: an operational import,
    # not an engagement command. Once it has finished, text entered in the
    # shared assistant drawer starts the unified command runner instead of
    # replaying the same completed batch. Any other terminal non-command record
    # is a pre-cutover shape and fails closed rather than being replayed.
    if run["status"] in store.TERMINAL_STATUSES:
        if run.get("engine") != store.INTAKE_ENGINE:
            raise WorkspaceError(
                "This run predates the supported agent run schema; start a new "
                "request instead."
            )
        follow_up = start_command_run(
            workspace,
            run["mode"],
            {"source": "follow_up", "text": content, "parent_command_id": None},
            parent_run_id=run_id,
        )
        return {"handled": "follow_up_run", "run": follow_up}

    handle = get_handle(run_id)
    if handle is not None:
        with handle.lock:
            handle.inbox.append(content)
        # The worker persists and emits it at the next checkpoint; emit a
        # provisional event now so the drawer shows the message immediately.
        store.append_event(
            workspace,
            run_id,
            "message",
            {"message": {"role": "user", "content": content, "at": store.utcnow()}},
        )
        return {"handled": "steering", "run": run}

    # Paused/interrupted with no thread: persist directly (no write contention).
    run["messages"].append(
        {"role": "user", "content": content, "at": store.utcnow(), "handled": False}
    )
    store.save_run(workspace, run)
    store.append_event(
        workspace,
        run_id,
        "message",
        {"message": run["messages"][-1]},
    )
    return {"handled": "queued", "run": run}


def _run_engine(workspace: Workspace, run: dict, handle: RunHandle) -> None:
    """Dispatch one loaded run to exactly one engine and drive it to a stop.

    The one engine switch in the process. A top-level run reaches it on its own
    thread through :func:`_execute`; a child run of the steering loop reaches it
    inline through :func:`run_child_run`, on the loop's thread. Both paths get
    the same engines, the same routing, and the same fail-closed rule for a
    record whose engine is missing or unsupported.
    """

    from .routing import dispatch_engine

    # One classification per run: `dispatch_engine` only finalizes a pending
    # route or finishes a run whose route selects no engine. It never infers an
    # engine from `kind`, `schema_version`, or the presence of a workflow
    # record.
    engine = dispatch_engine(workspace, run, handle)
    if engine is None:
        return  # the route selected no engine; the run is finished
    if engine == store.INTAKE_ENGINE:
        from .intake_runner import IntakeRunner

        IntakeRunner(workspace, run, handle).execute()
    elif engine == store.WORKFLOW_ENGINE:
        from .workflow_dispatch import build_workflow_runner

        build_workflow_runner(workspace, run, handle).execute()
    elif engine == store.AGENT_ENGINE:
        from .agent_loop import AgentLoop

        AgentLoop(workspace, run, handle).execute()
    else:
        raise WorkspaceError(f"Agent run engine is {engine!r} or unsupported.")


def run_child_run(
    workspace: Workspace,
    parent_run: dict,
    command: dict,
    context: dict | None = None,
) -> dict:
    """Create, route, execute inline, and return one child command run.

    No thread is started and ``start_command_run`` is not called, so the
    one-live-run rule holds by construction: the workspace still has exactly one
    worker thread, and it is the parent's. Everything else about the child is an
    ordinary command run — its own record, its own route, its own sidecars, its
    own receipts — which is what makes the loop's work indistinguishable from
    the same work asked for directly.
    """

    parent_handle = get_handle(parent_run["id"])
    if parent_handle is None:
        raise WorkspaceError("A child run needs a live parent run.")
    child_command = {
        **dict(command),
        "chat_id": parent_run.get("chat_id"),
        "source_message_id": parent_run.get("source_message_id"),
        "parent_command_id": (parent_run.get("command") or {}).get("id"),
    }
    child_context = dict(context or {})
    basis = str(parent_run.get("planning_basis_run_id") or "").strip()
    if basis and not child_context.get("planning_basis_run_id"):
        child_context["planning_basis_run_id"] = basis
    child = store.new_command_run(
        workspace,
        parent_run["mode"],
        child_command,
        parent_run_id=parent_run["id"],
        context=child_context,
    )
    # A child is part of the parent's request and must reach the provider with
    # the identities the request was admitted under, not whatever local settings
    # say now.
    child["model_profiles"] = parent_run.get("model_profiles") or llm.model_profile_snapshot()
    child["model_profiles_snapshotted"] = True
    store.save_run(workspace, child)
    from .routing import resolve_route

    try:
        resolve_route(workspace, child)
    except Exception as error:
        # A child that cannot be routed is a finished child, not a record left
        # queued forever: the loop is handed the refusal and the ledger says
        # what happened to the run it asked for.
        child["status"] = "failed"
        child["error"] = str(error)
        child["finished"] = store.utcnow()
        store.save_run(workspace, child)
        store.append_event(
            workspace, child["id"], "run_status",
            {"status": "failed", "error": str(error)},
        )
        parent_children = parent_run.setdefault("children", [])
        if child["id"] not in parent_children:
            parent_children.append(child["id"])
            store.save_run(workspace, parent_run)
        raise
    store.append_event(workspace, child["id"], "run_status", {"status": "queued"})
    children = parent_run.setdefault("children", [])
    if child["id"] not in children:
        children.append(child["id"])
        store.save_run(workspace, parent_run)
    # Announce the child immediately so any client streaming the parent run
    # refreshes its transcript and tracks the child while it executes.
    store.append_event(
        workspace,
        parent_run["id"],
        "child_run",
        {"run_id": child["id"], "status": "queued"},
    )
    return _drive_child(workspace, child, parent_handle)


def run_child_run_resume(
    workspace: Workspace, parent_run: dict, child: dict
) -> dict:
    """Drive a child run left non-terminal by a crash to its own stop.

    The loop resumes its children before it decides anything else, so a request
    that was interrupted mid-stage continues that stage rather than planning
    around a run whose record is still open.
    """

    parent_handle = get_handle(parent_run["id"])
    if parent_handle is None:
        raise WorkspaceError("A child run needs a live parent run.")
    if child.get("status") in store.TERMINAL_STATUSES:
        return child
    return _drive_child(workspace, child, parent_handle)


def _drive_child(
    workspace: Workspace, child: dict, parent_handle: RunHandle
) -> dict:
    """Run one child record on its parent's thread, under its own handle."""

    handle = RunHandle.child_of(parent_handle, child["id"])
    with _HANDLES_LOCK:
        _HANDLES[child["id"]] = handle
    try:
        _run_engine(workspace, child, handle)
    finally:
        with handle.lock:
            stranded, handle.command_queue = handle.command_queue[:], []
        handle.command_queued.clear()
        if stranded:
            try:
                latest_child = store.load_run(workspace, child["id"])
                latest_child.setdefault("pending_commands", []).extend(stranded)
                store.save_run(workspace, latest_child)
            except Exception:
                pass
        with _HANDLES_LOCK:
            if _HANDLES.get(child["id"]) is handle:
                _HANDLES.pop(child["id"], None)
    return store.load_run(workspace, child["id"])


def _launch(
    workspace: Workspace, run_id: str, *, handle: RunHandle | None = None
) -> None:
    """Start the run thread, handing it the workspace rather than an ID.

    A daemon thread has no request context, so in multi-user mode it has no
    principal and cannot resolve an ID to a root.  It does not need to: the
    caller already holds an authorized ``Workspace``, and re-reading it from
    disk is what ``reload()`` is for.
    """
    handle = handle or RunHandle(workspace.id, run_id, owner_id=workspace.owner_id)
    thread = threading.Thread(
        target=_execute, args=(workspace, run_id, handle), daemon=True,
        name=f"agent-run-{run_id}",
    )
    with _HANDLES_LOCK:
        handle.thread = thread
        _HANDLES[run_id] = handle
        thread.start()
        handle.starting = False


def _execute(seed: Workspace, run_id: str, handle: RunHandle) -> None:
    workspace_id = seed.id
    try:
        workspace = seed.reload()
        run = store.load_run(workspace, run_id)
        with debug_store.trace_context(
            workspace_id=workspace_id, workspace_root=str(workspace.root), run_id=run_id, chat_id=run.get("chat_id"),
            purpose="agent_run", trigger="agent.run.worker",
        ):
            debug_store.capture_structural_state(workspace, trigger="run_start", run_id=run_id)
            try:
                _run_engine(workspace, run, handle)
            finally:
                debug_store.capture_structural_state(workspace, trigger="run_completion", run_id=run_id)
    except Exception as error:  # last-resort: never leave a run stuck 'active'
        try:
            workspace = seed.reload()
            run = store.load_run(workspace, run_id)
            if run["status"] not in store.TERMINAL_STATUSES:
                run["status"] = "failed"
                run["error"] = str(error)
                run["finished"] = store.utcnow()
                store.save_run(workspace, run)
                store.append_event(
                    workspace, run_id, "run_status",
                    {"status": "failed", "error": str(error)},
                )
        except Exception:
            pass
    finally:
        with _HANDLES_LOCK:
            current = _HANDLES.get(run_id)
            if current is handle:
                _HANDLES.pop(run_id, None)
        # Whatever the run committed, including sidecars written after its last
        # workspace save, is in what the stored stage status must now answer.
        try:
            stage_status.mark_dirty(seed)
        except Exception:
            pass
        try:
            workspace = seed.reload()
            finished = store.load_run(workspace, run_id)
            # A follow-up queued while the run was live sits on the handle until
            # an engine drains it, and only the action path ever did. Whatever an
            # engine left there is carried onto the record here, or it would
            # leave with the handle and the chat would show it queued forever.
            with handle.lock:
                stranded, handle.command_queue = handle.command_queue[:], []
            handle.command_queued.clear()
            if stranded:
                finished.setdefault("pending_commands", []).extend(stranded)
                store.save_run(workspace, finished)
            if store.is_command_run(finished) and finished["status"] == "cancelled":
                _hold_queue_after_cancel(workspace, finished)
            elif store.is_command_run(finished) and finished["status"] in store.TERMINAL_STATUSES:
                _launch_next_command(workspace, finished)
        except Exception:
            pass


def _hold_queue_after_cancel(workspace: Workspace, run: dict) -> None:
    """A run the auditor stopped does not hand its queue on.

    The queue holds "do this after the current run". After a stop that is no
    longer what was asked: the oldest request — often one the auditor had
    already overtaken — used to start the moment the run died, while the newer
    ones were left behind on the cancelled record. Each is settled as not run,
    with the reason, and the chat offers to send it again.
    """

    pending = list(run.get("pending_commands") or [])
    if not pending:
        return
    for command in pending:
        command["status"] = "not_run"
        command["not_run_reason"] = "The run it was queued behind was stopped."
    run["pending_commands"] = []
    run.setdefault("unrun_commands", []).extend(pending)
    store.save_run(workspace, run)
    store.append_event(
        workspace, run["id"], "commands_not_run",
        {"command_ids": [command.get("id") for command in pending], "reason": "cancelled"},
    )


def _launch_next_command(workspace: Workspace, run: dict) -> None:
    pending = run.get("pending_commands") or []
    if not pending:
        return
    command, rest = pending[0], pending[1:]
    run["pending_commands"] = []
    store.save_run(workspace, run)
    try:
        # The rest of the queue travels with the run that starts now. Left on
        # this finished record, nothing would ever start them: only a run's own
        # end launches its queue.
        started = start_command_run(
            workspace, run["mode"], command, parent_run_id=run["id"],
            context=command.get("run_context") or {},
            **({"pending_commands": rest} if rest else {}),
        )
    except Exception as error:
        run = store.load_run(workspace, run["id"])
        run["pending_commands"] = [command, *rest]
        run.setdefault("warnings", []).append(f"Queued command could not start yet: {error}")
        store.save_run(workspace, run)
        return
    run = store.load_run(workspace, run["id"])
    run.setdefault("launched_commands", {})[str(command.get("id") or "")] = started["id"]
    for item in rest:
        run.setdefault("forwarded_commands", {})[str(item.get("id") or "")] = started["id"]
    store.save_run(workspace, run)
