"""Document-analysis capability group.

Owns every outcome of the authoritative document graph in
:mod:`agent.workflows.documents`: ``documents.text_ready``,
``documents.analysis_chunks_ready``, ``documents.analysis_generated``, and
``documents.analysis_reviewed``.

Each capability is declared here: its readiness (existence and structural
usability only), its semantic unit expansion, and the registry key for its
declared context. The dependency edges come from the authoritative graph; this
module never restates them.

Document scope resolution lives here too. Standalone document analysis defaults
to every imported document; audit planning uses the bounded planning-relevant
subset that its context presets consume.

Everything in this module is read-only. Unit expansion in particular never
extracts: it reads the extraction cache, so asking what work remains cannot
itself perform the work.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ... import (
    document_analysis,
    document_classification,
    document_masters,
    document_media,
    document_outline,
    document_requirements,
    document_schemas,
    document_segmentation,
    document_types,
    documents as document_service,
    intake,
    requirement_registers,
)
from ...text import counted, verb
from ...workspaces import AUDIT_PLAN_WORKSPACE_KIND, Workspace, slugify
from ..context import presets
from ..workflow import (
    READ_REPAIR_ATTEMPTS,
    Capability,
    Readiness,
    UnitSpec,
    semantic_unit_id,
)
from ..workflows import documents as documents_workflow

CAPABILITY_IDS: tuple[str, ...] = (
    "documents.text_ready",
    "documents.pages_transcribed",
    "documents.outline_ready",
    "documents.categorized",
    "documents.segmented",
    "documents.types_classified",
    "documents.evidence_read",
    "documents.schemas_stamped",
    "documents.analysis_chunks_ready",
    "documents.analysis_groups_merged",
    "documents.analysis_generated",
    "documents.analysis_reviewed",
    "documents.requirements_registered",
    "documents.requirements_mapped",
    "documents.checklist_scoped",
)

# The subset the audit graph also declares. Auditor review is excluded: an audit
# run must never wait on, or imply, an auditor's review of a generated analysis.
AUDIT_CAPABILITY_IDS: tuple[str, ...] = documents_workflow.AUDIT_CAPABILITY_IDS

# The bounded planning fallback: with no explicitly named document, an audit
# planning workflow analyzes at most this many planning-relevant documents.
MAX_SCOPE_DOCUMENTS = 12

# Extraction states that carry model-usable text. ``image_only`` and ``failed``
# documents are reported rather than analyzed — the existing eligibility rule.
ELIGIBLE_TEXT_STATES = frozenset({"extracted", "partial"})
ELIGIBLE_CONTENT_STATES = frozenset({"extracted", "partial", "image_only"})


@dataclass(frozen=True)
class DocumentScope:
    """The resolved document scope shared by every document capability."""

    document_ids: tuple[str, ...]
    requested: tuple[str, ...]
    unknown: tuple[str, ...]
    ambiguity: str | None = None

    @property
    def explicit(self) -> bool:
        return bool(self.requested)


def _requested_ids(scope: dict) -> tuple[str, ...]:
    """Explicit document targets from the command or a selected UI artifact."""

    names: list[str] = []
    source_id = str(scope.get("source_document_id") or "").strip()
    if source_id:
        names.append(source_id)
    for value in scope.get("target_document_ids") or []:
        text = str(value or "").strip()
        if text:
            names.append(text)
    for value in scope.get("document_ids") or []:
        text = str(value or "").strip()
        if text:
            names.append(text)
    for value in scope.get("target_refs") or []:
        ref = str(value or "").strip()
        kind, separator, item = ref.partition(":")
        if separator and kind == "document" and item.strip():
            names.append(item.strip())
    return tuple(dict.fromkeys(names))


def _planning_relevant(document: dict) -> bool:
    """Whether a document is eligible for unscoped audit planning.

    Reads the entry's mirrored copy rather than the sidecar, because callers hold
    a document dict. An unset category is relevant — a document nothing has read
    yet must stay in scope, or the stage that would categorize it never sees it.
    """

    category = str(document.get("category") or "")
    return not category or category in intake.PLANNING_DOCUMENT_CATEGORIES


def resolve_document_scope(workspace: Workspace, scope: dict) -> DocumentScope:
    """Resolve the document workflow scope for its owning route.

    ``document_scope_mode == "planning"`` preserves the bounded
    planning-relevant default used by the audit workflow. The standalone
    document-analysis workflow defaults to every imported document, including
    transaction evidence, which is read under its type's induced schema.
    """

    known = {str(item.get("id")): item for item in workspace.documents}
    requested = _requested_ids(scope)
    selected = [value for value in requested if value in known]
    unknown = [value for value in requested if value not in known]

    ambiguity: str | None = None
    if requested:
        document_ids = tuple(dict.fromkeys(selected))
    elif scope.get("document_scope_mode") == "planning":
        eligible = tuple(
            document_id
            for document_id in sorted(known)
            if _planning_relevant(known[document_id])
        )
        document_ids = eligible[:MAX_SCOPE_DOCUMENTS]
        if len(eligible) > MAX_SCOPE_DOCUMENTS:
            ambiguity = (
                f"{len(eligible)} planning-relevant documents are available and none "
                f"was named; analysing the first {MAX_SCOPE_DOCUMENTS} in identifier "
                "order. Name the documents to analyse instead."
            )
    else:
        document_ids = tuple(sorted(known))
    return DocumentScope(
        document_ids=document_ids,
        requested=requested,
        unknown=tuple(dict.fromkeys(unknown)),
        ambiguity=ambiguity,
    )


def corpus_scope(workspace: Workspace, scope: dict) -> DocumentScope:
    """Every readable document, whatever the run's analysis scope.

    Three capabilities run over the corpus rather than the planning-scoped
    subset: text extraction, categorization and type classification. What a
    document *is* is not a planning question, and asking it of the planning
    subset made an audit run answer it about nothing.

    The bound this lifts is real and stays where it belongs. ``planning`` mode
    exists so an unscoped audit does not push eighty documents through the
    expensive analysis pass, and ``documents.analysis_chunks_ready`` still honours
    it. But the cheap stages ahead of it were bounded by the same rule, and
    ``_planning_relevant`` is disjoint from the evidence category by construction
    — so an audit run extracted no evidence text, classified no evidence, induced
    no schema, and ``documents.schemas_stamped`` reported satisfied having
    induced nothing. Both Phase 8 edges into ``planning.rcm_ready`` were then
    satisfied by an empty vocabulary, and the RCM was written against fields no
    document stated.

    An explicitly named document set still wins: naming files is the auditor
    saying which documents this run is about, and that is not overridden here.
    """

    if _requested_ids(scope):
        return resolve_document_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    return DocumentScope(
        document_ids=tuple(sorted(known)),
        requested=(),
        unknown=(),
        ambiguity=None,
    )


def _expand_segmented_ids(
    workspace: Workspace, document_ids: Sequence[str]
) -> list[str]:
    """Replace any segmented parent pack with its child sub-documents in page order."""
    expanded: list[str] = []
    seen: set[str] = set()
    for raw_id in document_ids:
        doc_id = str(raw_id)
        children = document_service.sub_document_ids(workspace, doc_id)
        targets = children if children else [doc_id]
        for target_id in targets:
            if target_id not in seen:
                seen.add(target_id)
                expanded.append(target_id)
    return expanded


def _top_level_ids(workspace: Workspace, document_ids: Sequence[str]) -> list[str]:
    """Keep top-level uploaded documents only (excluding generated sub-documents)."""
    known = {str(item.get("id")): item for item in workspace.documents}
    return [
        str(doc_id)
        for doc_id in document_ids
        if not document_service.is_sub_document(known.get(str(doc_id)))
    ]


def scoped_documents(workspace: Workspace, scope: dict) -> list[dict]:
    """The workspace document entries in scope, in resolved order."""

    resolved = resolve_document_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    return [known[document_id] for document_id in resolved.document_ids]


def _forced(scope: dict) -> bool:
    return str(scope.get("generation_mode") or "") == "force"


#: What a forced run is allowed to do to a type's vocabulary. ``force`` has to
#: split, because under a master the one button that exists today is being asked
#: two different questions and can only answer one of them.
#:
#: The old scoping trick — re-derive only the targeted documents' own types —
#: rested on a schema coming from a *sample*, which made re-deriving one type a
#: couple of documents' work. A master comes from every document of the type, in
#: order, so "re-read this document" and "possibly move the vocabulary" are no
#: longer separable and there is nothing left for the trick to scope.
#: Three, not two, and the third is the ordinary one. ``accumulate`` is what an
#: unforced pass does: the master grows as the type is read, which is the whole
#: mechanism. The other two are the two halves ``force`` had to split into.
VOCABULARY_MODES = ("accumulate", "frozen", "rebuild")


def vocabulary_mode(scope: dict) -> str:
    """What this pass may do to a type's vocabulary.

    ``accumulate``          the ordinary read. A document states something the
                            master has no place for and the master takes the
                            field. Additions are monotone and cannot invalidate
                            an earlier reading.
    ``frozen``              ``refresh``. The targeted documents are re-read under
                            exactly the vocabulary their siblings were read
                            under, so nothing about them is disturbed and the
                            action stays cheap by construction. Its *refusal* is
                            the useful part: a refresh is asked for because
                            something looks wrong, and one thing that can be
                            wrong is that the master has no place for what this
                            document states — which a frozen re-read cannot fix
                            and would otherwise fail at silently, reading the
                            document a second time under the same blind spot.
    ``rebuild``             ``revise_vocabulary``. An ordinary read pass over a
                            narrower corpus, from the start in order, which is
                            what keeps ``introduced_at`` meaningful and the
                            sweep bounded. Appending instead would leave indices
                            that no longer describe what any document was asked.

    An unforced run is always ``accumulate``: a first pass has nothing to freeze,
    and treating it as frozen would refuse every field the corpus states and
    stamp an empty vocabulary.
    """

    if not _forced(scope):
        return "accumulate"
    value = str(scope.get("vocabulary_mode") or "frozen")
    return value if value in VOCABULARY_MODES else "frozen"


def _rebuilding(scope: dict) -> bool:
    return vocabulary_mode(scope) == "rebuild"


def _revision_types(workspace: Workspace, scope: dict) -> set[str] | None:
    """The types a forced run may move, or None for "every type in scope".

    ``_pending_types`` computed exactly this set and used it to scope schema
    *derivation*; ``revise_vocabulary`` feeds it back into the *document* scope
    instead — every document of those types — which is what makes the expensive
    action expensive in the honest way rather than a small button quietly doing
    it.
    """

    if not _forced(scope):
        return None
    requested = _requested_ids(scope)
    if not requested:
        return None
    inducible = set(document_classification.types_for_induction(workspace))
    return {
        document_classification.document_type(workspace, document_id)
        for document_id in requested
    } & inducible


def _revision_documents(workspace: Workspace, scope: dict) -> set[str] | None:
    """Which documents a forced read re-reads, or None for the whole scope.

    A refresh re-reads the documents it was pointed at and no others. A
    ``revise_vocabulary`` widens to every document of their types, because a
    master is rebuilt from the pass rather than patched — and re-reading
    eighteen payment instructions to fix one document's vocabulary is what the
    repair actually costs. Neither action surprises anyone: one is a document,
    one is a type, and the expensive one is only ever reached deliberately.
    """

    if not _forced(scope):
        return None
    requested = _requested_ids(scope)
    if not requested:
        return None
    if not _rebuilding(scope):
        return set(requested)
    types = _revision_types(workspace, scope) or set()
    return {
        str(document.get("id"))
        for document in workspace.documents
        if document_classification.document_type(workspace, str(document.get("id")))
        in types
    } | set(requested)


def _unknown_documents(document_scope: DocumentScope) -> Readiness | None:
    if document_scope.unknown:
        return Readiness(
            "blocked",
            tuple(
                f"'{document_id}' is not an imported document"
                for document_id in document_scope.unknown
            ),
        )
    return None


def analyzable(workspace: Workspace, document_id: str) -> dict | None:
    """The cached extraction for a document whose text a worker may consume.

    ``None`` means there is nothing to analyze *yet* or *ever*: no extraction has
    been cached for the current source, or the document is image-only/failed.
    Callers distinguish the two by asking for the extraction directly.
    """
    extracted = document_service.cached_extraction(workspace, document_id)
    if extracted is None or extracted.get("state") not in ELIGIBLE_CONTENT_STATES:
        return None
    return extracted


def _routed_pdf_pages(workspace: Workspace, document_id: str) -> list[dict]:
    """Unbounded routed PDF pages for one document, in page order.

    Routes textless PDF pages (fewer than ``MIN_TEXT_CHARACTERS`` in raw
    ``text``) across all categories including ``evidence``, so scanned vouchers
    become classifiable and reach ``documents.evidence_read`` with both their
    transcript and their page images; and, outside evidence, pages laid out as
    pictures (``visual_layout``), which :func:`transcription_plan` keeps only
    when a vision model is configured. Standalone image files keep their own
    visual path.
    """
    extracted = document_service.cached_extraction(workspace, document_id)
    if extracted is None or extracted.get("state") == "failed":
        return []
    suffix = str(extracted.get("source_suffix") or "").lower()
    if suffix in document_service.IMAGE_SUFFIXES or suffix != ".pdf":
        return []
    document = next(
        (item for item in workspace.documents if str(item.get("id")) == str(document_id)),
        None,
    )
    if document is None:
        return []
    source_sha1 = str(document.get("sha1") or "")
    # Layout routing (2.3) is for prose: a flowchart's arrows. An evidence
    # reading takes a page's own text whenever it has some
    # (``page_effective_text``), so transcribing a picture-heavy voucher page
    # buys a transcript nothing reads. Its textless pages are still routed.
    is_evidence = (
        document_classification.category(workspace, str(document_id))
        in intake.EVIDENCE_DOCUMENT_CATEGORIES
    )
    specs: list[dict] = []
    for page in extracted.get("pages") or []:
        is_textless = (
            len(str(page.get("text") or "").strip())
            < document_service.MIN_TEXT_CHARACTERS
        )
        is_visual_layout = (
            not is_evidence and document_service.is_visual_layout_page(page)
        )
        if not is_textless and not is_visual_layout:
            continue
        page_no = int(page.get("page") or 0)
        if page_no < 1:
            continue
        prepared_set_identity = document_media.planned_prepared_set_hash(
            source_sha1, page_no
        )
        specs.append(
            {
                "document_id": str(document_id),
                "page": page_no,
                "frame": page_no,
                "prepared_set_identity": prepared_set_identity,
                "has_transcript": document_service.page_transcription_settled(page),
                "visual_layout": is_visual_layout and not is_textless,
            }
        )
    return specs


def transcription_plan(
    workspace: Workspace,
    document_ids: Sequence[str],
    scope: dict,
) -> tuple[list[dict], list[dict]]:
    """Gather textless PDF pages across ``document_ids`` and apply ``visual_page_limit`` once.

    Returns ``(allowed, withheld)`` in stable ``(document_id, page)`` order so
    a run-level cap bounds total vision calls across the corpus and every
    withheld page is accounted for rather than silently dropped.
    """
    # Sub-documents read their parent's pages, so routing them too would count
    # (and transcribe) each of those pages twice against the visual budget.
    ordered_ids = sorted(
        {
            str(item)
            for item in _top_level_ids(workspace, document_ids)
            if str(item)
        }
    )
    # A page that has text but is laid out as a picture (a flowchart) is
    # routed only when a vision model can read it. Without one it stays in the
    # text chunks (``visual_layout_text_only``); routing it anyway would leave
    # the stage missing forever and spend visual budget a scan needs.
    vision_configured = bool(scope.get("vision_configured"))
    gathered = [
        spec
        for document_id in ordered_ids
        for spec in _routed_pdf_pages(workspace, document_id)
        if vision_configured or not spec.get("visual_layout")
    ]
    limit = visual_page_limit(scope)
    return gathered[:limit], gathered[limit:]


def unsupported_visual_documents(
    workspace: Workspace, document_ids: Sequence[str]
) -> list[dict]:
    """Non-PDF, non-standalone-image documents carrying image-only pages (e.g. pasted-scan .docx)."""
    known = {str(item.get("id")): item for item in workspace.documents}
    findings: list[dict] = []
    for document_id in sorted({str(item) for item in document_ids if str(item)}):
        extracted = document_service.cached_extraction(workspace, document_id)
        if extracted is None or extracted.get("state") == "failed":
            continue
        suffix = str(extracted.get("source_suffix") or "").lower()
        if suffix == ".pdf" or suffix in document_service.IMAGE_SUFFIXES:
            continue
        pages = [
            int(page.get("page") or 0)
            for page in extracted.get("pages") or []
            if bool(page.get("image_only"))
        ]
        if pages:
            doc = known.get(document_id) or {}
            findings.append(
                {
                    "document_id": document_id,
                    "title": str(doc.get("title") or doc.get("source") or document_id),
                    "suffix": suffix,
                    "pages": pages,
                    "reason": "document_visual_source_unsupported",
                }
            )
    return findings


def transcribable_pages(
    workspace: Workspace, document_id: str, scope: dict
) -> list[dict]:
    """Textless PDF pages routed for intake transcription for one document, bounded by visual_page_limit."""
    allowed, _withheld = transcription_plan(workspace, [document_id], scope)
    return allowed


def chunk_specs(workspace: Workspace, document_id: str, scope: dict) -> list[dict]:
    """The bounded section-packed source units one document contributes, in source order.

    Visual-only and unusable pages without a stored transcript are excluded
    *before* packing so an untranscribed scan never pollutes a packed text
    unit. Structured pages prefer their stored canonical ``markdown`` layer
    (``origin='structured_markdown'``) so tables and de-headered prose reach
    the model intact; legacy or plain extractions fall back to raw ``text``
    (``origin='extracted_text'``). Pages carrying a persisted intake transcript
    enter the text stream with ``origin='model_transcript'`` so they are
    analysed and cited without a second vision call.

    Reads the persisted deterministic outline when current, or computes the
    same pure outline in memory when called read-only before ``outline_ready``,
    so consecutive outline sections pack up to ``ANALYSIS_CHUNK_CHARACTERS``
    without splitting sections unless a single section exceeds the limit.
    """
    extracted = analyzable(workspace, document_id)
    if extracted is None:
        return []
    full_visual = _full_visual_coverage(scope, document_id)
    vision_configured = bool(scope.get("vision_configured"))
    eligible_pages: list[dict] = []
    for page in extracted.get("pages") or []:
        text = str(page.get("text") or "")
        markdown = str(page.get("markdown") or "")
        is_textless = bool(page.get("image_only")) or bool(
            page.get("no_usable_text_no_image")
        )
        is_visual_layout = document_service.is_visual_layout_page(page)
        if (
            (is_textless or is_visual_layout)
            and not full_visual
            and document_service.page_has_transcript(page)
        ):
            transcript_md = document_service.page_transcript_markdown(page)
            eligible_pages.append(
                {
                    **dict(page),
                    "text": transcript_md,
                    "characters": len(transcript_md),
                    "origin": "model_transcript",
                }
            )
        elif (
            is_visual_layout
            and not full_visual
            and vision_configured
            and str(extracted.get("source_suffix") or "").lower() == ".pdf"
        ):
            # When a vision model is configured, an untranscribed visual-layout
            # page (e.g. a flowchart) is routed to vision rather than analysed
            # as scrambled plain text.
            continue
        elif not is_textless and markdown.strip():
            eligible_pages.append(
                {
                    **dict(page),
                    "text": markdown,
                    "characters": len(markdown),
                    "origin": "structured_markdown",
                }
            )
        elif not is_textless and text:
            eligible_pages.append({**dict(page), "origin": "extracted_text"})
    limit = page_limit(scope)
    if limit:
        eligible_pages = eligible_pages[:limit]
    outline = (
        document_outline.load_outline(workspace, document_id)
        if document_outline.is_current(workspace, document_id, extracted)
        else document_outline.build_outline(extracted, document_id=document_id)
    )
    chunks = document_analysis.analysis_units(outline, {"pages": eligible_pages})
    # The opening unit is the first one carrying text, which is not page 1
    # when the cover is an untranscribed scan. Only that unit is asked for
    # front-matter governance metadata, so it is marked here rather than
    # inferred from its page number.
    for index, chunk in enumerate(chunks):
        chunk["opening"] = index == 0
    return chunks


def visual_page_limit(scope: dict) -> int:
    try:
        return max(
            1,
            int(
                scope.get("visual_page_limit")
                or document_media.DEFAULT_VISUAL_PAGE_LIMIT
            ),
        )
    except (TypeError, ValueError):
        return document_media.DEFAULT_VISUAL_PAGE_LIMIT


def _full_visual_coverage(scope: dict, document_id: str) -> bool:
    return document_id in {
        str(value)
        for value in scope.get("full_visual_document_ids") or []
    }


def _visual_page(
    document: dict,
    extracted: dict,
    page: dict,
    scope: dict,
    *,
    keep_transcribed: bool = False,
) -> tuple[bool, str | None]:
    """Apply the plan's visual routing predicate.

    Prose analysis (``keep_transcribed=False``) skips pages that already carry a
    settled intake transcript so scanned PDFs never pay a second vision call.
    Evidence reading (``keep_transcribed=True``) keeps images for transcribed
    non-blank pages so stamps and signatures remain visible alongside the
    transcript. Pages settled as blank are never routed visually except under
    explicit full visual coverage.
    """

    suffix = str(extracted.get("source_suffix") or "").lower()
    standalone = suffix in document_service.IMAGE_SUFFIXES
    if standalone:
        return True, None
    if _full_visual_coverage(scope, str(document.get("id"))):
        return True, None
    if document_service.page_is_blank_transcript(page):
        return False, None
    if not keep_transcribed and document_service.page_has_transcript(page):
        return False, None
    if suffix == ".docx" and bool(page.get("image_only")):
        return False, "document_visual_source_unsupported"
    if bool(page.get("image_only")):
        return True, None
    if suffix == ".pdf" and bool(page.get("no_usable_text_no_image")):
        return True, None
    if (
        not keep_transcribed
        and suffix == ".pdf"
        and document_service.is_visual_layout_page(page)
        and bool(scope.get("vision_configured"))
    ):
        # Layout routing (2.3) is for prose analysis: a flowchart's arrows. An
        # evidence reading has the page's text already, and sending every
        # picture-heavy voucher page as an image would re-read born-digital
        # vouchers under new input and push a long pack over the reader's
        # image cap (EVIDENCE_READ_VISUAL_MEDIA), leaving it unread.
        return True, None
    return False, None


def analysis_unit_specs(
    workspace: Workspace,
    document_id: str,
    scope: dict,
    *,
    keep_transcribed: bool = False,
) -> list[dict]:
    """Generalized text and visual map units in document source order."""

    extracted = analyzable(workspace, document_id)
    if extracted is None:
        return []
    document = next(
        item for item in workspace.documents if str(item.get("id")) == document_id
    )
    text_chunks = chunk_specs(workspace, document_id, scope)
    # There is one text kind left. ``analysis_profile`` asked two questions — is
    # this document transaction evidence, and does its type have a schema — and
    # routed to the structured profile only when both said yes. The second
    # disappears under 4b.1: a schema is now an *output* of reading the evidence
    # rather than an input to it, so there is nothing to ask at routing time.
    # And the first moves to ``evidence_read``'s unit generation, where it is the
    # only question asked — this pass carries planning prose, which needs no
    # vocabulary, and excludes transaction evidence in both modalities.
    text_kind = "document_chunk_analysis"
    by_page: dict[int, list[dict]] = {}
    for chunk in text_chunks:
        by_page.setdefault(int(chunk["page"]), []).append(
            {**chunk, "kind": text_kind, "modality": "text"}
        )
    routed_visual: list[tuple[dict, str | None]] = []
    for page in extracted.get("pages") or []:
        selected, unsupported = _visual_page(
            document, extracted, page, scope, keep_transcribed=keep_transcribed
        )
        if selected or unsupported:
            routed_visual.append((page, unsupported))
    run_withheld_pages: set[int] = set()
    if not keep_transcribed and not _full_visual_coverage(scope, document_id):
        doc_scope = corpus_scope(workspace, scope)
        _, withheld = transcription_plan(workspace, doc_scope.document_ids, scope)
        run_withheld_pages = {
            int(item["page"])
            for item in withheld
            if str(item.get("document_id")) == str(document_id)
        }
    limit = visual_page_limit(scope)
    allowed_visual_pages = {
        int(page.get("page") or 0)
        for page, unsupported in routed_visual[:limit]
        if unsupported is None and int(page.get("page") or 0) not in run_withheld_pages
    }
    unsupported_by_page = {
        int(page.get("page") or 0): unsupported
        for page, unsupported in routed_visual
        if unsupported
    }
    values: list[dict] = []
    for page in extracted.get("pages") or []:
        page_no = int(page.get("page") or 0)
        values.extend(by_page.get(page_no, ()))
        if page_no in unsupported_by_page:
            values.append(
                {
                    "id": f"VISUAL-UNSUPPORTED-{page_no:04d}",
                    "kind": "document_visual_page_analysis",
                    "modality": "image",
                    "page": page_no,
                    "frame": page_no,
                    "prepared_set_identity": document_media.planned_prepared_set_hash(
                        str(document.get("sha1") or ""), page_no
                    ),
                    "unsupported_reason": unsupported_by_page[page_no],
                }
            )
        elif page_no in allowed_visual_pages:
            prepared_set_identity = document_media.planned_prepared_set_hash(
                str(document.get("sha1") or ""), page_no
            )
            values.append(
                {
                    "id": f"VISUAL-{page_no:04d}-{prepared_set_identity[-12:]}",
                    "kind": "document_visual_page_analysis",
                    "modality": "image",
                    "page": page_no,
                    "frame": page_no,
                    "prepared_set_identity": prepared_set_identity,
                    "unsupported_reason": None,
                }
            )
    return values


# A typed section note (3.3) is a far larger response than the free-text map
# output the per-turn allowance was sized for: measured on C6-Annex-II, 12.5k
# to 15.3k completion tokens per note. Each text unit is allowed one note plus
# one repair at that size, on top of the per-turn allowance every turn gets.
SECTION_NOTE_COMPLETION_TOKENS = 16_000
_PER_TURN_COMPLETION_TOKENS = 4_000


def section_note_completion_allowance(text_units: int) -> int:
    """Completion tokens text map units need beyond the per-turn allowance."""
    extra = SECTION_NOTE_COMPLETION_TOKENS - _PER_TURN_COMPLETION_TOKENS
    return max(0, int(text_units)) * (extra + SECTION_NOTE_COMPLETION_TOKENS)


def page_limit(scope: dict) -> int:
    """The configured per-analysis page bound, or 0 when unbounded."""

    try:
        return max(0, int(scope.get("page_limit") or 0))
    except (TypeError, ValueError):
        return 0


def has_generated_analysis(workspace: Workspace, document_id: str) -> bool:
    """Whether a durable generated analysis exists for the document.

    Existence only. Whether that analysis is substantively current with respect
    to a changed source or a newer prompt is deliberately not assessed here — the
    auditor decides when to force a regeneration.

    A superseded *schema* stamp is the one exception, and it is a different
    question — see :func:`has_usable_analysis`.
    """
    return document_analysis.generated_record(workspace, document_id) is not None


def has_usable_analysis(workspace: Workspace, document_id: str) -> bool:
    """Whether a generated analysis exists that can still be used as evidence.

    Annual planning requires a current reading under the planning profile.
    A compatible candidate already awaiting review counts as generated.
    In an engagement, a stale source or an older prompt leaves an analysis
    that is merely out of date, and the auditor decides what to do about it. A structured extraction
    whose ``schema_ref`` no longer matches the live schema is not out of date —
    it is excluded from evidence outright, because reinterpreting values under
    fields they were never read against is exactly what the stamp prevents.

    Readiness has to ask the second question or the exclusion is silent: with
    five schemas re-derived, every voucher extraction in an engagement was
    superseded, ``documents.analysis_generated`` still reported satisfied,
    every capability was reused, no unit expanded, and the run completed having
    left the workspace with no usable cycle evidence at all. The interlock that
    would have re-generated each chunk — the schema descriptor moving the unit's
    input hash — never got the chance, because the capability was reused whole
    before any unit ran.

    A retype asks the same question from the other side, and the stamp answers
    it only if the *type* on it is compared too. An extraction stamped
    ``investment_confirmation`` is still current under that type's schema after
    an auditor retypes the document to ``local.internal_deal_confirmation`` —
    nothing about that schema moved — so an existence-shaped check reuses it,
    the chunks never re-expand, and the correction is half-applied: the type
    changes, the extraction stays under the old type's fields.

    This is *not* the reclassification case the Phase 2a note in
    ``docs/dynamic-cycle-contracts.md`` rules out. That note is about the
    **catalog** changing — re-examining what an ``other`` document might be is a
    question about the vocabulary, and the answer has no bearing on what the map
    worker extracted, so ``POST /documents/reclassify`` requests only
    ``documents.types_classified``. Here the **document's own type** changed, so
    the fields it was read against are the wrong fields. Conflating the two
    would either re-analyze a corpus every time a type is coined, or leave every
    auditor correction half-applied.
    """

    if workspace.kind == AUDIT_PLAN_WORKSPACE_KIND:
        status = document_analysis.status_catalog(workspace)["entries"].get(document_id, {})
        return bool(
            status.get("planning_candidate_current")
            or status.get("analysis_validity_state") == "current"
        )
    record = document_analysis.generated_record(workspace, document_id)
    if record is None:
        return False
    if str(record.get("analysis_profile") or "") != "structured":
        return True
    return document_schemas.is_current_for(
        workspace,
        record.get("schema_ref"),
        document_classification.document_type(workspace, document_id),
    )


# --------------------------------------------------------------------------- #
# documents.text_ready (P9.3)
# --------------------------------------------------------------------------- #
def _text_ready(workspace: Workspace, scope: dict) -> Readiness:
    document_scope = corpus_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    if not document_scope.document_ids:
        # No document in scope is a satisfied outcome, not a blocked one: an
        # engagement with no documents has nothing to extract.
        return Readiness("satisfied", details={"documents": 0})
    pending = [
        document_id
        for document_id in document_scope.document_ids
        if document_service.cached_extraction(workspace, document_id) is None
    ]
    # An extraction cached before the structured view existed (or by a fast
    # upload, which never runs the layout model) is upgraded here, on the run's
    # thread, so prose documents reach the outline and section stages with
    # their headings, not only the evidence documents a read happens to touch.
    unstructured = [
        document_id
        for document_id in document_scope.document_ids
        if document_id not in pending
        and document_service.document_needs_structure(workspace, document_id)
    ]
    details = {
        "documents": len(document_scope.document_ids),
        "unextracted": len(pending),
        "unstructured": len(unstructured),
    }
    if not pending and not unstructured:
        return Readiness("satisfied", details=details)
    reasons = []
    if pending:
        reasons.append(
            f"{counted(len(pending), 'document')} {verb(len(pending), 'has', 'have')} no extracted text"
        )
    if unstructured:
        reasons.append(
            f"{counted(len(unstructured), 'document')} {verb(len(unstructured), 'has', 'have')} no structured layout yet"
        )
    return Readiness("missing", tuple(reasons), details=details)


def _text_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    document_scope = corpus_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    forced = _forced(scope)
    return [
        UnitSpec(
            semantic_unit_id("document_text", document_id),
            "document_extraction",
            f"Extract text — {known[document_id].get('title') or document_id}",
            (f"document:{document_id}",),
            {"document_id": document_id},
        )
        for document_id in document_scope.document_ids
        if forced
        or document_service.cached_extraction(workspace, document_id) is None
        or document_service.document_needs_structure(workspace, document_id)
    ]


def _documents_text_ready() -> Capability:
    return Capability(
        "documents.text_ready",
        "document_text",
        "Document content",
        "document_extraction",
        documents_workflow.dependencies("documents.text_ready"),
        _text_ready,
        _text_units,
        # Deterministic local extraction: no model ever sees this capability's
        # inputs, so it declares no context.
        context=None,
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.pages_transcribed
# --------------------------------------------------------------------------- #
def _pages_transcribed_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every textless PDF page within the run's visual budget carries a settled transcript."""
    document_scope = corpus_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    doc_ids = _top_level_ids(workspace, document_scope.document_ids)
    # ``_routed_pdf_pages`` runs on top-level uploaded documents only; sub-documents
    # inherit transcriptions from their parent extraction.
    allowed, withheld = transcription_plan(workspace, doc_ids, scope)
    pending = [spec for spec in allowed if not spec["has_transcript"]]
    withheld_by_document: dict[str, list[int]] = {}
    for spec in withheld:
        withheld_by_document.setdefault(str(spec["document_id"]), []).append(
            int(spec["page"])
        )
    details: dict[str, Any] = {
        "documents": len(document_scope.document_ids),
        "pending_pages": len(pending),
        "withheld_pages": len(withheld),
        "coverage_bounded": bool(withheld),
    }
    if withheld:
        details["omission_reason"] = "visual_page_limit_reached"
        details["withheld_by_document"] = withheld_by_document
    if not pending:
        reasons = (
            (
                f"{counted(len(withheld), 'scanned page')} omitted: over the "
                f"visual page limit ({visual_page_limit(scope)})",
            )
            if withheld
            else ()
        )
        return Readiness("satisfied", reasons=reasons, details=details)
    reasons_list = [f"{counted(len(pending), 'scanned page')} awaiting transcription"]
    if withheld:
        reasons_list.append(
            f"{counted(len(withheld), 'scanned page')} omitted: over the "
            f"visual page limit ({visual_page_limit(scope)})"
        )
    return Readiness(
        "missing",
        tuple(reasons_list),
        details=details,
    )


