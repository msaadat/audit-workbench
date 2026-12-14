"""Domain adapters that populate local context-resolver candidate scopes.

These functions translate existing document and methodology context builders
to the generic data-only candidate contract.  They do not select sources,
enforce context policy, call a model, or duplicate domain retrieval logic.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace

from ... import (
    assistant,
    control_gaps,
    criteria,
    cycle_linking,
    cycle_vouching,
    doc_tests,
    document_analysis,
    document_classification,
    document_context,
    document_outline,
    document_population,
    document_schemas,
    documents,
    intake,
    methodology,
    model_context,
    requirement_registers,
    templates_store,
)
from ... import apm_analytics
from ...analysis_memo import flatten_embeds
from ...text import relevance_tokens
from ...workspaces import Workspace, WorkspaceError
from .. import joins as join_diagnostics
from ..workflows import analysis as analysis_workflow
from .resolver import ContextCandidate, ContextScope


APM_DOCUMENT_SOURCE_ID = "documents"
APM_METHODOLOGY_SOURCE_ID = "methodology"
APM_TABLE_METADATA_SOURCE_ID = "table_metadata"
APM_TABLE_PROFILE_SOURCE_ID = "table_profiles"
APM_PLANNING_SOURCE_ID = "planning_context"
APM_TEMPLATE_SOURCE_ID = "apm_template"
APM_CURRENT_ARTIFACT_SOURCE_ID = "current_apm"
APM_SUMMARY_SOURCE_ID = "analysis_summary"
APM_POPULATION_SOURCE_ID = "population_summary"


def _normalized_document_ids(
    workspace: Workspace,
    document_ids: Iterable[str] | None,
) -> tuple[str, ...]:
    available = {str(item.get("id")): item for item in workspace.documents}
    requested = (
        tuple(available)
        if document_ids is None
        else tuple(dict.fromkeys(str(value).strip() for value in document_ids if str(value).strip()))
    )
    missing = [document_id for document_id in requested if document_id not in available]
    if missing:
        raise WorkspaceError(f"Document '{missing[0]}' not found.")
    return requested


def _document_display_name(
    document: Mapping[str, object] | None, fallback: str = ""
) -> str:
    """The name a reader — or a drafting model — recognises.

    Delegates to :func:`documents.display_name`, which owns the precedence, so
    a worker, a narration line and this adapter cannot drift apart on what a
    document is called. The intake slug is still indexed for lexical selection
    wherever it was before, so naming a document differently never changes
    which documents are chosen.
    """
    return documents.display_name(document, fallback)


def _planning_relevant(document: Mapping[str, object], curated: bool) -> bool:
    """Whether a document is planning material under the declared category rule.

    The vocabulary is the one intake already suggests planning documents from:
    background, policy, regulation, contract, minutes, prior reports, and
    correspondence, plus anything uncategorized. Explicit auditor curation is
    authoritative over the rule.
    """
    category = str(document.get("category") or "")
    return bool(
        curated or not category or category in intake.PLANNING_DOCUMENT_CATEGORIES
    )


PARTIAL_ANALYSIS_EXCERPT_CHARACTERS = 4_000
PLANNING_SEARCHED_NOTES_CHARACTERS = 4_000


def _document_excerpts(
    workspace: Workspace,
    document_id: str,
    query: str,
    *,
    purpose: str,
    pages: list[int] | None = None,
    max_characters: int | None = None,
) -> str:
    """Locally retrieved passages for a document (or its uncovered pages)."""
    excerpts = document_context.get_document_context(
        workspace,
        document_id,
        "search_excerpts",
        query=query,
        pages=pages,
        max_characters=max_characters,
        purpose=purpose,
        stage=purpose,
        record_activity=False,
    )
    return str(excerpts.get("content") or "")


def apm_document_candidates(
    workspace: Workspace,
    *,
    document_ids: Iterable[str] | None = None,
    excerpt_query: str | None = None,
    include_audit_notes: bool = True,
    use_abstract_with_notes: bool = False,
) -> tuple[ContextCandidate, ...]:
    """Expose bounded document material as planning candidates.

    A document with a current analysis contributes that analysis' bounded
    ``summary``. When ``use_abstract_with_notes`` is enabled and the document
    carries both a persisted ``abstract_markdown`` and durable current section
    notes alongside an ``excerpt_query``, the candidate supplies the concise
    abstract plus locally retrieved section notes and clauses so multi-document
    engagements fit within planning budgets without losing clause precision.
    When ``excerpt_query`` is supplied, one without a current analysis is still
    a candidate through locally retrieved ``excerpt`` passages, so an imported
    document informs planning without a durable analysis having been generated
    first. Nothing here generates one.

    Each candidate also carries the ``planning_relevant`` flag the planning
    presets constrain their selectors on, so a transaction voucher or raw
    evidence file is not offered as planning material even though it is a valid
    engagement document. Explicit auditor curation overrides the rule.

    ``include_audit_notes`` is passed through to the document-context boundary;
    see :func:`document_context.apm_document_context` for why a downstream turn
    that already inherits the APM asks for the process description alone.
    """
    curated = document_ids is not None
    documents_by_id = {str(item.get("id")): item for item in workspace.documents}
    candidates = []
    for document_id in _normalized_document_ids(workspace, document_ids):
        document = documents_by_id[document_id]
        has_section_notes = bool(
            use_abstract_with_notes
            and excerpt_query
            and document_analysis.current_section_notes(workspace, document_id)
        )
        context = document_context.apm_document_context(
            workspace,
            document_id,
            include_audit_notes=include_audit_notes,
            prefer_abstract=has_section_notes,
        )
        representations: dict[str, object] = {}
        if context.get("outcome") == "supplied" and context.get("content"):
            summary_text = str(context["content"])
            if has_section_notes and context.get("has_abstract") and excerpt_query:
                searched_notes = _document_excerpts(
                    workspace,
                    document_id,
                    excerpt_query,
                    purpose="apm_context",
                    max_characters=PLANNING_SEARCHED_NOTES_CHARACTERS,
                )
                if searched_notes:
                    summary_text = (
                        f"{summary_text}\n\n"
                        f"Relevant section notes and clauses\n{searched_notes}"
                    )
            omitted_pages = [int(p) for p in context.get("omitted_pages") or []]
            if (
                context.get("coverage_state") == "partial"
                and excerpt_query
                and omitted_pages
            ):
                uncovered = _document_excerpts(
                    workspace,
                    document_id,
                    excerpt_query,
                    purpose="apm_context",
                    pages=omitted_pages,
                    max_characters=PARTIAL_ANALYSIS_EXCERPT_CHARACTERS,
                )
                if uncovered:
                    summary_text = (
                        f"{summary_text}\n\n"
                        f"Pages not covered by the analysis\n{uncovered}"
                    )
            representations = {"summary": summary_text}
        elif excerpt_query:
            excerpt = _document_excerpts(
                workspace, document_id, excerpt_query, purpose="apm_context"
            )
            if excerpt:
                representations = {"excerpt": excerpt}
        category = str(document.get("category") or "")
        metadata = {
            "document_id": document_id,
            "title": _document_display_name(document, document_id),
            "source": document.get("source") or "",
            "category": category,
            "text_state": document.get("text_state") or "",
            "analysis_id": context.get("analysis_id"),
            "analysis_validity_state": context.get("analysis_validity_state"),
            "planning_relevant": _planning_relevant(document, curated),
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"document:{document_id}",
                source={
                    **metadata,
                    "source_sha1": document.get("sha1"),
                    "analysis_id": context.get("analysis_id"),
                },
                representations=representations,
                metadata=metadata,
                lexical_text="\n".join(
                    str(value or "")
                    for value in (
                        metadata["title"],
                        metadata["source"],
                        # The intake slug stays indexed even though it is no
                        # longer the name shown: dropping it would quietly
                        # change which documents a lexical selector matches.
                        document.get("title"),
                        metadata["category"],
                        *representations.values(),
                    )
                ),
            )
        )
    return tuple(candidates)


def apm_methodology_candidates(workspace: Workspace) -> tuple[ContextCandidate, ...]:
    """Expose the methodology module's indexed sections as APM candidates."""
    candidates = []
    for section in methodology.context_sections(workspace):
        source_ref = (
            f"methodology:{section['scope']}:{section['pack_id']}:"
            f"{int(section['section_index'])}"
        )
        metadata = {
            "pack_id": section["pack_id"],
            "pack_name": section["pack_name"],
            "scope": section["scope"],
            "version": section["version"],
            "section": section["section"],
            "section_index": section["section_index"],
        }
        candidates.append(
            ContextCandidate(
                source_ref=source_ref,
                source={
                    **metadata,
                    "sha1": section["sha1"],
                },
                representations={"excerpt": section["text"]},
                metadata=metadata,
                lexical_text="\n".join(
                    str(value or "")
                    for value in (
                        section["pack_name"],
                        section["section"],
                        section["text"],
                    )
                ),
            )
        )
    return tuple(candidates)


def supplied_source_provenance(
    workspace: Workspace,
    manifest: object,
) -> tuple[dict[str, object], ...]:
    """Derive document and methodology-pack provenance from one manifest.

    Manifest selections are content-free, so they carry a source reference and a
    content hash but not the document or pack identity a provenance ledger
    records. This resolves each selected reference against the same deterministic
    inventories the candidates came from, so a model turn's recorded sources are
    exactly what the resolver supplied to it.
    """
    sections = {
        (
            f"methodology:{section['scope']}:{section['pack_id']}:"
            f"{int(section['section_index'])}"
        ): section
        for section in methodology.context_sections(workspace)
    }
    documents_by_id = {str(item.get("id")): item for item in workspace.documents}
    entries: dict[str, dict[str, object]] = {}
    for selection in getattr(manifest, "selections", ()) or ():
        source_type = getattr(selection, "source_type", "")
        source_ref = getattr(selection, "source_ref", "")
        if source_type == "methodology":
            section = sections.get(source_ref)
            if section is None:
                continue
            pack_ref = f"pack:{section['scope']}:{section['pack_id']}"
            entries.setdefault(
                pack_ref,
                {
                    "source_ref": pack_ref,
                    "document_id": None,
                    "source_sha1": section["sha1"],
                    "pages": [],
                },
            )
        elif source_type == "documents":
            document_id = str(source_ref).split(":")[1] if ":" in source_ref else ""
            document = documents_by_id.get(document_id)
            if document is None:
                continue
            entries.setdefault(
                document_id,
                {
                    "source_ref": document_id,
                    "document_id": document_id,
                    "source_sha1": document.get("sha1"),
                    "pages": [],
                },
            )
    return tuple(entries[key] for key in sorted(entries))


def _apm_for_model(workspace: Workspace, matrix: str = "default") -> str:
    """The memorandum as every planning turn reads it.

    Its data-analytics section reproduces the analysis memo, exhibits and all,
    for the page. A model reads that block as a digest instead: the memo is a
    source of its own where a turn needs it, and pasted whole it would push the
    memorandum's own risks out of a planning budget.

    A turn drafting a matrix that covers part of the engagement reads the
    section for that matrix's memos alone (framework 4f, slice 3).
    """
    from ... import analysis_memos, rcm_files

    titles = {str(item.get("id") or ""): str(item.get("title") or "") for item in workspace.analyses}
    memo_ids = rcm_files.scoped_memos(workspace, matrix)
    keep = (
        None
        if memo_ids is None
        else [
            apm_analytics.memo_sha(analysis_memos.markdown(analysis_memos.get(workspace, memo_id)))
            for memo_id in memo_ids
        ]
    )
    return apm_analytics.for_model(
        str(workspace.planning.get("apm_markdown") or ""), titles, keep=keep
    )


def matrix_scope_names(workspace: Workspace, matrix: str) -> tuple[list[str] | None, list[str] | None]:
    """The tables and documents a matrix covers, ``None`` for every one."""

    from ... import findings, rcm_files

    return rcm_files.scoped_tables(workspace, matrix), rcm_files.scoped_documents(workspace, matrix)


def _within(document_ids: Iterable[str] | None, covered: list[str] | None) -> list[str] | None:
    """Curated documents narrowed to a matrix's documents, keeping either alone."""

    if covered is None:
        return None if document_ids is None else list(document_ids)
    if document_ids is None:
        return list(covered)
    held = set(covered)
    return [value for value in document_ids if value in held]


def apm_analysis_summary_candidates(
    workspace: Workspace,
) -> tuple[ContextCandidate, ...]:
    """The EDA memo, if one has been written, as planning can consume it.

    Embed directives are flattened to inline citations first. Planning has no
    renderer for them, and a raw ``embed`` fence copied into an APM would print
    as stray text — so the reference survives as prose instead of as markup the
    reader cannot resolve.

    The memo is supplied whether or not it is current against the latest
    results. A memo written from slightly older results still describes this
    engagement's data far better than nothing; the Summary screen is where its
    freshness is reported and acted on.

    With several memos (one per scope of tables) they are supplied as one
    candidate, each under its own title and the engagement-wide memo first, so
    the budget's cut falls on the narrowest memo's tail rather than on
    whichever memo's id sorts last. With one, the candidate is what it always
    was.
    """
    from ... import analysis_memos

    memos = analysis_memos.written(workspace)
    if not memos:
        return ()
    titles = {
        str(item.get("id") or ""): str(item.get("title") or "")
        for item in workspace.analyses
    }
    if len(memos) == 1:
        (memo,) = memos
        flattened = flatten_embeds(analysis_memos.markdown(memo).strip(), titles)
    else:
        flattened = "\n\n".join(
            f"# {memo.get('title') or analysis_memos.DEFAULT_TITLE}\n\n"
            + (f"_Tables: {', '.join(memo.get('tables') or [])}_\n\n" if memo.get("tables") else "")
            + flatten_embeds(analysis_memos.markdown(memo).strip(), titles)
            for memo in memos
        )
    content = {
        "markdown": flattened,
        "generated_at": max(str(memo.get("generated_at") or "") for memo in memos) or None,
        "cited_analysis_ids": list(
            dict.fromkeys(
                str(value) for memo in memos for value in memo.get("cited_analysis_ids") or []
            )
        ),
    }
    return (
        ContextCandidate(
            source_ref=analysis_memos.ref(str(memos[0]["id"])),
            source=content,
            representations={"analysis_summary": content},
            metadata={
                "artifact": "analysis_summary",
                **({"memos": [analysis_memos.ref(str(memo["id"])) for memo in memos]} if len(memos) > 1 else {}),
            },
            lexical_text=flattened,
        ),
    )


def _imported_table_names(workspace: Workspace) -> set[str]:
    """The tables imported from a source file, without the derived join frames.

    ``Workspace.table_names()`` is both: imported tables *and* the frames join
    inference derived from them. A planning turn describes the populations
    received, and a derived frame is a downstream analysis artifact carrying
    the same data under another name. Admitting them is not merely redundant —
    a budgeted source fills in candidate-name order, so on this workspace 14
    join frames crowded 4 of the 6 real populations out of the APM turn
    entirely.
    """
    return {str(table.get("name") or "").strip() for table in workspace.tables}


def apm_table_metadata_candidates(
    workspace: Workspace,
    *,
    imported_only: bool = False,
    names: Iterable[str] | None = None,
) -> tuple[ContextCandidate, ...]:
    """Expose schema-only table metadata through the existing assistant builder."""
    imported = _imported_table_names(workspace) if imported_only else None
    candidates = []
    for table in assistant.schema_brief(workspace, tables=list(names) if names is not None else None):
        table_name = str(table.get("table") or "").strip()
        if not table_name or table.get("error"):
            continue
        if imported is not None and table_name not in imported:
            continue
        columns = [str(column.get("name") or "") for column in table.get("columns") or []]
        candidates.append(
            ContextCandidate(
                source_ref=f"table:{table_name}",
                source=table,
                representations={"table_metadata": table},
                metadata={"table": table_name},
                lexical_text=" ".join((table_name, *columns)),
            )
        )
    return tuple(candidates)


def apm_table_profile_candidates(
    workspace: Workspace,
    *,
    imported_only: bool = False,
    names: Iterable[str] | None = None,
) -> tuple[ContextCandidate, ...]:
    """Expose bounded statistical profiles, plus category values where safe.

    A value list is kept on a column only when it is a *category domain*, not
    its rows restated: the table has a population, each value recurs across it,
    the values read as labels rather than prose (``MIN_CATEGORY_ROWS``,
    ``MIN_CATEGORY_REPETITION``, ``_label_domain`` — the same gate
    ``test_generate_table_metadata_candidates`` applies), and the underlying
    frequency list holds one entry per distinct value rather than a truncated
    top-N. Anything narrower carries its distinct count alone.
    """
    imported = _imported_table_names(workspace) if imported_only else None
    candidates = []
    for table_name in (names if names is not None else workspace.table_names()):
        if imported is not None and table_name not in imported:
            continue
        try:
            profile = assistant.table_metadata(
                workspace,
                table_name,
                include_category_values=True,
            )
        except (OSError, WorkspaceError):
            continue
        rows = profile.get("rows")
        rows = rows if isinstance(rows, int) else 0
        columns = []
        for column in profile.get("columns") or []:
            entry = dict(column)
            distinct = entry.get("distinct")
            values = entry.get("values")
            keep_values = (
                isinstance(values, list)
                and isinstance(distinct, int)
                and len(values) == distinct
                and rows >= MIN_CATEGORY_ROWS
                and distinct * MIN_CATEGORY_REPETITION <= rows
                and _label_domain(values)
            )
            if not keep_values:
                entry.pop("values", None)
            columns.append(entry)
        profile = {**profile, "columns": columns}
        candidates.append(
            ContextCandidate(
                source_ref=f"table:{table_name}",
                source=profile,
                representations={"table_profile": profile},
                metadata={"table": table_name},
                lexical_text=" ".join(
                    (table_name, *(str(column.get("name") or "") for column in columns))
                ),
            )
        )
    return tuple(candidates)


# Per table, per kind. A wide workspace can carry more dated or valued columns
# than a planning turn has any use for, and an over-budget block is dropped
# whole rather than trimmed — which is exactly what happened the first time
# this shipped — so the cap is applied here where what it removed can still be
# counted.
MAX_SUMMARY_COLUMNS = 12


def population_summary_candidates(workspace: Workspace) -> tuple[ContextCandidate, ...]:
    """Expose the scale of the imported populations in one block.

    What the per-table profiles cannot state is the engagement's size: how many
    records were received in total, and what the valued columns add up to. A
    memo covering billions in payments should be able to say so, and no profile
    beside it carries a total.

    It deliberately computes no overall period. The first version did, and on
    the procurement workspace it returned 2010-01-15 — a staff hire date, not
    the start of anything auditable. Spanning every date column conflates
    master data with transactions, and a single range hides which column it
    came from. Per-table ranges are supplied instead and the memo proposes the
    period from them, which is what the model already does well when it can see
    the columns.

    Read through the same projection the profiles themselves travel under, so
    the summary can never state a figure the profile beside it contradicts. No
    row-level content is reachable from here, which is why it carries the
    profile permission rather than one of its own.
    """
    tables: list[dict] = []
    total_rows = 0
    for table_name in sorted(_imported_table_names(workspace)):
        try:
            profile = assistant.table_metadata(
                workspace,
                table_name,
                include_category_values=False,
            )
        except (OSError, WorkspaceError):
            continue
        rows = profile.get("rows")
        rows = rows if isinstance(rows, int) else 0
        total_rows += rows
        dated: list[dict] = []
        valued: list[dict] = []
        for column in profile.get("columns") or []:
            name = str(column.get("name") or "")
            if column.get("type") == "date" and (
                column.get("min") is not None or column.get("max") is not None
            ):
                dated.append(
                    {"column": name, "min": column.get("min"), "max": column.get("max")}
                )
            elif column.get("type") == "numeric" and column.get("sum") is not None:
                valued.append({"column": name, "total": column["sum"]})
        entry = {"table": table_name, "rows": rows}
        for key, columns in (("date_columns", dated), ("numeric_columns", valued)):
            entry[key] = columns[:MAX_SUMMARY_COLUMNS]
            if len(columns) > MAX_SUMMARY_COLUMNS:
                entry[f"{key}_omitted"] = len(columns) - MAX_SUMMARY_COLUMNS
        tables.append(entry)
    if not tables:
        return ()
    content: dict[str, object] = {"tables": tables, "total_rows": total_rows}
    return (
        ContextCandidate(
            source_ref="workspace:populations",
            source=content,
            representations={"population_summary": content},
            metadata={"scope": "workspace"},
            lexical_text=" ".join(str(item["table"]) for item in tables),
        ),
    )


# A table this small is one an aggregate profile cannot describe faithfully:
# min/max/null statistics over a handful of rows lose exactly the correlation
# (which row holds which value) that a reference or dimension table is for.
# Below this ceiling the whole table is supplied instead of its profile.
MAX_SMALL_TABLE_ROWS = 50


def small_table_row_candidates(
    workspace: Workspace,
    *,
    imported_only: bool = False,
    names: Iterable[str] | None = None,
) -> tuple[ContextCandidate, ...]:
    """Expose the complete rows of tables at or under the small-table ceiling.

    Row count is read from the cached profile so this never triggers a fresh
    scan; only a table already known to be small loads its frame at all.
    """
    imported = _imported_table_names(workspace) if imported_only else None
    named = None if names is None else set(names)
    candidates = []
    for table_name in workspace.table_names():
        if imported is not None and table_name not in imported:
            continue
        if named is not None and table_name not in named:
            continue
        try:
            profile = workspace.get_profile(table_name)
        except (OSError, WorkspaceError):
            continue
        rows = profile.get("rows")
        if not isinstance(rows, int) or rows <= 0 or rows > MAX_SMALL_TABLE_ROWS:
            continue
        try:
            frame = workspace.get_frame(table_name)
        except (OSError, WorkspaceError):
            continue
        content = {"table": table_name, **model_context.project_frame(frame, row_limit=MAX_SMALL_TABLE_ROWS)}
        candidates.append(
            ContextCandidate(
                source_ref=f"table:{table_name}",
                source=content,
                representations={"table_rows_small": content},
                metadata={"table": table_name},
                lexical_text=table_name,
            )
        )
    return tuple(candidates)


#: The source id every preset that accepts steering declares. One name, so a
#: worker reads the instruction the same way whatever capability it belongs to.
INSTRUCTION_SOURCE_ID = "instruction"


def instruction_candidates(
    instruction: str | None,
) -> tuple[ContextCandidate, ...]:
    """Expose what the auditor said as one declared, hash-identified source.

    The only source supplied at run time rather than read from the workspace,
    which is exactly why it is declared: a prompt patched in by a binder is
    invisible to the manifest, unbudgeted, and untruncatable, and the run then
    has no record of what the worker was actually told. As a source it is none
    of those things — the manifest records the ref, the hash and the size, and
    the words themselves live only in the local bundle, like every other
    supplied content.

    Empty in, nothing out: an absent instruction is an absent optional source,
    not a source carrying an empty string.
    """
    text = str(instruction or "").strip()
    if not text:
        return ()
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
    source = {"sha1": digest, "characters": len(text)}
    return (
        ContextCandidate(
            source_ref=f"instruction:{digest[:12]}",
            source=source,
            representations={"auditor_instruction": text},
            metadata={"characters": len(text)},
        ),
    )


RISK_EXTRACT_SOURCE_ID = "risk_extract"


def risk_extract_candidates(workspace: Workspace) -> tuple[ContextCandidate, ...]:
    """Expose the read-only risk assessment extract when present on an audit workspace (§4.7)."""
    from ...audit_plan import engagements as plan_engagements

    extract = plan_engagements.read_risk_extract(workspace)
    if not extract:
        return ()
    return (
        ContextCandidate(
            source_ref="planning:risk_extract",
            source=extract,
            representations={"planning_context": extract},
            metadata={"artifact": "risk_extract"},
        ),
    )


def apm_document_methodology_scope(
    workspace: Workspace,
    *,
    planning_context: Mapping[str, object] | None = None,
    document_ids: Iterable[str] | None = None,
    instruction: str | None = None,
) -> ContextScope:
    """Build the complete local candidate scope for the live APM capability."""
    context = dict(planning_context or workspace.planning.get("context") or {})
    apm_query = " ".join(
        str(context.get(key) or "")
        for key in ("objective", "scope", "background_notes", "entity", "period")
    ).strip() or "internal audit risk controls procedures"
    planning_content = {
        "context": context,
        "ownership": {
            key: workspace.planning.get(key)
            for key in ("created_by", "agent_run_id", "updated")
        },
    }
    template = templates_store.get_template(workspace, "apm")["markdown"]
    current_apm = _apm_for_model(workspace)
    return ContextScope(
        candidates={
            APM_PLANNING_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:context",
                    source=planning_content,
                    representations={"planning_context": planning_content},
                    metadata={"artifact": "planning_context"},
                ),
            ),
            APM_TEMPLATE_SOURCE_ID: (
                ContextCandidate(
                    source_ref="template:apm",
                    source=template,
                    representations={"artifact_template": template},
                    metadata={"template": "apm"},
                ),
            ),
            APM_CURRENT_ARTIFACT_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:apm",
                    source=current_apm,
                    representations={"current_artifact": current_apm},
                    metadata={"artifact": "apm"},
                ),
            ),
            APM_SUMMARY_SOURCE_ID: apm_analysis_summary_candidates(workspace),
            APM_POPULATION_SOURCE_ID: population_summary_candidates(workspace),
            APM_TABLE_METADATA_SOURCE_ID: apm_table_metadata_candidates(
                workspace, imported_only=True
            ),
            APM_TABLE_PROFILE_SOURCE_ID: apm_table_profile_candidates(
                workspace, imported_only=True
            ),
            APM_DOCUMENT_SOURCE_ID: apm_document_candidates(
                workspace,
                document_ids=document_ids,
                excerpt_query=apm_query,
                use_abstract_with_notes=True,
            ),
            APM_METHODOLOGY_SOURCE_ID: apm_methodology_candidates(workspace),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
            RISK_EXTRACT_SOURCE_ID: risk_extract_candidates(workspace),
        },
        selector_context={**context, "apm_query": apm_query},
    )


