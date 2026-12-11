"""The read-only workspace tools the steering loop looks with.

The loop — in a chat, every typed message is a turn of it — has to look at the
engagement before it decides anything. This module is where the schemas and
the dispatch for that live: one registry, one set of bounds, one place a new
read is added.

Only reads. Nothing here starts a run, commits an artifact, or reaches the
provider — the loop's mutating tools are its own (:mod:`.agent.loop_tools`).

The handler bodies live on :class:`assistant._Session`, which also keeps a chat
turn's tables and charts as chat artifacts; this module composes that session
with the artifact-index reads the action planner already had, and returns
plain JSON-safe dicts (with the artifact, for a chat turn, beside them).
"""

from __future__ import annotations

from typing import Any

from . import mcp_connectors, web_research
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

#: Reads a chat turn adds. A turn of the chat's agent answers the auditor
#: directly, so a table or chart it shows them is kept in the chat, rerunnable,
#: and ``query_table`` — the declarative read a reply most often shows — is
#: offered beside ``run_python``. A loop working outside a chat is not sent its
#: schema.
CHAT_READ_TOOL_NAMES = ("query_table",)

#: Reads both registries define, whose handler here is the artifact session's:
#: the loop steers capabilities and spends the operations vocabulary those
#: records carry, so ownership is named rather than left to which branch of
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


def loop_tool_schemas(*, workspace_kind: str = "audit", chat: bool = False) -> list[dict]:
    """Wire schemas for the reads the loop may make, in a stable order.

    ``chat`` adds the reads a turn of the chat's agent has
    (:data:`CHAT_READ_TOOL_NAMES`).
    """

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
    if chat and workspace_kind != AUDIT_PLAN_WORKSPACE_KIND:
        wanted.extend(CHAT_READ_TOOL_NAMES)
    missing = [name for name in wanted if name not in available]
    if missing:
        raise RuntimeError(
            "Loop read tools name schemas that are not registered: "
            + ", ".join(missing)
        )
    # Tools of any configured MCP servers, whose schemas are the servers' own.
    return [*(available[name] for name in wanted), *mcp_connectors.tool_schemas()]


class ReadToolSession:
    """Dispatch for one caller's reads, with a per-request frame cache."""

    def __init__(
        self,
        workspace: Workspace,
        *,
        chat_id: str | None = None,
        names: tuple[str, ...] | None = None,
        chat: bool = False,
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
        if chat and names is None and getattr(workspace, "kind", "audit") != AUDIT_PLAN_WORKSPACE_KIND:
            default_names = (*default_names, *CHAT_READ_TOOL_NAMES)
        if names is None:
            default_names = (*default_names, *mcp_connectors.tool_names())
        self.names = tuple(names if names is not None else default_names)
        # A chat turn keeps what it computed as chat artifacts it may show;
        # elsewhere a result is a preview the model reads and nothing more.
        self._assistant = assistant._Session(
            workspace, chat_id=chat_id, record_artifacts=chat, isolate_python=True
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

        return self.dispatch_result(name, args)[0]

    def dispatch_result(self, name: str, args: dict) -> tuple[dict[str, Any], dict | None]:
        """Like :meth:`dispatch`, with the chat artifact the read made, if any.

        Only a chat session (``chat=True``) makes artifacts: a table or chart
        from ``query_table`` or ``run_python`` that the turn may show the
        auditor.
        """

        from . import assistant

        if name not in self.names:
            raise LookupError(f"Unknown read tool '{name}'.")
        if mcp_connectors.owns(name):
            return mcp_connectors.call(name, args), None
        if name in plan_read.PLAN_READ_TOOL_NAMES:
            return plan_read.dispatch_plan_read(self.workspace, name, args), None
        if name in assistant.READ_TOOL_REGISTRY and name not in ARTIFACT_READ_TOOL_NAMES:
            handler = assistant.READ_TOOL_REGISTRY[name].handler
            content, artifact = getattr(self._assistant, handler)(args)
            content = content if isinstance(content, dict) else {"result": content}
            return content, artifact if isinstance(artifact, dict) else None
        result = self._artifacts.dispatch(name, args)
        # ``ActionToolSession`` reports failures as a payload; the loop wants
        # the same shape every other read raises with.
        if isinstance(result, dict) and set(result) == {"error"}:
            raise ValueError(str(result["error"]))
        return result, None


__all__ = [
    "ARTIFACT_READ_TOOL_NAMES",
    "CHAT_READ_TOOL_NAMES",
    "LOOP_READ_TOOL_NAMES",
    "PLAN_LOOP_READ_TOOL_NAMES",
    "TOOL_LABELS",
    "ReadToolSession",
    "loop_tool_schemas",
]
