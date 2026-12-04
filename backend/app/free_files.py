"""Free files: work products of no built-in kind.

File model step 1f, built only as far as skills need it (framework slices
S2–S3). A free file is one record of ``workspace.files`` — revisioned,
hydrated and checkpointed like every artifact. Since framework 4a′ it is
stored natively: a row in the workspace database's ``files`` table and its
content at a readable path under ``Files/Skill outputs/`` (see
``workspaces._NATIVE_STORES``). The
record holds:

- ``title`` and ``output_kind``, the kind its producer says it is
  (``generic`` unless named);
- ``content`` and ``content_type``: ``json`` for a model's validated answer,
  ``table`` for a script's result frame;
- ``skill`` (name, scope, version) and ``input_refs`` when a skill produced it;
- ``provenance``, the file model's block.

A table's rows stay on the machine like every other table's: a free file is a
local artifact, and it reaches a model only through the ``record`` view its
kind declares. A result frame larger than :data:`MAX_TABLE_ROWS` keeps its
leading rows and says how many it withheld, for the reason ``rows_withheld``
exists everywhere else — a truncated table must never read as the whole.

Binary content (an xlsx, a docx) and the folder view are the rest of 1f and
1g, and are not here yet.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone

import polars as pl

from . import artifact_provenance
from .explore import frame_payload
from .workspaces import Workspace, WorkspaceError, _editor_id

CONTENT_TYPES = ("json", "table")
MAX_TITLE = 200
MAX_JSON_CHARACTERS = 1_000_000
MAX_TABLE_ROWS = 10_000


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_file_id() -> str:
    return f"FILE-{uuid.uuid4().hex[:10].upper()}"


def table_content(frame: pl.DataFrame) -> dict:
    """A result frame as stored content, capped by both row count and size."""

    payload = frame_payload(frame, MAX_TABLE_ROWS)
    rows = payload["rows"]
    result = {
        **payload,
        "row_count": frame.height,
        "rows_withheld": max(0, frame.height - len(rows)),
    }
    if len(json.dumps(result, default=str)) <= MAX_JSON_CHARACTERS:
        return result
    # Wide tables can cross MAX_JSON_CHARACTERS well before MAX_TABLE_ROWS;
    # keep the longest leading prefix that fits and report the rest honestly.
    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = {
            **payload,
            "rows": rows[:mid],
            "row_count": frame.height,
            "rows_withheld": frame.height - mid,
        }
        if len(json.dumps(candidate, default=str)) <= MAX_JSON_CHARACTERS:
            lo = mid
        else:
            hi = mid - 1
    return {
        **payload,
        "rows": rows[:lo],
        "row_count": frame.height,
        "rows_withheld": frame.height - lo,
    }


def model_view(record: Mapping) -> dict:
    """One free file as a model may see it: never a table's raw rows."""

    item = dict(record)
    content = item.get("content")
    if item.get("content_type") == "table" and isinstance(content, Mapping):
        row_count = int(content.get("row_count") or len(content.get("rows") or ()))
        item["content"] = {
            "columns": list(content.get("columns") or []),
            "dtypes": list(content.get("dtypes") or []),
            "row_count": row_count,
            "rows_withheld": row_count,
            "rows_omitted": True,
        }
    return item


def build(
    *,
    title: str,
    content: object,
    content_type: str = "json",
    output_kind: str = "generic",
    skill: Mapping | None = None,
    input_refs: list[str] | None = None,
    coverage: list[Mapping] | None = None,
    provenance: Mapping | None = None,
    file_id: str | None = None,
) -> dict:
    """One validated free-file record, not yet stored."""

    title = str(title or "").strip()[:MAX_TITLE]
    if not title:
        raise WorkspaceError("A file needs a title.")
    if content_type not in CONTENT_TYPES:
        raise WorkspaceError(f"A file's content type is one of {', '.join(CONTENT_TYPES)}.")
    encoded = json.dumps(content, default=str)
    if len(encoded) > MAX_JSON_CHARACTERS:
        raise WorkspaceError(
            f"The file's content is {len(encoded):,} characters; the limit is "
            f"{MAX_JSON_CHARACTERS:,}."
        )
    now = utcnow()
    return {
        "id": str(file_id or new_file_id()),
        "title": title,
        "output_kind": str(output_kind or "generic"),
        "content_type": content_type,
        "content": json.loads(encoded),
        **({"skill": dict(skill)} if skill else {}),
        "input_refs": [str(ref) for ref in input_refs or []],
        # What of each named document the output was written from. A file
        # made from part of a document must say so wherever it is read: here,
        # in the model view, and on the page.
        **({"coverage": [dict(item) for item in coverage]} if coverage else {}),
        **(
            {"complete": all(bool(item.get("complete")) for item in coverage)}
            if coverage
            else {}
        ),
        "provenance": dict(provenance)
        if provenance
        else artifact_provenance.authored_by_person(user_id=_editor_id()),
        "created": now,
        "updated": now,
    }


def add(workspace: Workspace, record: Mapping) -> dict:
    """Store a built record in the workspace's ``Files`` collection."""

    item = dict(record)
    if any(existing.get("id") == item["id"] for existing in workspace.files):
        raise WorkspaceError(f"File '{item['id']}' already exists.")
    workspace.files.append(item)
    workspace.save()
    return item


def get(workspace: Workspace, file_id: str) -> dict:
    item = next((value for value in workspace.files if value.get("id") == file_id), None)
    if item is None:
        raise WorkspaceError(f"File '{file_id}' not found.")
    return item


def rename(workspace: Workspace, file_id: str, title: str) -> dict:
    item = get(workspace, file_id)
    title = str(title or "").strip()[:MAX_TITLE]
    if not title:
        raise WorkspaceError("A file needs a title.")
    item["provenance"] = artifact_provenance.edited_by_person(item, user_id=_editor_id())
    item["title"] = title
    item["updated"] = utcnow()
    workspace.save()
    return item


def remove(workspace: Workspace, file_id: str) -> None:
    item = get(workspace, file_id)
    workspace.files.remove(item)
    workspace.save()


def summary(item: Mapping) -> dict:
    """What a listing shows: everything but the content itself."""

    content = item.get("content")
    size = (
        {"rows": (content or {}).get("row_count")}
        if item.get("content_type") == "table" and isinstance(content, Mapping)
        else {"characters": len(json.dumps(content, default=str))}
    )
    return {
        key: item.get(key)
        for key in (
            "id", "title", "output_kind", "content_type", "skill", "input_refs",
            "provenance", "created", "updated",
        )
    } | size


__all__ = [
    "CONTENT_TYPES",
    "MAX_TABLE_ROWS",
    "add",
    "build",
    "get",
    "model_view",
    "new_file_id",
    "remove",
    "rename",
    "summary",
    "table_content",
]