# --------------------------------------------------------------------------- #
# planning.delta — what new evidence changes (step 9)
# --------------------------------------------------------------------------- #
DELTA_DOCUMENT_SOURCE_ID = "new_document_analyses"
DELTA_CURRENT_APM_SOURCE_ID = "current_apm"
DELTA_CURRENT_ROWS_SOURCE_ID = "current_rcm"
DELTA_PLANNING_SOURCE_ID = "planning_context"


#: How much of an unanalysed document the assessment reads. Enough to judge
#: what it is about; not a substitute for analysing it.
MAX_DELTA_DOCUMENT_CHARACTERS = 8_000


def delta_document_candidates(
    workspace: Workspace, document_ids: Iterable[str]
) -> tuple[ContextCandidate, ...]:
    """Expose each named document as the assessment would read it.

    Its analysis where one exists — that is the reading the plan should be
    measured against — and its bounded leading pages where none does. Not
    query-matched excerpts, which is how the APM turn reads a document and is
    wrong here for a precise reason: retrieval scores a document against what is
    already planned, and a document that changes the plan is exactly the one
    that will match it least. The first evidence of a new risk would be filtered
    out for not resembling the old ones.

    Its audit notes travel with it. A note is a conclusion already drawn about
    the document, and whether the plan accounts for that conclusion is the
    question being asked.
    """

    documents_by_id = {str(item.get("id")): item for item in workspace.documents}
    candidates = []
    for document_id in _normalized_document_ids(workspace, document_ids):
        document = documents_by_id[document_id]
        analysis = document_context.apm_document_context(workspace, document_id)
        if analysis.get("outcome") == "supplied" and analysis.get("content"):
            representations: dict[str, object] = {"summary": analysis["content"]}
        else:
            pages = document_context.get_document_context(
                workspace,
                document_id,
                "pages",
                max_characters=MAX_DELTA_DOCUMENT_CHARACTERS,
                purpose="change_assessment",
                stage="change_assessment",
                record_activity=False,
            )
            content = str(pages.get("content") or "")
            representations = {"raw_pages": content} if content else {}
        if not representations:
            continue
        metadata = {
            "document_id": document_id,
            "title": _document_display_name(document, document_id),
            "category": str(document.get("category") or ""),
            "text_state": document.get("text_state") or "",
            "analysis_id": analysis.get("analysis_id"),
            "analysis_validity_state": analysis.get("analysis_validity_state"),
            # An explicitly named document is relevant by virtue of being named.
            "planning_relevant": True,
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"document:{document_id}",
                source={**metadata, "source_sha1": document.get("sha1")},
                representations=representations,
                metadata=metadata,
                lexical_text="\n".join(
                    str(value or "")
                    for value in (metadata["title"], *representations.values())
                ),
            )
        )
    return tuple(candidates)


def delta_review_scope(
    workspace: Workspace,
    *,
    document_ids: Iterable[str],
    instruction: str | None = None,
) -> ContextScope:
    """The three things an assessment compares, and nothing else.

    What the named documents say, what the memorandum says, and what the matrix
    says. No tables, no profiles, no methodology: the question is not "what
    should this engagement plan" but "does what we already planned still hold
    given this". A turn shown the whole planning corpus answers the first
    question, at length, and calls it an assessment.
    """

    named = [str(value) for value in document_ids if str(value or "").strip()]
    context = dict(workspace.planning.get("context") or {})
    planning_content = {
        "context": context,
        "ownership": {
            key: workspace.planning.get(key)
            for key in ("created_by", "agent_run_id", "updated")
        },
    }
    current_apm = _apm_for_model(workspace)
    return ContextScope(
        candidates={
            DELTA_DOCUMENT_SOURCE_ID: delta_document_candidates(workspace, named),
            DELTA_CURRENT_APM_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:apm",
                    source=current_apm,
                    representations={"current_artifact": current_apm},
                    metadata={"artifact": "apm"},
                ),
            ),
            DELTA_CURRENT_ROWS_SOURCE_ID: drafted_matrix_row_candidates(workspace),
            DELTA_PLANNING_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:context",
                    source=planning_content,
                    representations={"planning_context": planning_content},
                    metadata={"artifact": "planning_context"},
                ),
            ),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context=context,
    )


PLANNING_CONTEXT_CURRENT_SOURCE_ID = "current_planning_context"
PLANNING_CONTEXT_DOCUMENT_SOURCE_ID = "planning_documents"
# Per-document share of the declared planning-document character budget, so one
# long document cannot consume the whole synthesis context.
MAX_PLANNING_CONTEXT_DOCUMENT_CHARACTERS = 5_000


def planning_context_document_candidates(
    workspace: Workspace,
    *,
    document_ids: Iterable[str] | None = None,
) -> tuple[ContextCandidate, ...]:
    """Expose bounded document material for planning-context synthesis.

    A document with a current analysis contributes that analysis' bounded
    ``summary``. One without falls back to its bounded leading ``raw_pages``
    rather than to query-matched excerpts: this capability *produces* the
    objective and scope, so at this point there is no meaningful query to
    retrieve against. Nothing here generates a document analysis.

    Each candidate carries the ``planning_relevant`` flag the declared selector
    matches on — a category rule over the same planning vocabulary intake
    suggests from. An explicitly curated document is always relevant, because the
    auditor's curation is authoritative over the rule.
    """
    curated = document_ids is not None
    documents_by_id = {str(item.get("id")): item for item in workspace.documents}
    candidates = []
    for document_id in _normalized_document_ids(workspace, document_ids):
        document = documents_by_id[document_id]
        analysis = document_context.apm_document_context(
            workspace,
            document_id,
            include_audit_notes=False,
            prefer_abstract=True,
        )
        if analysis.get("outcome") == "supplied" and analysis.get("content"):
            representations: dict[str, object] = {"summary": analysis["content"]}
        else:
            pages = document_context.get_document_context(
                workspace,
                document_id,
                "pages",
                max_characters=MAX_PLANNING_CONTEXT_DOCUMENT_CHARACTERS,
                purpose="planning_context",
                stage="planning_context",
                record_activity=False,
            )
            content = str(pages.get("content") or "")
            representations = {"raw_pages": content} if content else {}
        if not representations:
            continue
        category = str(document.get("category") or "")
        metadata = {
            "document_id": document_id,
            "title": _document_display_name(document, document_id),
            "category": category,
            "text_state": document.get("text_state") or "",
            "analysis_id": analysis.get("analysis_id"),
            "analysis_validity_state": analysis.get("analysis_validity_state"),
            "planning_relevant": _planning_relevant(document, curated),
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"document:{document_id}",
                source={**metadata, "source_sha1": document.get("sha1")},
                representations=representations,
                metadata=metadata,
                lexical_text="\n".join(
                    str(value or "")
                    for value in (
                        metadata["title"],
                        document.get("title"),
                        category,
                        *representations.values(),
                    )
                ),
            )
        )
    return tuple(candidates)


def planning_context_scope(
    workspace: Workspace,
    *,
    document_ids: Iterable[str] | None = None,
    instruction: str | None = None,
) -> ContextScope:
    """Build the local candidate scope for the planning-context synthesis unit."""
    context = dict(workspace.planning.get("context") or {})
    return ContextScope(
        candidates={
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
            PLANNING_CONTEXT_CURRENT_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:context",
                    source=context,
                    representations={"planning_context": context},
                    metadata={"artifact": "planning_context"},
                ),
            ),
            PLANNING_CONTEXT_DOCUMENT_SOURCE_ID: planning_context_document_candidates(
                workspace,
                document_ids=document_ids,
            ),
            RISK_EXTRACT_SOURCE_ID: risk_extract_candidates(workspace),
        },
        selector_context=dict(context),
    )


RCM_PLANNING_SOURCE_ID = "planning_context"
RCM_TEMPLATE_SOURCE_ID = "rcm_template"
RCM_CONTROLS_TEMPLATE_SOURCE_ID = "rcm_controls_template"
RCM_ATTRIBUTES_TEMPLATE_SOURCE_ID = "rcm_attributes_template"
RCM_CURRENT_APM_SOURCE_ID = "current_apm"
RCM_CURRENT_ROWS_SOURCE_ID = "current_rcm"
RCM_DOCUMENT_SOURCE_ID = "documents"
RCM_METHODOLOGY_SOURCE_ID = "methodology"
RCM_TABLE_METADATA_SOURCE_ID = "table_metadata"
RCM_TABLE_PROFILE_SOURCE_ID = "table_profiles"
RCM_SMALL_TABLE_ROWS_SOURCE_ID = "small_table_rows"

# The bounded identification and matching fields supplied per current RCM row.
# Planned tests, roll-ups, and evidence references stay out of the provider
# context; row revision only needs the narrative and ownership fields.
_RCM_ROW_CONTEXT_FIELDS = (
    "id",
    "semantic_id",
    "process",
    "risk",
    "risk_rating",
    "business_cycle",
    "control_attributes",
    "control",
    "control_type",
    "control_owner",
    "criteria",
    "test_procedure",
    "review_status",
    "created_by",
)


RCM_REQUIREMENT_MAPPINGS_SOURCE_ID = "requirement_mappings"
DOCUMENT_REQUIREMENT_SOURCE_ID = "requirement"
DOCUMENT_RETRIEVAL_CANDIDATES_SOURCE_ID = "retrieval_candidates"


def rcm_requirement_mapping_candidates(
    workspace: Workspace,
) -> tuple[ContextCandidate, ...]:
    """Answered requirement registers as cited RCM criteria: each register's
    gaps first, then what is met, with what the budget left out counted
    (``requirement_registers.planning_summary``)."""
    summaries = requirement_registers.planning_summary(workspace)
    return tuple(
        ContextCandidate(
            source_ref=f"requirement_register:{item['register_id']}",
            source=item,
            representations={"current_artifact": item},
            metadata={
                "source_document_id": item["source_document_id"],
                "title": item["title"],
                "total_requirements": item["total_requirements"],
            },
        )
        for item in summaries
    )


def document_requirement_mapping_scope(
    source_document: Mapping[str, object],
    requirement: Mapping[str, object],
    target_documents: Iterable[Mapping[str, object]],
    retrieval_candidates: Iterable[Mapping[str, object]],
    *,
    source_ref: str = "",
) -> ContextScope:
    """Build the local candidate scope for judging one requirement.

    ``source_document`` is where the requirement was read from — the
    regulation a register was made from, or the register itself when it was
    imported or written by hand. ``source_ref`` names the requirement in the
    manifest (a register item's criteria ref); by default its place in the
    source document.
    """
    source_document_id = str(source_document.get("document_id") or "")
    source_ref = source_ref or f"document:{source_document_id}#req:{requirement.get('requirement_key')}"
    req_payload = {
        "source_document": {
            "document_id": str(source_document.get("document_id") or ""),
            "title": str(source_document.get("title") or ""),
            "category": str(source_document.get("category") or ""),
        },
        "target_documents": [
            {
                "document_id": str(item.get("document_id") or ""),
                "title": str(item.get("title") or item.get("document_id") or ""),
                "category": str(item.get("category") or ""),
            }
            for item in target_documents
            if isinstance(item, Mapping)
        ],
        "requirement": {
            "requirement_key": str(requirement.get("requirement_key") or ""),
            "requirement_index": int(requirement.get("requirement_index") or 0),
            "heading_path": list(requirement.get("heading_path") or []),
            "pages": list(requirement.get("pages") or []),
            "actor": str(requirement.get("actor") or ""),
            "action": str(requirement.get("action") or ""),
            "timing_or_frequency": str(requirement.get("timing_or_frequency") or ""),
            "threshold": str(requirement.get("threshold") or ""),
            "evidence_expected": str(requirement.get("evidence_expected") or ""),
            "source_citations": [
                {
                    "id": str(cit.get("id") or ""),
                    "page": int(cit.get("page") or 1),
                    "excerpt": str(cit.get("excerpt") or "")[:600],
                }
                for cit in (requirement.get("source_citations") or [])[:4]
                if isinstance(cit, Mapping)
            ],
        },
    }
    candidate_items: list[ContextCandidate] = []
    for raw in retrieval_candidates:
        if not isinstance(raw, Mapping):
            continue
        cid = str(raw.get("candidate_id") or "").strip()
        if not cid:
            continue
        compact = {
            "candidate_id": cid,
            "document_id": str(raw.get("document_id") or ""),
            "title": str(raw.get("title") or ""),
            "category": str(raw.get("category") or ""),
            "page": int(raw.get("page") or 1),
            "heading_path": list(raw.get("heading_path") or []),
            "origin": str(raw.get("origin") or "extracted_text"),
            "excerpt": str(raw.get("excerpt") or ""),
            **(
                {"matched_section_note": str(raw["note_text"])}
                if raw.get("note_text")
                else {}
            ),
        }
        candidate_items.append(
            ContextCandidate(
                source_ref=f"candidate:{cid}:{compact['document_id']}:p{compact['page']}",
                source=compact,
                representations={"excerpt": compact},
                metadata={
                    "candidate_id": cid,
                    "document_id": compact["document_id"],
                    "page": compact["page"],
                },
            )
        )
    return ContextScope(
        candidates={
            DOCUMENT_REQUIREMENT_SOURCE_ID: (
                ContextCandidate(
                    source_ref=source_ref,
                    source=req_payload,
                    representations={"current_artifact": req_payload},
                    metadata={
                        "document_id": str(source_document_id),
                        "requirement_key": str(requirement.get("requirement_key") or ""),
                    },
                ),
            ),
            DOCUMENT_RETRIEVAL_CANDIDATES_SOURCE_ID: tuple(candidate_items),
        },
        selector_context={
            "source_document_id": str(source_document_id),
            "requirement_key": str(requirement.get("requirement_key") or ""),
        },
    )


CHECKLIST_SCOPE_REGISTER_SOURCE_ID = "register"
CHECKLIST_SCOPE_REQUIREMENTS_SOURCE_ID = "requirements"
#: A requirement's text as the scope turn reads it. Register fields are
#: capped at 20,000 characters on write; a batch of twenty must still fit its
#: budget whole, because a requirement truncated out of the bundle is one the
#: turn cannot decide and the stage would report it owed for no reason.
_SCOPE_FIELD_CHARS = {
    "requirement": 1_200,
    "actor": 200,
    "timing": 300,
    "threshold": 300,
    "evidence_expected": 400,
    "section": 300,
    "citation": 120,
}
_SCOPE_GAP_CHARS = 400


def checklist_scope_context(
    register: Mapping[str, object],
    batch: Iterable[tuple[int, Mapping[str, object]]],
    instruction: str | None,
) -> ContextScope:
    """The local candidates for one checklist-scope batch: the register, each
    requirement in the batch, and what the auditor asked.

    A requirement carries its own fields and, where a gap assessment has
    judged it, the design verdict and the gap in a sentence — never the
    rationale or the citations behind them, which run to kilobytes per item
    and decide nothing about whether it can be checked per instance.
    """
    from ... import requirement_registers

    register_id = str(register.get("id") or "")
    gap_columns = requirement_registers.gap_columns(register)
    source = dict(register.get("source") or {})
    register_payload = {
        "register_id": register_id,
        "title": str(register.get("title") or ""),
        "description": str(register.get("description") or "")[:1_000],
        "requirements": len(requirement_registers.items(register)),
        **({"drawn_from": str(source.get("title"))[:300]} if source.get("title") else {}),
    }
    candidates: list[ContextCandidate] = []
    for position, item in batch:
        item_id = str(item.get("id") or "")
        payload: dict[str, object] = {"item_id": item_id, "position": int(position)}
        for key, limit in _SCOPE_FIELD_CHARS.items():
            value = str(item.get(key) or "").strip()
            if value:
                payload[key] = value[:limit]
        cells = dict(item.get("cells") or {})
        design = [
            {
                "column": str(column.get("title") or ""),
                "verdict": str((cells.get(column["id"]) or {}).get("value") or ""),
                **(
                    {"gap": str((cells.get(column["id"]) or {}).get("note") or "")[:_SCOPE_GAP_CHARS]}
                    if (cells.get(column["id"]) or {}).get("note")
                    else {}
                ),
            }
            for column in gap_columns
            if (cells.get(column["id"]) or {}).get("value")
        ]
        if design:
            payload["design_coverage"] = design
        candidates.append(
            ContextCandidate(
                # Zero-padded so source-ref order is the register's order.
                source_ref=f"requirement:{register_id}/{int(position):05d}:{item_id}",
                source=payload,
                representations={"current_artifact": payload},
                metadata={"register_id": register_id, "item_id": item_id},
            )
        )
    return ContextScope(
        candidates={
            CHECKLIST_SCOPE_REGISTER_SOURCE_ID: (
                ContextCandidate(
                    source_ref=f"requirement_register:{register_id}",
                    source=register_payload,
                    representations={"current_artifact": register_payload},
                    metadata={"register_id": register_id},
                ),
            ),
            CHECKLIST_SCOPE_REQUIREMENTS_SOURCE_ID: tuple(candidates),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context={"register_id": register_id},
    )


def rcm_current_row_candidates(
    workspace: Workspace, matrix: str = "default"
) -> tuple[ContextCandidate, ...]:
    """Expose each current RCM row as one bounded revision candidate: the rows
    of the matrix being drafted, the default's unless another is named
    (framework 4f)."""
    from ... import findings, rcm_files

    candidates = []
    for row in rcm_files.drafted_rows(workspace, matrix):
        projection = {key: row.get(key) for key in _RCM_ROW_CONTEXT_FIELDS}
        candidates.append(
            ContextCandidate(
                source_ref=f"rcm:{row['id']}",
                source=projection,
                representations={"current_artifact": projection},
                metadata={"rcm_id": str(row["id"])},
            )
        )
    return tuple(candidates)


def drafted_matrix_row_candidates(workspace: Workspace) -> tuple[ContextCandidate, ...]:
    """Every drafted matrix's rows, each saying which matrix it is in.

    What a change assessment weighs new evidence against (framework 4f). With
    one matrix these are the default's rows exactly as before; with several,
    each row carries its matrix's title as ``matrix``.
    """
    from ... import findings, rcm_files

    if not workspace.rcm_files:
        return rcm_current_row_candidates(workspace)
    candidates = []
    for matrix in rcm_files.drafted_instances(workspace):
        title = rcm_files.title_of(workspace, matrix)
        for candidate in rcm_current_row_candidates(workspace, matrix):
            projection = {**dict(candidate.source), "matrix": title}
            candidates.append(
                replace(
                    candidate,
                    source=projection,
                    representations={"current_artifact": projection},
                )
            )
    return tuple(candidates)


RCM_RETIRED_ROWS_SOURCE_ID = "retired_rcm"


def rcm_retired_row_candidates(
    workspace: Workspace, matrix: str = "default"
) -> tuple[ContextCandidate, ...]:
    """Expose each retired risk as the narrative it was retired under."""
    candidates = []
    for entry in workspace.retired_rcm_rows(matrix):
        projection = {
            key: entry.get(key)
            for key in ("semantic_id", "process", "risk", "reason")
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"retired_rcm:{entry.get('semantic_id')}",
                source=projection,
                representations={"current_artifact": projection},
                metadata={"semantic_id": str(entry.get("semantic_id") or "")},
            )
        )
    return tuple(candidates)


def rcm_scope(
    workspace: Workspace,
    *,
    planning_context: Mapping[str, object] | None = None,
    document_ids: Iterable[str] | None = None,
    instruction: str | None = None,
    matrix: str = "default",
) -> ContextScope:
    """Build the complete local candidate scope for the live RCM capability.

    ``matrix`` is the matrix being drafted (framework 4f): its rows are the
    current rows the draft revises.
    """
    context = dict(planning_context or workspace.planning.get("context") or {})
    rcm_query = " ".join(
        str(context.get(key) or "")
        for key in ("objective", "scope", "background_notes", "entity", "period")
    ).strip() or "internal audit risk controls procedures"
    planning_content = {
        "context": context,
        "ownership": {
            key: workspace.planning.get(key)
            for key in ("created_by", "agent_run_id", "updated")
        },
    }
    template = templates_store.get_template(workspace, "rcm")["markdown"]
    controls_template = templates_store.get_template(workspace, "rcm_controls")[
        "markdown"
    ]
    attributes_template = templates_store.get_template(
        workspace, "rcm_attributes"
    )["markdown"]
    # What the matrix covers (slice 3): the default, and a matrix naming
    # nothing, cover every table and document.
    tables, covered_documents = matrix_scope_names(workspace, matrix)
    document_ids = _within(document_ids, covered_documents)
    current_apm = _apm_for_model(workspace, matrix)
    return ContextScope(
        candidates={
            RCM_PLANNING_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:context",
                    source=planning_content,
                    representations={"planning_context": planning_content},
                    metadata={"artifact": "planning_context"},
                ),
            ),
            RCM_TEMPLATE_SOURCE_ID: (
                ContextCandidate(
                    source_ref="template:rcm",
                    source=template,
                    representations={"artifact_template": template},
                    metadata={"template": "rcm"},
                ),
            ),
            RCM_CONTROLS_TEMPLATE_SOURCE_ID: (
                ContextCandidate(
                    source_ref="template:rcm_controls",
                    source=controls_template,
                    representations={"artifact_template": controls_template},
                    metadata={"template": "rcm_controls"},
                ),
            ),
            RCM_ATTRIBUTES_TEMPLATE_SOURCE_ID: (
                ContextCandidate(
                    source_ref="template:rcm_attributes",
                    source=attributes_template,
                    representations={"artifact_template": attributes_template},
                    metadata={"template": "rcm_attributes"},
                ),
            ),
            RCM_CURRENT_APM_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:apm",
                    source=current_apm,
                    representations={"current_artifact": current_apm},
                    metadata={"artifact": "apm"},
                ),
            ),
            RCM_CURRENT_ROWS_SOURCE_ID: rcm_current_row_candidates(workspace, matrix),
            RCM_RETIRED_ROWS_SOURCE_ID: rcm_retired_row_candidates(workspace, matrix),
            RCM_TABLE_METADATA_SOURCE_ID: apm_table_metadata_candidates(
                workspace, imported_only=True, names=tables
            ),
            RCM_TABLE_PROFILE_SOURCE_ID: apm_table_profile_candidates(
                workspace, imported_only=True, names=tables
            ),
            RCM_SMALL_TABLE_ROWS_SOURCE_ID: small_table_row_candidates(
                workspace, imported_only=True, names=tables
            ),
            RCM_DOCUMENT_SOURCE_ID: apm_document_candidates(
                workspace,
                document_ids=document_ids,
                excerpt_query=rcm_query,
                # The RCM turn takes the APM as its parent, and the APM already
                # carries every audit note forward. Supplying the numbered
                # deficiency list a second time here is what makes the turn
                # transcribe observations into rows instead of deriving the
                # process risk set; the process description alone is what a
                # risk-and-control matrix is built from.
                include_audit_notes=False,
                use_abstract_with_notes=True,
            ),
            RCM_METHODOLOGY_SOURCE_ID: apm_methodology_candidates(workspace),
            RCM_REQUIREMENT_MAPPINGS_SOURCE_ID: rcm_requirement_mapping_candidates(
                workspace
            ),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context={**context, "rcm_query": rcm_query},
    )


#: What a revision is shown of each row: what the row says, who owns it, and
#: how much has been built on it. No control attributes — a revision rewrites
#: what a control says and the attributes call re-derives the rest — which is
#: what lets a whole matrix fit one turn.
_RCM_REVISION_ROW_FIELDS = (
    "id",
    "process",
    "risk",
    "risk_rating",
    "control",
    "control_type",
    "control_owner",
    "criteria",
    "review_status",
    "created_by",
)


def rcm_revision_row_candidates(
    workspace: Workspace, row_ids: Iterable[str]
) -> tuple[ContextCandidate, ...]:
    """Each row in a revision's scope, with the counts that say it was relied on."""

    wanted = {str(value) for value in row_ids}
    finding_counts: dict[str, int] = {}
    for finding in workspace.findings:
        for ref in set(criteria.ids_of_kind(criteria.finding_refs(finding), "rcm")):
            finding_counts[ref] = finding_counts.get(ref, 0) + 1
    candidates = []
    for row in workspace.rcm:
        if str(row.get("id")) not in wanted:
            continue
        projection = {
            **{key: row.get(key) for key in _RCM_REVISION_ROW_FIELDS},
            "test_count": len(row.get("test_refs") or []),
            "finding_count": finding_counts.get(str(row.get("id")), 0),
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"rcm:{row['id']}",
                source=projection,
                representations={"current_artifact": projection},
                metadata={"rcm_id": str(row["id"])},
            )
        )
    return tuple(candidates)