def _pages_transcribed_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One parallel transcription unit per textless PDF page lacking a settled transcript."""
    document_scope = corpus_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    forced_transcription = bool(scope.get("force_transcription"))
    allowed, _withheld = transcription_plan(
        workspace, _top_level_ids(workspace, document_scope.document_ids), scope
    )
    units: list[UnitSpec] = []
    for spec in allowed:
        if not forced_transcription and spec["has_transcript"]:
            continue
        document_id = str(spec["document_id"])
        title = (known.get(document_id) or {}).get("title") or document_id
        page_no = int(spec["page"])
        units.append(
            UnitSpec(
                semantic_unit_id(
                    "document_page_transcription",
                    document_id,
                    page_no,
                    spec["prepared_set_identity"],
                ),
                "document_page_transcription",
                f"Transcribe {title} — page {page_no}",
                (f"document:{document_id}",),
                {
                    "document_id": document_id,
                    "page": page_no,
                    "frame": page_no,
                    "prepared_set_identity": spec["prepared_set_identity"],
                },
            )
        )
    return units


def _documents_pages_transcribed() -> Capability:
    return Capability(
        "documents.pages_transcribed",
        "document_transcription",
        "Document page transcription",
        "document_page_transcription",
        documents_workflow.dependencies("documents.pages_transcribed"),
        _pages_transcribed_ready,
        _pages_transcribed_units,
        context="documents.page_transcription",
        barrier="all_settled_parallel",
        invalidate_on=("documents",),
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.outline_ready
# --------------------------------------------------------------------------- #
def _outline_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every extracted document carries a current deterministic outline sidecar."""
    document_scope = corpus_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    pending: list[str] = []
    for document_id in document_scope.document_ids:
        extracted = document_service.cached_extraction(workspace, document_id)
        if extracted is None or str(extracted.get("state") or "") == "failed":
            continue
        if not document_outline.is_current(workspace, document_id, extracted):
            pending.append(document_id)
    details = {
        "documents": len(document_scope.document_ids),
        "missing_outline": len(pending),
    }
    if not pending:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (
            f"{counted(len(pending), 'document')} "
            f"{verb(len(pending), 'has', 'have')} no current outline",
        ),
        details=details,
    )


