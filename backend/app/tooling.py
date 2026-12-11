"""Shared bounded workspace-metadata tools for model-facing profiles.

Profiles decide which tools they expose. This module owns the schemas and the
local implementations for metadata reads that are safe for both chat and
action planning; it intentionally contains no row-preview, query, sandbox, or
mutation capability.
"""

from __future__ import annotations

from . import model_context, profiler
from .workspaces import Workspace, WorkspaceError


CATEGORY_SAMPLE_MAX = 30
#: How many artifact-index entries one listing may carry. It lives here
#: rather than with the action planner because both the planner and the
#: chat's read tools advertise it in a tool schema, and this module is
#: the one they can both import without a cycle.
MAX_ARTIFACTS = 50

#: ``get_artifact``'s parameters, shared by the two registries that define it.
#: ``column``, ``value`` and ``offset`` narrow a requirement register only.
GET_ARTIFACT_PARAMETERS = {
    "type": "object",
    "properties": {
        "ref": {"type": "string"},
        "column": {
            "type": "string",
            "description": (
                "Requirement register only: keep the items with a value in this "
                "column (its id, e.g. design_coverage)."
            ),
        },
        "value": {
            "type": "string",
            "description": (
                "Requirement register only, with column: keep the items holding "
                "this value (e.g. partly_covered, not_found, no)."
            ),
        },
        "offset": {
            "type": "integer",
            "minimum": 0,
            "description": "Requirement register only: the next_offset a previous read gave.",
        },
    },
    "required": ["ref"],
}


def function_tool(name: str, description: str, parameters: dict) -> dict:
    """Build one OpenAI-compatible function-tool schema."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


TABLE_SCHEMAS_TOOL = function_tool(
    "get_table_schemas",
    "Get column schemas for named tables. Omit tables to list all table schemas.",
    {
        "type": "object",
        "properties": {"tables": {"type": "array", "items": {"type": "string"}}},
    },
)

TABLE_PROFILE_TOOL = function_tool(
    "get_table_profile",
    "Get the bounded aggregate profile for one table, including observed category values where available. Never invent values not returned here.",
    {
        "type": "object",
        "properties": {"table": {"type": "string"}},
        "required": ["table"],
    },
)


def _column_meta(profile: dict, *, include_category_values: bool = True) -> dict:
    return model_context.project_column_profile(
        profile,
        category_limit=CATEGORY_SAMPLE_MAX,
        include_category_values=include_category_values,
    )


def table_profile(
    workspace: Workspace,
    table: str,
    *,
    include_category_values: bool = True,
) -> dict:
    """Return a compact profile with no row-level values."""
    if table not in workspace.table_names():
        raise WorkspaceError(f"Unknown table '{table}'.")
    profile = workspace.get_profile(table)
    return {
        "table": table,
        "rows": profile["rows"],
        "columns": [
            _column_meta(column, include_category_values=include_category_values)
            for column in profile["column_profiles"]
        ],
    }


def table_schemas(workspace: Workspace, tables: list[str] | None = None) -> list[dict]:
    """Return table/column metadata for the selected tables, in stable order."""
    requested = [str(value) for value in (tables or []) if str(value)]
    names = requested or workspace.table_names()
    available = set(workspace.table_names())
    unknown = next((name for name in names if name not in available), None)
    if unknown:
        raise WorkspaceError(f"Unknown table '{unknown}'.")
    brief = []
    for name in names:
        try:
            frame = workspace.get_frame(name)
        except Exception as error:
            brief.append({"table": name, "error": str(error)})
            continue
        brief.append(
            {
                "table": name,
                "rows": frame.height,
                "columns": [
                    {"name": column["name"], "dtype": column["dtype"], "type": column["kind"]}
                    for column in profiler.schema_payload(frame)
                ],
            }
        )
    return brief