def rcm_revision_scope(
    workspace: Workspace,
    *,
    row_ids: Iterable[str],
    instruction: str | None = None,
    matrix: str = "default",
) -> ContextScope:
    """What a matrix revision decides over, and what it decides against.

    ``matrix`` is the matrix revised (framework 4f): the memorandum's
    analytics and the tables are those it covers, and the retired risks are
    its own.
    """

    current_apm = _apm_for_model(workspace, matrix)
    tables, _documents = matrix_scope_names(workspace, matrix)
    attributes_template = templates_store.get_template(
        workspace, "rcm_attributes"
    )["markdown"]
    return ContextScope(
        candidates={
            RCM_CURRENT_ROWS_SOURCE_ID: rcm_revision_row_candidates(workspace, row_ids),
            RCM_RETIRED_ROWS_SOURCE_ID: rcm_retired_row_candidates(workspace, matrix),
            RCM_CURRENT_APM_SOURCE_ID: (
                (
                    ContextCandidate(
                        source_ref="planning:apm",
                        source=current_apm,
                        representations={"current_artifact": current_apm},
                        metadata={"artifact": "apm"},
                    ),
                )
                if current_apm.strip()
                else ()
            ),
            RCM_ATTRIBUTES_TEMPLATE_SOURCE_ID: (
                ContextCandidate(
                    source_ref="template:rcm_attributes",
                    source=attributes_template,
                    representations={"artifact_template": attributes_template},
                    metadata={"template": "rcm_attributes"},
                ),
            ),
            RCM_TABLE_METADATA_SOURCE_ID: apm_table_metadata_candidates(
                workspace, imported_only=True, names=tables
            ),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context=dict(workspace.planning.get("context") or {}),
    )


def apm_revision_scope(
    workspace: Workspace,
    *,
    instruction: str | None = None,
) -> ContextScope:
    """What a memorandum revision reads: the memorandum, and what was asked."""

    current_apm = _apm_for_model(workspace)
    return ContextScope(
        candidates={
            RCM_CURRENT_APM_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:apm",
                    source=current_apm,
                    representations={"current_artifact": current_apm},
                    metadata={"artifact": "apm"},
                ),
            ),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context=dict(workspace.planning.get("context") or {}),
    )


CYCLE_PLANNING_SOURCE_ID = "planning_context"
CYCLE_CURRENT_APM_SOURCE_ID = "current_apm"
CYCLE_TABLE_METADATA_SOURCE_ID = "table_metadata"
CYCLE_SCHEMA_SOURCE_ID = "cycle_schemas"


def _cycle_schema_candidates(
    workspace: Workspace, document_types: Iterable[str] | None = None
) -> tuple[ContextCandidate, ...]:
    """Every induced schema, as one candidate the rules are written against.

    One item carrying every type, not one per type. A cycle is a statement
    about how the whole set relates, so the vocabulary is atomic: a budget that
    dropped one schema would leave rules describing a cycle with a role missing
    and no way to say which one, which is worse than proposing none. No rows
    and no document text: rules describe what the documents *are*.
    """

    from ... import cycle_linking

    schemas = cycle_linking.schema_catalog(workspace)
    if document_types is not None:
        # A matrix covering part of the engagement relates the evidence it
        # covers: the types its documents hold, and no others.
        held = set(document_types)
        schemas = [item for item in schemas if item.get("document_type") in held]
    if not schemas:
        return ()
    content = {"schemas": schemas}
    return (
        ContextCandidate(
            source_ref="workspace:schemas",
            source=content,
            representations={"cycle_schema": content},
            metadata={"document_types": [item["document_type"] for item in schemas]},
        ),
    )


def cycle_scope(
    workspace: Workspace,
    *,
    planning_context: Mapping[str, object] | None = None,
    instruction: str | None = None,
    matrix: str = "default",
) -> ContextScope:
    """Build the local candidate scope for the cycle-design capability.

    The shape of a process is stated in the memorandum, and what it may name is
    settled by lists the binder computes locally — so this turn is shown the
    memorandum, the planning context and the table columns. The rules linking
    the cycle's documents are written in the induced field vocabulary, so it is
    also shown every schema: what a record of each type states, never what any
    record contains.
    """
    context = dict(planning_context or workspace.planning.get("context") or {})
    planning_content = {
        "context": context,
        "ownership": {
            key: workspace.planning.get(key)
            for key in ("created_by", "agent_run_id", "updated")
        },
    }
    current_apm = _apm_for_model(workspace, matrix)
    # What the matrix covers (slice 3); ``None`` is every table and type.
    tables, covered_documents = matrix_scope_names(workspace, matrix)
    document_types = (
        None
        if covered_documents is None
        else [
            entry["document_type"]
            for entry in document_classification.evidence_type_counts(
                workspace, covered_documents
            )
        ]
    )
    return ContextScope(
        candidates={
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
            CYCLE_PLANNING_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:context",
                    source=planning_content,
                    representations={"planning_context": planning_content},
                    metadata={"artifact": "planning_context"},
                ),
            ),
            CYCLE_CURRENT_APM_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:apm",
                    source=current_apm,
                    representations={"current_artifact": current_apm},
                    metadata={"artifact": "apm"},
                ),
            ),
            CYCLE_TABLE_METADATA_SOURCE_ID: apm_table_metadata_candidates(
                workspace, imported_only=True, names=tables
            ),
            CYCLE_SCHEMA_SOURCE_ID: _cycle_schema_candidates(workspace, document_types),
        },
        selector_context=dict(context),
    )


# The bounded fields supplied for the one RCM row a generation unit plans
# against. Roll-ups, evidence references, and execution state stay out;
# generation needs the risk/control narrative and the row's current tests so
# a re-run revises them rather than duplicating them.
_TEST_DRAFT_ROW_FIELDS = (
    "id",
    "semantic_id",
    "process",
    "risk",
    "risk_rating",
    "business_cycle",
    "control_attributes",
    "control",
    "control_type",
    "control_owner",
    "criteria",
)
_TEST_DRAFT_EXISTING_FIELDS = (
    "id",
    "title",
    "objective",
    "criteria",
    "steps",
    "created_by",
)


def linked_test_projections(workspace: Workspace, rcm_id: str) -> list[dict]:
    """Bounded plan projections of every test currently linked to one row."""
    projections = [
        {
            **{key: item.get(key) for key in _TEST_DRAFT_EXISTING_FIELDS},
            "source": "data",
        }
        for item in workspace.data_tests
        if str(item.get("rcm_id") or "") == str(rcm_id)
    ]
    projections.extend(
        {
            **{key: summary.get(key) for key in _TEST_DRAFT_EXISTING_FIELDS},
            "source": "document",
        }
        for summary in doc_tests.list_tests(workspace)
        if str(summary.get("rcm_id") or "") == str(rcm_id)
    )
    return projections


def test_draft_row_candidates(
    workspace: Workspace,
    rcm_id: str,
) -> tuple[ContextCandidate, ...]:
    """Expose the one target RCM row, with the tests already linked to it."""
    row = next(
        (item for item in workspace.rcm if str(item.get("id")) == str(rcm_id)), None
    )
    if row is None:
        raise WorkspaceError(f"RCM row '{rcm_id}' not found.")
    projection = {
        **{key: row.get(key) for key in _TEST_DRAFT_ROW_FIELDS},
        "existing_tests": linked_test_projections(workspace, rcm_id),
    }
    return (
        ContextCandidate(
            source_ref=f"rcm:{row['id']}",
            source=projection,
            representations={"current_artifact": projection},
            metadata={"rcm_id": str(row["id"])},
        ),
    )


def test_draft_methodology_candidates(
    workspace: Workspace,
) -> tuple[ContextCandidate, ...]:
    """Expose methodology sections that carry their citation with the excerpt.

    A committed test persists ``methodology_refs``, so the supplied
    content includes the pack/version/section citation alongside the text rather
    than the bare excerpt string used by the APM and RCM presets. The citation
    fields come from the same indexed inventory, not a second index.
    """
    candidates = []
    for section in methodology.context_sections(workspace):
        source_ref = (
            f"methodology:{section['scope']}:{section['pack_id']}:"
            f"{int(section['section_index'])}"
        )
        metadata = {
            "pack_id": section["pack_id"],
            "pack_name": section["pack_name"],
            "scope": section["scope"],
            "version": section["version"],
            "section": section["section"],
            "section_index": section["section_index"],
        }
        content = {
            "pack_id": section["pack_id"],
            "pack_name": section["pack_name"],
            "version": section["version"],
            "sha1": section["sha1"],
            "section": section["section"],
            "citation": section["citation"],
            "text": section["text"],
        }
        candidates.append(
            ContextCandidate(
                source_ref=source_ref,
                source={**metadata, "sha1": section["sha1"]},
                representations={"excerpt": content},
                metadata=metadata,
                lexical_text="\n".join(
                    str(value or "")
                    for value in (
                        section["pack_name"],
                        section["section"],
                        section["text"],
                    )
                ),
            )
        )
    return tuple(candidates)


# The identity and citation fields a Document Test item must be able to
# reference. Content still comes through the single document-context boundary.
_DOCUMENT_TEST_DOCUMENT_FIELDS = (
    "id",
    "title",
    "category",
    "source",
    "pages",
    "text_state",
    "sha1",
)
_MAX_DOCUMENT_TEST_CITATIONS = 12


def _spec_test_record(workspace: Workspace, kind: str, test_id: str) -> dict:
    """Load one durable test record by kind, for scopes that reference it."""
    if kind == "datatest":
        record = next(
            (item for item in workspace.data_tests if str(item.get("id")) == str(test_id)),
            None,
        )
        if record is None:
            raise WorkspaceError(f"Data Test '{test_id}' not found.")
        return record
    return doc_tests.load_test(workspace, str(test_id))


def document_test_document_candidates(
    workspace: Workspace,
    *,
    document_ids: Iterable[str] | None = None,
    include_audit_notes: bool = True,
    exclude_evidence: bool = False,
) -> tuple[ContextCandidate, ...]:
    """Expose every document with the identity and citations an item may cite.

    Unlike the APM projection, a document with no current analysis is still a
    candidate: a Document Test item must be able to attach it as evidence even
    when no summary exists. Content is still composed through
    :func:`document_context.apm_document_context`, the single model-facing
    document boundary.

    ``exclude_evidence`` withholds *transaction evidence* documents outright.
    A step no longer names them: it names a type, and the workspace resolves the
    documents at run time, so their per-document identity items were twelve — or
    eighty-four — lines saying what :func:`test_generate_evidence_type_candidates`
    says in one. Withholding their prose came first, for size: measured on the
    treasury engagement, 82 evidence documents carried 145k characters across six
    types. Withholding the identities too is the consequence of the type becoming
    the thing a step names. Planning material stays in full — a policy has no
    schema to stand in for it, its prose is the thing being reasoned about rather
    than a sample of a population, and a question may legitimately be asked of
    one named policy document.
    """
    documents_by_id = {str(item.get("id")): item for item in workspace.documents}
    candidates = []
    for document_id in _normalized_document_ids(workspace, document_ids):
        document = documents_by_id[document_id]
        category = str(document.get("category") or "")
        # An evidence document's type is what connects it to the schema that
        # replaced its prose. Supplied for every document so a question can name
        # a document and a schema in the same breath; empty where nothing was
        # typed, which is what an untyped document honestly offers.
        document_type = document_classification.document_type(workspace, document_id)
        if exclude_evidence and category == "evidence":
            continue
        context = document_context.apm_document_context(
            workspace, document_id, include_audit_notes=include_audit_notes
        )
        metadata = {
            "document_id": document_id,
            "title": _document_display_name(document, document_id),
            "category": category,
            "document_type": document_type,
            "text_state": document.get("text_state") or "",
        }
        content = {
            **{key: document.get(key) for key in _DOCUMENT_TEST_DOCUMENT_FIELDS},
            # The worker is handed both fields; naming them the same thing
            # removes the chance of it quoting the slug as the document's name.
            "title": metadata["title"],
            "document_type": document_type,
        }
        content.update(
            {
                "analysis_id": context.get("analysis_id"),
                "citations": [
                    {key: citation.get(key) for key in ("id", "page", "excerpt")}
                    for citation in (context.get("citations") or [])[
                        :_MAX_DOCUMENT_TEST_CITATIONS
                    ]
                ],
                "summary": context.get("content") or "",
            }
        )
        candidates.append(
            ContextCandidate(
                source_ref=f"document:{document_id}",
                source=content,
                representations={"summary": content},
                metadata=metadata,
                lexical_text="\n".join(
                    str(value or "")
                    for value in (
                        metadata["title"],
                        document.get("title"),
                        metadata["category"],
                        document_type,
                        content.get("summary") or "",
                    )
                ),
            )
        )
    return tuple(candidates)


TEST_GENERATE_PLANNING_SOURCE_ID = "planning_context"
TEST_GENERATE_ROW_SOURCE_ID = "rcm_row"
TEST_GENERATE_SCHEMA_SOURCE_ID = "evidence_schemas"


def _row_named_document_types(row: Mapping[str, object]) -> list[str]:
    """Document types this row's attributes name outright.

    A ``transaction_cycle`` attribute states its comparisons as operand pairs,
    each carrying the type it reads. Those are not a guess about what the row is
    about — they are the row saying it, so they are taken exactly and never
    scored.
    """

    named: list[str] = []
    for attribute in row.get("control_attributes") or []:
        if not isinstance(attribute, Mapping):
            continue
        for comparison in attribute.get("required_comparisons") or []:
            if not isinstance(comparison, Mapping):
                continue
            for side in ("left", "right"):
                operand = comparison.get(side)
                if isinstance(operand, Mapping):
                    value = str(operand.get("document_type") or "").strip()
                    if value:
                        named.append(value)
    return list(dict.fromkeys(named))


#: How much a hit on the type's own name or discriminator outweighs one on a
#: field label, and how much a type must score before the row is held to be
#: about it. Mirrors ``TABLE_NAME_WEIGHT``/``MIN_TABULAR_RELEVANCE`` in the RCM
#: worker, and for the reason that made those numbers necessary there: field
#: labels are generic. "Amount", "Date" and "Reference" occur on every induced
#: type in every engagement, so unweighted overlap admitted six types out of six
#: for half the rows measured — which is the fallback wearing a scoring
#: function's clothes. The floor is one name hit: a type *named* for what the
#: row asks about, or four field labels' worth of corroboration.
_TYPE_NAME_WEIGHT = 4
_MIN_TYPE_RELEVANCE = _TYPE_NAME_WEIGHT


def _scored_document_types(
    row: Mapping[str, object], catalog: list[dict]
) -> list[str]:
    """Types whose vocabulary overlaps what this row asks about.

    Scored on the type's own name and discriminator, weighted, plus its field
    labels — the same shape the table selector uses, and for the same reason: a
    requirement names the record it is about ("the payment instruction is
    authorised") far more often than the row narrative does.
    """

    query = set().union(
        *(
            relevance_tokens(value)
            for value in (
                row.get("process"),
                row.get("risk"),
                row.get("control"),
                row.get("criteria"),
                *(
                    str(attribute.get(key) or "")
                    for attribute in row.get("control_attributes") or []
                    if isinstance(attribute, Mapping)
                    for key in ("key", "requirement")
                ),
            )
        )
    )
    if not query:
        return []
    scored = []
    for index, entry in enumerate(catalog):
        name_terms = set().union(
            *(
                relevance_tokens(value)
                for value in (entry.get("document_type"), entry.get("discriminator"))
            )
        )
        field_terms = set().union(
            *(
                relevance_tokens(field.get("label"))
                for field in entry.get("fields") or []
                if isinstance(field, Mapping)
            ),
            set(),
        )
        score = (
            _TYPE_NAME_WEIGHT * len(query & name_terms)
            + len(query & (field_terms - name_terms))
        )
        if score >= _MIN_TYPE_RELEVANCE:
            scored.append((score, -index, str(entry.get("document_type") or "")))
    scored.sort(key=lambda item: (-item[0], -item[1]))
    return [name for _, _, name in scored if name]


def test_generate_schema_candidates(
    workspace: Workspace,
    row: Mapping[str, object],
    document_types: Iterable[str] | None = None,
) -> tuple[ContextCandidate, ...]:
    """The induced vocabulary one RCM row's tests may be written against.

    Scoped to the row, not to the engagement. A treasury engagement induces six
    schemas and a row about settlement authorisation reads two of them; shipping
    all six would spend more than the document summaries this source replaces —
    measured, the full set costs 25k where the summaries it displaces cost 15k
    per unit. Scoping is what makes the substitution pay on an engagement whose
    documents do not collapse into a handful of types.

    Selection is the row's own naming first (``required_comparisons`` operands),
    then lexical overlap, and only then everything. The last case is deliberate
    and is not a failure: a row that needs documents and matched no type by name
    is exactly the row whose author could not say which record answers it, and
    withholding the vocabulary there would have it invent a field instead.

    One atomic candidate carrying the scoped set, following
    :func:`cycle_scope`: a budget that dropped one schema would leave a
    turn writing questions against a vocabulary with a hole in it and nothing
    saying where. Starved, the source reports as starved.

    ``document_types`` bounds the catalog first: a row of a matrix covering
    part of the engagement is written against the evidence it covers.
    """

    catalog = cycle_linking.schema_catalog(workspace)
    if document_types is not None:
        held = set(document_types)
        catalog = [entry for entry in catalog if entry.get("document_type") in held]
    if not catalog:
        return ()
    by_type = {str(entry.get("document_type") or ""): entry for entry in catalog}
    chosen = [name for name in _row_named_document_types(row) if name in by_type]
    if not chosen:
        chosen = _scored_document_types(row, catalog)
    if not chosen:
        chosen = [str(entry.get("document_type") or "") for entry in catalog]
    scoped = [by_type[name] for name in dict.fromkeys(chosen) if name in by_type]
    if not scoped:
        return ()
    content = {"schemas": scoped}
    return (
        ContextCandidate(
            source_ref="workspace:schemas",
            source=content,
            representations={"cycle_schema": content},
            metadata={
                "document_types": [
                    str(entry.get("document_type") or "") for entry in scoped
                ]
            },
        ),
    )


TEST_GENERATE_EVIDENCE_TYPE_SOURCE_ID = "evidence_types"


def test_generate_evidence_type_candidates(
    workspace: Workspace,
) -> tuple[ContextCandidate, ...]:
    """What evidence this engagement holds, once per type rather than per file.

    One item, because a step names a *type* and the workspace resolves the
    documents at run time. What the turn needs from this is the count — a
    requirement written against a population cannot be answered by a type
    carrying one record — and it pairs with ``evidence_schemas``, which says
    what a record of that type states.
    """

    items = document_population.evidence_type_items(workspace)
    if not items:
        return ()
    content = {"types": items}
    return (
        ContextCandidate(
            source_ref="evidence-types:workspace",
            source=content,
            representations={"cycle_schema": content},
            metadata={
                "document_types": [
                    str(entry.get("document_type") or "") for entry in items
                ]
            },
        ),
    )


TEST_GENERATE_TABLE_METADATA_SOURCE_ID = "table_metadata"
TEST_GENERATE_DOCUMENT_SOURCE_ID = "planning_documents"
TEST_GENERATE_METHODOLOGY_SOURCE_ID = "methodology"
TEST_GENERATE_TRANSACTION_EVIDENCE_SOURCE_ID = "transaction_evidence"

# A column's value set is only a *category domain* — as opposed to its rows
# restated — when there is a population and each value recurs across it. Below
# either bound the values are withheld and the column carries its distinct count
# alone, so a narrow or near-unique column can never become a row disclosure.
MIN_CATEGORY_ROWS = 20
MIN_CATEGORY_REPETITION = 4
#: The longest a *phrase* may be and still be read as a label rather than free
#: text. The two bounds above were supposed to make "an identifier, a name, or a
#: free-text field fail by construction", and on real data they do not: a note
#: column written from three templates repeats often enough to pass, and its
#: complete contents then travel as a category domain. Measured across the
#: engagements on this machine, every genuine label domain — job titles, account
#: names, departments, approval channels, counterparty types — tops out at 27
#: characters, and the next value up is 44. This sits in that gap.
MAX_CATEGORY_LABEL_CHARACTERS = 32


def _label_domain(values: Iterable[object]) -> bool:
    """Whether a value set reads as labels rather than as free text.

    Length is only applied to values that contain a space, because a long
    unbroken token is a code and codes are exactly what the domain is disclosed
    for — ``MM_PLACEMENT;MM_BORROWING;TBILL_PURCHASE`` is forty characters and
    is the kind of vocabulary a predicate has to name. A *phrase* running past
    the bound is prose, and prose has no domain: it repeats because the data is
    small, not because the column is coded.

    One clause on purpose. Terminal punctuation catches "Sr. Accountant" and a
    dash separator catches "Chief Dealer - Money Market", both of which are
    labels; length is the only signal that separated the two prose columns from
    every legitimate one without a false positive.
    """

    return all(
        " " not in str(value).strip()
        or len(str(value).strip()) <= MAX_CATEGORY_LABEL_CHARACTERS
        for value in values
    )

#: How much more a match on the table's own name is worth than a match on one
#: of its columns. The same weighting the test worker's own schema ranking
#: applies, so the selector that decides which schemas survive the budget and
#: the worker that decides which of the survivors to prompt with cannot reach
#: different conclusions about the same row.
_TABLE_NAME_WEIGHT = 4
#: The weight a derived frame's name carries instead. A join frame's name is
#: the concatenation of the names of everything it was built from, so at equal
#: weight it matches every query its parents match and outranks all of them —
#: six joins *over* the vendor master crowded out the vendor master itself.
#: Ranking a population above a view over that population is the right default
#: where both answer the query; where the view is what the test needs, it is
#: still ahead of every frame that does not mention the subject at all.
_DERIVED_TABLE_NAME_WEIGHT = 2


def _table_lexical_text(
    table_name: str,
    columns: Iterable[Mapping[str, object]],
    *,
    derived: bool = False,
) -> str:
    """The words of a table, weighted the way relevance is scored downstream.

    Two things have to be undone for a generic lexical scorer to rank tables
    usefully. It reads ``vendor_master_file`` as one atomic term, which matches
    no phrase an auditor writes, so the identifiers are split into words with
    the shared :func:`relevance_tokens`. And it scores by term *occurrence*,
    which on a schema is a proxy for column count — a 47-column join frame
    outscored the 14-column vendor master on a vendor-master risk purely on
    width. Emitting each column word once removes that, and repeating the
    table's own words restores the intended emphasis.
    """
    weight = _DERIVED_TABLE_NAME_WEIGHT if derived else _TABLE_NAME_WEIGHT
    name_terms = sorted(relevance_tokens(table_name))
    column_terms: set[str] = set()
    for column in columns:
        column_terms |= relevance_tokens(column.get("name"))
    return " ".join([*(name_terms * weight), *sorted(column_terms)])


def test_generate_table_metadata_candidates(
    workspace: Workspace,
    *,
    document_ids: Iterable[str] | None = None,
) -> tuple[ContextCandidate, ...]:
    """Expose table schemas plus the complete value set of each category column.

    A generated Data Test is a *predicate*, not a description, so a step written
    against column names alone has to guess what a status column holds. A guess
    that is wrong does not fail loudly: it either matches every row, which reads
    as a total control failure, or none, which reads as a clean control. Neither
    is visible to the schema-only validation the generation worker runs.

    Two conditions keep this category metadata rather than row data, and both
    matter:

    A value is a category only when many rows share it. In a narrow table the
    "complete set of values" of a column is just its rows restated, so a column
    qualifies only when the table is large enough to have a population and each
    value recurs across it (``MIN_CATEGORY_ROWS``, ``MIN_CATEGORY_REPETITION``).
    An identifier or a name fails this by construction. Free text does not: a
    note column written from a handful of templates repeats often enough to
    pass, and a treasury engagement disclosed the complete text of its
    discrepancy notes on that basis. ``_label_domain`` is the third bound, and
    it is about shape rather than frequency — free text is prose, and prose has
    no domain.

    A vocabulary is supplied only when it is provably complete. The profile keeps
    a bounded number of the most frequent values, so a column with more distinct
    values than that yields a *truncated* list the model would have no way to
    recognise as partial — worse than supplying nothing, because it would license
    excluding a value that does occur. A list is therefore passed on only when it
    holds one entry per distinct value; every other column carries its distinct
    count alone, which says "do not guess" without implying a domain.
    """
    candidates = []
    for table in assistant.schema_brief(workspace):
        table_name = str(table.get("table") or "").strip()
        if not table_name or table.get("error"):
            continue
        try:
            profile = assistant.table_metadata(
                workspace, table_name, include_category_values=True
            )
        except (OSError, WorkspaceError):
            profile = {"columns": []}
        profiled = {
            str(column.get("name")): column for column in profile.get("columns") or []
        }
        rows = table.get("rows")
        rows = rows if isinstance(rows, int) else 0
        columns = []
        for column in table.get("columns") or []:
            entry = dict(column)
            column_profile = profiled.get(str(column.get("name"))) or {}
            distinct = column_profile.get("distinct")
            values = column_profile.get("values")
            if isinstance(distinct, int) and column.get("type") in {"categorical", "text"}:
                entry["distinct"] = distinct
                if (
                    isinstance(values, list)
                    and len(values) == distinct
                    and rows >= MIN_CATEGORY_ROWS
                    and distinct * MIN_CATEGORY_REPETITION <= rows
                    and _label_domain(values)
                ):
                    entry["values"] = values
            columns.append(entry)
        # Which population a frame has one row of. A generated step cannot
        # judge whether it is asserting about the right population from a
        # column list — the requisition columns are present on the
        # invoice-grained join frame exactly as they are on ``requisitions``,
        # and only their reach differs.
        grain = join_diagnostics.frame_grain(workspace, table_name)
        content = {
            **table,
            "columns": columns,
            "grain": grain,
            "derived": grain != table_name,
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"table:{table_name}",
                source=content,
                representations={"table_metadata": content},
                metadata={"table": table_name, "grain": grain},
                lexical_text=_table_lexical_text(
                    table_name, columns, derived=grain != table_name
                ),
            )
        )
    return tuple(candidates)


