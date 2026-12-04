"""The EDA memos: several per engagement, each over a scope of tables.

Framework chunk 4a′. A memo is written over a scope of tables, and an
engagement may want more than one — one per cycle's data, or a second after new
extracts arrive. Each is a native file (``workspace.analysis_memos``: a row in
the workspace database and its Markdown at ``Files/Analysis/<title>.md``)
recording the tables it covers:

- **the default memo** (id ``current``, ``tables`` ``None``) covers the whole
  engagement: every saved analysis, as the single memo always did. It is what
  ``Analyses/.summary.json`` migrates into, so ``analysis_summary:current``
  still names what it named.
- **a scoped memo** covers the analyses whose frames all rest on its tables.
  Its id is derived from the table set (``M-…``), so a run can name the memo it
  will write before writing it, and the same scope always reaches the same memo.

A run's explicit table scope picks its memo (:func:`scope_of`); naming every
table, or none, is the default memo. Each memo is current while the results in
its own scope are the ones it was written from (:func:`is_current`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping

from .workspaces import DEFAULT_MEMO_ID, Workspace

KIND = "analysis_summary"
DEFAULT_ID = DEFAULT_MEMO_ID
DEFAULT_TITLE = "EDA memo"
_MAX_TITLE = 160


def ref(memo_id: str) -> str:
    return f"{KIND}:{memo_id}"


def _joins(workspace: Workspace) -> dict[str, dict]:
    return {str(join.get("name")): join for join in workspace.joins}


def base_tables(workspace: Workspace, frame: str, *, _seen: frozenset = frozenset()) -> set[str]:
    """The imported tables a frame rests on: itself, or a join's sides, all the
    way down. A frame that is neither is no table at all."""

    tables = {str(item.get("name")) for item in workspace.tables}
    if frame in tables:
        return {frame}
    join = _joins(workspace).get(frame)
    if join is None or frame in _seen:
        return set()
    seen = _seen | {frame}
    return base_tables(workspace, str(join.get("left") or ""), _seen=seen) | base_tables(
        workspace, str(join.get("right") or ""), _seen=seen
    )


def analysis_tables(workspace: Workspace, analysis: Mapping) -> set[str]:
    """The imported tables a saved analysis reads. Empty when that cannot be
    known — a script that reaches its frames dynamically, say."""

    from .analysis_inputs import frame_names, source_refs

    if analysis.get("alignment"):
        return {
            name
            for item in source_refs(analysis["alignment"])
            for name in base_tables(workspace, item.split(":", 1)[1])
        }
    # A script reaching its frames dynamically reads every frame, which rests
    # on every table: that is the engagement, which only the default memo covers.
    frames = frame_names(workspace, analysis)
    resolved: set[str] = set()
    for frame in frames:
        found = base_tables(workspace, frame)
        if not found:
            return set()
        resolved |= found
    return resolved


def scope_of(workspace: Workspace, tables: Iterable[str] | None) -> tuple[str, ...] | None:
    """The memo scope a set of tables or joins names: its imported tables, in
    name order. ``None`` — the default memo — for no tables, or for every one."""

    if tables is None:
        return None
    resolved: set[str] = set()
    for name in tables:
        resolved |= base_tables(workspace, str(name))
    everything = {str(item.get("name")) for item in workspace.tables}
    if not resolved or resolved >= everything:
        return None
    return tuple(sorted(resolved))


def memo_id(scope: tuple[str, ...] | None) -> str:
    if scope is None:
        return DEFAULT_ID
    digest = hashlib.sha1("\n".join(scope).encode("utf-8")).hexdigest()[:10].upper()
    return f"M-{digest}"


def title_for(scope: tuple[str, ...] | None) -> str:
    if scope is None:
        return DEFAULT_TITLE
    title = f"{DEFAULT_TITLE} – {', '.join(scope)}"
    return title if len(title) <= _MAX_TITLE else title[: _MAX_TITLE - 1].rstrip(", ") + "…"


def memos(workspace: Workspace) -> list[dict]:
    """Every memo, the default first, the rest in the order they were written."""

    return sorted(workspace.analysis_memos, key=lambda memo: memo.get("id") != DEFAULT_ID)


def get(workspace: Workspace, memo_id_: str) -> dict | None:
    return next((memo for memo in workspace.analysis_memos if memo.get("id") == memo_id_), None)


def default(workspace: Workspace) -> dict:
    """The engagement-wide memo, or ``{}`` before one is written."""

    return get(workspace, DEFAULT_ID) or {}


def markdown(memo: Mapping | None) -> str:
    return str((memo or {}).get("markdown") or "")


def scope(memo: Mapping) -> tuple[str, ...] | None:
    tables = memo.get("tables")
    return tuple(tables) if tables else None


def put(workspace: Workspace, memo: Mapping) -> dict:
    """Write a memo into the workspace in memory, replacing one of its id."""

    record = dict(memo)
    record.setdefault("id", DEFAULT_ID)
    record.setdefault("title", title_for(scope(record)))
    record.setdefault("tables", None)
    existing = get(workspace, str(record["id"]))
    if existing is None:
        workspace.analysis_memos.append(record)
        return record
    # Keep the path unless the title moved; the store places it either way.
    path = existing.get("path")
    existing.clear()
    existing.update(record)
    if path and "path" not in record:
        existing["path"] = path
    return existing


def in_scope(workspace: Workspace, analysis: Mapping, tables: tuple[str, ...] | None) -> bool:
    if tables is None:
        return True
    read = analysis_tables(workspace, analysis)
    return bool(read) and read <= set(tables)


def analyses_in_scope(workspace: Workspace, tables: tuple[str, ...] | None) -> list[dict]:
    if tables is None:
        return list(workspace.analyses)
    return [item for item in workspace.analyses if in_scope(workspace, item, tables)]


def basis_digest(workspace: Workspace, tables: tuple[str, ...] | None) -> str:
    from .analysis_results import summary_basis_digest

    return summary_basis_digest(workspace, tables=tables)


def is_current(workspace: Workspace, memo: Mapping) -> bool:
    """Written, and from the results now recorded in its scope."""

    return bool(markdown(memo).strip()) and str(memo.get("basis_sha1") or "") == basis_digest(
        workspace, scope(memo)
    )


def written(workspace: Workspace) -> list[dict]:
    """The memos with prose, the default first."""

    return [memo for memo in memos(workspace) if markdown(memo).strip()]


def splice_inputs(workspace: Workspace) -> list[tuple[str, str]]:
    """``(title, markdown)`` of every written memo, for the memorandum's
    *Data analytics performed* section (``apm_analytics.splice``)."""

    return [(str(memo.get("title") or DEFAULT_TITLE), markdown(memo)) for memo in written(workspace)]


def summary(workspace: Workspace, memo: Mapping) -> dict:
    """What a listing shows of one memo: everything but its prose."""

    return {
        "id": memo.get("id"),
        "ref": ref(str(memo.get("id"))),
        "title": memo.get("title"),
        "tables": list(scope(memo) or []),
        "path": memo.get("path"),
        "generated_at": memo.get("generated_at"),
        "run_id": memo.get("run_id"),
        "cited": len(memo.get("cited_analysis_ids") or []),
        "stale": bool(markdown(memo).strip()) and not is_current(workspace, memo),
        "unrepaired": list(memo.get("unrepaired") or []),
    }


__all__ = [
    "DEFAULT_ID",
    "DEFAULT_TITLE",
    "KIND",
    "analyses_in_scope",
    "analysis_tables",
    "base_tables",
    "basis_digest",
    "default",
    "get",
    "in_scope",
    "is_current",
    "markdown",
    "memo_id",
    "memos",
    "put",
    "ref",
    "scope",
    "scope_of",
    "splice_inputs",
    "summary",
    "title_for",
    "written",
]