def _outline_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    document_scope = corpus_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    forced = _forced(scope)
    units: list[UnitSpec] = []
    for document_id in document_scope.document_ids:
        extracted = document_service.cached_extraction(workspace, document_id)
        if extracted is None or str(extracted.get("state") or "") == "failed":
            continue
        if not forced and document_outline.is_current(workspace, document_id, extracted):
            continue
        units.append(
            UnitSpec(
                semantic_unit_id("document_outline", document_id),
                "document_outline",
                f"Build outline — {known[document_id].get('title') or document_id}",
                (f"document:{document_id}",),
                {"document_id": document_id},
            )
        )
    return units


def _documents_outline_ready() -> Capability:
    return Capability(
        "documents.outline_ready",
        "document_outline",
        "Document outline",
        "document_outline",
        documents_workflow.dependencies("documents.outline_ready"),
        _outline_ready,
        _outline_units,
        context=None,
        invalidate_on=("documents",),
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.categorized
# --------------------------------------------------------------------------- #
def _categorized_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every readable document says what this engagement holds it as.

    Unlike the type, there is no truthful "none of these fits": the four values
    partition the corpus by construction, so a document without one is a gap and
    is reported as one rather than passed over.
    """

    document_scope = corpus_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    scoped = set(document_scope.document_ids)
    pending = [
        document_id
        for document_id in document_classification.uncategorized_ids(workspace)
        if document_id in scoped
    ]
    categorized = [
        document_id
        for document_id in scoped
        if document_classification.is_categorized(workspace, document_id)
    ]
    details = {
        "documents": len(scoped),
        "categorized": len(categorized),
        "evidence": len(document_classification.transaction_evidence(workspace)),
    }
    if pending:
        return Readiness(
            "missing",
            (
                f"{counted(len(pending), 'document')} "
                f"{verb(len(pending), 'has', 'have')} no category",
            ),
            details=details,
        )
    return Readiness("satisfied", details=details)


def _categorized_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per document still to be categorized.

    The unit carries the opening page it will be asked about, from the same
    ``classification_text`` the type worker reads, so both calls agree on what
    "page one" means and a document is never categorized from a wider window
    than it is typed from.
    """

    document_scope = corpus_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    scoped = set(document_scope.document_ids)
    # A forced regeneration does **not** re-ask this. Every other document stage
    # widens under force, and this one deliberately does not: re-categorizing
    # can move a document across the planning/evidence partition mid-run, which
    # takes its type, its schema and its extraction with it — a refresh asking
    # for one document's analysis would silently invalidate the vocabulary the
    # rest of the corpus was read under. Correcting a category is an auditor
    # assignment, the same answer the type gives, and it is not overwritten by
    # any rerun.
    candidates = [
        document_id
        for document_id in document_classification.uncategorized_ids(workspace)
        if document_id in scoped and document_id in known
    ]
    return [
        UnitSpec(
            semantic_unit_id("document_category", document_id),
            "document_category",
            f"Classify document — {known[document_id].get('title') or document_id}",
            (f"document:{document_id}",),
            {
                "document_id": document_id,
                "title": str(known[document_id].get("title") or ""),
                "text": document_classification.classification_text(
                    workspace, document_id
                ),
            },
        )
        for document_id in dict.fromkeys(candidates)
    ]


def _documents_categorized() -> Capability:
    return Capability(
        "documents.categorized",
        "document_categories",
        "Document classification",
        "document_category",
        documents_workflow.dependencies("documents.categorized"),
        _categorized_ready,
        _categorized_units,
        context={"document_category": "documents.category"},
        # Sequential, for the reason the type capability is: the commit mirrors
        # the category onto the shared ``documents`` collection so the readers
        # that hold a document dict keep working, and two units landing at once
        # would race on it. Independence of inputs is not independence of
        # commits.
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.segmented (V3)
# --------------------------------------------------------------------------- #
def _segmentable_evidence_ids(workspace: Workspace, scope: dict) -> list[str]:
    """Multi-page top-level evidence documents eligible for pack segmentation."""
    document_scope = corpus_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    result: list[str] = []
    for document_id in _top_level_ids(workspace, document_scope.document_ids):
        doc = known.get(document_id)
        if doc is None or document_service.is_sub_document(doc):
            continue
        cat = document_classification.category(workspace, document_id)
        if cat not in intake.EVIDENCE_DOCUMENT_CATEGORIES:
            continue
        extracted = document_service.cached_extraction(workspace, document_id)
        if extracted is None or str(extracted.get("state") or "") == "failed":
            continue
        pages = [
            p
            for p in extracted.get("pages") or []
            if isinstance(p, dict)
            and not document_service.page_is_blank_transcript(p)
            and document_service.page_effective_text(p)[0].strip()
        ]
        if len(pages) < 2:
            continue
        result.append(document_id)
    return result


def _segmented_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every multi-page evidence document has a current segmentation decision."""
    document_scope = corpus_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    candidates = _segmentable_evidence_ids(workspace, scope)
    pending = [
        doc_id
        for doc_id in candidates
        if not document_segmentation.is_current(
            workspace, doc_id, document_service.cached_extraction(workspace, doc_id)
        )
    ]
    details = {
        "candidates": len(candidates),
        "segmented": len(candidates) - len(pending),
        "pending": len(pending),
    }
    if pending:
        return Readiness(
            "missing",
            (
                f"{counted(len(pending), 'multi-page evidence document')} "
                "awaiting pack segmentation",
            ),
            details=details,
        )
    return Readiness("satisfied", details=details)


def _segmented_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per multi-page evidence file awaiting boundary detection."""
    known = {str(item.get("id")): item for item in workspace.documents}
    forced = _forced(scope)
    units: list[UnitSpec] = []
    for document_id in _segmentable_evidence_ids(workspace, scope):
        extracted = document_service.cached_extraction(workspace, document_id)
        if extracted is None:
            continue
        if not forced and document_segmentation.is_current(workspace, document_id, extracted):
            continue
        title = str((known.get(document_id) or {}).get("title") or document_id)
        seg_id = document_segmentation.segmentation_identity(extracted)
        units.append(
            UnitSpec(
                semantic_unit_id("document_segment", document_id, seg_id),
                "document_segment",
                f"Segment evidence pack — {title}",
                (f"document:{document_id}",),
                {
                    "document_id": document_id,
                    "title": title,
                    "segmentation_identity": seg_id,
                    "page_count": len(extracted.get("pages") or []),
                },
            )
        )
    return units


def _documents_segmented() -> Capability:
    return Capability(
        "documents.segmented",
        "document_segmentation",
        "Document segmentation",
        "document_segment",
        documents_workflow.dependencies("documents.segmented"),
        _segmented_ready,
        _segmented_units,
        context={"document_segment": "documents.segment_pack"},
        invalidate_on=("documents",),
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.types_classified
# --------------------------------------------------------------------------- #
def _classified_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every scoped document with usable text carries a document type.

    An ``other`` assignment satisfies this. It is a truthful answer — nothing in
    the catalog fits — and blocking on it would make an engagement wait for an
    auditor to review a bucket they may reasonably leave alone. The gap is
    reported instead, in ``details``, so a workspace whose evidence never became
    classifiable says so rather than passing quietly.
    """

    document_scope = corpus_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    scoped = set(_expand_segmented_ids(workspace, document_scope.document_ids))
    pending = [
        document_id
        for document_id in document_classification.unclassified_ids(workspace)
        if document_id in scoped
    ]
    summary = document_classification.summary(workspace)
    details = {
        "documents": len(scoped),
        "classified": len(scoped) - len(pending),
        "other": summary["other"],
        "types_present": summary["types_present"],
    }
    if pending:
        return Readiness(
            "missing",
            (
                f"{counted(len(pending), 'document')} "
                f"{verb(len(pending), 'has', 'have')} no document type",
            ),
            details=details,
        )
    return Readiness("satisfied", details=details)


def _classified_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per document needing a type, plus any ``other`` a rerun may revisit.

    The offered catalog travels on the unit input rather than being read from the
    global list at validation time, because a workspace's coined types are part
    of what the prompt showed. It is also what re-expands these units when an
    auditor coins a type: the catalog is in ``input_payload``, so ``input_sha1``
    moves and the remaining ``other`` documents are swept again.
    """

    document_scope = corpus_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    expanded_ids = _expand_segmented_ids(workspace, document_scope.document_ids)
    scoped = set(expanded_ids)
    # Classification runs over transaction evidence only. A forced regeneration
    # widens *which* of those are re-asked, never what the question applies to —
    # otherwise `refresh` would classify the prose that the normal path, the
    # readiness check and the summary all agree to leave alone.
    evidence = {
        str(document.get("id"))
        for document in document_classification.transaction_evidence(workspace)
    }
    forced = _forced(scope)
    if forced:
        # An auditor's type is excluded from the forced sweep as much as from
        # the unforced one. ``assign`` refuses to overwrite it, so a unit here
        # can only spend a model turn on an answer that cannot be committed —
        # which is exactly what one forced run did, failing the stage and
        # blocking every stage that depends on it.
        candidates = [
            document_id for document_id in expanded_ids
            if document_id in known
            and document_id in evidence
            and not document_classification.is_auditor_assigned(workspace, document_id)
        ]
    else:
        candidates = [
            document_id
            for document_id in (
                *document_classification.unclassified_ids(workspace),
                *document_classification.reclassifiable_ids(workspace),
            )
            if document_id in scoped
        ]
    local = document_schemas.local_types(workspace)
    selectable = list(document_schemas.effective_type_ids(workspace))
    catalog = document_types.prompt_catalog(local_types=local)
    signature = document_classification.catalog_signature(workspace)
    return [
        UnitSpec(
            semantic_unit_id("document_classification", document_id),
            "document_classification",
            f"Identify document type — {known[document_id].get('title') or document_id}",
            (f"document:{document_id}",),
            {
                "document_id": document_id,
                "title": str(known[document_id].get("title") or ""),
                "text": document_classification.classification_text(
                    workspace, document_id
                ),
                "selectable_types": selectable,
                "catalog": catalog,
                "catalog_sha1": signature,
            },
        )
        for document_id in dict.fromkeys(candidates)
    ]


def _documents_types_classified() -> Capability:
    return Capability(
        "documents.types_classified",
        "document_types",
        "Document types",
        "document_classification",
        documents_workflow.dependencies("documents.types_classified"),
        _classified_ready,
        _classified_units,
        context={"document_classification": "documents.classification"},
        # Sequential, despite each document being classified independently of
        # every other. The assignment commits onto the shared ``documents``
        # artifact collection, so two units landing at once would race on the
        # same collection — which is exactly what the parallel barrier asserts
        # cannot happen. Independence of *inputs* is not independence of commits.
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.evidence_read / documents.schemas_stamped (4b.1)
# --------------------------------------------------------------------------- #
#
# One sequential unit per evidence document, then one stamp per type. Two
# capabilities rather than one, for the reason induction already paid for: units
# within a stage execute in sorted *id* order, so a capability holding both the
# readings and the freeze binds the freeze first — ``document_schema:x`` sorts
# before ``document_schema_sample:x:y`` because ``:`` precedes ``_`` — and reads
# back nothing. Making the stamp a dependent capability is what makes the
# ordering something the scheduler honours rather than something a sort order
# has to be trusted for.
def evidence_read_text(workspace: Workspace, document_id: str) -> str:
    """The whole document's text, in page order, bounded by the read's window.

    Not ``induction_text``: that is a 3-page, 12,000-character sample window, and
    a read that produces citations across a document needs the document. The
    bound is applied by :func:`read_over_window`, which reports rather than
    truncating — a citation binds to text the worker saw, and a master built
    from a clipped document would record absence for pages nobody read.

    A PDF page is given as laid out (``layout_text``) where the extraction has
    it, because a table's columns are only legible by position: the plain text
    drops empty cells, and a statement line's lone amount then reads the same
    under Debit as under Credit. Layout spacing can roughly double a page, so a
    document the layout view alone pushes over the bound is read as plain text
    rather than reported — losing columns is better than not being read.

    Pages carrying a persisted intake transcript rather than an extracted text
    layer are read through :func:`document_service.page_effective_text` and
    prefixed with ``[Page N — model transcription, not auditor-confirmed]`` so
    the reader knows the provenance of what it is reading.
    """

    extracted = analyzable(workspace, document_id)
    if extracted is None:
        return ""
    plain_parts: list[str] = []
    laid_out_parts: list[str] = []
    for page in sorted(
        extracted.get("pages") or [],
        key=lambda item: int(item.get("page") or 0),
    ):
        effective, origin = document_service.page_effective_text(page)
        effective_stripped = effective.strip()
        if not effective_stripped:
            continue
        page_no = int(page.get("page") or 0)
        if origin == "model_transcript":
            header = f"[Page {page_no} — model transcription, not auditor-confirmed]\n"
            rendered = header + effective_stripped
            plain_parts.append(rendered)
            laid_out_parts.append(rendered)
        else:
            plain_parts.append(effective_stripped)
            laid_out_parts.append(
                str(page.get("layout_text") or effective).strip()
            )
    plain = "\n\n".join(plain_parts).strip()
    laid_out = "\n\n".join(laid_out_parts).strip()
    if (
        len(laid_out) > presets.EVIDENCE_READ_CHARACTERS
        and len(plain) <= presets.EVIDENCE_READ_CHARACTERS
    ):
        return plain
    return laid_out


def evidence_read_pages(workspace: Workspace, document_id: str) -> list[int]:
    extracted = analyzable(workspace, document_id)
    if extracted is None:
        return []
    return sorted(
        int(page.get("page") or 0)
        for page in (extracted.get("pages") or [])
        if document_service.page_effective_text(page)[0].strip()
    )


def evidence_read_supplied_pages(
    workspace: Workspace, document_id: str, media: Sequence[Mapping[str, Any]] = ()
) -> list[int]:
    """Every page a reading is given, as text or as an image.

    A page reaches the reader as text, as an image, or both. One given only as
    an image (a scan with no transcript) was supplied too, and producing
    nothing from it is exactly what ``supplied_not_read`` reports; counting
    only the text pages let such a page drop out of coverage unmentioned.
    ``media`` is what the read actually sends: empty when no vision model will
    see the images.
    """

    return sorted(
        set(evidence_read_pages(workspace, document_id))
        | {int(spec.get("page") or 0) for spec in media if int(spec.get("page") or 0) >= 1}
    )


def evidence_read_page_origins(
    workspace: Workspace, document_id: str
) -> dict[int, str]:
    """Map each readable page number to ``extracted_text`` or ``model_transcript``."""
    extracted = analyzable(workspace, document_id)
    if extracted is None:
        return {}
    origins: dict[int, str] = {}
    for page in extracted.get("pages") or []:
        text, origin = document_service.page_effective_text(page)
        if not text.strip():
            continue
        page_no = int(page.get("page") or 0)
        if page_no >= 1:
            origins[page_no] = origin
    return origins


def evidence_read_media(
    workspace: Workspace, document_id: str, scope: dict
) -> list[dict]:
    """The document's visually-routed pages, as prepared-media specs.

    Page routing is independent of the text profile: ``_visual_page`` sends a
    page to images when the source is a standalone image, when the page is
    ``image_only``, when a PDF page has ``no_usable_text_no_image``, or when the
    auditor asked for full coverage. Passes ``keep_transcribed=True`` so
    transcribed scanned vouchers keep their page images alongside the
    transcript (stamps, signatures, and visual layout still count).

    The same specs ``analysis_unit_specs`` builds, so ``prepared_set_identity``
    travels with them: re-preparing a page moves the read's ``input_sha1`` and
    the document is read again rather than being reduced under images it never
    saw.
    """

    return [
        spec
        for spec in analysis_unit_specs(
            workspace, document_id, scope, keep_transcribed=True
        )
        if spec.get("kind") == "document_visual_page_analysis"
        and not spec.get("unsupported_reason")
    ]


def read_over_window(
    workspace: Workspace, document_id: str, scope: dict
) -> str | None:
    """Why this document exceeds the read's bound, or None.

    One rule covers both halves, which is the point: the read either saw the
    document or it says it did not. A document over either bound is reported
    rather than silently truncated — the same rule the chunk budgets already
    keep, and the property that makes absence in a master mean *the document
    does not state this*.
    """

    characters = len(evidence_read_text(workspace, document_id))
    if characters > presets.EVIDENCE_READ_CHARACTERS:
        return (
            f"This document carries {characters:,} characters, above the "
            f"{presets.EVIDENCE_READ_CHARACTERS:,} one reading covers. It is "
            "reported rather than read in part, because a vocabulary built from "
            "half a document records absence for pages nobody read."
        )
    media = evidence_read_media(workspace, document_id, scope)
    if len(media) > presets.EVIDENCE_READ_VISUAL_MEDIA:
        return (
            f"This document routes {len(media)} page images to a single reading, "
            f"above the {presets.EVIDENCE_READ_VISUAL_MEDIA} one call carries."
        )
    return None


def has_evidence_reading(workspace: Workspace, document_id: str) -> bool:
    """Whether the read is done with this document.

    A third state, and it has to exist. ``has_usable_analysis`` asks two
    questions — does the stored ``schema_ref`` still match the live schema, and
    does the type stamped on it still match the assignment — and an *unstamped*
    reading has no ``schema_ref`` to answer either with. It is therefore not
    "usable" by that test, correctly: it is a reading and not yet evidence. But
    a read whose units were generated from that test would re-read every
    document on each re-expansion within the same run.

    So: a reading exists when a structured analysis carries either a master
    reference (read, awaiting its type's stamp) or a current schema stamp (read
    and stamped). Both mean the same thing to the *read* — this document has
    been read under the vocabulary its siblings are being read under.
    """

    record = document_analysis.generated_record(workspace, document_id)
    if record is None:
        return False
    if str(record.get("analysis_profile") or "") != "structured":
        return False
    document_type = document_classification.document_type(workspace, document_id)
    if str(record.get("master_ref") or ""):
        # Read, awaiting its type's stamp — but only if it was read under the
        # type this document now carries. A retype leaves the reading perfectly
        # present and made against the wrong vocabulary, which is the same
        # half-applied correction ``is_current_for`` exists to catch one stage
        # later.
        return str(record.get("master_type") or "") == str(document_type or "")
    return document_schemas.is_current_for(
        workspace, record.get("schema_ref"), document_type
    )


def _readable_evidence(workspace: Workspace, scope: dict) -> list[str]:
    """Evidence documents this run reads, in type-then-document order.

    Both gates, the pair Phase 9 restored. Category says whether the engagement
    holds the document as transaction evidence; type says what it is. An
    approval matrix is genuinely a ``delegation_of_authority`` and genuinely
    still policy, and only one of those was once being asked.

    ``other`` is excluded here and lands in 4b.2, which coins a type for it. It
    is a transient state — a document is ``other`` until something reads it and
    names it — not a terminal one.
    """

    # ``revise_vocabulary`` widens the document scope to whole types, which is
    # the honest price of rebuilding a vocabulary and the thing the action exists
    # to make deliberate. Every other pass reads what it was scoped to.
    widened = _revision_documents(workspace, scope) if _rebuilding(scope) else None
    scoped = widened or set(
        _expand_segmented_ids(workspace, corpus_scope(workspace, scope).document_ids)
    )
    return [
        str(document.get("id"))
        for document in document_classification.transaction_evidence(workspace)
        if str(document.get("id")) in scoped
        and document_classification.is_classified(workspace, str(document.get("id")))
        and not document_classification.is_other(workspace, str(document.get("id")))
        and analyzable(workspace, str(document.get("id"))) is not None
    ]


def _evidence_read_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every evidence document in scope has been read under its type's master."""

    document_scope = corpus_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    documents = _readable_evidence(workspace, scope)
    pending = [
        document_id
        for document_id in documents
        if not has_evidence_reading(workspace, document_id)
    ]
    details = {
        "evidence": len(documents),
        "read": len(documents) - len(pending),
        "types": document_classification.types_for_induction(workspace),
    }
    if not pending:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (
            f"{counted(len(pending), 'evidence document')} "
            f"{verb(len(pending), 'has', 'have')} not been read",
        ),
        details=details,
    )


def _evidence_read_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per evidence document, keyed ``<type>:<document>``.

    Units execute in sorted id order, so keying the type first puts a type's
    documents in one contiguous run for free — which is what lets the master
    accumulate in a sensible order and bounds the late-field sweep. The
    contiguity is a convenience, not the stamp's correctness condition: the
    stamp is a dependent capability and runs after the whole stage settles.
    """

    known = {str(item.get("id")): item for item in workspace.documents}
    forced = _forced(scope)
    targeted = _revision_documents(workspace, scope)
    units: list[UnitSpec] = []
    for document_id in _readable_evidence(workspace, scope):
        if not forced and has_evidence_reading(workspace, document_id):
            continue
        if forced and targeted is not None and document_id not in targeted:
            continue

        document_type = document_classification.document_type(workspace, document_id)
        master = document_masters.master(workspace, document_type)
        units.append(
            UnitSpec(
                semantic_unit_id("evidence_read", document_type, document_id),
                "document_evidence_read",
                f"Read evidence — {known[document_id].get('title') or document_id}",
                (f"document:{document_id}",),
                {
                    "document_type": document_type,
                    "document_id": document_id,
                    "title": str(known[document_id].get("title") or ""),
                    # The vocabulary this document is read against travels on the
                    # input, so a master that moved while its siblings were read
                    # moves this unit's ``input_sha1`` and the document is read
                    # again rather than reduced under names it never saw.
                    "master_ref": str(master.get("master_ref") or ""),
                    "vocabulary_mode": vocabulary_mode(scope),
                },
            )
        )
    return units


def _documents_evidence_read() -> Capability:
    return Capability(
        "documents.evidence_read",
        "document_masters",
        "Evidence readings",
        "document_evidence_read",
        documents_workflow.dependencies("documents.evidence_read"),
        _evidence_read_ready,
        _evidence_read_units,
        context={"document_evidence_read": "documents.evidence_read"},
        # SEQUENTIAL, and this one is the mechanism rather than a concession.
        # A serialized unit sees its predecessor's work by rebinding against
        # committed workspace state; the parallel path binds every unit before
        # running any of them, so a unit's input is resolved at stage start and
        # can never see what a sibling settled. Per-document calls can only agree
        # about a vocabulary if they are not independent — which is why "make the
        # read parallel and lock the master" is not an option: the reads would
        # not be wrong about the master, they would never have been shown it.
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=(),
    )


def unread_documents_of_type(
    workspace: Workspace, document_type: str, scope: dict
) -> list[str]:
    """Evidence documents of one type that this run has no reading for.

    The stamp's correctness condition, asked per type. A master built from eight
    of eighteen documents is not the type's vocabulary, and stamping it writes a
    ``schema_version`` claiming otherwise.
    """

    read = set(document_masters.master(workspace, document_type).get("documents_read") or [])
    return [
        document_id
        for document_id in _readable_evidence(workspace, scope)
        if document_classification.document_type(workspace, document_id) == document_type
        and document_id not in read
    ]


def _types_awaiting_stamp(workspace: Workspace, scope: dict) -> list[str]:
    """Types carrying a complete master whose vocabulary is not yet a schema.

    ``types_awaiting_schema``'s counterpart: same shape, different predicate.

    **A type whose documents were not all read is not offered for stamping**,
    and that guard belongs *here* rather than on the capability edge. It was on
    the edge, which made it a claim about the whole stage: one bank statement
    failing on a dangling citation blocked every stamp in the corpus, and
    ``fx_contract`` and ``payment_instruction`` — both read cleanly, both
    corroborated by two documents — got no schema either. The plan puts the
    guarantee on *the type*: a read that dies at document 9 leaves that type
    with no vocabulary and no evidence, and says so. It does not cost a
    different type its vocabulary, because nothing about that type failed.
    """

    targeted = _revision_types(workspace, scope)
    return [
        document_type
        for document_type in document_masters.types_with_master(workspace)
        if (targeted is None or document_type in targeted)
        and not unread_documents_of_type(workspace, document_type, scope)
        and (
            _forced(scope)
            or document_schemas.load_schema(workspace, document_type) is None
            or not _stamp_current(workspace, document_type)
        )
    ]


def _stamp_current(workspace: Workspace, document_type: str) -> bool:
    """Whether the stored schema already says what the master says.

    ``save_schema`` is a no-op when the meaning has not moved, so a stamp that
    runs anyway costs nothing and bumps nothing — but expanding a unit for it on
    every re-expansion would make the capability never settle.
    """

    schema = document_schemas.load_schema(workspace, document_type)
    if schema is None:
        return False
    master = document_masters.master(workspace, document_type)
    accepted_fields, held_entries = document_schemas.partition_candidate_fields(
        workspace, document_type, master, prior=schema
    )
    expected_hash = document_schemas.canonical_sha256(
        document_schemas.meaning(document_type, accepted_fields)
    )
    return (
        str(schema.get("schema_hash") or "") == expected_hash
        and document_schemas.held_signature(schema.get("held_fields"))
        == document_schemas.held_signature(held_entries)
    )


def _schemas_stamped_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every type the corpus's evidence carries has a current schema.

    Measured against the types those documents actually carry, exactly as the
    induced-schema readiness was: a type nothing carries needs no schema, and a
    type only planning material carries needs none either.
    """

    inducible = document_classification.types_for_induction(workspace)
    awaiting = [
        document_type
        for document_type in inducible
        if document_schemas.load_schema(workspace, document_type) is None
    ]
    stamped = document_schemas.list_schemas(workspace)
    # Reported rather than inferred from the gap: a type left unstamped because
    # one of its documents could not be read is a different problem from one
    # nothing has read yet, and they are repaired in different places.
    incomplete = {
        document_type: unread_documents_of_type(workspace, document_type, scope)
        for document_type in inducible
    }
    details = {
        "types_for_induction": inducible,
        "stamped": len(stamped),
        "types_with_unread_documents": {
            document_type: len(unread)
            for document_type, unread in incomplete.items()
            if unread
        },
        "low_confidence": [
            record["document_type"] for record in stamped if record.get("low_confidence")
        ],
    }
    if awaiting:
        return Readiness(
            "missing",
            (
                f"{counted(len(awaiting), 'document type')} "
                f"{verb(len(awaiting), 'has', 'have')} no stamped schema",
            ),
            details=details,
        )
    return Readiness("satisfied", details=details)


def _schemas_stamped_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per type carrying a master with no current schema.

    Keyed ``document_schema:<type>`` — the same id the freeze used — so the
    executor's artifact ref, its postcondition and every receipt keyed on it
    keep their meaning across the change.
    """

    return [
        UnitSpec(
            semantic_unit_id("document_schema", document_type),
            "document_schema_stamp",
            f"Stamp vocabulary — {document_types.label(document_type)}",
            tuple(
                f"document:{document_id}"
                for document_id in document_masters.master(
                    workspace, document_type
                ).get("documents_read")
                or []
            ),
            {"document_type": document_type},
        )
        for document_type in _types_awaiting_stamp(workspace, scope)
    ]


def _documents_schemas_stamped() -> Capability:
    return Capability(
        "documents.schemas_stamped",
        "document_schemas",
        "Document schemas",
        "document_schema_stamp",
        documents_workflow.dependencies("documents.schemas_stamped"),
        _schemas_stamped_ready,
        _schemas_stamped_units,
        # No model turn. The stamp reads the finished master, calls
        # ``save_schema`` once, and back-stamps the type's readings — all through
        # ``commit_local``, the shape the freeze binder already used when its
        # samples agreed.
        context=None,
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=(),
    )


def preparation_model_turns(workspace: Workspace, scope: dict) -> int:
    """Model turns the stages *before* analysis will spend for this scope.

    These were model-backed stages of the same workflow sitting entirely outside
    the document budget's arithmetic, which was sized from chunks and documents
    alone. On a one-document refresh that was the whole failure: seven turns, six
    of them gone on schema work, and the analysis it was asked for never reached.

    Under 4b.1 the terms move in both directions and leaving it stale reproduces
    the failure it was written for. Categorization is unchanged. The sample pass
    and its reconcile call are gone; in their place is a turn for *every*
    evidence document, which is a much larger number. The stamp adds nothing —
    it takes no model turn at all. And the analysis budget that follows shrinks,
    because evidence documents leave the chunk path entirely: their reading is
    the extraction pass.

    Counted rather than expanded. The unit builders carry each document's text
    with them, and a budget has no use for it.
    """

    transcriptions = len(_pages_transcribed_units(workspace, scope)) * 2
    if workspace.kind == AUDIT_PLAN_WORKSPACE_KIND:
        # The narrative branch never segments, types or reads evidence packs.
        return transcriptions
    document_scope = resolve_document_scope(workspace, scope)
    scoped = set(_expand_segmented_ids(workspace, document_scope.document_ids))
    evidence_ids = {
        str(document.get("id"))
        for document in document_classification.transaction_evidence(workspace)
    }
    if _forced(scope):
        # Forcing widens which documents are re-asked, not what the question
        # applies to: ``_classified_units`` re-classifies scoped transaction
        # evidence and leaves prose alone, so counting the whole scope here
        # would buy turns for units that are never expanded.
        classifications = len(scoped & evidence_ids)
    else:
        classifications = len(
            {
                document_id
                for document_id in (
                    *document_classification.unclassified_ids(workspace),
                    *document_classification.reclassifiable_ids(workspace),
                )
                if document_id in scoped
            }
        )
    # One per evidence document the read will expand for, times what a *failed*
    # one is allowed to cost. A repair is a model turn like any other, and the
    # read takes two of them where the other document workers take one — so a
    # budget counting one turn per read would be short by a factor of three on
    # exactly the run that needs it most. ``revise_vocabulary`` widens the
    # document set to the targeted documents' whole types, which is the honesty
    # the split is for: re-reading eighteen payment instructions to fix one
    # document's vocabulary is expensive, and it is what the repair costs.
    segmentations = len(_segmented_units(workspace, scope)) * 2
    readings = len(_evidence_read_units(workspace, scope)) * (
        1 + READ_REPAIR_ATTEMPTS
    )
    # The stamp is deliberately absent. It reads the finished master, calls
    # ``save_schema``, and back-stamps — no model sees any of it.
    return transcriptions + segmentations + classifications + readings


# --------------------------------------------------------------------------- #
# documents.analysis_chunks_ready (P9.4 / P9.5)
# --------------------------------------------------------------------------- #
def _prose_documents(workspace: Workspace, scope: dict) -> list[str]:
    """The documents this pass analyses: everything that is not evidence.

    ``analysis_chunks_ready`` carries planning prose under 4b.1, and transaction
    evidence has its own pass in both modalities — text chunks and visual pages
    alike. Leaving evidence here would analyse it twice under two vocabularies,
    which is the drift the read removes, relocated.

    The exclusion is by *category*, which is the gate Phase 9 restored and the
    one this capability still needs. A document the engagement does not hold as
    transaction evidence is prose whatever its type says it is: an approval
    matrix is genuinely a ``delegation_of_authority`` and genuinely still policy,
    and routing it to a record dump replaces the narrative planning consumes.

    **An uncategorized document is not prose — it is undecided, and it expands
    to nothing.** Treating a blank category as "not evidence" is the inverse of
    the default ``_planning_relevant`` takes, and it has to be, because
    ``ensure_stage_units`` only ever *adds* units: a stage expanded before
    ``documents.categorized`` has run keeps whatever it materialized then, and
    re-expansion cannot withdraw it. Measured on the treasury corpus: at routing
    time nothing carried a category, all nine documents looked like prose, nine
    chunk units were written into the stage, and their reductions later
    overwrote all eight structured readings with narrative ones — a document
    read twice under two vocabularies, with the second silently winning. The
    capability's dependency on ``documents.categorized`` is what makes expanding
    to nothing safe: by the time it legitimately runs, every document has an
    answer.
    """

    classifiable = {
        str(document.get("id"))
        for document in document_classification.classifiable(workspace)
    }
    prose: list[str] = []
    for document_id in resolve_document_scope(workspace, scope).document_ids:
        category = document_classification.category(workspace, document_id)
        if category:
            if category not in intake.EVIDENCE_DOCUMENT_CATEGORIES:
                prose.append(document_id)
            continue
        if document_service.cached_extraction(workspace, document_id) is None:
            # Text has not been extracted yet, so the category question has not
            # been *asked*. Undecided, and it expands to nothing.
            continue
        if document_id not in classifiable:
            # Extracted, and carries no page-one text to read a category from —
            # an image-only PDF, a PNG, a failed extraction. It will never be
            # categorized, so the question is settled rather than pending, and
            # excluding it here would leave it analysed by nothing at all. Its
            # visual pages are exactly what this pass still handles.
            prose.append(document_id)
    return prose


def _chunks_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Chunk maps are run-local, so readiness is the outcome they feed.

    A chunk analysis is an input to the reduced artifact, never a durable
    engagement record: the only thing outside the run that can show the mapping
    happened is the generated analysis itself. Readiness therefore reports
    existence of that artifact, and the scheduler's own durable unit state — not
    a workspace probe — is what stops a resumed run from re-mapping a chunk it
    already paid for.
    """
    document_scope = resolve_document_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    prose = _prose_documents(workspace, scope)
    pending = [
        document_id
        for document_id in prose
        if not has_usable_analysis(workspace, document_id)
        and analyzable(workspace, document_id) is not None
        and bool(analysis_unit_specs(workspace, document_id, scope))
    ]
    details = {
        "documents": len(prose),
        "unanalyzed": len(pending),
        "evidence_excluded": len(document_scope.document_ids) - len(prose),
    }
    if not pending:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(pending), 'document')} {verb(len(pending), 'has', 'have')} no analysed source chunks",),
        details=details,
    )