def _covered(candidates, covered, key) -> tuple[ContextCandidate, ...]:
    """The candidates whose key a matrix covers; all of them for ``None``."""

    candidates = tuple(candidates or ())
    if covered is None:
        return candidates
    held = set(covered)
    return tuple(candidate for candidate in candidates if key(candidate) in held)


def _covered_types(candidates, covered_types) -> tuple[ContextCandidate, ...]:
    """The evidence-types item narrowed to the types a matrix covers."""

    candidates = tuple(candidates or ())
    if covered_types is None:
        return candidates
    narrowed = []
    for candidate in candidates:
        items = [
            item for item in (candidate.source or {}).get("types") or []
            if str(item.get("document_type") or "") in covered_types
        ]
        if not items:
            continue
        content = {"types": items}
        narrowed.append(
            replace(
                candidate,
                source=content,
                representations={"cycle_schema": content},
                metadata={"document_types": [str(item.get("document_type") or "") for item in items]},
            )
        )
    return tuple(narrowed)


def test_generate_shared_candidates(
    workspace: Workspace,
    *,
    document_ids: Iterable[str] | None = None,
) -> dict[str, object]:
    """Workspace-level candidates shared across every RCM row in one stage.

    Computing these once per ``tests.specified`` stage avoids repeating
    ``cycle_linking.candidate``, table metadata/grain inspection, document
    listing, evidence-type counts, and methodology loading once per RCM row.
    """
    return {
        "transaction_manifest": cycle_linking.candidate(workspace),
        TEST_GENERATE_TABLE_METADATA_SOURCE_ID: (
            test_generate_table_metadata_candidates(
                workspace, document_ids=document_ids
            )
        ),
        TEST_GENERATE_DOCUMENT_SOURCE_ID: document_test_document_candidates(
            workspace,
            document_ids=document_ids,
            include_audit_notes=False,
            exclude_evidence=True,
        ),
        TEST_GENERATE_EVIDENCE_TYPE_SOURCE_ID: (
            test_generate_evidence_type_candidates(workspace)
        ),
        TEST_GENERATE_METHODOLOGY_SOURCE_ID: test_draft_methodology_candidates(
            workspace
        ),
    }


