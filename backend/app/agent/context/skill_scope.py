"""The candidates a skill run reads, built from the refs its request named.

A skill declares *kinds* of input — documents, tables, artifacts — and the
request names which ones. This module turns those refs into candidates for the
``skills.single`` preset's declared sources, through the same builders every
built-in capability uses: document pages through
:func:`document_context.get_document_context`, tables as schema and profile
only (never rows), and an artifact as its bounded current record. What a skill
may read is therefore the preset's privacy, fixed in code; a skill's own files
cannot widen it.
"""

from __future__ import annotations

from collections.abc import Iterable

from ... import document_context, free_files
from ...workspaces import Workspace, WorkspaceError
from .adapters import (
    apm_table_metadata_candidates,
    apm_table_profile_candidates,
    instruction_candidates,
)
from .resolver import ContextCandidate, ContextScope
from .skill_coverage import document_coverage, page_ranges, supplied_page

SKILL_DOCUMENT_SOURCE_ID = "documents"
SKILL_TABLE_METADATA_SOURCE_ID = "table_metadata"
SKILL_TABLE_PROFILE_SOURCE_ID = "table_profile"
SKILL_ARTIFACT_SOURCE_ID = "artifacts"
SKILL_INSTRUCTION_SOURCE_ID = "instruction"

#: How much of one document becomes candidates. Far above the preset's own
#: budget on purpose: the preset decides what is supplied, and every page it
#: could not fit is then an omission the run can state. A page past this
#: bound is still counted as held (:func:`skill_documents`), so a document
#: longer than it never reads as complete.
SKILL_DOCUMENT_CHARACTERS = 1_000_000


def _pages_context(workspace: Workspace, document_id: str) -> dict:
    return document_context.get_document_context(
        workspace,
        str(document_id),
        "pages",
        pages=None,
        max_characters=SKILL_DOCUMENT_CHARACTERS,
        purpose="skill",
        stage="skill",
        record_activity=False,
    )


def _text_pages(context: dict) -> list[int]:
    return [
        int(page["page"])
        for page in context.get("page_items") or []
        if str(page.get("text") or "").strip()
    ]


def skill_document_candidates(
    workspace: Workspace, document_id: str
) -> tuple[ContextCandidate, ...]:
    """Every page of one document, in page order, as ``raw_pages``."""

    context = _pages_context(workspace, document_id)
    return tuple(
        ContextCandidate(
            source_ref=f"document:{document_id}:page:{int(page['page']):05d}",
            source={"page": int(page["page"]), "text": str(page.get("text") or "")},
            representations={
                "raw_pages": {
                    "document_id": str(document_id),
                    "title": context.get("title"),
                    "page": int(page["page"]),
                    "text": str(page.get("text") or ""),
                }
            },
            metadata={
                "document_id": str(document_id),
                "page": int(page["page"]),
                "source_sha1": context.get("source_sha1") or "",
            },
        )
        for page in context.get("page_items") or []
        if str(page.get("text") or "").strip()
    )


def skill_documents(workspace: Workspace, input_refs: Iterable[str]) -> list[dict]:
    """The pages each named document holds, before any budget is applied.

    This is the denominator a run's coverage is stated against. It is taken
    from the same page items the candidates are built from, so a page counts as
    held exactly when it could have been supplied; blank pages are neither.
    Pages beyond :data:`SKILL_DOCUMENT_CHARACTERS` are added from the
    document's page count, so a very long document is held in full.
    """

    held: list[dict] = []
    for ref in input_refs:
        kind, _, document_id = str(ref).partition(":")
        if kind != "document":
            continue
        context = _pages_context(workspace, document_id)
        pages = _text_pages(context)
        if context.get("trimmed"):
            document = next(
                (item for item in workspace.documents if item.get("id") == document_id),
                {},
            )
            total = int(document.get("pages") or 0)
            pages.extend(range(max(pages, default=0) + 1, total + 1))
        held.append(
            {
                "id": document_id,
                "title": str(context.get("title") or document_id),
                "pages": sorted(set(pages)),
            }
        )
    return held


def skill_artifact_candidates(
    workspace: Workspace, refs: Iterable[str]
) -> tuple[ContextCandidate, ...]:
    """Each named artifact as the bounded record ``get_artifact`` reads."""

    from ..actions import artifact_snapshot
    from ..artifact_index import build, by_ref

    index = build(workspace)
    candidates: list[ContextCandidate] = []
    for ref in refs:
        entry = by_ref(index, str(ref))
        if entry is None:
            raise WorkspaceError(f"The skill's input '{ref}' is not a current artifact.")
        record = artifact_snapshot(workspace, str(entry["kind"]), str(entry["id"]))
        if record is None:
            raise WorkspaceError(f"The skill's input '{ref}' has no readable record.")
        if entry["kind"] == "file":
            # A table-typed free file holds up to 10,000 rows on disk; never
            # hand those rows to a model through the artifact channel.
            record = free_files.model_view(record)
        content = {"ref": entry["ref"], "kind": entry["kind"], "title": entry["title"], "record": record}
        candidates.append(
            ContextCandidate(
                source_ref=str(entry["ref"]),
                source=content,
                representations={"current_artifact": content},
                metadata={"kind": entry["kind"], "sha1": entry["sha1"]},
            )
        )
    return tuple(candidates)


def skill_scope(
    workspace: Workspace,
    input_refs: Iterable[str],
    *,
    instruction: str | None = None,
) -> ContextScope:
    """The candidate scope for one skill run over the refs it was given."""

    documents: list[ContextCandidate] = []
    tables: list[str] = []
    artifacts: list[str] = []
    for ref in input_refs:
        kind, _, item_id = str(ref).partition(":")
        if kind == "document":
            documents.extend(skill_document_candidates(workspace, item_id))
        elif kind in ("table", "join"):
            tables.append(item_id)
        else:
            artifacts.append(str(ref))
    candidates: dict[str, tuple[ContextCandidate, ...]] = {}
    if documents:
        candidates[SKILL_DOCUMENT_SOURCE_ID] = tuple(documents)
    if tables:
        candidates[SKILL_TABLE_METADATA_SOURCE_ID] = apm_table_metadata_candidates(
            workspace, names=tables
        )
        candidates[SKILL_TABLE_PROFILE_SOURCE_ID] = apm_table_profile_candidates(
            workspace, names=tables
        )
    if artifacts:
        candidates[SKILL_ARTIFACT_SOURCE_ID] = skill_artifact_candidates(workspace, artifacts)
    instruction_items = instruction_candidates(instruction)
    if instruction_items:
        candidates[SKILL_INSTRUCTION_SOURCE_ID] = instruction_items
    return ContextScope(candidates=candidates)


__all__ = [
    "SKILL_ARTIFACT_SOURCE_ID",
    "SKILL_DOCUMENT_SOURCE_ID",
    "SKILL_INSTRUCTION_SOURCE_ID",
    "SKILL_TABLE_METADATA_SOURCE_ID",
    "SKILL_TABLE_PROFILE_SOURCE_ID",
    "document_coverage",
    "page_ranges",
    "skill_documents",
    "skill_scope",
    "supplied_page",
]