def _chunk_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per bounded source chunk of every document still to analyze.

    Expansion is empty until ``documents.text_ready`` has cached an extraction,
    which is exactly what the scheduler's re-expansion between stages is for: a
    stage that materialized empty at routing time fans out for real once its
    prerequisite has run.
    """
    known = {str(item.get("id")): item for item in workspace.documents}
    forced = _forced(scope)
    units: list[UnitSpec] = []
    for document_id in _prose_documents(workspace, scope):
        if not forced and has_usable_analysis(workspace, document_id):
            continue
        title = known[document_id].get("title") or document_id
        for chunk in analysis_unit_specs(workspace, document_id, scope):
            visual = chunk["kind"] == "document_visual_page_analysis"
            pages = [int(p) for p in (chunk.get("pages") or [chunk["page"]])]
            page_label = (
                f"pages {pages[0]}–{pages[-1]}"
                if len(pages) > 1
                else f"page {pages[0]}"
            )
            units.append(
                UnitSpec(
                    (
                        semantic_unit_id(
                            "document_chunk",
                            document_id,
                            chunk.get("unit_key") or chunk["id"],
                        )
                        if not visual
                        else semantic_unit_id(
                            "document_visual_page",
                            document_id,
                            chunk["page"],
                            chunk["prepared_set_identity"],
                        )
                    ),
                    chunk["kind"],
                    (
                        f"Analyze {title} — {page_label}"
                        if not visual
                        else f"Analyze visual page — {title}, page {chunk['page']}"
                    ),
                    (f"document:{document_id}",),
                    {
                        "document_id": document_id,
                        "page": chunk["page"],
                        **(
                            {
                                "unit_text_sha": chunk.get("unit_text_sha") or "",
                                "pages": pages,
                                "start_character": chunk["start_character"],
                                "end_character": chunk["end_character"],
                            }
                            if not visual
                            else {
                                "chunk_id": chunk["id"],
                                "frame": chunk["frame"],
                                "prepared_set_identity": chunk[
                                    "prepared_set_identity"
                                ],
                                "unsupported_reason": chunk[
                                    "unsupported_reason"
                                ],
                            }
                        ),
                    },
                )
            )
    return units


def _documents_analysis_chunks_ready() -> Capability:
    return Capability(
        "documents.analysis_chunks_ready",
        "document_chunks",
        "Document chunk analysis",
        "document_chunk_analysis",
        documents_workflow.dependencies("documents.analysis_chunks_ready"),
        _chunks_ready,
        _chunk_units,
        context={
            "document_chunk_analysis": "documents.analysis_chunk",
            "document_visual_page_analysis": "documents.analysis_visual_page",
            "document_structured_analysis": "documents.analysis_structured",
        },
        # Chunks are independent of each other and never commit, so they are the
        # one capability whose units the scheduler may run concurrently.
        barrier="all_settled_parallel",
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.analysis_groups_merged
# --------------------------------------------------------------------------- #
def _groups_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Intermediate group digests are run-local and needed only when chunks overflow one merge."""
    document_scope = resolve_document_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    planned = scope.get("document_analysis_groups") or {}
    forced = _forced(scope)
    prose = _prose_documents(workspace, scope)
    pending = [
        group
        for document_id in prose
        if forced or not has_usable_analysis(workspace, document_id)
        for group in (planned.get(document_id) or [])
    ]
    details = {
        "documents": len(prose),
        "groups": len(pending),
    }
    if not pending:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(pending), 'document group')} awaiting consolidation",),
        details=details,
    )