def test_generate_scope(
    workspace: Workspace,
    rcm_id: str,
    *,
    planning_context: Mapping[str, object] | None = None,
    document_ids: Iterable[str] | None = None,
    instruction: str | None = None,
    shared: Mapping[str, object] | None = None,
) -> ContextScope:
    """Build the local candidate scope for one merged test-generation unit.

    Replaces the separate ``tests.draft``/``tests.spec`` scopes: one RCM row's
    generation turn needs the row narrative, duplicate-avoidance context, table
    schemas, and every candidate document in one bundle, since the model chooses
    data vs document sources itself rather than a unit kind choosing them
    beforehand. The document source is
    :func:`document_test_document_candidates` only — the planning-relevant
    filter :func:`apm_document_candidates` applies would force every Document
    Test into ``missing_evidence``.
    """
    context = dict(planning_context or workspace.planning.get("context") or {})
    row = next(
        (item for item in workspace.rcm if str(item.get("id")) == str(rcm_id)), None
    )
    if row is None:
        raise WorkspaceError(f"RCM row '{rcm_id}' not found.")
    # The attribute requirements carry the nouns that name a population — "bank
    # account", "vendor record", "goods receipt" — where the row narrative
    # often stays at the level of the process. They are what lets the table
    # selector rank the population a requirement is about above the frame that
    # merely sorts first.
    attribute_terms = [
        str(attribute.get(key) or "")
        for attribute in row.get("control_attributes") or []
        if isinstance(attribute, Mapping)
        for key in ("key", "requirement")
    ]
    test_generate_query = " ".join(
        str(value or "")
        for value in (
            row.get("process"),
            row.get("risk"),
            row.get("control"),
            row.get("criteria"),
            *attribute_terms,
            context.get("objective"),
            context.get("scope"),
        )
    ).strip() or "internal audit risk controls procedures"
    planning_content = {
        "context": context,
        "ownership": {
            key: workspace.planning.get(key)
            for key in ("created_by", "agent_run_id", "updated")
        },
    }
    workspace_candidates = (
        shared
        if shared is not None
        else test_generate_shared_candidates(workspace, document_ids=document_ids)
    )
    # The rules the row's own matrix has in force (framework 4f): the shared
    # manifest is the default's, computed once per stage.
    from ... import findings, rcm_files

    matrix = rcm_files.instance_of(row)
    transaction_manifest = (
        workspace_candidates["transaction_manifest"]
        if matrix == rcm_files.DEFAULT
        else cycle_linking.candidate(workspace, matrix)
    )
    # What the row's matrix covers (slice 3). The shared candidates are the
    # engagement's; a scoped row reads its matrix's tables, documents and the
    # evidence types those documents hold. A type's count stays the
    # engagement's: a step names a type, and runs over every document of it.
    covered_tables, covered_documents = matrix_scope_names(workspace, matrix)
    covered_types = (
        None
        if covered_documents is None
        else {
            str(entry["document_type"])
            for entry in document_classification.evidence_type_counts(
                workspace, covered_documents
            )
        }
    )
    tables = _covered(
        workspace_candidates[TEST_GENERATE_TABLE_METADATA_SOURCE_ID],
        covered_tables,
        lambda candidate: str(candidate.metadata.get("table") or ""),
    )
    documents = _covered(
        workspace_candidates[TEST_GENERATE_DOCUMENT_SOURCE_ID],
        covered_documents,
        lambda candidate: candidate.source_ref.partition(":")[2],
    )
    evidence_types = _covered_types(
        workspace_candidates[TEST_GENERATE_EVIDENCE_TYPE_SOURCE_ID], covered_types
    )
    return ContextScope(
        candidates={
            TEST_GENERATE_PLANNING_SOURCE_ID: (
                ContextCandidate(
                    source_ref="planning:context",
                    source=planning_content,
                    representations={"planning_context": planning_content},
                    metadata={"artifact": "planning_context"},
                ),
            ),
            TEST_GENERATE_ROW_SOURCE_ID: test_draft_row_candidates(workspace, rcm_id),
            TEST_GENERATE_TABLE_METADATA_SOURCE_ID: tables,
            TEST_GENERATE_TRANSACTION_EVIDENCE_SOURCE_ID: (
                ContextCandidate(
                    source_ref=f"transaction-evidence:{rcm_id}",
                    source=transaction_manifest,
                    representations={"table_metadata": transaction_manifest},
                    metadata={"rcm_id": str(rcm_id)},
                ),
            ),
            TEST_GENERATE_DOCUMENT_SOURCE_ID: documents,
            TEST_GENERATE_EVIDENCE_TYPE_SOURCE_ID: evidence_types,
            TEST_GENERATE_SCHEMA_SOURCE_ID: test_generate_schema_candidates(
                workspace, row, covered_types
            ),
            TEST_GENERATE_METHODOLOGY_SOURCE_ID: workspace_candidates[
                TEST_GENERATE_METHODOLOGY_SOURCE_ID
            ],
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context={**context, "test_generate_query": test_generate_query},
    )


DOCUMENT_QA_ITEM_SOURCE_ID = "qa_item"
DOCUMENT_QA_PAGE_SOURCE_ID = "document_pages"
DOCUMENT_QA_READING_SOURCE_ID = "document_reading"
DOCUMENT_QA_CRITERIA_SOURCE_ID = "criteria_excerpt"

# The item fields a Q&A answer is derived from. Existing
# answers, and evidence anchors are deliberately excluded: the worker answers the
# question from the supplied pages and nothing else.
_DOCUMENT_QA_ITEM_FIELDS = ("id", "label", "question", "pages")


def document_qa_page_candidates(
    workspace: Workspace,
    document_id: str,
    *,
    question: str,
    pages: Iterable[int] | None = None,
    fallback_to_pages: bool = False,
) -> tuple[ContextCandidate, ...]:
    """Expose one candidate per included document page.

    Content is composed through :func:`document_context.get_document_context`,
    the single model-facing document boundary: scoped pages resolve as
    ``raw_pages`` and an unscoped question as locally retrieved ``excerpt``
    passages. Page numbers are zero-padded in the source reference so the
    deterministic ascending tie-break is page order, which is also the order a
    budget truncation should keep.
    """
    scoped = [int(value) for value in pages or []]
    mode = "pages" if scoped else "search_excerpts"
    context = document_context.get_document_context(
        workspace,
        str(document_id),
        mode,
        query=None if scoped else str(question),
        pages=scoped or None,
        purpose="document_qa",
        stage="document_qa",
        record_activity=False,
    )
    if not scoped and fallback_to_pages and not (context.get("citations") or []):
        # Retrieval found nothing to match on. Where the caller asked for pages
        # because the reading was *silent* about a field, an empty result would
        # answer that silence with more silence, so the document's own pages are
        # supplied and the budget decides how much of them fits.
        mode = "pages"
        context = document_context.get_document_context(
            workspace,
            str(document_id),
            "pages",
            pages=None,
            purpose="document_qa",
            stage="document_qa",
            record_activity=False,
        )
    if mode == "pages":
        included = [
            {"page": int(page["page"]), "text": str(page.get("text") or "")}
            for page in context.get("page_items") or []
        ]
        representation = "raw_pages"
    else:
        # Search returns passage-level results, and several non-overlapping
        # passages may legitimately belong to the same page.  The Q&A worker
        # and its evidence contract are page-oriented, so preserve every
        # distinct passage while collapsing them into one candidate per page.
        # This also keeps ``source_ref`` unique within the declared source.
        excerpts_by_page: dict[int, list[str]] = {}
        seen_text_by_page: dict[int, set[str]] = {}
        for citation in context.get("citations") or []:
            page_number = int(citation["page"])
            text = str(citation.get("excerpt") or "").strip()
            if not text:
                continue
            seen_text = seen_text_by_page.setdefault(page_number, set())
            if text in seen_text:
                continue
            seen_text.add(text)
            excerpts_by_page.setdefault(page_number, []).append(text)
        included = [
            {"page": page_number, "text": "\n\n".join(excerpts)}
            for page_number, excerpts in sorted(excerpts_by_page.items())
        ]
        representation = "excerpt"
    return tuple(
        ContextCandidate(
            source_ref=f"document:{document_id}:page:{page['page']:05d}",
            source=page,
            representations={representation: page},
            metadata={
                "document_id": str(document_id),
                "page": page["page"],
                "source_sha1": context.get("source_sha1") or "",
            },
        )
        for page in included
        if page["text"]
    )


def document_reading_candidates(
    workspace: Workspace,
    population: Mapping[str, object],
    document_id: str,
    record_index: int,
) -> tuple[tuple[ContextCandidate, ...], list[str]]:
    """One record's reading, and the fields it does not state.

    The second return value is what decides whether this unit costs a page
    fetch: a reading that states every field the question names answers it in a
    few hundred characters, and only a gap in the reading sends the unit back to
    the document text.
    """

    schema = document_schemas.load_schema(
        workspace, str(population.get("document_type") or "")
    )
    projection = document_population.record_projection(
        workspace,
        str(document_id),
        int(record_index),
        fields=[str(value) for value in population.get("fields") or []],
        identifiers=document_population.identifier_fields(schema),
    )
    candidate = ContextCandidate(
        source_ref=f"record:{document_id}:{int(record_index):05d}",
        source=projection,
        representations={"current_artifact": projection},
        metadata={
            "document_id": str(document_id),
            "record_index": int(record_index),
            "document_type": projection["document_type"],
        },
    )
    return (candidate,), list(projection.get("missing_fields") or [])


def criteria_excerpt_candidates(
    workspace: Workspace,
    population: Mapping[str, object],
    *,
    question: str,
) -> tuple[ContextCandidate, ...]:
    """The policy text one population's answers are judged against."""

    excerpts = document_population.criteria_excerpts(
        workspace, population.get("criteria_refs") or [], question=question
    )
    return tuple(
        ContextCandidate(
            source_ref=(
                f"criteria:{excerpt.get('rcm_id') or excerpt.get('document_id')}:{index:03d}"
            ),
            source=excerpt,
            representations={"excerpt": excerpt},
            metadata={
                "kind": str(excerpt.get("kind") or ""),
                "document_id": str(excerpt.get("document_id") or ""),
                "section": str(excerpt.get("section") or ""),
            },
        )
        for index, excerpt in enumerate(excerpts)
    )


def document_qa_scope(
    workspace: Workspace,
    test_id: str,
    item_id: str,
    document_id: str,
    record_index: object = None,
) -> ContextScope:
    """Build the local candidate scope for one bounded document-assessment unit.

    Two shapes behind one declaration. A question over named documents reads
    pages, as it always has. A question over a typed population reads *one
    record's structured reading* — the fields already extracted with their
    citations — plus the criteria it is judged against, and reaches for pages
    only where the reading is silent about a field the question names.
    """
    test = doc_tests.load_test(workspace, str(test_id))
    item = next(
        (
            value
            for value in test.get("items") or []
            if str(value.get("id")) == str(item_id)
        ),
        None,
    )
    if item is None:
        raise WorkspaceError(
            f"Document Test '{test_id}' has no item '{item_id}'."
        )
    unit = document_population.unit_key(str(document_id), record_index)
    known = {value["key"] for value in document_population.assessment_units(item)}
    if unit not in known:
        raise WorkspaceError(
            f"'{unit}' is not an assessment unit of Document Test item '{item_id}'."
        )
    kind = str(test.get("kind") or "")
    question = str(item.get("question") or "").strip()
    if kind == "attribute":
        requested = "; ".join(
            f"{value.get('name')}: expected {value.get('expected', 'present')}"
            for value in item.get("attributes") or []
        )
        question = "Assess these document attributes and cite supporting pages: " + requested
    elif kind == "review":
        question = str(item.get("instruction") or item.get("label") or "Review this document evidence.")
    if not question:
        raise WorkspaceError(f"Document Test item '{item_id}' has no assessable instruction.")
    population = item.get("population") or {}
    projection = {
        **{key: item.get(key) for key in _DOCUMENT_QA_ITEM_FIELDS},
        "document_test_id": str(test_id),
        "document_id": str(document_id),
        "question": question,
    }
    if population:
        projection.update(
            document_type=str(population.get("document_type") or ""),
            fields=[str(value) for value in population.get("fields") or []],
            record_index=int(record_index or 0),
        )
    candidates: dict[str, tuple[ContextCandidate, ...]] = {
        DOCUMENT_QA_ITEM_SOURCE_ID: (
            ContextCandidate(
                source_ref=f"docitem:{item_id}",
                source=projection,
                representations={"current_artifact": projection},
                metadata={"document_test_id": str(test_id), "item_id": str(item_id)},
            ),
        ),
    }
    if not population:
        candidates[DOCUMENT_QA_PAGE_SOURCE_ID] = document_qa_page_candidates(
            workspace,
            str(document_id),
            question=question,
            pages=item.get("pages"),
        )
        return ContextScope(
            candidates=candidates,
            selector_context={"document_qa_query": question},
        )
    reading, missing_fields = document_reading_candidates(
        workspace, population, str(document_id), int(record_index or 0)
    )
    candidates[DOCUMENT_QA_READING_SOURCE_ID] = reading
    criteria = criteria_excerpt_candidates(workspace, population, question=question)
    if criteria:
        candidates[DOCUMENT_QA_CRITERIA_SOURCE_ID] = criteria
    if missing_fields:
        # The reading is silent about a field the question names. Silence is not
        # a value, so the pages are fetched to settle it rather than the answer
        # being inferred from the absence.
        pages = document_qa_page_candidates(
            workspace,
            str(document_id),
            question=f"{question} {' '.join(missing_fields)}",
            fallback_to_pages=True,
        )
        if pages:
            candidates[DOCUMENT_QA_PAGE_SOURCE_ID] = pages
    return ContextScope(
        candidates=candidates,
        selector_context={"document_qa_query": question},
    )


FINDING_OBSERVATION_SOURCE_ID = "observation"
FINDING_ROW_SOURCE_ID = "rcm_row"
FINDING_TEST_SOURCE_ID = "test"
FINDING_EXECUTION_SOURCE_ID = "execution_result"
FINDING_TEMPLATE_SOURCE_ID = "finding_template"
FINDING_EXCEPTION_ROWS_SOURCE_ID = "exception_rows"

# The cap on the exception table one finding may be drafted from. A finding
# names the records that failed; it does not reproduce a population. Past the
# cap the model is given the leading rows and told how many were withheld, so
# the narrative reports a truncated illustration rather than implying it saw
# everything.
FINDING_EXCEPTION_ROW_LIMIT = 25
FINDING_EXCEPTION_ROW_CHARACTERS = 8_000

_FINDING_ROW_FIELDS = ("id", "risk", "control", "criteria", "risk_rating")
_FINDING_TEST_FIELDS = (
    "id",
    "title",
    "objective",
    "criteria",
    "result_summary",
    "scope_limitations",
)
_FINDING_DATA_TEST_FIELDS = (
    "id",
    "status",
    "verdict",
    "exception_count",
    "semantic_valid",
    "dataset_fingerprints",
    "source_sha1",
    "result_sha1",
    "statistics",
    "verdict_text",
    "semantic_issues",
    "error",
)


def _document_titles(workspace: Workspace, document_ids: Iterable[str]) -> list[dict]:
    """Name the documents behind a tested item, in stable order.

    A finding that says "the supplied documentation did not establish X" is not
    actionable; one that names the document is. This resolves the id the
    evidence anchor carries into the name the auditor recognizes — not the
    intake slug, and not the file name either: a drafting model quotes what it
    is handed, and the finding template forbids file names in report prose.
    """
    by_id = {str(item.get("id")): item for item in workspace.documents}
    named: dict[str, dict] = {}
    for value in document_ids:
        key = str(value or "")
        document = by_id.get(key)
        if key and key not in named:
            named[key] = {
                "id": key,
                "title": documents.prose_name(workspace, document, key),
                "sha1": (document or {}).get("sha1"),
            }
    return list(named.values())


def _item_document_ids(item: Mapping[str, object]) -> list[str]:
    """Every document one tested item is grounded in, declared or cited."""
    ids = [str(value) for value in item.get("document_ids") or []]
    ids.extend(
        str(anchor.get("source_id"))
        for anchor in item.get("evidence_refs") or []
        if isinstance(anchor, Mapping) and anchor.get("source_kind") == "document"
    )
    return ids


def finding_exception_rows(workspace: Workspace, execution_ref: str) -> dict | None:
    """The capped exception table one Data Test flagged, or None.

    This is the row-level source class in the finding contract, admitted under
    ``allow_datatest_exception_rows`` alone. It is capped twice — by row count
    and by serialized size — and always states how many rows were withheld, so
    a narrative drafted from a truncated table cannot silently read as a
    complete one. Document Tests have no tabular exception population and
    return None rather than an empty table.
    """
    from ... import data_tests

    kind, _separator, source_id = str(execution_ref or "").partition(":")
    if kind != "datatest":
        return None
    artifact = data_tests.result_artifact(workspace, source_id)
    if not artifact:
        return None
    result = artifact["item"]
    frame = result.get("exception_frame") or {}
    columns = [str(value) for value in frame.get("columns") or []]
    rows = list(frame.get("rows") or [])
    if not columns or not rows:
        return None
    supplied: list[list] = []
    characters = 0
    for row in rows[:FINDING_EXCEPTION_ROW_LIMIT]:
        size = len(json.dumps(row, default=str))
        if supplied and characters + size > FINDING_EXCEPTION_ROW_CHARACTERS:
            break
        supplied.append(list(row))
        characters += size
    withheld = len(rows) - len(supplied)
    definition = next(
        (
            item
            for item in workspace.data_tests
            if str(item.get("id")) == str(result.get("data_test_id") or "")
        ),
        None,
    )
    instructions = {
        str(step.get("step_id") or ""): step.get("instruction")
        for step in ((definition or {}).get("spec") or {}).get("steps") or []
    }
    return {
        "execution_ref": execution_ref,
        "result_sha1": result.get("result_sha1"),
        "semantic_valid": result.get("semantic_valid"),
        "exception_count": result.get("exception_count"),
        "columns": columns,
        "rows": supplied,
        "rows_supplied": len(supplied),
        "rows_withheld": withheld,
        "truncated": bool(withheld) or bool(frame.get("truncated")),
        # What each step was looking for, so the rows can be read as evidence
        # of a specific failure rather than as an undifferentiated table. The
        # instruction comes from the test definition; the outcome from the run.
        "steps": [
            {
                "step_id": step.get("step_id"),
                "label": step.get("step_label"),
                "instruction": instructions.get(str(step.get("step_id") or "")),
                "exception_count": step.get("exception_count"),
            }
            for step in result.get("step_results") or []
        ],
    }


_FINDING_ANCHOR_FIELDS = (
    "source_kind", "source_id", "source_sha1", "page", "item_id", "field",
)


def _finding_cycle_assertion(key: str, result: Mapping[str, object]) -> dict:
    """One assertion of a cycle item, as a finding drafter needs it."""

    verdict = result.get("verdict")
    if verdict == "match":
        return {"key": key, "verdict": verdict}
    return {
        "key": key,
        "verdict": verdict,
        # "20 vs 17": what the documents printed, so the finding can name it.
        "values": result.get("display"),
        "reason": result.get("reason"),
        "assertion_sha1": result.get("assertion_sha1"),
        "result_sha1": result.get("result_sha1"),
        "evidence": [
            {field: anchor.get(field) for field in _FINDING_ANCHOR_FIELDS}
            for anchor in result.get("evidence_refs") or []
        ],
    }


def _finding_execution_projection(
    workspace: Workspace,
    execution_ref: str,
    *,
    cycle_item_id: str | None = None,
) -> dict | None:
    """Project the immutable execution result a finding must be grounded in."""
    from ... import data_tests

    kind, _separator, source_id = str(execution_ref or "").partition(":")
    if kind == "datatest":
        artifact = data_tests.result_artifact(workspace, source_id)
        if not artifact:
            return None
        result = artifact["item"]
        return {key: result.get(key) for key in _FINDING_DATA_TEST_FIELDS}
    if kind == "doctest" and doc_tests.exists(workspace, source_id):
        test = doc_tests.load_test(workspace, source_id)
        if doc_tests.is_cycle_test(test):
            selected = next(
                (
                    item
                    for item in test.get("items") or []
                    if str(item.get("id") or "") == str(cycle_item_id or "")
                ),
                None,
            )
            if selected is None:
                return None
            return {
                "id": test.get("id"),
                "kind": "cycle_vouch",
                "status": test.get("status"),
                "sha1": test.get("sha1"),
                "definition_sha1": cycle_vouching.cycle_definition_sha1(test),
                "assurance_scope": doc_tests.assurance_scope(test),
                "rollup": doc_tests.result_rollup(test),
                "item": {
                    "id": selected.get("id"),
                    "evaluation": dict(selected.get("evaluation") or {}),
                    "disposition": dict(selected.get("disposition") or {}),
                    "documents": _document_titles(
                        workspace, _item_document_ids(selected)
                    ),
                    # The assertions this test's requirement asks for, not
                    # the whole cycle the ruleset contracts: the rest are
                    # exceptions to other controls, and carrying them with
                    # their anchors overflowed the source's budget, which
                    # drops the projection whole and leaves the draft nothing.
                    # What disagreed carries its values, the reader's reason
                    # and its pages; what agreed is named and nothing more.
                    "assertion_scope": cycle_vouching.assertion_scope_of(test),
                    "assertion_results": [
                        _finding_cycle_assertion(key, result)
                        for key, result in cycle_vouching.scoped_results(
                            selected, cycle_vouching.assertion_scope_of(test)
                        ).items()
                    ],
                },
            }
        return {
            "id": test.get("id"),
            "status": test.get("status"),
            "sha1": test.get("sha1"),
            "rollup": doc_tests.result_rollup(test),
            "items": [
                {
                    **{
                        key: item.get(key)
                        for key in (
                            "id", "label", "state", "runner_note", "question",
                        )
                    },
                    # Which documents the item was answered from. Without these
                    # a finding can only say "the supplied documentation", which
                    # management cannot act on.
                    "documents": _document_titles(workspace, _item_document_ids(item)),
                    "checks": [
                        {
                            key: check.get(key)
                            for key in ("field", "expected", "found", "verdict")
                        }
                        for check in item.get("checks") or []
                        if check.get("verdict") in ("mismatch", "missing")
                    ],
                    "check_verdicts": {
                        verdict: sum(
                            check.get("verdict") == verdict
                            for check in item.get("checks") or []
                        )
                        for verdict in ("match", "mismatch", "missing", "pending")
                    },
                }
                for item in test.get("items") or []
            ],
        }
    return None


FINDING_SIBLING_OBSERVATIONS_SOURCE_ID = "sibling_observations"
FINDING_SIBLING_EXECUTION_SOURCE_ID = "sibling_execution_results"
FINDING_SIBLING_EXCEPTION_ROWS_SOURCE_ID = "sibling_exception_rows"
FINDING_CONSOLIDATION_BRIEF_SOURCE_ID = "consolidation_brief"
_FINDING_OBSERVATION_FIELDS = (
    "id", "rcm_id", "test_id", "execution_ref", "exception_count",
    "summary", "classification", "outcome", "cycle_item_id",
    "assurance_scope", "definition_sha1", "evaluation_result_sha1",
    "evaluation_state", "disposition_state", "assertion_keys",
    "assertion_mismatch_count",
)


_FINDING_REQUIREMENT_FIELDS = (
    "requirement", "actor", "timing", "threshold", "evidence_expected", "section",
)


def _finding_criterion(
    workspace: Workspace, observation: Mapping[str, object]
) -> tuple[dict, str, dict]:
    """The criterion an observation was raised under, as the draft reads it:
    ``(projection, source ref, metadata)``. An RCM row as it always was; a
    register's requirement — what it requires, of whom, when, and the
    evidence expected — where the observation has no row."""

    from ... import criteria, requirement_registers

    row = next(
        (
            item
            for item in workspace.rcm
            if str(item.get("id")) == str(observation.get("rcm_id") or "")
        ),
        None,
    ) if observation.get("rcm_id") else None
    if row is not None:
        projection = {key: row.get(key) for key in _FINDING_ROW_FIELDS}
        if control_gaps.no_control(row):
            projection["control_objective"] = control_gaps.control_objective(row)
        return (
            projection,
            f"rcm:{row['id']}",
            {"rcm_id": str(row["id"])},
        )
    reference = criteria.observation_ref(observation)
    kind, _separator, item_id = str(reference or "").partition(":")
    if kind == requirement_registers.CRITERIA_KIND:
        register_id, requirement_id = requirement_registers.split_id(item_id)
        register = requirement_registers.find(workspace, register_id)
        item = requirement_registers.find_item(register, requirement_id) if register else None
        if item is not None:
            # Where the requirement comes from, as prose names it: the
            # document the checklist was made from, not the register's title,
            # which is derived from the file name ("branch-cash-policy —
            # requirements") and was quoted as such.
            source_id = str((register.get("source") or {}).get("document_id") or "")
            source = next(
                (document for document in workspace.documents if str(document.get("id")) == source_id),
                None,
            ) if source_id else None
            return (
                {
                    "id": reference,
                    "source": (
                        documents.prose_name(workspace, source) if source is not None
                        else str(register.get("title") or register_id)
                    ),
                    **{
                        key: requirement_registers.stated(item.get(key))
                        if key != "section" else requirement_registers.section_name(item.get(key))
                        for key in _FINDING_REQUIREMENT_FIELDS
                    },
                },
                reference,
                {"criterion_ref": reference},
            )
    raise WorkspaceError(
        f"Observation '{observation.get('id')}' does not resolve to a criterion."
    )


def _finding_answer_material(
    workspace: Workspace, observation: Mapping[str, object], execution_ref: str
) -> tuple[dict, dict]:
    """An answer read as the procedure and its result: ``(procedure, result)``.

    The person who answered the requirement performed the procedure; the
    answer, its note and the documents named beside it are what was found.
    """

    from ... import requirement_registers

    resolved = requirement_registers.resolve_answer(workspace, execution_ref.partition(":")[2])
    if resolved is None or resolved[3] is None:
        raise WorkspaceError(f"Answer '{execution_ref}' no longer exists.")
    register, item, column, cell = resolved
    if requirement_registers.is_gap(column):
        return _finding_gap_material(workspace, observation, execution_ref, column, item, cell)
    title = str(register.get("title") or register.get("id"))
    # The document the checklist was made from states the requirement; it is
    # not evidence of what was found, and offered as support it is cited as
    # such ("the supporting evidence document was the policy").
    criteria_document = str((register.get("source") or {}).get("document_id") or "")
    procedure = {
        "id": execution_ref,
        "title": f"{title} — {column.get('title') or 'Answer'}",
        "objective": (
            "Answered by the auditor against the requirement"
            if cell.get("by") != "model"
            else "Answered by the assistant against the requirement"
        ),
        "criteria": item.get("requirement"),
        "result_summary": observation.get("summary"),
        "scope_limitations": "",
    }
    result = {
        "answer": cell.get("value"),
        "state": cell.get("state"),
        "note": cell.get("note") or "",
        "answered_by": cell.get("by") or "auditor",
        "answered_at": cell.get("at"),
        "documents": _document_titles(
            workspace,
            [
                document_id
                for value in cell.get("support") or ()
                if str(value).startswith("document:")
                and (document_id := str(value).partition(":")[2].split("#", 1)[0])
                != criteria_document
            ],
        ),
        "other_support": [
            str(value) for value in cell.get("support") or ()
            if not str(value).startswith("document:")
        ],
    }
    return procedure, result


#: A design verdict's citations offered to the draft, and how much of each.
_GAP_CITATIONS = 4
_GAP_EXCERPT_CHARACTERS = 400


def _without_candidate_marks(value: object) -> str:
    """A gap verdict's text without the ``[T1]`` marks that tie it to the
    candidates it was judged on; a finding names the policy instead."""

    text = re.sub(r"\s*\[T\d+(?:\s*,\s*T\d+)*\]", "", str(value or ""))
    return " ".join(text.split())


def _finding_gap_material(
    workspace: Workspace,
    observation: Mapping[str, object],
    execution_ref: str,
    column: Mapping,
    item: Mapping,
    cell: Mapping,
) -> tuple[dict, dict]:
    """A gap assessment's verdict read as the procedure and its result.

    The procedure is a reading of the named policies against the regulation's
    requirement — of their design, not of anything done under them — and the
    result is what those policies were found to require, or not, with the
    passages the verdict cited.
    """

    from ... import requirement_registers

    target_ids = list((column.get("assessment") or {}).get("target_document_ids") or ())
    policies = _document_titles(workspace, target_ids)
    detail = dict(cell.get("detail") or {})
    names = {str(policy.get("id")): str(policy.get("title")) for policy in policies}
    procedure = {
        "id": execution_ref,
        "title": "Design coverage of the requirement by "
        + (", ".join(names.values()) or "the policies named"),
        "objective": (
            "Read the named policies for what they require against the requirement "
            "(design only: no transaction, record or operation was examined)"
        ),
        "criteria": item.get("requirement"),
        "result_summary": observation.get("summary"),
        "scope_limitations": (
            "Design only. Whether the requirement is met in practice was not tested."
        ),
    }
    result = {
        "assessment": "design coverage",
        "verdict": requirement_registers.VALUE_LABELS.get(
            str(cell.get("value") or ""), cell.get("value")
        ),
        "state": cell.get("state"),
        "assessed_by": "auditor" if cell.get("by") != "model" else "assistant",
        "assessed_at": cell.get("at"),
        "policies_read": policies,
        "rationale": _without_candidate_marks(detail.get("rationale")),
        "gap": _without_candidate_marks(detail.get("gap") or cell.get("note")),
        "policy_wording": [
            {
                "policy": names.get(str(citation.get("document_id")))
                or str(citation.get("title") or ""),
                "wording": str(citation.get("excerpt") or "")[:_GAP_EXCERPT_CHARACTERS],
            }
            for citation in (detail.get("target_citations") or ())[:_GAP_CITATIONS]
            if isinstance(citation, Mapping)
        ],
    }
    return procedure, result


#: Planning documents a matrix is drafted from; the basis a missing control
#: was read for. Evidence documents are a population, not a description of
#: controls.
_CONTROL_BASIS_CATEGORIES = ("policy", "regulation", "minutes", "background")
_CONTROL_BASIS_LIMIT = 8


def _finding_control_gap_material(
    workspace: Workspace, observation: Mapping[str, object], execution_ref: str
) -> tuple[dict, dict, dict | None]:
    """A risk with no control read as the procedure and its result:
    ``(procedure, result, exception_rows)``.

    The procedure is the reading of the planning basis for a control over the
    risk, which found none. The result is the gap, and what the row's tests
    found when they looked for the risk itself: their results, folded into
    this finding, with the first flagged table as its exception rows.
    """

    from ... import findings, rcm_files

    row_id = control_gaps.row_id_of(execution_ref)
    row = next((item for item in workspace.rcm if str(item.get("id")) == row_id), None) or {}
    scoped = rcm_files.scoped_documents(workspace, rcm_files.instance_of(row)) if row else None
    basis = [
        str(document.get("id"))
        for document in workspace.documents
        if str(document.get("category") or "") in _CONTROL_BASIS_CATEGORIES
        and (scoped is None or str(document.get("id")) in scoped)
    ][:_CONTROL_BASIS_LIMIT]
    procedure = {
        "id": execution_ref,
        "title": "Identification of the control over the risk",
        "objective": (
            "Read the planning memorandum and the policies for a control "
            "addressing the risk (design only: what the documents describe, "
            "confirmed by walkthrough before the finding is relied on)"
        ),
        "criteria": control_gaps.control_objective(row) or row.get("risk"),
        "result_summary": observation.get("summary"),
        "scope_limitations": (
            "Identified from the documents read. A control the documents do "
            "not describe may still operate; a walkthrough confirms the gap."
        ),
    }
    folded = findings.folded_control_gap_observations(
        workspace, str(observation.get("id") or "")
    )
    tested = []
    exception_rows = None
    for item in folded:
        item_ref = str(item.get("execution_ref") or "")
        kind = item_ref.partition(":")[0]
        try:
            test = _spec_test_record(workspace, kind or "doctest", str(item.get("test_id") or ""))
        except WorkspaceError:
            continue
        tested.append({
            "test": test.get("title"),
            "objective": test.get("objective"),
            "summary": item.get("summary"),
            "exception_count": item.get("exception_count"),
            "result": _finding_execution_projection(
                workspace, item_ref,
                cycle_item_id=str(item.get("cycle_item_id") or "") or None,
            ),
        })
        if exception_rows is None:
            exception_rows = finding_exception_rows(workspace, item_ref)
    result = {
        "assessment": "control gap",
        "verdict": "No control identified",
        "risk": row.get("risk"),
        "risk_rating": row.get("risk_rating"),
        "process": row.get("process"),
        "control_objective": control_gaps.control_objective(row),
        "documents_read": _document_titles(workspace, basis),
        # What the tests that looked for the risk itself found: how many
        # completed, and those that flagged it occurring. None flagged with
        # some completed means the risk was not seen in what they covered.
        "tests_completed_on_the_risk": int(
            (row.get("execution_rollup") or {}).get("completed") or 0
        ),
        "risk_occurred": tested,
    }
    return procedure, result, exception_rows


def _finding_observation_material(
    workspace: Workspace, observation: Mapping[str, object]
) -> dict[str, object]:
    """One observation, its criterion, its procedure, its result and its
    flagged rows."""
    from ... import findings, requirement_registers

    test_id = str(observation.get("test_id") or "")
    execution_ref = str(observation.get("execution_ref") or "")
    kind, _separator, _source_id = execution_ref.partition(":")
    row_projection, row_ref, row_metadata = _finding_criterion(workspace, observation)
    exception_rows = finding_exception_rows(workspace, execution_ref)
    if kind == requirement_registers.ANSWER_KIND:
        test_projection, result = _finding_answer_material(workspace, observation, execution_ref)
        test_ref, test_metadata = execution_ref, {"test_id": execution_ref, "kind": kind}
    elif kind == control_gaps.KIND:
        test_projection, result, exception_rows = _finding_control_gap_material(
            workspace, observation, execution_ref
        )
        test_ref, test_metadata = execution_ref, {"test_id": execution_ref, "kind": kind}
    else:
        test = _spec_test_record(workspace, kind or "doctest", test_id)
        test_projection = {key: test.get(key) for key in _FINDING_TEST_FIELDS}
        test_ref, test_metadata = f"{kind}:{test['id']}", {"test_id": str(test["id"]), "kind": kind}
        result = _finding_execution_projection(
            workspace,
            execution_ref,
            cycle_item_id=str(observation.get("cycle_item_id") or "") or None,
        )
    return {
        "kind": kind,
        "execution_ref": execution_ref,
        "exception_rows": exception_rows,
        "execution": {
            "execution_ref": execution_ref,
            "immutable_execution_result": result,
            "evidence_anchor": findings.anchor_from_ref(workspace, execution_ref),
        },
        "row_projection": row_projection,
        "row_ref": row_ref,
        "row_metadata": row_metadata,
        "test_projection": test_projection,
        "test_ref": test_ref,
        "test_metadata": test_metadata,
        "observation_projection": {
            key: observation.get(key) for key in _FINDING_OBSERVATION_FIELDS
        },
    }


def finding_draft_scope(
    workspace: Workspace,
    observation_id: str,
    *,
    instruction: str | None = None,
    sibling_observation_ids: Iterable[str] = (),
    consolidation_brief: Mapping[str, object] | None = None,
) -> ContextScope:
    """Build the local candidate scope for one finding-draft unit.

    With ``sibling_observation_ids`` the unit redrafts a consolidated lead:
    every sibling's observation, result and flagged rows travel as their own
    sources, each capped exactly as the lead's are, and the
    ``consolidation_brief`` says what the auditor accepted — the relation,
    the title and the root-cause hypothesis — so the redraft states one
    condition across its instances and one cause under them.
    """
    observation = next(
        (
            item
            for item in workspace.observations
            if str(item.get("id")) == str(observation_id)
        ),
        None,
    )
    if observation is None:
        raise WorkspaceError(f"Observation '{observation_id}' not found.")
    material = _finding_observation_material(workspace, observation)
    finding_template = templates_store.get_template(workspace, "finding")["markdown"]
    execution_ref = material["execution_ref"]
    exception_rows = material["exception_rows"]
    execution = material["execution"]
    row_projection = material["row_projection"]
    test_projection = material["test_projection"]
    observation_projection = material["observation_projection"]

    siblings = []
    for sibling_id in dict.fromkeys(str(value) for value in sibling_observation_ids):
        if sibling_id == str(observation_id):
            continue
        sibling = next(
            (item for item in workspace.observations if str(item.get("id")) == sibling_id),
            None,
        )
        if sibling is None:
            continue
        siblings.append((sibling_id, _finding_observation_material(workspace, sibling)))
    sibling_observations = tuple(
        ContextCandidate(
            source_ref=f"observation:{sibling_id}",
            source={
                **entry["observation_projection"],
                "rcm_row": entry["row_projection"],
                "test": entry["test_projection"],
            },
            representations={
                "current_artifact": {
                    **entry["observation_projection"],
                    "rcm_row": entry["row_projection"],
                    "test": entry["test_projection"],
                }
            },
            metadata={"observation_id": sibling_id},
        )
        for sibling_id, entry in siblings
    )
    sibling_executions = tuple(
        ContextCandidate(
            source_ref=entry["execution_ref"] or f"observation:{sibling_id}",
            source=entry["execution"],
            representations={"current_artifact": entry["execution"]},
            metadata={"execution_ref": entry["execution_ref"], "observation_id": sibling_id},
        )
        for sibling_id, entry in siblings
    )
    sibling_rows = tuple(
        ContextCandidate(
            source_ref=f"{entry['execution_ref']}:exceptions",
            source=entry["exception_rows"],
            representations={"datatest_exception_rows": entry["exception_rows"]},
            metadata={"execution_ref": entry["execution_ref"], "observation_id": sibling_id},
        )
        for sibling_id, entry in siblings
        if entry["exception_rows"]
    )
    brief = dict(consolidation_brief or {})
    return ContextScope(
        candidates={
            FINDING_SIBLING_OBSERVATIONS_SOURCE_ID: sibling_observations,
            FINDING_SIBLING_EXECUTION_SOURCE_ID: sibling_executions,
            FINDING_SIBLING_EXCEPTION_ROWS_SOURCE_ID: sibling_rows,
            FINDING_CONSOLIDATION_BRIEF_SOURCE_ID: (
                (
                    ContextCandidate(
                        source_ref=f"finding:{brief.get('lead_finding_id') or observation_id}:consolidation",
                        source=brief,
                        representations={"current_artifact": brief},
                        metadata={"group_id": str(brief.get("group_id") or "")},
                    ),
                )
                if brief and siblings
                else ()
            ),
            FINDING_OBSERVATION_SOURCE_ID: (
                ContextCandidate(
                    source_ref=f"observation:{observation['id']}",
                    source=observation_projection,
                    representations={"current_artifact": observation_projection},
                    metadata={"observation_id": str(observation["id"])},
                ),
            ),
            # The criterion: an RCM row, or a register's requirement. The
            # source keeps its id so the preset reads either.
            FINDING_ROW_SOURCE_ID: (
                ContextCandidate(
                    source_ref=material["row_ref"],
                    source=row_projection,
                    representations={"current_artifact": row_projection},
                    metadata=material["row_metadata"],
                ),
            ),
            # The procedure: a test, or the answer a person gave.
            FINDING_TEST_SOURCE_ID: (
                ContextCandidate(
                    source_ref=material["test_ref"],
                    source=test_projection,
                    representations={"current_artifact": test_projection},
                    metadata=material["test_metadata"],
                ),
            ),
            FINDING_EXECUTION_SOURCE_ID: (
                ContextCandidate(
                    source_ref=execution_ref or f"observation:{observation['id']}",
                    source=execution,
                    representations={"current_artifact": execution},
                    metadata={"execution_ref": execution_ref},
                ),
            ),
            # The finding template is the narrative's contract: its headings are
            # the sections the draft must answer and its guidance comments are
            # how the firm's house style reaches the turn.
            FINDING_TEMPLATE_SOURCE_ID: (
                ContextCandidate(
                    source_ref="template:finding",
                    source=finding_template,
                    representations={"artifact_template": finding_template},
                    metadata={"template": "finding"},
                ),
            ),
            # The rows the test flagged, so the finding names the records that
            # failed instead of only counting them. Empty for a Document Test,
            # which has no tabular exception population.
            FINDING_EXCEPTION_ROWS_SOURCE_ID: (
                (
                    ContextCandidate(
                        source_ref=f"{execution_ref}:exceptions",
                        source=exception_rows,
                        representations={"datatest_exception_rows": exception_rows},
                        metadata={"execution_ref": execution_ref},
                    ),
                )
                if exception_rows
                else ()
            ),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context={
            "finding_query": " ".join(
                str(value or "")
                for value in (
                    observation.get("summary"),
                    row_projection.get("risk") or row_projection.get("requirement"),
                )
            )
        },
    )


# --------------------------------------------------------------------------- #
# reporting.finding_consolidation
# --------------------------------------------------------------------------- #
CONSOLIDATION_OBSERVATIONS_SOURCE_ID = "exception_observations"
CONSOLIDATION_KEYS_SOURCE_ID = "observation_exception_keys"
CONSOLIDATION_OVERLAPS_SOURCE_ID = "observation_overlaps"
#: Identifiers admitted per observation. A cap, not a sample: an observation
#: flagging more records than this states ``ids_withheld`` so the overlap it
#: reports is never read as complete.
CONSOLIDATION_KEY_LIMIT = 50
#: Shared identifiers named per overlapping pair; the count is always full.
CONSOLIDATION_SHARED_ID_LIMIT = 10
#: Pairs the overlap table carries, strongest first.
CONSOLIDATION_PAIR_LIMIT = 200
#: Pairs per overlap candidate so large tables stay within the per-source
#: character budget instead of being dropped wholesale as one oversized item.
CONSOLIDATION_OVERLAP_CHUNK_SIZE = 10
#: The key document-test observations contribute under: the documents whose
#: items failed, which is the record a document test flags.
DOCUMENT_KEY = "DOCUMENT_ID"


def _observation_row(
    workspace: Workspace, item: Mapping[str, object]
) -> Mapping[str, object] | None:
    """The row an observation sits under — by id, or by semantic id once the
    row has been regenerated under another id."""
    rcm_id = str(item.get("rcm_id") or "")
    semantic = str(item.get("rcm_semantic_id") or "")
    return next(
        (
            row
            for row in workspace.rcm
            if str(row.get("id")) == rcm_id
            or (semantic and str(row.get("semantic_id") or "") == semantic)
        ),
        None,
    )


def observation_exception_keys(
    workspace: Workspace, item: Mapping[str, object]
) -> dict[str, object]:
    """The identifiers one observation's execution result flagged, by key.

    A Data Test contributes the distinct values of its run's ``entity_key``
    column from the exception frame — the key the exception profile resolved,
    never any other column. A Document Test contributes the ids of the
    documents whose items failed, under ``DOCUMENT_ID``. Nothing else from
    either result travels: no amounts, no dates, no row.
    """
    from ... import data_tests

    keys: dict[str, list[str]] = {}
    withheld = 0
    refs = [item["execution_ref"]] if item.get("execution_ref") else []
    for value in refs:
        kind, _separator, source_id = str(value or "").partition(":")
        if kind == "datatest":
            artifact = data_tests.result_artifact(workspace, source_id)
            if not artifact:
                continue
            result = artifact["item"]
            key = str((result.get("exception_profile") or {}).get("entity_key") or "")
            frame = result.get("exception_frame") or {}
            columns = [str(column) for column in frame.get("columns") or []]
            if not key or key not in columns:
                continue
            position = columns.index(key)
            values = list(
                dict.fromkeys(
                    str(row[position])
                    for row in frame.get("rows") or []
                    if position < len(row) and row[position] is not None
                )
            )
            keys.setdefault(key, []).extend(values)
        elif kind == "doctest" and doc_tests.exists(workspace, source_id):
            test = doc_tests.load_test(workspace, source_id)
            failed = [
                entry
                for entry in test.get("items") or []
                if str(entry.get("state") or "") in {"exception", "mismatch"}
                or (entry.get("disposition") or {}).get("state") == "exception"
            ]
            keys.setdefault(DOCUMENT_KEY, []).extend(
                document_id
                for entry in failed
                for document_id in _item_document_ids(entry)
            )
    supplied: dict[str, list[str]] = {}
    for key, values in keys.items():
        distinct = list(dict.fromkeys(values))
        supplied[key] = distinct[:CONSOLIDATION_KEY_LIMIT]
        withheld += max(0, len(distinct) - CONSOLIDATION_KEY_LIMIT)
    return {
        "observation_id": str(item.get("id") or ""),
        "keys": supplied,
        "ids_supplied": sum(len(values) for values in supplied.values()),
        "ids_withheld": withheld,
    }


def flags_identical_records(workspace: Workspace, observation_ids: Iterable[str]) -> bool:
    """Whether every observation flagged exactly the same records.

    The cross-row counterpart of the roll-up's same-row duplicate rule, and as
    deterministic: the same key columns, the same non-empty id set under each,
    and nothing withheld by the cap — a truncated set cannot prove two
    populations equal. How the review labelled the group plays no part, which
    is the point: the same five documents were called the same condition on
    one run and a shared cause on the next.
    """
    by_id = {str(item.get("id") or ""): item for item in workspace.observations}
    members = [by_id.get(str(value)) for value in observation_ids]
    if len(members) < 2 or any(member is None for member in members):
        return False
    flagged = [observation_exception_keys(workspace, member) for member in members]
    if any(int(item.get("ids_withheld") or 0) for item in flagged):
        return False
    shapes = {
        frozenset((key, frozenset(values)) for key, values in dict(item.get("keys") or {}).items())
        for item in flagged
    }
    [shape] = shapes if len(shapes) == 1 else [frozenset()]
    return bool(shape) and all(values for _key, values in shape)


def observation_overlaps(
    observation_keys: Mapping[str, Mapping[str, object]],
    processes: Mapping[str, str],
) -> list[dict[str, object]]:
    """Every pair of observations that share identifiers, and every
    same-process pair that shares none, computed locally.

    Entity-backed pairs carry the count, the Jaccard over the union, and up to
    ten shared ids; the validator holds a ``same_condition`` group to them.
    Process-only pairs are flagged ``basis: "process"`` so the model may still
    propose a ``shared_cause`` group the auditor can weigh, and the validator
    can tell the two apart.
    """
    ids = sorted(observation_keys)
    pairs: list[dict[str, object]] = []
    for index, left in enumerate(ids):
        for right in ids[index + 1:]:
            left_keys = dict(observation_keys[left].get("keys") or {})
            right_keys = dict(observation_keys[right].get("keys") or {})
            best: dict[str, object] | None = None
            for key in set(left_keys) & set(right_keys):
                a = set(left_keys[key])
                b = set(right_keys[key])
                shared = a & b
                if not shared:
                    continue
                candidate = {
                    "observation_ids": [left, right],
                    "basis": "entity",
                    "key": key,
                    "shared_count": len(shared),
                    "left_count": len(a),
                    "right_count": len(b),
                    "jaccard": round(len(shared) / len(a | b), 4),
                    "shared_ids": sorted(shared)[:CONSOLIDATION_SHARED_ID_LIMIT],
                }
                if best is None or (
                    candidate["shared_count"],
                    candidate["jaccard"],
                ) > (best["shared_count"], best["jaccard"]):
                    best = candidate
            if best is not None:
                pairs.append(best)
                continue
            process = str(processes.get(left) or "")
            if process and process == str(processes.get(right) or ""):
                pairs.append(
                    {
                        "observation_ids": [left, right],
                        "basis": "process",
                        "process": process,
                        "shared_count": 0,
                        "jaccard": 0.0,
                        "shared_ids": [],
                    }
                )
    pairs.sort(
        key=lambda pair: (
            pair["basis"] != "entity",
            -int(pair["shared_count"]),
            -float(pair["jaccard"]),
            tuple(pair["observation_ids"]),
        )
    )
    return pairs[:CONSOLIDATION_PAIR_LIMIT]


def finding_consolidation_scope(
    workspace: Workspace,
    *,
    observation_ids: Iterable[str] | None = None,
    instruction: str | None = None,
) -> ContextScope:
    """Every exception observation still to draft, the ids each flagged, and
    the overlaps between them.

    The row's process, risk and control, the test that found it, the count
    and the run's entity key — and nothing a draft would add. The question is
    which observations are one finding, and the deterministic overlap table
    answers most of it; the turn is for the judgment the table cannot make (is
    this one cause?) and for the combined title and hypothesis.
    ``observation_ids`` is the unit's set; without it the groupable
    observations are taken as they stand.
    """
    from ... import finding_consolidation

    if observation_ids is None:
        selected = finding_consolidation.groupable_observations(workspace)
    else:
        wanted = {str(value) for value in observation_ids}
        selected = [
            item for item in workspace.observations if str(item.get("id") or "") in wanted
        ]
    test_titles = {
        str(item.get("id")): str(item.get("title") or "") for item in workspace.data_tests
    }
    for summary in doc_tests.list_tests(workspace):
        test_titles[str(summary.get("id"))] = str(summary.get("title") or "")
    keys_by_observation: dict[str, dict[str, object]] = {}
    processes: dict[str, str] = {}
    observation_candidates = []
    key_candidates = []
    for item in selected:
        observation_id = str(item.get("id") or "")
        row = _observation_row(workspace, item) or {}
        keys = observation_exception_keys(workspace, item)
        keys_by_observation[observation_id] = keys
        processes[observation_id] = str(row.get("process") or "")
        test_id = str(item.get("test_id") or "")
        projection = {
            "id": observation_id,
            "summary": str(item.get("summary") or ""),
            "exception_count": int(item.get("exception_count") or 0),
            "process": processes[observation_id],
            "risk": str(row.get("risk") or ""),
            "control": str(row.get("control") or ""),
            "test": {"id": test_id, "title": test_titles.get(test_id, "")},
            "entity_keys": sorted(dict(keys.get("keys") or {})),
        }
        observation_candidates.append(
            ContextCandidate(
                source_ref=f"observation:{observation_id}",
                source=projection,
                representations={"current_artifact": projection},
                metadata={"observation_id": observation_id},
                lexical_text=projection["summary"] or projection["test"]["title"],
            )
        )
        key_candidates.append(
            ContextCandidate(
                source_ref=f"observation:{observation_id}:keys",
                source=keys,
                representations={"datatest_exception_keys": keys},
                metadata={"observation_id": observation_id},
            )
        )
    overlaps = observation_overlaps(keys_by_observation, processes)
    entity_pairs = sum(pair["basis"] == "entity" for pair in overlaps)
    process_pairs = sum(pair["basis"] == "process" for pair in overlaps)
    if not overlaps:
        overlap_candidates: tuple[ContextCandidate, ...] = (
            ContextCandidate(
                source_ref="observations:overlaps",
                source={
                    "pairs": [],
                    "entity_pairs": 0,
                    "process_pairs": 0,
                },
                representations={
                    "current_artifact": {
                        "pairs": [],
                        "entity_pairs": 0,
                        "process_pairs": 0,
                    }
                },
                metadata={"pairs": 0},
            ),
        )
    else:
        chunks = [
            overlaps[offset : offset + CONSOLIDATION_OVERLAP_CHUNK_SIZE]
            for offset in range(0, len(overlaps), CONSOLIDATION_OVERLAP_CHUNK_SIZE)
        ]
        built: list[ContextCandidate] = []
        for idx, chunk in enumerate(chunks, start=1):
            payload: dict[str, object] = {"pairs": chunk}
            if idx == 1:
                payload["entity_pairs"] = entity_pairs
                payload["process_pairs"] = process_pairs
                if len(chunks) > 1:
                    payload["total_pairs"] = len(overlaps)
            ref = "observations:overlaps" if idx == 1 else f"observations:overlaps:{idx}"
            built.append(
                ContextCandidate(
                    source_ref=ref,
                    source=payload,
                    representations={"current_artifact": payload},
                    metadata={"pairs": len(chunk), "chunk": idx, "chunks": len(chunks)},
                )
            )
        overlap_candidates = tuple(built)
    return ContextScope(
        candidates={
            CONSOLIDATION_OBSERVATIONS_SOURCE_ID: tuple(observation_candidates),
            CONSOLIDATION_KEYS_SOURCE_ID: tuple(key_candidates),
            CONSOLIDATION_OVERLAPS_SOURCE_ID: overlap_candidates,
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
        selector_context={},
    )


# --------------------------------------------------------------------------- #
# analysis.definitions (P8.6)
# --------------------------------------------------------------------------- #
AUTHORING_ITEMS_SOURCE_ID = "work_items"
AUTHORING_FRAMES_SOURCE_ID = "frame_schemas"
ANALYSIS_DOMAIN_SOURCE_ID = "value_domains"
ANALYSIS_CURRENT_SOURCE_ID = "current_analyses"
ANALYSIS_WORKFLOW_EXCLUDED_TEST_IDS = (
    analysis_workflow.EXCLUDED_ANALYTICS_TEST_IDS
)

# Aggregate columns are bounded so a wide table cannot consume the declaration's
# whole character budget before the resolver even sees it.
MAX_AGGREGATE_COLUMNS = 24

# Profiler fields that are literal values drawn from rows. ``top_values`` is
# category-domain content that ``apm_table_profile_candidates`` admits under a
# gate (a real population where every value recurs); this adapter's aggregates
# stay value-free regardless, since analysis-definition context is metadata
# and aggregates only, by design, independent of that gate.
_LITERAL_PROFILE_FIELDS = ("top_values",)


def _aggregate_column(profile: Mapping[str, object]) -> dict[str, object]:
    """One value-free column aggregate derived from the cached profile."""
    inferred = str(profile.get("inferred_type") or "")
    aggregate: dict[str, object] = {
        "column": profile.get("name"),
        "dtype": profile.get("dtype"),
        "inferred_type": inferred,
        "rows": profile.get("total"),
        "blank_count": profile.get("blank_count"),
        "blank_pct": profile.get("blank_pct"),
        "distinct_count": profile.get("distinct_count"),
        "distinct_pct": profile.get("distinct_pct"),
    }
    if inferred in {"numeric", "date"}:
        aggregate.update(
            minimum=profile.get("min"),
            maximum=profile.get("max"),
            mean=profile.get("mean"),
        )
    return aggregate


def analysis_aggregate_candidates(
    workspace: Workspace,
    target: str,
) -> tuple[ContextCandidate, ...]:
    """Bounded, value-free aggregates for one analysis target frame.

    Derived from the workspace's cached profile rather than a fresh Polars pass,
    so this adapter reuses the existing deterministic service instead of
    duplicating it. Category literals and top-value samples are dropped: an
    aggregate describes shape and distribution, never the population's values.
    """
    try:
        profile = workspace.get_profile(target)
    except (OSError, WorkspaceError):
        return ()
    columns = list(profile.get("column_profiles") or [])[:MAX_AGGREGATE_COLUMNS]
    overview = {
        "table": target,
        "scope": "table",
        "rows": profile.get("rows"),
        "columns": profile.get("columns"),
        "duplicate_rows": profile.get("duplicate_rows"),
        "sampled": profile.get("sampled"),
        "profiled_columns": len(columns),
    }
    candidates = [
        ContextCandidate(
            source_ref=f"aggregate:{target}",
            source=overview,
            representations={"table_aggregate": overview},
            metadata={"table": target, "scope": "table"},
            lexical_text=target,
        )
    ]
    for column_profile in columns:
        if any(field in column_profile for field in _LITERAL_PROFILE_FIELDS):
            column_profile = {
                key: value
                for key, value in column_profile.items()
                if key not in _LITERAL_PROFILE_FIELDS
            }
        aggregate = {"table": target, "scope": "column", **_aggregate_column(column_profile)}
        candidates.append(
            ContextCandidate(
                source_ref=f"aggregate:{target}:{aggregate['column']}",
                source=aggregate,
                representations={"table_aggregate": aggregate},
                metadata={"table": target, "column": aggregate["column"]},
                lexical_text=f"{target} {aggregate['column']}",
            )
        )
    return tuple(candidates)


# A lookup key must actually identify rows of its frame. Measured from the
# cached profile rather than by loading frames: a column is a key when it is
# populated throughout and distinct on every row.
def _key_columns(workspace: Workspace, table: str) -> list[str]:
    try:
        profile = workspace.get_profile(table)
    except (OSError, WorkspaceError):
        return []
    rows = profile.get("rows")
    if not isinstance(rows, int) or rows <= 0:
        return []
    keys = []
    for column in profile.get("column_profiles") or []:
        distinct = column.get("distinct_count")
        blanks = column.get("blank_count") or 0
        name = str(column.get("name") or "").strip()
        if name and isinstance(distinct, int) and distinct == rows and not blanks:
            keys.append(name)
    return keys


# How many key columns of one lookup frame are worth offering. The submission
# schema spends a branch per lookup table and repeats the target's own column
# enum inside each, so this is the term that decides whether a wide workspace
# turns the reconciliation test into a third of the prompt.
MAX_LOOKUP_KEYS = 3



def analysis_domain_candidates(
    domains: Iterable[Mapping[str, object]],
) -> tuple[ContextCandidate, ...]:
    """Declare the value vocabularies the sweep read off the frame.

    Computed there rather than here for the same reason the sample is: reading
    a frame is the sweep's job, and this module is held to metadata and cached
    profiles by a boundary test that checks the whole file.
    """
    return tuple(
        ContextCandidate(
            source_ref=f"domain:{item.get('table')}:{item.get('column')}",
            source=dict(item),
            representations={"value_domain": dict(item)},
            metadata={
                "table": str(item.get("table") or ""),
                "column": str(item.get("column") or ""),
            },
            lexical_text=f"{item.get('table')} {item.get('column')}",
        )
        for item in domains
    )


def analysis_relationship_candidates(
    workspace: Workspace,
    target: str,
    relationships: Iterable[Mapping[str, object]] | None = None,
) -> tuple[ContextCandidate, ...]:
    """Deterministic join evidence involving the target frame.

    ``relationships`` are the diagnostics the relationship capability already
    recorded on the run. Nothing is re-derived here and no relationship fact is
    ever asked of the model; this only exposes the aggregate evidence for the
    joins the target participates in.

    An empty ``target`` asks for the whole map rather than for nothing. That is
    what the reading turn needs: the relationships that were *not* materialized
    are as much a part of the map as the ones that were, and a pair whose keys
    mostly fail to match is exactly where an unreconciled population lives.
    """
    candidates = []
    records = (
        candidate for record in relationships or ()
        for candidate in ((record.get("candidates") or []) if "candidates" in record else [record])
    )
    for record in records:
        left = str(record.get("left") or "")
        right = str(record.get("right") or "")
        if target and target not in {left, right}:
            continue
        evidence = {
            "scope": "relationship",
            "left": left,
            "right": right,
            "left_on": list(record.get("left_on") or []),
            "right_on": list(record.get("right_on") or []),
            "how": record.get("how"),
            "strength": record.get("strength"),
            **({"compatible": record["compatible"]} if "compatible" in record else {}),
            "materialized_join": record.get("join"),
            "diagnostics": dict(record.get("diagnostics") or {}),
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"relationship:{left}:{right}:"
                f"{'-'.join(evidence['left_on'])}:{'-'.join(evidence['right_on'])}",
                source=evidence,
                representations={"table_aggregate": evidence},
                metadata={"left": left, "right": right},
                lexical_text=f"{left} {right}",
            )
        )
    return tuple(candidates)


def _join_candidate_identity(item: Mapping[str, object]) -> frozenset:
    """One join, whichever way round its two sides were diagnosed.

    Pairing each table with its own key columns keeps genuinely different routes
    over the same pair distinct — an alternate key, or a role key reaching the
    same dimension as requester rather than approver — while collapsing the
    mirror that only swaps the sides.
    """
    return frozenset({
        (
            str(item.get("left") or ""),
            tuple(str(column) for column in item.get("left_on") or []),
        ),
        (
            str(item.get("right") or ""),
            tuple(str(column) for column in item.get("right_on") or []),
        ),
    })


def _join_orientation_rank(item: Mapping[str, object]) -> tuple[float, str]:
    """Prefer the side order that does not fan out, then the stable reference.

    Both directions of a one-to-one relationship carry identical diagnostics,
    but a one-to-many multiplies rows one way round and not the other, and the
    orientation retained here is the one that later gets materialized.
    """
    diagnostics = item.get("diagnostics") or {}
    try:
        multiplication = float(diagnostics.get("row_multiplication"))
    except (TypeError, ValueError):
        multiplication = float("inf")
    return (multiplication, str(item.get("ref") or ""))


def join_utility_scope(
    workspace: Workspace,
    relationships: Iterable[Mapping[str, object]],
) -> ContextScope:
    """Bounded, row-free catalog for the pre-materialization join gate."""
    # Diagnosis records a relationship from both sides, so the same join
    # arrives twice with its sides swapped. The gate must see it once: shown
    # both ways round it reads as two independent candidates that each make the
    # other redundant, and a reader told to retain one route per pair rejects
    # each of them in favour of the other until nothing is left.
    chosen: dict[frozenset, dict[str, object]] = {}
    tables: set[str] = set()
    for record in relationships:
        for item in record.get("candidates") or []:
            if not isinstance(item, Mapping) or item.get("strength") not in {"strong", "moderate"}:
                continue
            ref = str(item.get("ref") or "").strip()
            if not ref:
                continue
            left, right = str(item.get("left") or ""), str(item.get("right") or "")
            tables.update((left, right))
            entry = {
                "ref": ref,
                "left": left,
                "right": right,
                "left_on": list(item.get("left_on") or []),
                "right_on": list(item.get("right_on") or []),
                "role_key": bool(item.get("role_key")),
                "strength": item.get("strength"),
                "diagnostics": dict(item.get("diagnostics") or {}),
            }
            identity = _join_candidate_identity(entry)
            incumbent = chosen.get(identity)
            if incumbent is None or _join_orientation_rank(entry) < _join_orientation_rank(incumbent):
                chosen[identity] = entry
    candidates = sorted(chosen.values(), key=lambda item: str(item["ref"]))
    schemas = [
        item for item in assistant.schema_brief(workspace)
        if str(item.get("table") or "") in tables and not item.get("error")
    ]
    table_columns = {
        str(item["table"]): [
            str(column.get("name"))
            for column in item.get("columns") or []
            if str(column.get("name") or "").strip()
        ]
        for item in schemas
    }
    # The model must nominate concrete schema-visible columns from both sides
    # of a retained relationship.  This supports deterministic validation of
    # the stated hypothesis without ever disclosing a row or category value.
    catalog = {"candidates": candidates, "table_columns": table_columns}
    schema_candidates = tuple(
        ContextCandidate(
            source_ref=f"table:{item['table']}", source=item,
            representations={"table_metadata": item}, metadata={"table": item["table"]},
            lexical_text=str(item["table"]),
        )
        for item in schemas
    )
    return ContextScope(candidates={
        "join_candidates": (ContextCandidate(
            source_ref="analysis:join_candidates", source=catalog,
            representations={"table_aggregate": catalog}, metadata={"scope": "join_utility"},
            lexical_text="join utility candidates",
        ),),
        "join_tables": schema_candidates,
    })


READING_FRAMES_SOURCE_ID = "frame_map"
READING_NOMINATIONS_SOURCE_ID = "nominations"
READING_RELATIONSHIP_SOURCE_ID = "relationship_map"
READING_HYPOTHESIS_SOURCE_ID = "join_hypotheses"
READING_DOMAIN_SOURCE_ID = "value_domains"
READING_REGISTRY_SOURCE_ID = "analytics_registry"
READING_PROFILE_SOURCE_ID = "population_profile"
READING_REFERENCE_SOURCE_ID = "reference_tables"
#: The most rows a reference table may hold and still be supplied whole. The
#: caller decides which tables are reference data; this is the structural cap
#: that holds whatever it decides.
MAX_REFERENCE_TABLE_ROWS = 50


def reference_table_row_candidates(
    workspace: Workspace, tables: Iterable[str]
) -> tuple[ContextCandidate, ...]:
    """The complete rows of the named reference tables, each under the cap."""
    candidates = []
    for name in tables:
        try:
            rows = workspace.get_profile(name).get("rows")
        except (OSError, WorkspaceError):
            continue
        if not isinstance(rows, int) or rows <= 0 or rows > MAX_REFERENCE_TABLE_ROWS:
            continue
        try:
            frame = workspace.get_frame(name)
        except (OSError, WorkspaceError):
            continue
        content = {"table": name, **model_context.project_frame(frame, row_limit=MAX_REFERENCE_TABLE_ROWS)}
        candidates.append(ContextCandidate(
            source_ref=f"table:{name}", source=content,
            representations={"table_rows_reference": content},
            metadata={"table": name}, lexical_text=name,
        ))
    return tuple(candidates)


def analysis_reading_scope(
    workspace: Workspace,
    frames: Iterable[str],
    *,
    nominations: Iterable[Mapping[str, object]] = (),
    relationships: Iterable[Mapping[str, object]] | None = None,
    hypotheses: Iterable[Mapping[str, object]] = (),
    value_domains: Iterable[Mapping[str, object]] = (),
    analytics_registry: object = None,
    instruction: str | None = None,
    profile: Iterable[Mapping[str, object]] = (),
    reference_tables: Iterable[str] = (),
) -> ContextScope:
    """The whole map, once: every frame's columns and every measured nomination.

    This is the one analysis bundle that is not frame-scoped, and the breadth is
    the point. A turn holding every frame's column inventory can say what no
    per-frame turn structurally can — that no field anywhere in the engagement
    records a competitive bid — and a turn holding every nomination at once can
    decide which frame a measurement belongs on instead of leaving that to
    whichever frame happened to run first.

    The privacy class is unchanged from the per-frame definition bundle it sits
    beside: schemas, cached profiles' column names and types, aggregate counts,
    and low-cardinality value vocabularies. Nothing here is a row, and breadth
    across frames does not widen the class — a column inventory of twenty frames
    discloses exactly what a column inventory of one frame discloses, twenty
    times.
    """
    from ... import analytics as analytics_module

    from ...analysis_inputs import compact_frame_map
    scoped = list(frames)
    described_by_name = compact_frame_map(workspace, scoped)
    for name, described in described_by_name.items():
        if name not in scoped:
            described["selectable"] = False
    frame_candidates = [
        ContextCandidate(
            source_ref=f"table:{name}", source=described,
            representations={"table_metadata": described},
            metadata={"table": name}, lexical_text=name,
        )
        for name, described in described_by_name.items()
    ]
    registry = (
        analytics_registry
        if analytics_registry is not None
        else [
            item
            for item in analytics_module.registry_payload()
            if item["id"] not in ANALYSIS_WORKFLOW_EXCLUDED_TEST_IDS
        ]
    )
    return ContextScope(
        candidates={
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
            READING_FRAMES_SOURCE_ID: tuple(frame_candidates),
            # Every measured nomination in the engagement, already deduplicated
            # and already ranked. Each carries the reference the reading turn
            # keeps or declines it by, so a decision names a measurement rather
            # than restating one.
            READING_NOMINATIONS_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=f"nomination:{item.get('ref')}",
                    source=dict(item),
                    representations={"table_aggregate": dict(item)},
                    metadata={
                        "table": str(item.get("frame") or ""),
                        "ref": str(item.get("ref") or ""),
                    },
                    lexical_text=str(item.get("reading") or ""),
                )
                for item in nominations
            ),
            READING_RELATIONSHIP_SOURCE_ID: analysis_relationship_candidates(
                workspace, "", relationships
            ),
            READING_HYPOTHESIS_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=f"hypothesis:{item.get('ref')}",
                    source=dict(item),
                    representations={"current_artifact": dict(item)},
                    metadata={"ref": str(item.get("ref") or "")},
                    lexical_text=str(item.get("hypothesis") or ""),
                )
                for item in hypotheses
            ),
            READING_DOMAIN_SOURCE_ID: analysis_domain_candidates(value_domains),
            # The population profile's summaries, computed for this turn: what
            # the data looks like, against which a nomination is read.
            READING_PROFILE_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=f"profile:{item.get('ref')}",
                    source=dict(item),
                    representations={"analysis_aggregate": dict(item)},
                    metadata={"ref": str(item.get("ref") or "")},
                    lexical_text=str(item.get("title") or ""),
                )
                for item in profile
            ),
            READING_REFERENCE_SOURCE_ID: reference_table_row_candidates(workspace, reference_tables),
            READING_REGISTRY_SOURCE_ID: (
                ContextCandidate(
                    source_ref="registry:analytics",
                    source=registry,
                    representations={"current_artifact": registry},
                    metadata={"registry": "analytics"},
                ),
            ),
        },
        selector_context={"analysis_query": " ".join(scoped)},
    )



