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

import re
from collections.abc import Iterable, Mapping

from ... import document_context, free_files
from ...workspaces import Workspace, WorkspaceError
from .adapters import (
    apm_table_metadata_candidates,
    apm_table_profile_candidates,
    instruction_candidates,
)
from .resolver import ContextCandidate, ContextScope
from .skill_coverage import (
    document_coverage,
    notes_coverage,
    page_ranges,
    supplied_page,
    supplied_section,
)

SKILL_DOCUMENT_SOURCE_ID = "documents"
SKILL_NOTES_SOURCE_ID = "notes"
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


_CITATION_MARK = re.compile(r"\[(c[A-Za-z0-9_-]*)\]")


def _scoped_citations(value: object, section: str) -> object:
    """A note field with its citation ids made unique across the document.

    A note numbers its citations ``c1``, ``c2`` within its own section, so the
    same id means a different passage in every section. Read together, they
    become ``s3.c1``: the section and the citation, which the answer cites and
    the filed output resolves back to a page and a passage.
    """

    if isinstance(value, str):
        return _CITATION_MARK.sub(lambda match: f"[{section}.{match.group(1)}]", value)
    if isinstance(value, Mapping):
        return {
            key: (
                [f"{section}.{item}" for item in item_value]
                if key == "citation_ids" and isinstance(item_value, list)
                else _scoped_citations(item_value, section)
            )
            for key, item_value in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scoped_citations(item, section) for item in value]
    return value


def _cited_ids(value: object) -> set[str]:
    found: set[str] = set()
    if isinstance(value, str):
        found.update(match.group(1) for match in re.finditer(r"\[(s\d+\.[^\]\s]+)\]", value))
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if key == "citation_ids" and isinstance(item, list):
                found.update(str(entry) for entry in item)
            else:
                found |= _cited_ids(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            found |= _cited_ids(item)
    return found


def note_sections(
    workspace: Workspace, document_id: str, fields: Iterable[str]
) -> list[dict]:
    """A document's section notes in source order, filtered to ``fields``.

    Each section is numbered in source order (``s1``, ``s2``…) and keeps only
    the named fields, with its citation ids made unique and only the
    citations those fields name. A section with nothing in the named fields is
    left out: it holds nothing the skill reads.
    """

    from ... import document_analysis, documents

    wanted = [str(field) for field in fields]
    document = next(
        (item for item in workspace.documents if str(item.get("id")) == str(document_id)),
        None,
    )
    title = documents.prose_name(workspace, document, str(document_id))
    sections: list[dict] = []
    for number, note in enumerate(
        document_analysis.current_section_notes(workspace, str(document_id)), start=1
    ):
        section = f"s{number}"
        content = {
            field: _scoped_citations(note.get(field), section)
            for field in wanted
            if note.get(field) not in (None, "", [], {})
        }
        if not content:
            continue
        cited = _cited_ids(content)
        citations = [
            {
                "id": f"{section}.{citation.get('id')}",
                "page": int(citation.get("page") or 0) or None,
                "excerpt": str(citation.get("excerpt") or "")[:400],
            }
            for citation in note.get("citations") or []
            if isinstance(citation, Mapping)
            and f"{section}.{citation.get('id')}" in cited
        ]
        sections.append(
            {
                "document_id": str(document_id),
                "title": title,
                "section": section,
                "number": number,
                "heading": " › ".join(
                    str(part).strip() for part in note.get("heading_path") or () if str(part).strip()
                ),
                "pages": sorted({int(page) for page in note.get("pages") or () if page}),
                **content,
                "citations": citations,
            }
        )
    return sections


def skill_note_candidates(sections: Iterable[dict]) -> tuple[ContextCandidate, ...]:
    """Each filtered section as a ``derived_text`` candidate, in source order."""

    return tuple(
        ContextCandidate(
            source_ref=f"document:{section['document_id']}:section:{int(section['number']):04d}",
            source={key: value for key, value in section.items() if key != "number"},
            representations={
                "derived_text": {key: value for key, value in section.items() if key != "number"}
            },
            metadata={
                "document_id": section["document_id"],
                "section": section["section"],
            },
        )
        for section in sections
    )


def skill_notes_scope(
    sections: Iterable[dict], *, instruction: str | None = None
) -> ContextScope:
    """The candidate scope for one document of an ``over_notes`` run."""

    candidates: dict[str, tuple[ContextCandidate, ...]] = {
        SKILL_NOTES_SOURCE_ID: skill_note_candidates(sections)
    }
    instruction_items = instruction_candidates(instruction)
    if instruction_items:
        candidates[SKILL_INSTRUCTION_SOURCE_ID] = instruction_items
    return ContextScope(candidates=candidates)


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
    "SKILL_NOTES_SOURCE_ID",
    "SKILL_TABLE_METADATA_SOURCE_ID",
    "SKILL_TABLE_PROFILE_SOURCE_ID",
    "document_coverage",
    "note_sections",
    "notes_coverage",
    "page_ranges",
    "skill_documents",
    "skill_note_candidates",
    "skill_notes_scope",
    "skill_scope",
    "supplied_page",
    "supplied_section",
]