def _group_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One parallel unit per planned contiguous chunk group; empty when chunks fit one merge."""
    planned = scope.get("document_analysis_groups") or {}
    if not planned:
        return []
    known = {str(item.get("id")): item for item in workspace.documents}
    forced = _forced(scope)
    units: list[UnitSpec] = []
    for document_id in _prose_documents(workspace, scope):
        if not forced and has_usable_analysis(workspace, document_id):
            continue
        title = known[document_id].get("title") or document_id
        for group in planned.get(document_id) or []:
            group_id = str(group.get("group_id") or "")
            pages = [int(p) for p in group.get("pages") or []]
            page_label = (
                f"pages {pages[0]}–{pages[-1]}"
                if len(pages) > 1
                else (f"page {pages[0]}" if pages else group_id)
            )
            section_titles = [
                str(section).strip()
                for section in group.get("section_titles") or []
                if str(section or "").strip()
            ]
            parent_path = [
                str(part).strip()
                for part in group.get("parent_path") or []
                if str(part or "").strip()
            ]
            section_hint = (
                f"{section_titles[0]} ({page_label})"
                if len(section_titles) == 1
                else page_label
            )
            units.append(
                UnitSpec(
                    semantic_unit_id("document_group", document_id, group_id),
                    "document_analysis_group_merge",
                    f"Consolidate group — {title} ({section_hint})",
                    (f"document:{document_id}",),
                    {
                        "document_id": document_id,
                        "group_id": group_id,
                        "chunk_ids": [str(cid) for cid in group.get("chunk_ids") or []],
                        "pages": pages,
                        **({"section_titles": section_titles} if section_titles else {}),
                        **({"parent_path": parent_path} if parent_path else {}),
                    },
                )
            )
    return units


def _documents_analysis_groups_merged() -> Capability:
    return Capability(
        "documents.analysis_groups_merged",
        "document_groups",
        "Document group consolidation",
        "document_analysis_group_merge",
        documents_workflow.dependencies("documents.analysis_groups_merged"),
        _groups_ready,
        _group_units,
        context="documents.analysis_group_merge",
        barrier="all_settled_parallel",
        # Load-bearing, not boilerplate. The group plan only exists once the
        # chunk maps have settled, so at routing time ``_groups_ready`` sees no
        # plan and reports satisfied, and ``workflow.materialize`` would reuse
        # (drop) this stage under ``reuse_existing``. It is scheduled because
        # ``documents.analysis_chunks_ready`` produces the ``documents`` basis
        # key and is scheduled first, which invalidates this capability. Narrow
        # this key and large documents silently lose their first merge level.
        invalidate_on=("documents",),
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.analysis_generated (P9.6 / P9.7)
# --------------------------------------------------------------------------- #
def _generated_ready(workspace: Workspace, scope: dict) -> Readiness:
    document_scope = resolve_document_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    # Prose only. Transaction evidence has its own pass, which commits the same
    # analysis artifact directly rather than reducing chunk proposals into one —
    # and a reading that is not yet stamped has no ``schema_ref``, so counting it
    # here would leave this outcome permanently unmet and block planning behind a
    # reduction that is never going to run.
    prose = _prose_documents(workspace, scope)
    analyzed = [
        document_id
        for document_id in prose
        if has_usable_analysis(workspace, document_id)
    ]
    # A document with no extractable text is deliberately *not* treated as
    # satisfied. It has no analysis and never will without auditor action, so the
    # outcome stays unmet and its unit settles for review; reporting it is the
    # whole point of scoping the document into the request.
    pending = [
        document_id
        for document_id in prose
        if document_id not in analyzed
    ]
    details = {
        "documents": len(prose),
        "generated": len(analyzed),
        "evidence_read": sum(
            1
            for document_id in document_scope.document_ids
            if document_id not in prose and has_evidence_reading(workspace, document_id)
        ),
    }
    if not pending:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(pending), 'document')} {verb(len(pending), 'has', 'have')} no generated analysis",),
        details=details,
    )


def _generated_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    known = {str(item.get("id")): item for item in workspace.documents}
    forced = _forced(scope)
    return [
        UnitSpec(
            semantic_unit_id("document_analysis", document_id),
            "document_analysis_reduction",
            f"Consolidate analysis — {known[document_id].get('title') or document_id}",
            (f"document:{document_id}",),
            {"document_id": document_id},
        )
        for document_id in _prose_documents(workspace, scope)
        if forced or not has_usable_analysis(workspace, document_id)
    ]


def _documents_analysis_generated() -> Capability:
    return Capability(
        "documents.analysis_generated",
        "document_analysis",
        "Document analysis",
        "document_analysis_reduction",
        documents_workflow.dependencies("documents.analysis_generated"),
        _generated_ready,
        _generated_units,
        context="documents.analysis_reduction",
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# documents.analysis_reviewed (P9.8)
# --------------------------------------------------------------------------- #
def _reviewed_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Generated and auditor-reviewed are separate outcomes, deliberately.

    A generated summary is never evidence that a control operated, so nothing the
    agent does can satisfy this outcome. It is satisfied only by the auditor's own
    review decision recorded through the Documents tab.
    """
    document_scope = resolve_document_scope(workspace, scope)
    blocked = _unknown_documents(document_scope)
    if blocked is not None:
        return blocked
    pending = [
        document_id
        for document_id in document_scope.document_ids
        if has_generated_analysis(workspace, document_id)
        and str(
            document_analysis.load_review(workspace, document_id).get("review_state")
            or ""
        )
        != "reviewed"
    ]
    details = {
        "documents": len(document_scope.document_ids),
        "awaiting_review": len(pending),
    }
    if not pending:
        return Readiness("satisfied", details=details)
    return Readiness(
        "review_required",
        (f"{len(pending)} generated analysis/analyses await auditor review",),
        details=details,
    )