def analysis_authoring_scope(
    workspace: Workspace,
    items: Iterable[Mapping[str, object]],
    *,
    value_domains: Iterable[Mapping[str, object]] = (),
    instruction: str | None = None,
) -> ContextScope:
    """Everything the one authoring turn writes against, for every frame at once.

    The work items are the register's: what each should establish, on which
    frame, reading which columns. Each frame they name is described by its
    schema, the table each column comes from and the table its rows are rows of
    — metadata only. Value domains name a category's real spellings. The
    analyses already saved on those frames' join families are listed so a
    computation is not written twice. No row reaches this turn.
    """
    work = [dict(item) for item in items]
    frames = list(dict.fromkeys(str(item.get("frame") or "") for item in work if item.get("frame")))
    schemas = []
    for frame in frames:
        if frame not in workspace.table_names():
            continue
        brief = next(
            (
                entry
                for entry in assistant.schema_brief(workspace, tables=[frame])
                if str(entry.get("table") or "") == frame and not entry.get("error")
            ),
            None,
        )
        if brief is None:
            continue
        schemas.append({
            **brief,
            "column_origins": join_diagnostics.column_origins(workspace, frame),
            "frame_root": join_diagnostics.frame_root(workspace, frame),
        })
    lineage = set()
    for frame in frames:
        if frame in workspace.table_names():
            lineage |= set(join_diagnostics.frame_lineage(workspace, frame))
    current = [
        {key: item.get(key) for key in ("id", "title", "kind", "table", "spec")}
        for item in workspace.analyses
        if str(item.get("table") or "") in workspace.table_names()
        and set(join_diagnostics.frame_lineage(workspace, str(item.get("table")))) & lineage
    ]
    return ContextScope(
        candidates={
            AUTHORING_ITEMS_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=f"work:{item.get('ref')}",
                    source=item,
                    representations={"current_artifact": item},
                    metadata={"ref": str(item.get("ref") or "")},
                    lexical_text=str(item.get("statement") or ""),
                )
                for item in work
            ),
            AUTHORING_FRAMES_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=f"table:{schema['table']}",
                    source=schema,
                    representations={"table_metadata": schema},
                    metadata={"table": str(schema["table"])},
                    lexical_text=str(schema["table"]),
                )
                for schema in schemas
            ),
            ANALYSIS_DOMAIN_SOURCE_ID: analysis_domain_candidates(value_domains),
            ANALYSIS_CURRENT_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=f"analysis:{item['id']}",
                    source=item,
                    representations={"current_artifact": item},
                    metadata={"analysis_id": str(item["id"])},
                )
                for item in current
            ),
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
        },
    )


# --------------------------------------------------------------------------- #
# analysis.summary
# --------------------------------------------------------------------------- #
SUMMARY_RESULTS_SOURCE_ID = "analysis_results"
SUMMARY_EXCEPTIONS_SOURCE_ID = "analysis_exceptions"
SUMMARY_AGGREGATES_SOURCE_ID = "analysis_aggregates"
#: What the reading turn said about the data that no procedure records: facts
#: that change what can be tested, and questions no column answers.
SUMMARY_READING_SOURCE_ID = "analysis_reading"


