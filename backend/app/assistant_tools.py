"""The read-only workspace tools, as one surface two callers share.

The Ask coordinator (:mod:`.assistant`) and the steering loop
(:mod:`.agent.agent_loop`) both need to look at the engagement before they
decide anything, and they must see the same thing when they do. This module is
where the schemas and the dispatch for that live: one registry, one set of
bounds, one place a new read is added.

Only reads. Nothing here starts a run, commits an artifact, or reaches the
provider — a caller that wants to change the workspace uses its own mutating
tools, which stay with the caller that owns the policy for them.

The handler bodies still live on :class:`assistant._Session`, which also holds
the coordinator's chat-artifact channel; this module composes that session with
the artifact-index reads the action planner already had, and returns plain
JSON-safe dicts rather than the coordinator's ``(content, artifact)`` pair.
"""

from __future__ import annotations

from typing import Any

from . import web_research
from .audit_plan import assistant_read as plan_read
from .workspaces import AUDIT_PLAN_WORKSPACE_KIND, Workspace

#: The reads the loop is given. Includes bounded read-only local compute
#: (``run_python``) so the steering loop can inspect data hypotheses or test
#: Polars logic before authoring or editing Data Tests, findings, or revisions
#: (``run_analytics`` is already a registered compute action reachable through
#: ``run_action``). It runs locally with ``record_artifacts=False`` and returns
#: bounded model previews without creating chat artifacts or mutating the
#: workspace. ``query_table`` stays the chat's: its declarative spec is the
#: largest read schema (1,101 characters, resent every turn) and the 6d spike's
#: loop called it 8 times against 110 for ``run_python``, which answers the
#: same questions.
#: ``get_latest_run`` stays the chat's: the loop reads runs with its own
#: ``inspect_run``, whose run id may be omitted for the latest.
LOOP_READ_TOOL_NAMES = (
    "get_audit_progress",
    "inspect_audit_artifacts",
    "search_documents",
    "get_document_records",
    "search_work_product",
    "read_document",
    "get_table_schemas",
    "get_table_profile",
    "run_python",
    "list_artifacts",
    "get_artifact",
)

#: Reads both registries now define, whose handler here is the artifact
#: session's. The coordinator registers its own read-only variant of these —
#: same records, no operations block, because a chat turn answers questions and
#: hands work over as a brief. The loop steers capabilities and spends that
#: vocabulary, so ownership is named rather than left to which branch of
#: :meth:`ReadToolSession.dispatch` happens to be tested first.
ARTIFACT_READ_TOOL_NAMES = ("list_artifacts", "get_artifact")

#: Read tools offered to the steering loop inside an ``audit_plan`` workspace.
PLAN_LOOP_READ_TOOL_NAMES = (
    *plan_read.PLAN_READ_TOOL_NAMES,
    "search_documents",
    "read_document",
)

#: Labels for the activity strip, keyed by tool name.
TOOL_LABELS = {
    "get_audit_progress": "Reading audit progress",
    "get_latest_run": "Reading the latest run",
    "inspect_audit_artifacts": "Reading audit artifacts",
    "search_documents": "Searching documents",
    "get_document_records": "Reading document records",
    "search_work_product": "Searching a work product",
    "read_document": "Reading a written document",
    "get_table_schemas": "Reading table schemas",
    "get_table_profile": "Profiling a table",
    "query_table": "Querying a table",
    "run_python": "Running a Polars check",
    "list_artifacts": "Listing current artifacts",
    "get_artifact": "Reading an artifact",
    **plan_read.PLAN_TOOL_LABELS,
    **web_research.WEB_TOOL_LABELS,
}


def loop_tool_schemas(*, workspace_kind: str = "audit") -> list[dict]:
    """Wire schemas for the reads the loop may make, in a stable order."""

    from . import assistant
    from .agent import action_tools

    available = {
        str(schema["function"]["name"]): schema
        for schema in [*assistant.TOOLS, *plan_read.PLAN_READ_TOOL_SCHEMAS, *action_tools.TOOL_SCHEMAS]
    }
    # ``action_tools`` comes second so its wording wins for the two names both
    # registries define: the loop is the caller those descriptions were written
    # for.
    wanted = list(
        PLAN_LOOP_READ_TOOL_NAMES
        if workspace_kind == AUDIT_PLAN_WORKSPACE_KIND
        else LOOP_READ_TOOL_NAMES
    )
    if web_research.is_enabled():
        wanted.extend(web_research.WEB_TOOL_NAMES)
    missing = [name for name in wanted if name not in available]
    if missing:
        raise RuntimeError(
            "Loop read tools name schemas that are not registered: "
            + ", ".join(missing)
        )
    return [available[name] for name in wanted]


class ReadToolSession:
    """Dispatch for one caller's reads, with a per-request frame cache."""

    def __init__(
        self,
        workspace: Workspace,
        *,
        chat_id: str | None = None,
        names: tuple[str, ...] | None = None,
    ):
        from . import assistant
        from .agent import action_tools

        self.workspace = workspace
        base_names = (
            PLAN_LOOP_READ_TOOL_NAMES
            if getattr(workspace, "kind", "audit") == AUDIT_PLAN_WORKSPACE_KIND
            else LOOP_READ_TOOL_NAMES
        )
        default_names = (
            (*base_names, *web_research.WEB_TOOL_NAMES)
            if web_research.is_enabled()
            else base_names
        )
        self.names = tuple(names if names is not None else default_names)
        self._assistant = assistant._Session(
            workspace, chat_id=chat_id, record_artifacts=False, isolate_python=True
        )
        # The action planner's catalog argument only feeds
        # ``get_action_definitions``, which is not one of the reads offered
        # here; the artifact reads it also owns need nothing from it.
        self._artifacts = action_tools.ActionToolSession(workspace, [])

    def dispatch(self, name: str, args: dict) -> dict[str, Any]:
        """Run one read and return its model-facing content.

        Raises :class:`WorkspaceError` (or whatever the handler raised) rather
        than swallowing it: the caller decides whether a failed read is a tool
        error handed back to the model or a run-ending fault.
        """

        from . import assistant

        if name not in self.names:
            raise LookupError(f"Unknown read tool '{name}'.")
        if name in plan_read.PLAN_READ_TOOL_NAMES:
            return plan_read.dispatch_plan_read(self.workspace, name, args)
        if name in assistant.READ_TOOL_REGISTRY and name not in ARTIFACT_READ_TOOL_NAMES:
            handler = assistant.READ_TOOL_REGISTRY[name].handler
            content, _artifact = getattr(self._assistant, handler)(args)
            return content if isinstance(content, dict) else {"result": content}
        result = self._artifacts.dispatch(name, args)
        # ``ActionToolSession`` reports failures as a payload; the loop wants
        # the same shape every other read raises with.
        if isinstance(result, dict) and set(result) == {"error"}:
            raise ValueError(str(result["error"]))
        return result


__all__ = [
    "ARTIFACT_READ_TOOL_NAMES",
    "LOOP_READ_TOOL_NAMES",
    "PLAN_LOOP_READ_TOOL_NAMES",
    "TOOL_LABELS",
    "ReadToolSession",
    "loop_tool_schemas",
]