def _review_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    document_scope = resolve_document_scope(workspace, scope)
    known = {str(item.get("id")): item for item in workspace.documents}
    return [
        UnitSpec(
            semantic_unit_id("document_review", document_id),
            "document_analysis_review",
            f"Auditor review — {known[document_id].get('title') or document_id}",
            (f"document:{document_id}",),
            {"document_id": document_id},
        )
        for document_id in document_scope.document_ids
        if has_generated_analysis(workspace, document_id)
        and str(
            document_analysis.load_review(workspace, document_id).get("review_state")
            or ""
        )
        != "reviewed"
    ]


def _documents_analysis_reviewed() -> Capability:
    return Capability(
        "documents.analysis_reviewed",
        "document_review",
        "Document analysis review",
        "document_analysis_review",
        documents_workflow.dependencies("documents.analysis_reviewed"),
        _reviewed_ready,
        _review_units,
        context=None,
        invalidate_on=("documents",),
    
        produces=("document",),
        accepts_refs=("document",),
    )


# Declared auditor-judgment checkpoint for this group. An unscoped request over a
# document library larger than the bounded fallback is a question only the
# auditor can settle, and it must be settled before any capability fans out
# against a guessed scope.
DOCUMENT_SCOPE_CHECKPOINT = "document_scope"
STAGE_CHECKPOINTS: dict[str, str] = {
    "documents.text_ready": DOCUMENT_SCOPE_CHECKPOINT,
    "documents.pages_transcribed": DOCUMENT_SCOPE_CHECKPOINT,
    "documents.outline_ready": DOCUMENT_SCOPE_CHECKPOINT,
    "documents.analysis_chunks_ready": DOCUMENT_SCOPE_CHECKPOINT,
}