def _frame_label(analysis: Mapping[str, object]) -> str:
    """What a procedure ran over, in the tables' own names.

    A frame built by an input recipe is named for the machinery
    (``profile_chain_requisitions_c284cfb7``), and a memo copies whatever name
    it is handed. The tables it was built from are what a reader recognises.
    """
    table = str(analysis.get("table") or "")
    recipe = analysis.get("alignment")
    if not isinstance(recipe, Mapping):
        return table
    root = str(recipe.get("root") or table)
    joined = [str(join.get("right") or "") for join in recipe.get("joins") or [] if isinstance(join, Mapping)]
    joined = [name for name in joined if name]
    return f"{root} joined to {', '.join(joined)}" if joined else root


def analysis_summary_aggregate_candidates(workspace: Workspace) -> tuple[ContextCandidate, ...]:
    """What each procedure computed, bounded, for the memo to describe."""
    from ...analysis_results import read_result_aggregate
    from ..data_map import is_profile

    candidates = []
    for item in workspace.analyses:
        aggregate = read_result_aggregate(workspace, item)
        if not aggregate:
            continue
        content = {
            "analysis_id": str(item.get("id") or ""),
            "title": item.get("title"),
            "frame": _frame_label(item),
            "test": (item.get("spec") or {}).get("test"),
            "profile": is_profile(item),
            "columns": list(aggregate.get("columns") or []),
            "rows": list(aggregate.get("rows") or []),
            "total_rows": aggregate.get("total_rows"),
            "rows_withheld": aggregate.get("rows_withheld"),
            "groups_withheld": aggregate.get("groups_withheld"),
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"analysis:{item['id']}",
                source=content,
                representations={"analysis_aggregate": content},
                metadata={"analysis_id": str(item.get("id") or "")},
                lexical_text=str(item.get("title") or ""),
            )
        )
    return tuple(candidates)
SUMMARY_ANOMALIES_SOURCE_ID = "analysis_anomalies"
SUMMARY_GAPS_SOURCE_ID = "coverage_gaps"
SUMMARY_JOINS_SOURCE_ID = "table_joins"
SUMMARY_TABLE_METADATA_SOURCE_ID = "table_metadata"
SUMMARY_TABLE_PROFILE_SOURCE_ID = "table_profiles"
SUMMARY_PLANNING_SOURCE_ID = "planning_context"

# How many flagged rows one procedure contributes to a summary turn. The
# durable sidecar retains far more (``analysis_results.EXCEPTION_ROWS``); a memo
# needs enough rows to characterise an exception and name its worst instances,
# not the whole population — the reader clicks through for that. With dozens of
# flagging procedures in a real engagement this bound is what keeps the bundle
# inside its token budget.
MAX_SUMMARY_EXCEPTION_ROWS = 12

# Flagged rows are split across two declared sources by severity, and that split
# is what makes truncation safe. Deterministic selectors order candidates by
# source_ref, so a single source dropped whichever procedures sorted late by
# analysis ID — a failed backdating test could be cut while a weekend-activity
# warning survived. Failures now have their own budget and cannot be crowded out
# by the merely unusual.
_FAILURE_VERDICTS = frozenset({"fail"})


# A procedure's Polars source, bounded. Long enough for every analysis this
# workflow writes and for an auditor's own one-expression checks; a genuinely
# long script is truncated rather than allowed to crowd out other procedures,
# and says so where it is cut.
MAX_SUMMARY_CODE_CHARACTERS = 1_500


def _bounded_code(spec: Mapping[str, object]) -> str | None:
    code = str(spec.get("code") or "").strip()
    if not code:
        return None
    if len(code) <= MAX_SUMMARY_CODE_CHARACTERS:
        return code
    return code[:MAX_SUMMARY_CODE_CHARACTERS] + "\n… truncated"


def _is_profile(analysis: Mapping[str, object]) -> bool:
    from ..data_map import is_profile

    return is_profile(analysis)


def _summary_result_projection(
    workspace: Workspace, analysis: Mapping[str, object]
) -> dict[str, object]:
    """What one saved procedure concluded, as the memo needs to read it."""
    from ...analysis_results import analysis_state

    result = dict(analysis.get("last_result") or {})
    spec = dict(analysis.get("spec") or {})
    state = analysis_state(workspace, analysis)
    return {
        "analysis_id": str(analysis.get("id") or ""),
        "title": analysis.get("title"),
        # The authored rationale. A memo that can say *why* a procedure was run
        # reads like an auditor wrote it; one that only has titles does not.
        "note": analysis.get("note"),
        # The tables the frame was built from, not the recipe's machine name.
        # The recipe itself is not supplied: its join keys are what the frame
        # *is*, and they are named in the label and the join definitions.
        "table": _frame_label(analysis),
        "profile": _is_profile(analysis),
        "kind": analysis.get("kind"),
        "test": spec.get("test"),
        # What the procedure actually did, not only what it was called. A title
        # is authored text and can describe a test the spec does not implement:
        # a duplicates test over two join keys titled as a mismatch check tests
        # for repeated key groups, and a date-lag test reads as backdating in
        # whichever direction its parameters happen to name. Without the
        # parameters those are indistinguishable from the outside, and a memo
        # that cannot distinguish them restates the title as a finding.
        "parameters": spec.get("params") or {},
        # The same problem in its sharpest form. A python procedure's audit
        # meaning is its code together with its outcome policy: under
        # ``exception_rows`` every returned row counts as a potential
        # exception, so code that returns its frame unfiltered reports the
        # population as exceptions. Both travel so the memo can tell the
        # difference.
        "code": _bounded_code(spec),
        "outcome_policy": dict(analysis.get("outcome_policy") or {}),
        "created_by": analysis.get("created_by"),
        "classification": state["classification"],
        "state": state["state"],
        "verdict": result.get("verdict"),
        "verdict_text": result.get("verdict_text"),
        # ``row_count`` is the size of the result frame, not of anything the
        # conclusion is about. The three below are the denominators — see
        # ``analysis_results.bounded_result``. Results recorded before they
        # were computed carry none, which reads correctly as unknown.
        "row_count": result.get("row_count"),
        "population": result.get("population"),
        "tested": result.get("tested"),
        "not_tested": result.get("not_tested"),
        "exception_count": result.get("exception_count"),
        "exception_rate": result.get("exception_rate"),
        "exception_rate_of": result.get("exception_rate_of"),
        # Whether the result establishes anything, decided locally rather than
        # left to be noticed. A saturated result is the shape most likely to be
        # written up as a systemic finding, because everything about it except
        # the denominator looks like one.
        "informative": result.get("informative"),
        "uninformative_reason": result.get("uninformative_reason"),
        "statistics": result.get("stats") or [],
        "error": result.get("error"),
        # Whether the memo draws this result or places its table: a library
        # test's form is the test's, so only authored code says it here.
        **(
            {"exhibit": "chart"}
            if analysis.get("kind") == "python"
            and str((analysis.get("viz") or {}).get("type") or "table") != "table"
            else {}
        ),
    }


def analysis_summary_result_candidates(
    workspace: Workspace,
) -> tuple[ContextCandidate, ...]:
    """Every saved procedure and the outcome it recorded.

    Deliberately every one, not only the workflow's own: a procedure the
    auditor wrote is part of the EDA the memo describes.
    """
    return tuple(
        ContextCandidate(
            source_ref=f"analysis:{item['id']}",
            source=projection,
            representations={"analysis_result": projection},
            metadata={"analysis_id": str(item.get("id") or "")},
            lexical_text=" ".join(
                str(value or "")
                for value in (item.get("title"), item.get("table"), item.get("note"))
            ),
        )
        for item in workspace.analyses
        for projection in (_summary_result_projection(workspace, item),)
    )


def analysis_summary_exception_candidates(
    workspace: Workspace, *, failures: bool
) -> tuple[ContextCandidate, ...]:
    """The rows each flagging procedure identified, bounded per procedure.

    ``failures`` selects the severity half: the procedures that concluded a
    failure, or the ones that merely flagged something unusual.
    """
    from ...analysis_results import read_exception_evidence

    candidates = []
    for item in workspace.analyses:
        verdict = str((item.get("last_result") or {}).get("verdict") or "")
        if (verdict in _FAILURE_VERDICTS) is not failures:
            continue
        evidence = read_exception_evidence(workspace, item)
        if evidence is None:
            continue
        frame = dict(evidence.get("frame") or {})
        rows = list(frame.get("rows") or [])[:MAX_SUMMARY_EXCEPTION_ROWS]
        flagged = {
            "analysis_id": str(item.get("id") or ""),
            "title": item.get("title"),
            "table": _frame_label(item),
            "verdict": verdict,
            "verdict_text": (item.get("last_result") or {}).get("verdict_text"),
            "exception_count": evidence.get("exception_count"),
            "rows_supplied": len(rows),
            "columns": list(frame.get("columns") or []),
            "rows": rows,
        }
        candidates.append(
            ContextCandidate(
                source_ref=f"analysis:{item['id']}",
                source=flagged,
                representations={"analysis_exception_rows": flagged},
                metadata={"analysis_id": str(item.get("id") or "")},
                lexical_text=str(item.get("title") or ""),
            )
        )
    return tuple(candidates)


def analysis_join_candidates(workspace: Workspace) -> tuple[ContextCandidate, ...]:
    """Every join the engagement defined, with the keys it was actually built on.

    A procedure runs against a frame, and for a joined frame what that frame
    *is* — which columns were matched, in which direction, how many left rows
    found a match, and whether the match multiplied rows — is not recoverable
    from the frame's name. Supplied because a memo asked to describe the
    relationships tested will otherwise describe plausible ones: join keys are
    exactly the kind of detail that reads as established fact and is invented
    silently. It also makes a duplicate-key result over a joined frame legible
    as the fan-out it may be rather than as a mismatch between two systems.
    """
    candidates = []
    for join in workspace.joins:
        name = str(join.get("name") or "")
        left, right = str(join.get("left") or ""), str(join.get("right") or "")
        left_on = [str(item) for item in (join.get("left_on") or [])]
        right_on = [str(item) for item in (join.get("right_on") or [])]
        content: dict[str, object] = {
            "frame": name,
            "how": join.get("how"),
            "left": left,
            "right": right,
            "left_on": left_on,
            "right_on": right_on,
        }
        # Match quality, where the pair is single-key: ``diagnose`` reports one
        # key pair, and a composite key is not the sum of its columns. A
        # composite join still supplies its definition, which is the part a
        # memo cannot otherwise know.
        if len(left_on) == 1 and len(right_on) == 1:
            try:
                content["match"] = join_diagnostics.diagnose(
                    workspace.get_frame(left),
                    workspace.get_frame(right),
                    left_on[0],
                    right_on[0],
                )
            except (OSError, WorkspaceError, ValueError, KeyError):
                # A frame that will not resolve leaves the definition standing
                # without measurements, which reads correctly as unmeasured.
                pass
        candidates.append(
            ContextCandidate(
                source_ref=f"join:{name}",
                source=content,
                representations={"table_metadata": content},
                metadata={"join": name, "table": name},
                lexical_text=" ".join([name, left, right, *left_on, *right_on]),
            )
        )
    return tuple(candidates)


