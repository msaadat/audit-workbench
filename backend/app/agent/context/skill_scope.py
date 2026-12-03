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

SKILL_DOCUMENT_SOURCE_ID = "documents"
SKILL_TABLE_METADATA_SOURCE_ID = "table_metadata"
SKILL_TABLE_PROFILE_SOURCE_ID = "table_profile"
SKILL_ARTIFACT_SOURCE_ID = "artifacts"
SKILL_INSTRUCTION_SOURCE_ID = "instruction"

#: Per document, before the preset's own budget: a skill over a long policy
#: reads its pages in order until the budget runs out, and the manifest says
#: which pages were left out.
SKILL_DOCUMENT_CHARACTERS = 80_000


def skill_document_candidates(
    workspace: Workspace, document_id: str
) -> tuple[ContextCandidate, ...]:
    """Every page of one document, in page order, as ``raw_pages``."""

    context = document_context.get_document_context(
        workspace,
        str(document_id),
        "pages",
        pages=None,
        max_characters=SKILL_DOCUMENT_CHARACTERS,
        purpose="skill",
        stage="skill",
        record_activity=False,
    )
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
    "skill_scope",
]