# --------------------------------------------- documents.requirements_mapped
#
# The gap assessment (framework 4d): one requirement register's coverage
# column, filled requirement by requirement against the policies and
# procedures it names. The register and its column exist before the run — the
# command that starts one makes them (``requirement_registers.from_document``
# and ``gap_column``) — because a capability never persists; this stage only
# fills cells, and never one an auditor filled.
def _regulation_source(workspace: Workspace, scope: dict) -> tuple[str | None, str | None]:
    """The source regulation a scope names, else the first in scope."""
    known = {str(item.get("id")): item for item in workspace.documents}
    explicit = str(scope.get("source_document_id") or "").strip()
    if explicit:
        if explicit not in known:
            return None, f"Source document '{explicit}' not found."
        return explicit, None
    doc_scope = resolve_document_scope(workspace, scope)
    for pool in (list(doc_scope.document_ids) or sorted(known), sorted(known)):
        for doc_id in pool:
            doc = known.get(doc_id)
            if doc and str(doc.get("category") or "").lower() == "regulation":
                return doc_id, None
    return None, "Select a source regulation document (or categorize a document as 'regulation')."


def _gap_targets(
    workspace: Workspace, scope: dict, source_id: str | None
) -> tuple[list[str], str | None]:
    """The documents a gap assessment reads against: the ones named, else
    every non-evidence document in scope but the source."""
    known = {str(item.get("id")): item for item in workspace.documents}
    raw_targets = [
        str(value or "").strip()
        for value in (scope.get("target_document_ids") or [])
        if str(value or "").strip()
    ]
    if raw_targets:
        unknown = [tid for tid in raw_targets if tid not in known]
        if unknown:
            return [], f"Target document '{unknown[0]}' not found."
        target_ids = sorted({tid for tid in raw_targets if tid != source_id})
    else:
        doc_scope = resolve_document_scope(workspace, scope)
        pool = list(doc_scope.document_ids) or sorted(known)
        target_ids = sorted(
            {
                doc_id
                for doc_id in pool
                if doc_id != source_id
                and doc_id in known
                and str(known[doc_id].get("category") or "").lower()
                not in intake.EVIDENCE_DOCUMENT_CATEGORIES
            }
        )
    if not target_ids:
        return [], "Select at least one target policy or procedure document to map against."
    return target_ids, None


def _named_register(scope: dict) -> tuple[str, str | None]:
    """The register a scope names: its ``register_id`` (the page's run
    context), else a ``requirement_register:<id>`` ref (how the steering loop
    names one). A ref accepted and then ignored assessed the first regulation
    in scope instead of the register asked about."""

    explicit = str(scope.get("register_id") or "").strip()
    if explicit:
        return explicit, None
    named = list(
        dict.fromkeys(
            item.strip()
            for kind, separator, item in (
                str(value or "").strip().partition(":") for value in scope.get("target_refs") or []
            )
            if separator and kind == "requirement_register" and item.strip()
        )
    )
    if len(named) > 1:
        return "", "Name one requirement register per gap assessment."
    return (named[0] if named else ""), None


def resolve_requirement_mapping_scope(
    workspace: Workspace, scope: dict
) -> tuple[dict | None, dict | None, list[str], str | None]:
    """Resolve ``(register, coverage column, target document ids, error)``.

    The register is the one a scope names, else the one made from the source
    regulation; the targets are the ones named, else every non-evidence
    document in scope; the column is the register's coverage column for
    exactly those targets. ``documents.requirements_registered`` makes the
    register and the column; until it has, the error says which is missing.
    """
    register_id, error = _named_register(scope)
    if error:
        return None, None, [], error
    if register_id:
        register = requirement_registers.find(workspace, register_id)
        if register is None:
            return None, None, [], f"Requirement register '{register_id}' not found."
        source_id = str((register.get("source") or {}).get("document_id") or "") or None
    else:
        source_id, error = _regulation_source(workspace, scope)
        if error or not source_id:
            return None, None, [], error
        register = requirement_registers.document_register(workspace, source_id)
    target_ids, error = _gap_targets(workspace, scope, source_id)
    if error:
        return register, None, [], error
    if register is None:
        return None, None, target_ids, "No requirement register has been made from the regulation yet."
    column = requirement_registers.find_gap_column(register, target_ids)
    if column is None:
        return register, None, target_ids, (
            f"Register '{register.get('title')}' has no coverage column for these documents yet."
        )
    return register, column, target_ids, None


def _gap_scope_state(workspace: Workspace, scope: dict) -> tuple[str, str, dict]:
    """Where a gap assessment's register stands: ``ready`` (the register and
    its column exist), ``owed`` (``documents.requirements_registered`` has
    them to make), ``nothing`` (the regulation states no requirement) or
    ``blocked`` (the scope names something that is not there)."""
    register, column, target_ids, error = resolve_requirement_mapping_scope(workspace, scope)
    details = {
        "register_id": (register or {}).get("id"),
        "column_id": (column or {}).get("id"),
        "target_document_ids": target_ids,
    }
    if column is not None:
        if (register.get("source") or {}).get("complete", True) is False:
            return "owed", "The register has not taken every requirement of its regulation yet", details
        return "ready", "", details
    if not target_ids:
        return "blocked", error or "Gap assessment scope is invalid.", details
    if register is not None:
        return "owed", error or "", details
    source_id, source_error = _regulation_source(workspace, scope)
    if source_error or not source_id:
        return "blocked", source_error or "Gap assessment scope is invalid.", details
    details["source_document_id"] = source_id
    if not document_analysis.current_section_notes(workspace, source_id):
        return "owed", "Source document section notes have not been generated yet", details
    if not document_requirements.requirements_from_section_notes(workspace, source_id):
        return "nothing", "", details
    return "owed", error or "", details


def checklist_source(workspace: Workspace, scope: dict) -> str | None:
    """The one document a register is asked for with nothing to assess it
    against: the register is then a checklist made from it.

    A gap assessment always names what it reads against (or a register to
    assess), so a scope naming exactly one document, no targets and no
    register can only be asking for that document's requirements as a list
    to answer. The document's category does not matter: a checklist is made
    from a policy as readily as from a regulation.
    """

    if scope.get("target_document_ids") or scope.get("gap_assessment"):
        return None
    register_id, error = _named_register(scope)
    if register_id or error:
        return None
    named = _requested_ids(scope)
    return named[0] if len(named) == 1 else None


def _checklist_state(workspace: Workspace, source_id: str) -> tuple[str, str, dict]:
    """Where a checklist from ``source_id`` stands, in ``_gap_scope_state``'s
    vocabulary."""

    details: dict = {"source_document_id": source_id, "checklist": True}
    document = next(
        (item for item in workspace.documents if str(item.get("id")) == source_id), None
    )
    if document is None:
        return "blocked", f"Document '{source_id}' not found.", details
    register = requirement_registers.document_register(workspace, source_id)
    if register is not None:
        details["register_id"] = register.get("id")
        if (register.get("source") or {}).get("complete", True) and (
            requirement_registers.answer_columns(register)
        ):
            return "ready", "", details
        return "owed", "The register has no column to answer its requirements in yet", details
    if not document_analysis.current_section_notes(workspace, source_id):
        return "owed", "The document's section notes have not been generated yet", details
    if not document_requirements.requirements_from_section_notes(workspace, source_id):
        title = str(document.get("title") or document.get("source") or source_id)
        return "nothing", (
            f"The analysis of '{title}' extracted no requirement, so there is "
            "nothing to make a checklist from."
        ), details
    return "owed", "", details


def _registered_scope_state(workspace: Workspace, scope: dict) -> tuple[str, str, dict]:
    if scope.get("checklist") and not scope.get("gap_assessment"):
        # Scoping a checklist from a register: the register is the source,
        # and there is nothing to make — not a coverage column for whatever
        # documents happen to be in scope.
        register_id, error = _named_register(scope)
        if error:
            return "blocked", error, {}
        if register_id:
            record = requirement_registers.find(workspace, register_id)
            if record is None:
                return "blocked", f"Requirement register '{register_id}' not found.", {}
            details = {"register_id": register_id, "checklist_register": True}
            if not requirement_registers.answer_columns(record):
                return "owed", "The register has no column to answer its requirements in yet", details
            return "ready", "", details
    source = checklist_source(workspace, scope)
    if source is not None:
        return _checklist_state(workspace, source)
    return _gap_scope_state(workspace, scope)


def _requirements_registered_ready(workspace: Workspace, scope: dict) -> Readiness:
    state, reason, details = _registered_scope_state(workspace, scope)
    if state == "nothing" and details.get("checklist"):
        # Asked for a checklist, a document that states no requirement is an
        # answer the auditor needs, not a stage satisfied with nothing in it.
        return Readiness("blocked", (reason,), details=details)
    if state == "blocked":
        return Readiness("blocked", (reason,))
    if state == "owed":
        return Readiness("missing", (reason,), details=details)
    return Readiness("satisfied", details=details)


def _requirements_registered_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    state, _reason, details = _registered_scope_state(workspace, scope)
    if state != "owed":
        return []
    if details.get("checklist_register"):
        register_id = str(details["register_id"])
        return [
            UnitSpec(
                semantic_unit_id("requirement_register", register_id, "checklist"),
                "requirement_register_prepared",
                "Make the register a checklist",
                (f"requirement_register:{register_id}",),
                {"register_id": register_id, "checklist_register": True},
            )
        ]
    if details.get("checklist"):
        source = str(details["source_document_id"])
        return [
            UnitSpec(
                semantic_unit_id("requirement_register", source, "checklist"),
                "requirement_register_prepared",
                "Make a checklist from the document's requirements",
                (f"document:{source}",),
                {"register_id": details.get("register_id"), "checklist_document_id": source},
            )
        ]
    subject = str(
        details.get("register_id") or details.get("source_document_id") or ""
    )
    targets = list(details.get("target_document_ids") or [])
    return [
        UnitSpec(
            semantic_unit_id("requirement_register", subject, *targets),
            "requirement_register_prepared",
            "Make the requirement register and its coverage column",
            tuple(
                f"document:{doc_id}"
                for doc_id in dict.fromkeys(
                    [*([details["source_document_id"]] if details.get("source_document_id") else []), *targets]
                )
            ),
            {"register_id": details.get("register_id"), "target_document_ids": targets},
        )
    ]


def _documents_requirements_registered() -> Capability:
    return Capability(
        "documents.requirements_registered",
        "requirement_register",
        "Requirement register",
        "requirement_register_prepared",
        documents_workflow.dependencies("documents.requirements_registered"),
        _requirements_registered_ready,
        _requirements_registered_units,
        invalidate_on=("documents",),
        produces=("requirement_register",),
        accepts_refs=("document", "requirement_register"),
    )