def analysis_coverage_gaps(
    workspace: Workspace,
    *,
    analyses: list[dict] | None = None,
    tables: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Locally computed inventory of what the analysis has not established.

    Supplied as fact rather than left to the model's imagination: an auditor's
    "further work" section is only trustworthy if the plainly outstanding items
    are in it, and those are knowable without a model. ``analyses`` and
    ``tables`` narrow it to one memo's scope.
    """
    from ...analysis_results import analysis_state

    analyses = list(workspace.analyses) if analyses is None else analyses
    outstanding: list[dict[str, object]] = []
    errored: list[dict[str, object]] = []
    for item in analyses:
        state = analysis_state(workspace, item)
        entry = {
            "analysis_id": str(item.get("id") or ""),
            "title": item.get("title"),
            "table": item.get("table"),
            "reason": state["classification"],
        }
        if state["classification"] in {"not_run", "stale"}:
            outstanding.append(entry)
        elif state["classification"] == "execution_error":
            entry["error"] = (item.get("last_result") or {}).get("error")
            errored.append(entry)

    covered = {str(item.get("table") or "") for item in analyses}
    frames = list(workspace.table_names())
    if tables is not None:
        from ... import analysis_memos

        frames = [
            name for name in frames
            if (found := analysis_memos.base_tables(workspace, name)) and found <= set(tables)
        ]
    uncovered = sorted(name for name in frames if name not in covered)

    joined: set[frozenset[str]] = set()
    for join in workspace.joins:
        joined.add(frozenset({str(join.get("left")), str(join.get("right"))}))
    base = sorted(
        str(item.get("name") or "")
        for item in workspace.tables
        if tables is None or str(item.get("name") or "") in tables
    )
    unjoined = sorted(
        f"{left} + {right}"
        for index, left in enumerate(base)
        for right in base[index + 1 :]
        if frozenset({left, right}) not in joined
    )
    return {
        "outstanding_procedures": outstanding,
        "errored_procedures": errored,
        "frames_without_any_procedure": uncovered,
        "table_pairs_never_joined": unjoined,
        "totals": {
            "analyses": len(analyses),
            "outstanding": len(outstanding),
            "errored": len(errored),
            "frames": len(frames),
            "joins": len(workspace.joins),
        },
    }


def analysis_summary_reading_candidates(workspace: Workspace) -> tuple[ContextCandidate, ...]:
    """The last reading's judgement, while the data it read is the data here.

    Model-written text about metadata and bounded summaries — no value the
    profile withheld, no row — kept by ``register.save_reading`` and read only
    while every table it stamped is unchanged.
    """
    from .. import register  # the register reads frames; context stays a leaf

    reading = register.load_reading(workspace)
    if not reading:
        return ()
    return (
        ContextCandidate(
            source_ref="analysis:reading",
            source=reading,
            representations={"analysis_result": reading},
            metadata={"kind": "analysis_reading"},
        ),
    )


def analysis_summary_scope(
    workspace: Workspace,
    *,
    instruction: str | None = None,
    tables: tuple[str, ...] | None = None,
) -> ContextScope:
    """Build the local candidate scope for one memo's summary unit.

    ``tables`` is the memo's scope (``app/analysis_memos``): only the analyses
    resting on those tables, the joins between them and their own profiles are
    supplied, so a scoped memo is written about its data and nothing else.
    ``None``, the default memo, is every table and every analysis.
    """
    from ... import analysis_memos

    in_scope = analysis_memos.analyses_in_scope(workspace, tables)
    analysis_ids = {str(item.get("id") or "") for item in in_scope}
    gaps = analysis_coverage_gaps(workspace, analyses=in_scope, tables=tables)
    planning_context = dict(workspace.planning.get("context") or {})
    # Base tables only. A join is a view over its sides, so its profile restates
    # populations already described and — because deterministic selectors order
    # by source_ref — enough joins would crowd the base tables out of the budget
    # entirely. The memo describes the data received; the joins built over it
    # are their own section.
    base_tables = {str(item.get("name") or "") for item in workspace.tables}
    if tables is not None:
        base_tables &= set(tables)

    def scoped(candidates: tuple[ContextCandidate, ...]) -> tuple[ContextCandidate, ...]:
        if tables is None:
            return candidates
        return tuple(
            candidate
            for candidate in candidates
            if str(candidate.metadata.get("analysis_id") or "") in analysis_ids
        )

    def scoped_joins(candidates: tuple[ContextCandidate, ...]) -> tuple[ContextCandidate, ...]:
        if tables is None:
            return candidates
        return tuple(
            candidate
            for candidate in candidates
            if analysis_memos.base_tables(workspace, str(candidate.metadata.get("join") or ""))
            <= set(tables)
        )

    return ContextScope(
        candidates={
            INSTRUCTION_SOURCE_ID: instruction_candidates(instruction),
            SUMMARY_RESULTS_SOURCE_ID: scoped(analysis_summary_result_candidates(workspace)),
            SUMMARY_EXCEPTIONS_SOURCE_ID: scoped(
                analysis_summary_exception_candidates(workspace, failures=True)
            ),
            SUMMARY_ANOMALIES_SOURCE_ID: scoped(
                analysis_summary_exception_candidates(workspace, failures=False)
            ),
            SUMMARY_AGGREGATES_SOURCE_ID: scoped(analysis_summary_aggregate_candidates(workspace)),
            SUMMARY_READING_SOURCE_ID: analysis_summary_reading_candidates(workspace),
            SUMMARY_GAPS_SOURCE_ID: (
                ContextCandidate(
                    source_ref="analysis:coverage_gaps",
                    source=gaps,
                    representations={"analysis_result": gaps},
                    metadata={"kind": "coverage_gaps"},
                ),
            ),
            SUMMARY_JOINS_SOURCE_ID: scoped_joins(analysis_join_candidates(workspace)),
            SUMMARY_TABLE_METADATA_SOURCE_ID: tuple(
                candidate
                for candidate in apm_table_metadata_candidates(workspace)
                if candidate.metadata.get("table") in base_tables
            ),
            SUMMARY_TABLE_PROFILE_SOURCE_ID: tuple(
                candidate
                for candidate in apm_table_profile_candidates(workspace)
                if candidate.metadata.get("table") in base_tables
            ),
            SUMMARY_PLANNING_SOURCE_ID: (
                (
                    ContextCandidate(
                        source_ref="planning:context",
                        source=planning_context,
                        representations={"planning_context": planning_context},
                        metadata={"artifact": "planning_context"},
                    ),
                )
                if any(str(value or "").strip() for value in planning_context.values())
                else ()
            ),
        },
        selector_context={},
    )


PROMOTION_SUBJECT_SOURCE_ID = "promotion_subject"
PROMOTION_RCM_SOURCE_ID = "rcm_rows"
PROMOTION_TABLE_SOURCE_ID = "table_metadata"

# What a fitting turn is shown of an RCM row. The narrative and the control
# requirements decide which control a flagged condition would be a failure of;
# planned tests, rollups and evidence references say nothing about that and
# would put the row's existing conclusions in front of a turn whose whole job
# is to judge the row's coverage independently of them.
_PROMOTION_ROW_FIELDS = (
    "id",
    "process",
    "risk",
    "risk_rating",
    "control",
    "control_attributes",
)


def promotion_scope(workspace: Workspace, analysis_id: str) -> ContextScope:
    """Build the candidate scope for fitting one saved procedure to the matrix.

    The procedure is supplied through ``analysis_promotion.fitting_subject``
    rather than through the memo's result projection: that projection carries
    bounded statistics and verdict text a memo narrates, and this turn needs
    the *definition* — the catalog test and its parameters, or the code — which
    is what decides whether the step can be carried through unchanged.
    """
    from ...analysis_promotion import fitting_subject

    analysis = next(
        (
            item
            for item in workspace.analyses
            if str(item.get("id")) == str(analysis_id)
        ),
        None,
    )
    from ...analysis_inputs import for_analysis
    workspace = for_analysis(workspace, analysis or {})
    subject = fitting_subject(analysis or {})
    return ContextScope(
        candidates={
            PROMOTION_SUBJECT_SOURCE_ID: (
                (
                    ContextCandidate(
                        source_ref=f"analysis:{analysis_id}",
                        source=subject,
                        representations={"analysis_result": subject},
                        metadata={"analysis_id": str(analysis_id)},
                    ),
                )
                if analysis is not None
                else ()
            ),
            PROMOTION_RCM_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=f"rcm:{row['id']}",
                    source=projection,
                    representations={"current_artifact": projection},
                    metadata={"rcm_id": str(row["id"])},
                )
                for row in workspace.rcm
                for projection in (
                    {key: row.get(key) for key in _PROMOTION_ROW_FIELDS},
                )
            ),
            # The same schema projection test generation is given, and for the
            # same two reasons: a step written against column names alone has
            # to guess what a status column holds, and each frame's declared
            # ``grain`` is what lets the anchor rule be checked here rather
            # than discovered at commit.
            #
            # Scoped, though, rather than handed the whole workspace. That
            # projection carries category values and is large, so twenty frames
            # overran the source budget and the resolver dropped eight of them
            # by reference order — including two base tables and the joined
            # frame one carried procedure actually reads. The turn then
            # declined it, reporting that no supplied table held the columns,
            # which was true of what it saw and false of the engagement. A
            # false decline is worse than a missing one: it is recorded as a
            # judgement about the audit.
            #
            # What a fitting turn can need is bounded and knowable: the frame
            # the procedure runs against, and the base populations it might
            # declare as its grain. Nothing else is reachable from a carried
            # procedure or a catalog test.
            PROMOTION_TABLE_SOURCE_ID: tuple(
                candidate
                for candidate in test_generate_table_metadata_candidates(workspace)
                if candidate.metadata.get("table")
                in {
                    str(subject.get("source_frame_name") or ""),
                    *(str(table.get("name") or "") for table in workspace.tables),
                }
            ),
        },
        selector_context={},
    )


DOCUMENT_ANALYSIS_METADATA_SOURCE_ID = "document_metadata"
DOCUMENT_ANALYSIS_IDENTITY_SOURCE_ID = "document_identity"
DOCUMENT_ANALYSIS_CHUNK_SOURCE_ID = "document_chunk"
DOCUMENT_CATEGORY_SOURCE_ID = "document_category"
DOCUMENT_CLASSIFICATION_SOURCE_ID = "document_classification"
DOCUMENT_STRUCTURED_CHUNK_SOURCE_ID = "document_structured_chunk"
DOCUMENT_ANALYSIS_VISUAL_SOURCE_ID = "document_page_images"
DOCUMENT_READ_TEXT_SOURCE_ID = "document_pages"
#: The read takes both modalities in one call, so it reuses the visual source
#: id rather than coining a second one — the prepared-media handle shape and
#: the ``page_image`` representation are the same ones the page-at-a-time path
#: already resolves.
DOCUMENT_READ_IMAGE_SOURCE_ID = DOCUMENT_ANALYSIS_VISUAL_SOURCE_ID
DOCUMENT_ANALYSIS_CHUNKS_SOURCE_ID = "chunk_analyses"
DOCUMENT_ANALYSIS_OUTLINE_SOURCE_ID = "document_outline"

# The document fields a chunk or reduction turn is allowed to see as
# classification context. Storage paths, sizes, and internal filenames are
# excluded; the source hash is included because a citation is bound to it.
_DOCUMENT_ANALYSIS_FIELDS = (
    "id",
    "title",
    "source",
    "category",
    "note",
    "relative_path",
)


def _document_entry(workspace: Workspace, document_id: str) -> Mapping[str, object]:
    document = next(
        (
            item
            for item in workspace.documents
            if str(item.get("id")) == str(document_id)
        ),
        None,
    )
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    return document


def document_metadata_candidate(
    workspace: Workspace, document_id: str
) -> ContextCandidate:
    """Expose one document's classification metadata as a single candidate.

    Metadata is explicitly not citation evidence: both document workers treat it
    as a fallible classification hint, and the map worker binds every citation to
    the supplied chunk text instead.
    """
    document = _document_entry(workspace, document_id)
    projection = {
        **{key: document.get(key) for key in _DOCUMENT_ANALYSIS_FIELDS},
        "document_id": str(document_id),
        "source_sha1": str(document.get("sha1") or ""),
    }
    return ContextCandidate(
        source_ref=f"document:{document_id}",
        source=projection,
        representations={"current_artifact": projection},
        metadata={
            "document_id": str(document_id),
            "category": str(document.get("category") or ""),
            "source_sha1": str(document.get("sha1") or ""),
        },
    )


def document_chunk_scope(
    workspace: Workspace,
    document_id: str,
    chunk: Mapping[str, object],
) -> ContextScope:
    """Build the local candidate scope for one document chunk-analysis unit.

    Exactly one chunk is supplied. The chunk text is the only evidence the map
    worker may cite, so no sibling chunk, retrieved passage, or generated
    orientation enters this scope — that is what makes each chunk unit
    independent enough for the scheduler to run concurrently and to resume from a
    persisted proposal without re-billing.
    """
    payload = {
        "id": str(chunk.get("id") or ""),
        **(
            {"unit_key": str(chunk["unit_key"])}
            if chunk.get("unit_key")
            else {}
        ),
        **(
            {"unit_text_sha": str(chunk["unit_text_sha"])}
            if chunk.get("unit_text_sha")
            else {}
        ),
        "page": int(chunk.get("page") or 0),
        "pages": [int(page) for page in chunk.get("pages") or []],
        "start_character": int(chunk.get("start_character") or 0),
        "end_character": int(chunk.get("end_character") or 0),
        "text": str(chunk.get("text") or ""),
        **({"opening": bool(chunk["opening"])} if "opening" in chunk else {}),
        **(
            {
                "heading_path": [
                    str(part) for part in chunk.get("heading_path") or [] if str(part)
                ]
            }
            if chunk.get("heading_path")
            else {}
        ),
        **(
            {
                "section_ids": [
                    str(sid) for sid in chunk.get("section_ids") or [] if str(sid)
                ]
            }
            if chunk.get("section_ids")
            else {}
        ),
        **(
            {
                "section_titles": [
                    str(t) for t in chunk.get("section_titles") or [] if str(t)
                ]
            }
            if chunk.get("section_titles")
            else {}
        ),
        **(
            {
                "segments": [
                    {
                        "page": int(seg["page"]),
                        "start_character": int(seg.get("start_character") or 0),
                        "end_character": int(seg.get("end_character") or 0),
                        "chunk_offset": int(seg.get("chunk_offset") or 0),
                        "length": int(
                            seg.get("length")
                            if seg.get("length") is not None
                            else int(seg.get("end_character") or 0)
                            - int(seg.get("start_character") or 0)
                        ),
                        **(
                            {"origin": str(seg["origin"])}
                            if seg.get("origin")
                            else {}
                        ),
                    }
                    for seg in chunk.get("segments") or []
                ]
            }
            if chunk.get("segments")
            else {}
        ),
    }
    return ContextScope(
        candidates={
            DOCUMENT_ANALYSIS_METADATA_SOURCE_ID: (
                document_metadata_candidate(workspace, document_id),
            ),
            DOCUMENT_ANALYSIS_CHUNK_SOURCE_ID: (
                ContextCandidate(
                    source_ref=(
                        f"document:{document_id}:chunk:{payload['id']}"
                    ),
                    source=payload,
                    representations={"raw_pages": payload},
                    metadata={
                        "document_id": str(document_id),
                        "chunk_id": payload["id"],
                        "page": payload["page"],
                    },
                ),
            ),
        },
    )


def document_category_scope(
    workspace: Workspace,
    document_id: str,
    text: str,
) -> ContextScope:
    """Build the local scope for one document category unit.

    The opening page and nothing else, for the reason the type unit gets nothing
    else: a filename like ``PO-2025-17.pdf`` answers the question outright, and
    supplying it would let the worker report what it read off the path. That
    matters more here than for the type, because the filename is exactly the
    evidence this stage exists to stop relying on.
    """

    payload = {"document_id": str(document_id), "page": 1, "text": str(text or "")}
    return ContextScope(
        candidates={
            DOCUMENT_CATEGORY_SOURCE_ID: (
                ContextCandidate(
                    source_ref=f"document:{document_id}:page:1",
                    source=payload,
                    representations={"raw_pages": payload},
                    metadata={"document_id": str(document_id), "page": 1},
                ),
            ),
        },
    )


def document_segmentation_scope(
    workspace: Workspace,
    document_id: str,
    openings: Sequence[Mapping[str, object]],
) -> ContextScope:
    """Build the local scope for one fallback multi-voucher segmentation call."""
    payload = {
        "document_id": str(document_id),
        "page_count": len(list(openings)),
        "pages": [dict(item) for item in openings],
    }
    return ContextScope(
        candidates={
            "document_segmentation": (
                ContextCandidate(
                    source_ref=f"document:{document_id}:openings",
                    source=payload,
                    representations={"raw_pages": payload},
                    metadata={"document_id": str(document_id)},
                ),
            )
        }
    )


def document_classification_scope(
    workspace: Workspace,
    document_id: str,
    text: str,
) -> ContextScope:
    """Build the local scope for one document type-classification unit.

    The opening page and nothing else — no metadata projection, no filename.
    A filename like ``PO-2025-17.pdf`` names the type outright, and supplying it
    would let the worker report a label it read off the path rather than off the
    document. The same reasoning already keeps the voucher profile on
    ``document_identity_candidate``; here it is stricter still, because there is
    no identifier the classifier legitimately needs.
    """

    payload = {"document_id": str(document_id), "page": 1, "text": str(text or "")}
    return ContextScope(
        candidates={
            DOCUMENT_CLASSIFICATION_SOURCE_ID: (
                ContextCandidate(
                    source_ref=f"document:{document_id}:page:1",
                    source=payload,
                    representations={"raw_pages": payload},
                    metadata={"document_id": str(document_id), "page": 1},
                ),
            ),
        },
    )


def document_structured_chunk_scope(
    workspace: Workspace,
    document_id: str,
    chunk: Mapping[str, object],
) -> ContextScope:
    """Build the local scope for one schema-guided extraction unit.

    Exactly one chunk, and no metadata projection: the schema names the fields,
    so a filename carrying an identifier would only invite the worker to report a
    value it read off the path. The same narrowing the pack profile already
    applies through ``document_identity_candidate``, taken one step further now
    that the vocabulary no longer has to be chosen from the document.
    """

    payload = {
        "id": str(chunk.get("id") or ""),
        "page": int(chunk.get("page") or 0),
        "text": str(chunk.get("text") or ""),
    }
    return ContextScope(
        candidates={
            DOCUMENT_STRUCTURED_CHUNK_SOURCE_ID: (
                ContextCandidate(
                    source_ref=f"document:{document_id}:chunk:{payload['id']}",
                    source=payload,
                    representations={"raw_pages": payload},
                    metadata={
                        "document_id": str(document_id),
                        "chunk_id": payload["id"],
                        "page": payload["page"],
                    },
                ),
            ),
        },
    )


def document_evidence_read_scope(
    workspace: Workspace,
    document_id: str,
    text: str,
    pages: Iterable[int] = (),
    handles: Iterable[Mapping[str, object]] = (),
) -> ContextScope:
    """Build the local scope for one whole-document evidence read.

    Two sources, because a scanned page is where a control signature lives. A
    text-only read fails two ways: a fully scanned confirmation contributes
    nothing and produces no records, silently; and the commoner case is worse —
    a mostly-digital PDF with one scanned approval page is read for everything
    except the page the control is on. ``second_approver`` on three of eighteen
    payment instructions is exactly the kind of field that lives in a signature
    block, and absence there is the finding.

    No metadata projection and no filename, for the reason the schema sample got
    none: a path like ``PMT-2025-00074.pdf`` names a value the document may not
    actually print, and a reading that took it would cite a filename.

    Media is optional. Most evidence is digital and routes no page visually, so
    an empty handle set is an ordinary reading rather than a contract breach —
    unlike ``document_visual_page_scope``, whose whole unit *is* the page.
    """

    payload = {
        "document_id": str(document_id),
        "text": str(text or ""),
        "pages": [int(page) for page in pages],
    }
    media = [dict(item) for item in handles]
    candidates: dict[str, tuple] = {
        DOCUMENT_READ_TEXT_SOURCE_ID: (
            ContextCandidate(
                source_ref=f"document:{document_id}:reading",
                source=payload,
                representations={"raw_pages": payload},
                metadata={"document_id": str(document_id)},
            ),
        ),
    }
    if media:
        candidates[DOCUMENT_READ_IMAGE_SOURCE_ID] = tuple(
            ContextCandidate(
                source_ref=str(item.get("source_ref") or ""),
                source=dict(item),
                representations={"page_image": dict(item)},
                metadata={
                    "document_id": str(document_id),
                    "page": item.get("page"),
                },
            )
            for item in media
        )
    return ContextScope(candidates=candidates)


def document_visual_page_scope(
    workspace: Workspace,
    document_id: str,
    handles: Iterable[Mapping[str, object]],
) -> ContextScope:
    """Supply only safe prepared-media handles for one visual map unit."""

    media = [dict(item) for item in handles]
    if not media:
        raise WorkspaceError(
            f"Document '{document_id}' has no prepared visual page parts."
        )
    return ContextScope(
        candidates={
            DOCUMENT_ANALYSIS_METADATA_SOURCE_ID: (
                document_metadata_candidate(workspace, document_id),
            ),
            DOCUMENT_ANALYSIS_VISUAL_SOURCE_ID: tuple(
                ContextCandidate(
                    source_ref=str(item.get("source_ref") or ""),
                    source={
                        key: value
                        for key, value in item.items()
                        if key != "cache_key"
                    },
                    representations={"page_image": item},
                    metadata={
                        "document_id": str(document_id),
                        "page": int(item.get("page") or 0),
                        "frame": int(item.get("frame") or 0),
                        "variant": str(item.get("variant") or ""),
                        "tile_order": int(item.get("tile_order") or 0),
                    },
                )
                for item in sorted(
                    media,
                    key=lambda value: (
                        int(value.get("page") or 0),
                        int(value.get("tile_order") or 0),
                    ),
                )
            ),
        },
    )


def compact_chunk_analysis(item: Mapping[str, object]) -> dict[str, object]:
    """Return a merge-ready chunk analysis without verbatim citation excerpts."""
    compact_citations: list[dict[str, object]] = []
    for raw in item.get("citations") or []:
        if not isinstance(raw, Mapping):
            continue
        entry: dict[str, object] = {
            "id": str(raw.get("id") or ""),
            "page": int(raw.get("page") or 0),
        }
        if str(raw.get("evidence_kind") or "") == "visual":
            entry["evidence_kind"] = "visual"
        compact_citations.append(entry)
    compact: dict[str, object] = {
        "chunk_id": str(item.get("chunk_id") or ""),
        "pages": [int(page) for page in item.get("pages") or []],
        "modality": str(item.get("modality") or "text"),
        "summary_markdown": str(item.get("summary_markdown") or ""),
        "audit_notes_markdown": str(item.get("audit_notes_markdown") or ""),
        "citations": compact_citations,
    }
    derived = str(item.get("derived_text_markdown") or "").strip()
    if derived:
        compact["derived_text_markdown"] = derived
    if item.get("chunk_ids"):
        compact["chunk_ids"] = [str(cid) for cid in item.get("chunk_ids") or []]
    heading_path = [
        str(part).strip()
        for part in item.get("heading_path") or []
        if str(part or "").strip()
    ]
    if heading_path:
        compact["heading_path"] = heading_path
    section_titles = [
        str(title).strip()
        for title in item.get("section_titles") or []
        if str(title or "").strip()
    ]
    if section_titles:
        compact["section_titles"] = section_titles
    return compact


GROUP_MERGE_BUDGET_CHARACTERS = 60_000


def _split_outline_bucket(
    entries: list[tuple[dict[str, object], int, tuple[str, ...]]],
    *,
    depth: int,
    limit: int,
) -> list[tuple[tuple[str, ...], list[tuple[dict[str, object], int, tuple[str, ...]]]]]:
    """Partition an ordered slice of chunk analyses by outline ancestor at ``depth``.

    Contiguous chunks sharing an ancestor stay in one atomic bucket whenever
    the bucket fits ``limit``. When a single ancestor exceeds ``limit`` and has
    deeper sub-headings, partition recursively at ``depth + 1`` before falling
    back to sequential chunk splitting.
    """
    runs: list[
        tuple[tuple[str, ...], list[tuple[dict[str, object], int, tuple[str, ...]]]]
    ] = []
    for entry in entries:
        path = entry[2]
        key = path[: depth + 1] if len(path) > depth else path
        if key and runs and runs[-1][0] == key:
            runs[-1][1].append(entry)
        elif key:
            runs.append((key, [entry]))
        else:
            runs.append(((), [entry]))

    atomic: list[
        tuple[tuple[str, ...], list[tuple[dict[str, object], int, tuple[str, ...]]]]
    ] = []
    for key, run in runs:
        run_chars = sum(size for _, size, _ in run)
        if run_chars <= limit or len(run) <= 1:
            atomic.append((key, run))
            continue
        if key and any(len(path) > depth + 1 for _, _, path in run):
            atomic.extend(_split_outline_bucket(run, depth=depth + 1, limit=limit))
        else:
            acc: list[tuple[dict[str, object], int, tuple[str, ...]]] = []
            acc_chars = 0
            for entry in run:
                if acc and acc_chars + entry[1] > limit:
                    atomic.append((key, acc))
                    acc = []
                    acc_chars = 0
                acc.append(entry)
                acc_chars += entry[1]
            if acc:
                atomic.append((key, acc))
    return atomic


def _build_group_record(
    index: int,
    buckets: list[
        tuple[tuple[str, ...], list[tuple[dict[str, object], int, tuple[str, ...]]]]
    ],
) -> dict[str, object]:
    items = [item for _, run in buckets for item, _, _ in run]
    keys = [key for key, _ in buckets if key]
    section_titles = list(dict.fromkeys(key[-1] for key in keys if key))
    shared_parent: list[str] = []
    if keys:
        prefix = list(keys[0])
        for key in keys[1:]:
            bound = min(len(prefix), len(key))
            pos = 0
            while pos < bound and prefix[pos] == key[pos]:
                pos += 1
            prefix = prefix[:pos]
            if not prefix:
                break
        shared_parent = prefix
    record: dict[str, object] = {
        "group_id": f"G-{index:04d}",
        "chunk_ids": [str(entry.get("chunk_id") or "") for entry in items],
        "pages": sorted(
            {
                int(page)
                for entry in items
                for page in entry.get("pages") or []
            }
        ),
    }
    if section_titles:
        record["section_titles"] = section_titles
    if shared_parent:
        record["parent_path"] = shared_parent
    return record


def plan_document_groups(
    chunk_analyses: Iterable[Mapping[str, object]],
    *,
    max_characters: int = GROUP_MERGE_BUDGET_CHARACTERS,
    outline: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    """Partition compact chunk analyses into outline-aligned merge groups when needed.

    Returns an empty list when all analyses fit inside a single reduction call.
    Otherwise groups chunks under their outline parent (descending into child
    headings only when a single parent exceeds ``max_characters``) and packs
    whole consecutive section buckets up to ``max_characters`` using the
    resolver's exact ``supplied_size`` measurement. When no outline or heading
    paths are available, falls back cleanly to contiguous chunk packing.
    """
    from .manifest import supplied_size

    ordered = sorted(
        (dict(item) for item in chunk_analyses),
        key=document_analysis.analysis_order_key,
    )
    if len(ordered) < 2:
        return []
    limit = max(1, int(max_characters))
    sizes = [
        supplied_size(compact_chunk_analysis(item)).characters for item in ordered
    ]
    if sum(sizes) <= limit:
        return []

    entries = [
        (item, item_chars, document_outline.chunk_outline_path(item, outline))
        for item, item_chars in zip(ordered, sizes)
    ]
    atomic_buckets = _split_outline_bucket(entries, depth=0, limit=limit)

    groups: list[dict[str, object]] = []
    current_buckets: list[
        tuple[tuple[str, ...], list[tuple[dict[str, object], int, tuple[str, ...]]]]
    ] = []
    current_chars = 0
    for key, run in atomic_buckets:
        run_chars = sum(size for _, size, _ in run)
        if current_buckets and current_chars + run_chars > limit:
            groups.append(_build_group_record(len(groups) + 1, current_buckets))
            current_buckets = []
            current_chars = 0
        current_buckets.append((key, run))
        current_chars += run_chars
    if current_buckets:
        groups.append(_build_group_record(len(groups) + 1, current_buckets))
    return groups if len(groups) >= 2 else []


def _document_outline_candidate(
    workspace: Workspace,
    document_id: str,
    outline: Mapping[str, object] | None = None,
) -> ContextCandidate | None:
    resolved_outline = outline
    if resolved_outline is None:
        resolved_outline = document_outline.load_outline(workspace, document_id)
    if resolved_outline is None:
        extracted = documents.cached_extraction(workspace, document_id)
        if extracted is not None and str(extracted.get("state") or "") != "failed":
            resolved_outline = document_outline.build_outline(
                extracted, document_id=document_id
            )
    compact = document_outline.compact_outline_for_merge(resolved_outline)
    if not compact:
        return None
    return ContextCandidate(
        source_ref=f"document_outline:{document_id}",
        source=compact,
        representations={"summary": compact},
        metadata={
            "document_id": str(document_id),
            "outline_identity": str((resolved_outline or {}).get("outline_identity") or ""),
            "fallback": bool(compact.get("fallback")),
        },
    )


def document_reduction_scope(
    workspace: Workspace,
    document_id: str,
    chunk_analyses: Iterable[Mapping[str, object]],
    *,
    outline: Mapping[str, object] | None = None,
) -> ContextScope:
    """Build the local candidate scope for one document reduction or group-merge unit.

    The merge sees no raw source and no verbatim citation excerpts — only the
    document metadata, the compact headings-only outline, and the validated
    chunk/group narratives with `{id, page}` citation catalogs. The binding
    re-attaches full excerpts and hashes by citation id at commit time, so the
    resolver's budget measures only what the model actually reads.
    """
    analyses = [dict(item) for item in chunk_analyses]
    if not analyses:
        raise WorkspaceError(
            f"Document '{document_id}' has no analyzed source chunks to consolidate."
        )
    outline_candidate = _document_outline_candidate(workspace, document_id, outline)
    candidates: dict[str, tuple[ContextCandidate, ...]] = {
        DOCUMENT_ANALYSIS_METADATA_SOURCE_ID: (
            document_metadata_candidate(workspace, document_id),
        ),
        DOCUMENT_ANALYSIS_CHUNKS_SOURCE_ID: tuple(
            ContextCandidate(
                source_ref=_merge_input_ref(document_id, item),
                source=item,
                representations={"summary": compact_chunk_analysis(item)},
                metadata={
                    "document_id": str(document_id),
                    "chunk_id": str(item.get("chunk_id") or ""),
                },
            )
            for item in sorted(analyses, key=document_analysis.analysis_order_key)
        ),
    }
    if outline_candidate is not None:
        candidates[DOCUMENT_ANALYSIS_OUTLINE_SOURCE_ID] = (outline_candidate,)
    return ContextScope(candidates=candidates)


def _merge_input_ref(document_id: str, item: Mapping[str, object]) -> str:
    """A merge input's reference, built so that sorting it is page order.

    The metadata selector orders candidates by ``source_ref``, and that order
    is what a contiguous budget cuts from the end of. A bare chunk id sorts
    every ``VISUAL-…`` page after every ``AC-…`` chunk, so the order key (first
    page, zero-padded, then text before image) sits ahead of the id. The id
    stays the last segment, and the second and third segments stay the
    document id and ``chunk``/``group`` that narration reads.
    """
    first_page, kind, _ = document_analysis.analysis_order_key(item)
    order = f"p{first_page:010d}{'v' if kind else 't'}"
    if item.get("group_id"):
        return f"document:{document_id}:group:{order}:{item.get('group_id')}"
    return f"document:{document_id}:chunk:{order}:{item.get('chunk_id') or ''}"


INTAKE_STAGED_FILE_SOURCE_ID = "staged_files"


def intake_staged_file_candidates(
    workspace: Workspace,
    batch: Mapping[str, object],
) -> tuple[ContextCandidate, ...]:
    """Expose one uploaded staged file per candidate, metadata only.

    The projection is exactly ``intake.classification_payload_for_model``'s per
    item shape, which is the existing privacy choke point for folder intake: no
    staging path, absolute path, cell value, row preview, formula, comment, or
    extracted document text crosses it. Building the candidates through that
    function rather than reading the batch directly keeps the projection rule in
    one place.
    """
    payload = intake.classification_payload_for_model(workspace, dict(batch))
    return tuple(
        ContextCandidate(
            source_ref=f"staged_file:{item['id']}",
            source=item,
            representations={"file_metadata": item},
            metadata={
                "item_id": str(item.get("id") or ""),
                "relative_path": str(item.get("relative_path") or ""),
                "route": str(
                    (item.get("deterministic") or {}).get("route") or ""
                ),
            },
        )
        for item in sorted(
            payload.get("items") or [],
            key=lambda value: str(value.get("id") or ""),
        )
    )


def intake_classification_scope(
    workspace: Workspace,
    batch: Mapping[str, object],
) -> ContextScope:
    """Build the local candidate scope for one folder-intake classification."""

    candidates = intake_staged_file_candidates(workspace, batch)
    if not candidates:
        raise WorkspaceError(
            f"Import batch '{batch.get('id')}' has no uploaded file to classify."
        )
    return ContextScope(candidates={INTAKE_STAGED_FILE_SOURCE_ID: candidates})


__all__ = [
    "MAX_REFERENCE_TABLE_ROWS",
    "READING_REFERENCE_SOURCE_ID",
    "reference_table_row_candidates",
    "SUMMARY_READING_SOURCE_ID",
    "analysis_summary_reading_candidates",
    "FINDING_TEST_SOURCE_ID",
    "linked_test_projections",
    "ANALYSIS_CURRENT_SOURCE_ID",
    "ANALYSIS_WORKFLOW_EXCLUDED_TEST_IDS",
    "MAX_AGGREGATE_COLUMNS",
    "analysis_aggregate_candidates",
    "analysis_authoring_scope",
    "AUTHORING_ITEMS_SOURCE_ID",
    "AUTHORING_FRAMES_SOURCE_ID",
    "analysis_reading_scope",
    "analysis_relationship_candidates",
    "PROMOTION_SUBJECT_SOURCE_ID",
    "PROMOTION_RCM_SOURCE_ID",
    "PROMOTION_TABLE_SOURCE_ID",
    "promotion_scope",
    "APM_DOCUMENT_SOURCE_ID",
    "APM_METHODOLOGY_SOURCE_ID",
    "APM_TABLE_METADATA_SOURCE_ID",
    "APM_TABLE_PROFILE_SOURCE_ID",
    "APM_PLANNING_SOURCE_ID",
    "APM_POPULATION_SOURCE_ID",
    "APM_TEMPLATE_SOURCE_ID",
    "APM_CURRENT_ARTIFACT_SOURCE_ID",
    "CYCLE_SCHEMA_SOURCE_ID",
    "DOCUMENT_ANALYSIS_CHUNK_SOURCE_ID",
    "DOCUMENT_ANALYSIS_CHUNKS_SOURCE_ID",
    "DOCUMENT_ANALYSIS_IDENTITY_SOURCE_ID",
    "DOCUMENT_ANALYSIS_METADATA_SOURCE_ID",
    "DOCUMENT_ANALYSIS_OUTLINE_SOURCE_ID",
    "DOCUMENT_ANALYSIS_VISUAL_SOURCE_ID",
    "DOCUMENT_QA_ITEM_SOURCE_ID",
    "DOCUMENT_QA_PAGE_SOURCE_ID",
    "FINDING_EXECUTION_SOURCE_ID",
    "FINDING_OBSERVATION_SOURCE_ID",
    "FINDING_ROW_SOURCE_ID",
    "INTAKE_STAGED_FILE_SOURCE_ID",
    "PLANNING_CONTEXT_CURRENT_SOURCE_ID",
    "PLANNING_CONTEXT_DOCUMENT_SOURCE_ID",
    "TEST_GENERATE_PLANNING_SOURCE_ID",
    "TEST_GENERATE_ROW_SOURCE_ID",
    "TEST_GENERATE_TABLE_METADATA_SOURCE_ID",
    "TEST_GENERATE_TABLE_PROFILE_SOURCE_ID",
    "TEST_GENERATE_DOCUMENT_SOURCE_ID",
    "TEST_GENERATE_EVIDENCE_TYPE_SOURCE_ID",
    "TEST_GENERATE_METHODOLOGY_SOURCE_ID",
    "TEST_GENERATE_TRANSACTION_EVIDENCE_SOURCE_ID",
    "test_generate_scope",
    "test_generate_shared_candidates",
    "RCM_CURRENT_APM_SOURCE_ID",
    "RCM_CURRENT_ROWS_SOURCE_ID",
    "RCM_DOCUMENT_SOURCE_ID",
    "RCM_METHODOLOGY_SOURCE_ID",
    "RCM_PLANNING_SOURCE_ID",
    "RCM_TABLE_METADATA_SOURCE_ID",
    "RCM_TABLE_PROFILE_SOURCE_ID",
    "RCM_SMALL_TABLE_ROWS_SOURCE_ID",
    "RCM_ATTRIBUTES_TEMPLATE_SOURCE_ID",
    "RCM_CONTROLS_TEMPLATE_SOURCE_ID",
    "RCM_TEMPLATE_SOURCE_ID",
    "apm_document_candidates",
    "apm_document_methodology_scope",
    "apm_methodology_candidates",
    "supplied_source_provenance",
    "apm_table_metadata_candidates",
    "apm_table_profile_candidates",
    "population_summary_candidates",
    "MAX_SUMMARY_COLUMNS",
    "small_table_row_candidates",
    "MAX_SMALL_TABLE_ROWS",
    "document_chunk_scope",
    "document_metadata_candidate",
    "criteria_excerpt_candidates",
    "document_qa_page_candidates",
    "document_qa_scope",
    "document_reading_candidates",
    "document_reduction_scope",
    "document_evidence_read_scope",
    "document_visual_page_scope",
    "document_test_document_candidates",
    "test_generate_evidence_type_candidates",
    "finding_consolidation_scope",
    "finding_draft_scope",
    "document_category_scope",
    "intake_classification_scope",
    "intake_staged_file_candidates",
    "planning_context_document_candidates",
    "planning_context_scope",
    "test_draft_methodology_candidates",
    "test_draft_row_candidates",
    "rcm_current_row_candidates",
    "rcm_scope",
]


CYCLE_VOUCH_ITEM_SOURCE_ID = "cycle_item"


def cycle_vouch_scope(workspace: Workspace, test_id: str, item_id: str) -> ContextScope:
    """The pending checks of one linked cycle, with the values each one reads.

    One candidate carrying the whole item, not one per check: a reader deciding
    whether an amount agrees needs the rest of the cycle in front of it, and
    splitting the grid would ask each half of a comparison separately.
    """
    test = doc_tests.load_test(workspace, str(test_id))
    projection = cycle_vouching.judgment_request(workspace, test, str(item_id))
    return ContextScope(
        candidates={
            CYCLE_VOUCH_ITEM_SOURCE_ID: (
                ContextCandidate(
                    source_ref=f"cycleitem:{item_id}",
                    source=projection,
                    representations={"current_artifact": projection},
                    metadata={
                        "document_test_id": str(test_id),
                        "item_id": str(item_id),
                        "checks": len(projection.get("checks") or []),
                    },
                ),
            ),
        },
        selector_context={"cycle_vouch_item": str(item_id)},
    )