def _owed_requirement_count(workspace: Workspace, scope: dict, *, force: bool) -> tuple[int, int]:
    """``(total, owed)`` requirements of a gap assessment, counted before
    its register exists from the regulation's extracted requirements."""
    register, column, _targets, _error = resolve_requirement_mapping_scope(workspace, scope)
    if register is not None and column is not None:
        total = len(requirement_registers.items(register))
        owed = requirement_registers.items_to_assess(workspace, register, column, force=force)
        return total, len(owed)
    if register is not None:
        total = len(requirement_registers.items(register))
        return total, total
    source_id, error = _regulation_source(workspace, scope)
    if error or not source_id:
        return 0, 0
    total = len(document_requirements.requirements_from_section_notes(workspace, source_id))
    return total, total


def requirement_mapping_unit_ceiling(workspace: Workspace, scope: dict) -> int:
    """Per-stage unit ceiling required by the register's requirements."""
    total, _owed = _owed_requirement_count(workspace, scope, force=False)
    return min(1_000, max(250, total + 25)) if total else 0


def requirement_mapping_model_turns(workspace: Workspace, scope: dict) -> int:
    """Estimated model turns (1 judgment + up to 1 repair) for owed requirements."""
    _total, owed = _owed_requirement_count(workspace, scope, force=_forced(scope))
    return 2 * owed


def _requirements_mapped_ready(workspace: Workspace, scope: dict) -> Readiness:
    state, reason, details = _gap_scope_state(workspace, scope)
    if state == "blocked":
        return Readiness("blocked", (reason,))
    if state == "nothing":
        return Readiness("satisfied", details={**details, "total_requirements": 0, "mapped": 0})
    if state == "owed":
        return Readiness("missing", (reason or "The requirement register is not made yet",), details=details)
    register, column, target_ids, _error = resolve_requirement_mapping_scope(workspace, scope)
    total = len(requirement_registers.items(register))
    owed = requirement_registers.items_to_assess(workspace, register, column)
    details = {
        "register_id": register["id"],
        "column_id": column["id"],
        "target_document_ids": target_ids,
        "total_requirements": total,
        "mapped": total - len(owed),
        "pending": len(owed),
    }
    if not owed:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (
            f"{counted(len(owed), 'requirement')} of {total} "
            f"{verb(len(owed), 'has', 'have')} not been assessed against these documents",
        ),
        details=details,
    )


def requirement_for_unit(
    workspace: Workspace, unit: dict
) -> tuple[dict, dict, dict, int] | None:
    """``(register, column, item, position)`` a gap-assessment unit was
    expanded for, or ``None`` when any of them is gone.

    The id is ``gap_assessment:<register>:<column>:<item>`` with each part
    slugified (``4.1`` becomes ``4-1``), and a unit's input payload never
    reaches its binder, so slugs are compared, never the raw id text.
    """
    parts = str(unit.get("id") or "").split(":")
    if len(parts) != 4:
        return None
    _kind, register_slug, column_slug, item_slug = parts
    register = next(
        (
            record for record in requirement_registers.registers(workspace)
            if slugify(str(record.get("id"))) == register_slug
        ),
        None,
    )
    if register is None:
        return None
    column = next(
        (
            value for value in requirement_registers.gap_columns(register)
            if slugify(str(value.get("id"))) == column_slug
        ),
        None,
    )
    found = next(
        (
            (position, item)
            for position, item in enumerate(requirement_registers.items(register), start=1)
            if slugify(str(item.get("id"))) == item_slug
        ),
        None,
    )
    if column is None or found is None:
        return None
    return register, column, found[1], found[0]


def _requirements_mapped_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    register, column, target_ids, error = resolve_requirement_mapping_scope(workspace, scope)
    if error or register is None or column is None:
        return []
    parents = tuple(f"document:{tid}" for tid in target_ids)
    units: list[UnitSpec] = []
    for index, item, _basis in requirement_registers.items_to_assess(
        workspace, register, column, force=_forced(scope)
    ):
        short = str(item.get("requirement") or "").strip()
        if len(short) > 72:
            short = short[:69] + "..."
        units.append(
            UnitSpec(
                semantic_unit_id("gap_assessment", register["id"], column["id"], item["id"]),
                "document_requirement_mapping",
                f"Assess requirement {item['id']} — {short}",
                parents,
                {
                    "register_id": register["id"],
                    "column_id": column["id"],
                    "item_id": str(item["id"]),
                    "requirement_index": index,
                    "target_document_ids": target_ids,
                },
            )
        )
    return units


def _documents_requirements_mapped() -> Capability:
    return Capability(
        "documents.requirements_mapped",
        "document_requirements",
        "Gap assessment",
        "document_requirement_mapping",
        documents_workflow.dependencies("documents.requirements_mapped"),
        _requirements_mapped_ready,
        _requirements_mapped_units,
        context={"document_requirement_mapping": "documents.requirement_mapping"},
        barrier="all_settled_parallel",
        invalidate_on=("documents",),
        produces=("requirement_register",),
        accepts_refs=("document", "requirement_register"),
    )


# ---------------------------------------------- documents.checklist_scoped
#
# A checklist is a register answered per instance; this scopes it. Under the
# auditor's instruction, each requirement of the register is judged checkable
# against one instance (a question and what to inspect) or entity-wide (left
# out, with the reason), into the register's scope column
# (``requirement_registers.SCOPE_KIND``). The register is the one named, or
# the one ``documents.requirements_registered`` makes from the named document
# — any format the document pipeline reads — so a checklist is that stage and
# this one, as a gap assessment is that stage and ``requirements_mapped``.
# The register's items are cut into fixed batches
# (``requirement_registers.SCOPE_BATCH_SIZE``), one model turn each.
def resolve_checklist_scope(
    workspace: Workspace, scope: dict
) -> tuple[dict | None, str, str | None, str | None]:
    """``(register, instruction, error, pending)``: ``error`` when the scope
    cannot be scoped at all, ``pending`` when the register is still to be made
    from the named document."""

    register_id, error = _named_register(scope)
    if error:
        return None, "", error, None
    if register_id:
        register = requirement_registers.find(workspace, register_id)
        if register is None:
            return None, "", f"Requirement register '{register_id}' not found.", None
    else:
        source_id = checklist_source(workspace, {**scope, "gap_assessment": False})
        if not source_id:
            return None, "", (
                "Name the requirement register, or the one document, to scope a checklist from."
            ), None
        register = requirement_registers.document_register(workspace, source_id)
        if register is None:
            state, reason, _details = _checklist_state(workspace, source_id)
            if state in {"blocked", "nothing"}:
                return None, "", reason, None
            return None, "", None, (
                "The checklist's register has not been made from the document yet"
            )
    if not requirement_registers.items(register):
        return None, "", f"Register '{register.get('title')}' holds no requirements to scope.", None
    instruction = requirement_registers.scope_instruction(register, scope.get("instruction"))
    return register, instruction, None, None


def _checklist_scoped_ready(workspace: Workspace, scope: dict) -> Readiness:
    register, instruction, error, pending = resolve_checklist_scope(workspace, scope)
    if error:
        return Readiness("blocked", (error,))
    if register is None:
        return Readiness("missing", (pending or "The checklist's register is not there yet",))
    total = len(requirement_registers.items(register))
    owed = requirement_registers.items_to_scope(register, instruction)
    details = {
        "register_id": register["id"],
        "total_requirements": total,
        "scoped": total - len(owed),
        "pending": len(owed),
    }
    if not owed:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (
            f"{counted(len(owed), 'requirement')} of {total} "
            f"{verb(len(owed), 'has', 'have')} not been scoped for the checklist",
        ),
        details=details,
    )


def checklist_batch_for_unit(
    workspace: Workspace, unit: dict
) -> tuple[dict, list[tuple[int, dict]]] | None:
    """``(register, [(position, item)])`` a scope unit was expanded for, or
    ``None`` when the register or the batch's bounds are gone.

    The id is ``checklist_scope:<register>:<first item>:<last item>``,
    slugified, and a unit's input payload never reaches its binder, so the
    batch is found again by its bounds in the register's item list.
    """
    parts = str(unit.get("id") or "").split(":")
    if len(parts) != 4:
        return None
    _kind, register_slug, first_slug, last_slug = parts
    register = next(
        (
            record for record in requirement_registers.registers(workspace)
            if slugify(str(record.get("id"))) == register_slug
        ),
        None,
    )
    if register is None:
        return None
    for batch in requirement_registers.scope_batches(register):
        if (
            slugify(str(batch[0][1].get("id"))) == first_slug
            and slugify(str(batch[-1][1].get("id"))) == last_slug
        ):
            return register, batch
    return None


def _checklist_scoped_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    register, instruction, error, _pending = resolve_checklist_scope(workspace, scope)
    if error or register is None:
        return []
    owed = {
        str(item["id"])
        for _index, item, _basis in requirement_registers.items_to_scope(
            register, instruction, force=_forced(scope)
        )
    }
    units: list[UnitSpec] = []
    for batch in requirement_registers.scope_batches(register):
        if not any(str(item["id"]) in owed for _index, item in batch):
            continue
        first, last = str(batch[0][1]["id"]), str(batch[-1][1]["id"])
        units.append(
            UnitSpec(
                semantic_unit_id("checklist_scope", register["id"], first, last),
                "checklist_scope_batch",
                f"Scope requirements {first}–{last} for the checklist",
                (f"requirement_register:{register['id']}",),
                {
                    "register_id": register["id"],
                    "item_ids": [str(item["id"]) for _index, item in batch],
                    "pending": [str(item["id"]) for _index, item in batch if str(item["id"]) in owed],
                    "instruction": instruction,
                },
            )
        )
    return units


def checklist_scope_model_turns(workspace: Workspace, scope: dict) -> int:
    """Estimated model turns (1 draft + up to 1 repair) per owed batch. A
    register still to be made from a document is counted from the
    requirements its analysis extracted."""
    register, _instruction, error, pending = resolve_checklist_scope(workspace, scope)
    if error:
        return 0
    if register is None:
        source_id = checklist_source(workspace, {**scope, "gap_assessment": False})
        count = (
            len(document_requirements.requirements_from_section_notes(workspace, source_id))
            if source_id
            else 0
        )
        batches = -(-count // requirement_registers.SCOPE_BATCH_SIZE)
        return 2 * max(1, batches) if pending else 0
    return 2 * len(_checklist_scoped_units(workspace, scope))


def _documents_checklist_scoped() -> Capability:
    return Capability(
        "documents.checklist_scoped",
        "checklist_scope",
        "Checklist scope",
        "checklist_scope_batch",
        documents_workflow.dependencies("documents.checklist_scoped"),
        _checklist_scoped_ready,
        _checklist_scoped_units,
        context={"checklist_scope_batch": "documents.checklist_scope"},
        barrier="all_settled_parallel",
        produces=("requirement_register",),
        accepts_refs=("document", "requirement_register"),
    )


_BUILDERS = {
    "documents.text_ready": _documents_text_ready,
    "documents.pages_transcribed": _documents_pages_transcribed,
    "documents.outline_ready": _documents_outline_ready,
    "documents.categorized": _documents_categorized,
    "documents.segmented": _documents_segmented,
    "documents.types_classified": _documents_types_classified,
    "documents.evidence_read": _documents_evidence_read,
    "documents.schemas_stamped": _documents_schemas_stamped,
    "documents.analysis_chunks_ready": _documents_analysis_chunks_ready,
    "documents.analysis_groups_merged": _documents_analysis_groups_merged,
    "documents.analysis_generated": _documents_analysis_generated,
    "documents.analysis_reviewed": _documents_analysis_reviewed,
    "documents.requirements_registered": _documents_requirements_registered,
    "documents.requirements_mapped": _documents_requirements_mapped,
    "documents.checklist_scoped": _documents_checklist_scoped,
}


def capabilities() -> tuple[Capability, ...]:
    """Return this group's capability declarations in authoritative order."""

    return tuple(_BUILDERS[capability_id]() for capability_id in CAPABILITY_IDS)


__all__ = [
    "AUDIT_CAPABILITY_IDS",
    "CAPABILITY_IDS",
    "DOCUMENT_SCOPE_CHECKPOINT",
    "ELIGIBLE_TEXT_STATES",
    "ELIGIBLE_CONTENT_STATES",
    "MAX_SCOPE_DOCUMENTS",
    "STAGE_CHECKPOINTS",
    "DocumentScope",
    "analyzable",
    "analysis_unit_specs",
    "capabilities",
    "VOCABULARY_MODES",
    "chunk_specs",
    "corpus_scope",
    "evidence_read_media",
    "evidence_read_page_origins",
    "evidence_read_pages",
    "evidence_read_supplied_pages",
    "evidence_read_text",
    "has_evidence_reading",
    "has_generated_analysis",
    "has_usable_analysis",
    "preparation_model_turns",
    "page_limit",
    "requirement_for_unit",
    "requirement_mapping_model_turns",
    "requirement_mapping_unit_ceiling",
    "resolve_requirement_mapping_scope",
    "section_note_completion_allowance",
    "read_over_window",
    "transcribable_pages",
    "transcription_plan",
    "unsupported_visual_documents",
    "vocabulary_mode",
    "visual_page_limit",
    "resolve_document_scope",
    "scoped_documents",
]
