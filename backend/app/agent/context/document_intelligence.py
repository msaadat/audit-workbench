"""Shared read-only document intelligence provider and read-side profile descriptors.

Supplies bounded, source-grounded document readings and supporting source
passages to downstream consumers without duplicating profile branching or
mixing model-generated prose into verbatim source evidence.

Invariants enforced here:
- Strictly read-only: never invokes a model or mutates analyses, reviews, or
  assessments.
- Strict scoping: returns material only for the document IDs explicitly named
  by the caller; unknown IDs fail closed with :class:`WorkspaceError`.
- Active-reading authority: a pending refresh candidate awaiting auditor
  acceptance is reported in metadata and never silently consumed.
- Human-edit authority: when ``summary_override`` or ``audit_notes_override``
  is present, effective edited Markdown is served and superseded generated
  structured claims (such as ``planning_reading``) are never restored.
- Source vs. analysis separation: generated/edited readings and verbatim source
  passages are emitted as distinct records and distinct context candidates so
  downstream validators cannot self-validate numbers from generated prose.
- Citation-pairing invariant: under a tight character budget, structured claims
  and their supporting source excerpts are accounted for together, and the
  complete verified citation map for the reading remains available for
  deterministic source grounding.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ... import document_analysis, document_context, documents
from ...workspaces import Workspace, WorkspaceError
from .resolver import ContextCandidate

#: Neutral fallback text emitted when no planning implications were found.
#: Never treated as a structured observation or risk driver.
_NEUTRAL_PLANNING_NOTES = frozenset(
    {
        "no specific planning implications identified.",
        "nothing on the face of this document was reported as irregular.",
    }
)

_CITATION_ID_RE = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9_-]*)\]")
#: Distinct blocker reported when a refresh candidate awaits auditor acceptance
#: and no compatible current active reading is available.
CANDIDATE_PENDING_ACCEPTANCE = "candidate_pending_acceptance"
_FALLBACK_MODES = frozenset({"raw_pages", "excerpts", "none"})
_DEFAULT_RAW_PAGE_CHARACTERS = 1_000_000


# --------------------------------------------------------------------------- #
# Read-side profile descriptors
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ReadProfileExtraction:
    """Result of projecting one reading through a profile descriptor."""

    fields: dict[str, Any]
    citation_ids: tuple[str, ...]
    human_edited: bool = False
    superseded_structured_fields: bool = False
    omissions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReadProfileDescriptor:
    """Declarative read-side view of one document-analysis profile.

    Consumers ask for fields by name; the descriptor owns profile compatibility
    checks and projection rules so consumer code does not branch on profile IDs.
    """

    profile_id: str
    default_version: str
    supported_fields: tuple[str, ...]
    structured_fields: tuple[str, ...] = ()
    compatibility_check: Callable[[Mapping[str, Any], str | None], bool] | None = None
    extractor: Callable[
        [Mapping[str, Any], Mapping[str, Any], tuple[str, ...], bool],
        ReadProfileExtraction,
    ] | None = None

    def is_compatible(
        self,
        record: Mapping[str, Any] | None,
        *,
        required_version: str | None = None,
    ) -> bool:
        if not record:
            return False
        if self.compatibility_check is not None:
            return bool(self.compatibility_check(record, required_version))
        record_profile = str(
            record.get("reading_profile") or document_analysis.AUDIT_ENGAGEMENT
        )
        if record_profile != self.profile_id:
            return False
        if required_version is not None:
            return str(record.get("reading_profile_version") or "") == required_version
        return True

    def extract(
        self,
        effective: Mapping[str, Any],
        generated: Mapping[str, Any],
        *,
        include: tuple[str, ...],
        has_overrides: bool,
    ) -> ReadProfileExtraction:
        if self.extractor is None:
            raise ValueError(f"Read profile '{self.profile_id}' has no extractor.")
        return self.extractor(effective, generated, include, has_overrides)


def _referenced_citations_in_text(*texts: object) -> list[str]:
    found: list[str] = []
    for raw in texts:
        for match in _CITATION_ID_RE.findall(str(raw or "")):
            if match not in found:
                found.append(match)
    return found


def _collect_citation_ids_from_points(items: object) -> list[str]:
    ids: list[str] = []
    if isinstance(items, Mapping):
        for cid in items.get("citation_ids") or []:
            clean = str(cid or "").strip()
            if clean and clean not in ids:
                ids.append(clean)
        return ids
    if isinstance(items, list):
        for entry in items:
            if isinstance(entry, Mapping):
                for cid in entry.get("citation_ids") or []:
                    clean = str(cid or "").strip()
                    if clean and clean not in ids:
                        ids.append(clean)
    return ids


def _is_neutral_note(text: str) -> bool:
    clean = " ".join(str(text or "").strip().split()).casefold()
    return not clean or clean in _NEUTRAL_PLANNING_NOTES


def _annual_planning_compatible(
    record: Mapping[str, Any], required_version: str | None
) -> bool:
    if record.get("reading_profile") != document_analysis.ANNUAL_PLANNING:
        return False
    expected_version = required_version or document_analysis.PLAN_PROMPT_VERSION
    if str(record.get("reading_profile_version") or "") != expected_version:
        return False
    return bool(record.get("planning_reading"))


def _extract_annual_planning(
    effective: Mapping[str, Any],
    generated: Mapping[str, Any],
    include: tuple[str, ...],
    has_overrides: bool,
) -> ReadProfileExtraction:
    del generated  # Never restore superseded generated planning_reading on edits.
    fields: dict[str, Any] = {}
    citation_ids: list[str] = []
    omissions: list[str] = []

    if has_overrides:
        # Human edits supersede generated structured points. Serve effective
        # Markdown and never resurrect generated planning_reading fields.
        summary_md = str(effective.get("summary_markdown") or "").strip()
        notes_md = str(effective.get("audit_notes_markdown") or "").strip()
        if summary_md:
            fields["summary_markdown"] = summary_md
        if notes_md and not _is_neutral_note(notes_md):
            fields["audit_notes_markdown"] = notes_md
        for cid in _referenced_citations_in_text(summary_md, notes_md):
            if cid not in citation_ids:
                citation_ids.append(cid)
        superseded_requested = [
            name
            for name in include
            if name
            in {
                "executive_summary",
                "developments",
                "outlook",
                "uncertainties",
                "risk_drivers",
            }
        ]
        if superseded_requested:
            omissions.append(
                "Structured fields ("
                + ", ".join(superseded_requested)
                + ") were superseded by human edits; supplied effective edited text instead."
            )
        return ReadProfileExtraction(
            fields=fields,
            citation_ids=tuple(citation_ids),
            human_edited=True,
            superseded_structured_fields=bool(superseded_requested),
            omissions=tuple(omissions),
        )

    planning_reading = effective.get("planning_reading")
    planning_map = planning_reading if isinstance(planning_reading, Mapping) else {}
    for name in include:
        if name == "supporting_excerpts":
            continue
        if name == "executive_summary":
            point = planning_map.get("executive_summary")
            if isinstance(point, Mapping):
                fields["executive_summary"] = {
                    "text": str(point.get("text") or "").strip(),
                    "citation_ids": [
                        str(c) for c in point.get("citation_ids") or [] if str(c)
                    ],
                }
                for cid in _collect_citation_ids_from_points(point):
                    if cid not in citation_ids:
                        citation_ids.append(cid)
        elif name in {"developments", "outlook", "uncertainties"}:
            raw_list = planning_map.get(name) or []
            points = [
                {
                    "text": str(item.get("text") or "").strip(),
                    "citation_ids": [
                        str(c) for c in item.get("citation_ids") or [] if str(c)
                    ],
                }
                for item in raw_list
                if isinstance(item, Mapping) and str(item.get("text") or "").strip()
            ]
            fields[name] = points
            for cid in _collect_citation_ids_from_points(points):
                if cid not in citation_ids:
                    citation_ids.append(cid)
        elif name == "risk_drivers":
            raw_drivers = planning_map.get("risk_drivers") or []
            drivers = [
                {
                    "driver": str(item.get("driver") or "").strip(),
                    "possible_exposure": str(item.get("possible_exposure") or "").strip(),
                    "planning_question": str(item.get("planning_question") or "").strip(),
                    "citation_ids": [
                        str(c) for c in item.get("citation_ids") or [] if str(c)
                    ],
                }
                for item in raw_drivers
                if isinstance(item, Mapping) and str(item.get("driver") or "").strip()
            ]
            # Empty list when no exposure applies; never inject neutral prose.
            fields["risk_drivers"] = drivers
            for cid in _collect_citation_ids_from_points(drivers):
                if cid not in citation_ids:
                    citation_ids.append(cid)
        elif name == "summary_markdown":
            summary_md = str(effective.get("summary_markdown") or "").strip()
            fields["summary_markdown"] = summary_md
            for cid in _referenced_citations_in_text(summary_md):
                if cid not in citation_ids:
                    citation_ids.append(cid)
        elif name == "audit_notes_markdown":
            notes_md = str(effective.get("audit_notes_markdown") or "").strip()
            fields["audit_notes_markdown"] = "" if _is_neutral_note(notes_md) else notes_md
            if fields["audit_notes_markdown"]:
                for cid in _referenced_citations_in_text(notes_md):
                    if cid not in citation_ids:
                        citation_ids.append(cid)

    return ReadProfileExtraction(
        fields=fields,
        citation_ids=tuple(citation_ids),
        human_edited=False,
        superseded_structured_fields=False,
        omissions=tuple(omissions),
    )


def _audit_engagement_compatible(
    record: Mapping[str, Any], required_version: str | None
) -> bool:
    record_profile = str(
        record.get("reading_profile") or document_analysis.AUDIT_ENGAGEMENT
    )
    if record_profile != document_analysis.AUDIT_ENGAGEMENT:
        return False
    if required_version is not None:
        return str(record.get("prompt_version") or "") == required_version
    return True


def _extract_audit_engagement(
    effective: Mapping[str, Any],
    generated: Mapping[str, Any],
    include: tuple[str, ...],
    has_overrides: bool,
) -> ReadProfileExtraction:
    del generated
    fields: dict[str, Any] = {}
    citation_ids: list[str] = []

    for name in include:
        if name == "supporting_excerpts":
            continue
        if name == "abstract":
            text = str(
                effective.get("abstract_markdown")
                or effective.get("summary_markdown")
                or ""
            ).strip()
            fields["abstract"] = text
            for cid in _referenced_citations_in_text(text):
                if cid not in citation_ids:
                    citation_ids.append(cid)
        elif name == "summary_markdown":
            text = str(effective.get("summary_markdown") or "").strip()
            fields["summary_markdown"] = text
            for cid in _referenced_citations_in_text(text):
                if cid not in citation_ids:
                    citation_ids.append(cid)
        elif name == "audit_notes_markdown":
            text = str(effective.get("audit_notes_markdown") or "").strip()
            fields["audit_notes_markdown"] = "" if _is_neutral_note(text) else text
            if fields["audit_notes_markdown"]:
                for cid in _referenced_citations_in_text(text):
                    if cid not in citation_ids:
                        citation_ids.append(cid)
        elif name == "derived_text_markdown":
            text = str(effective.get("derived_text_markdown") or "").strip()
            fields["derived_text_markdown"] = text

    return ReadProfileExtraction(
        fields=fields,
        citation_ids=tuple(citation_ids),
        human_edited=has_overrides,
        superseded_structured_fields=False,
    )


class ReadProfileRegistry:
    """Registry of read-side document-analysis profile descriptors."""

    def __init__(self) -> None:
        self._profiles: dict[str, ReadProfileDescriptor] = {}

    def register(self, descriptor: ReadProfileDescriptor) -> ReadProfileDescriptor:
        pid = str(descriptor.profile_id or "").strip()
        if not pid:
            raise ValueError("Read profile id must be non-empty.")
        self._profiles[pid] = descriptor
        return descriptor

    def get(self, profile_id: str) -> ReadProfileDescriptor:
        pid = str(profile_id or "").strip()
        if pid not in self._profiles:
            raise ValueError(f"Unknown document reading profile '{pid}'.")
        return self._profiles[pid]

    def all(self) -> tuple[ReadProfileDescriptor, ...]:
        return tuple(self._profiles.values())


READ_PROFILES = ReadProfileRegistry()
READ_PROFILES.register(
    ReadProfileDescriptor(
        profile_id=document_analysis.ANNUAL_PLANNING,
        default_version=document_analysis.PLAN_PROMPT_VERSION,
        supported_fields=(
            "executive_summary",
            "developments",
            "outlook",
            "uncertainties",
            "risk_drivers",
            "summary_markdown",
            "audit_notes_markdown",
            "supporting_excerpts",
        ),
        structured_fields=(
            "executive_summary",
            "developments",
            "outlook",
            "uncertainties",
            "risk_drivers",
        ),
        compatibility_check=_annual_planning_compatible,
        extractor=_extract_annual_planning,
    )
)
READ_PROFILES.register(
    ReadProfileDescriptor(
        profile_id=document_analysis.AUDIT_ENGAGEMENT,
        default_version=document_analysis.ANALYSIS_PROMPT_VERSION,
        supported_fields=(
            "abstract",
            "summary_markdown",
            "audit_notes_markdown",
            "derived_text_markdown",
            "supporting_excerpts",
        ),
        structured_fields=(),
        compatibility_check=_audit_engagement_compatible,
        extractor=_extract_audit_engagement,
    )
)


# --------------------------------------------------------------------------- #
# Request and response models
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class DocumentIntelligenceRequest:
    """Typed read-only request for bounded document intelligence."""

    document_ids: tuple[str, ...]
    profile: str
    include: tuple[str, ...]
    fallback: str = "raw_pages"
    excerpt_query: str | None = None
    require_reviewed: bool = False
    require_complete_coverage: bool = False
    required_profile_version: str | None = None
    max_characters: int | None = None
    purpose: str = "document_intelligence"

    def __post_init__(self) -> None:
        descriptor = READ_PROFILES.get(self.profile)
        cleaned_ids = tuple(
            dict.fromkeys(str(doc_id or "").strip() for doc_id in self.document_ids if str(doc_id or "").strip())
        )
        cleaned_include = tuple(
            dict.fromkeys(str(field_name or "").strip() for field_name in self.include if str(field_name or "").strip())
        )
        if not cleaned_include:
            raise ValueError("document_intelligence.include must request at least one field.")
        unknown = [name for name in cleaned_include if name not in descriptor.supported_fields]
        if unknown:
            raise ValueError(
                f"Field '{unknown[0]}' is not supported by reading profile '{descriptor.profile_id}'."
            )
        if self.fallback not in _FALLBACK_MODES:
            raise ValueError(
                f"Unsupported fallback '{self.fallback}'; expected one of {sorted(_FALLBACK_MODES)}."
            )
        if self.max_characters is not None:
            if isinstance(self.max_characters, bool) or not isinstance(self.max_characters, int) or self.max_characters <= 0:
                raise ValueError("document_intelligence.max_characters must be a positive integer.")
        object.__setattr__(self, "document_ids", cleaned_ids)
        object.__setattr__(self, "include", cleaned_include)
        object.__setattr__(self, "profile", descriptor.profile_id)


@dataclass(frozen=True)
class SupportingExcerpt:
    """One verified source passage, visual anchor, or fallback page."""

    document_id: str
    citation_id: str
    page: int | None
    text: str
    source_sha1: str
    evidence_kind: str  # verbatim_text | visual_description | model_generated_transcription | raw_page | search_excerpt
    anchor_status: str  # verified | moved | visual | unanchored | missing_page | raw_page | search_excerpt
    resolved_page: int | None = None
    tile_order: int | None = None

    @property
    def grounds_source_figures(self) -> bool:
        """Whether this excerpt carries source-grounded text/evidence suitable for figure checks."""
        return self.anchor_status in {"verified", "moved", "visual", "raw_page", "search_excerpt"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "citation_id": self.citation_id,
            "page": self.page,
            **({"resolved_page": self.resolved_page} if self.resolved_page is not None and self.resolved_page != self.page else {}),
            **({"tile_order": self.tile_order} if self.tile_order is not None else {}),
            "text": self.text,
            "source_sha1": self.source_sha1,
            "evidence_kind": self.evidence_kind,
            "anchor_status": self.anchor_status,
        }


@dataclass(frozen=True)
class DocumentIntelligenceItem:
    """Resolved read-only intelligence package for one document."""

    document_id: str
    title: str
    source_sha1: str
    mode: str  # reading | edited_reading | fallback_raw_pages | fallback_excerpts | unavailable
    profile: str
    profile_version: str | None
    analysis_id: str | None
    analysis_content_sha1: str | None
    validity_state: str | None
    review_state: str
    review_revision: int
    has_overrides: bool
    human_edited: bool
    superseded_structured_fields: bool
    pending_candidate_id: str | None
    coverage_state: str
    analyzed_pages: tuple[int, ...]
    omitted_pages: tuple[int, ...]
    reading: dict[str, Any]
    supporting_excerpts: tuple[SupportingExcerpt, ...]
    #: Complete verified supporting excerpts for the active reading before any
    #: prompt budget trimming, enabling truncation-safe downstream validation.
    all_verified_excerpts: tuple[SupportingExcerpt, ...] = ()
    fallback_reason: str | None = None
    blocker: str | None = None
    omissions: tuple[str, ...] = ()
    trimmed: bool = False
    effective_edits_sha1: str = ""

    def dependency_record(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "source_sha1": self.source_sha1,
            "mode": self.mode,
            "analysis_id": self.analysis_id,
            "analysis_content_sha1": self.analysis_content_sha1,
            "profile": self.profile,
            "profile_version": self.profile_version,
            "review_revision": self.review_revision,
            "has_overrides": self.has_overrides,
            "effective_edits_sha1": self.effective_edits_sha1,
        }


@dataclass(frozen=True)
class DocumentIntelligenceResult:
    """Resolved read-only intelligence across a bounded selection of documents."""

    profile: str
    items: tuple[DocumentIntelligenceItem, ...]
    omissions: tuple[str, ...] = ()
    trimmed: bool = False

    def by_document(self) -> dict[str, DocumentIntelligenceItem]:
        return {item.document_id: item for item in self.items}

    def verified_excerpts_by_document(self) -> dict[str, list[dict[str, Any]]]:
        """Source-grounded excerpts per document (excluding unanchored items and generated prose)."""
        out: dict[str, list[dict[str, Any]]] = {}
        for item in self.items:
            pool = item.all_verified_excerpts or item.supporting_excerpts
            grounded = [ex.to_dict() for ex in pool if ex.grounds_source_figures]
            if grounded:
                out[item.document_id] = grounded
        return out

    def dependency_fingerprint(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "documents": [item.dependency_record() for item in self.items],
        }

    def blockers(self) -> list[dict[str, Any]]:
        """Distinct blockers (e.g. ``candidate_pending_acceptance``) across resolved documents."""
        return [
            {
                "document_id": item.document_id,
                "blocker": item.blocker,
                "fallback_reason": item.fallback_reason,
                **({"pending_candidate_id": item.pending_candidate_id} if item.pending_candidate_id else {}),
            }
            for item in self.items
            if item.blocker
        ]


# --------------------------------------------------------------------------- #
# Citation verification against current extracted source text
# --------------------------------------------------------------------------- #


def _normalize_ws(text: str) -> str:
    return " ".join(str(text or "").split())


def _extract_pages_by_number(workspace: Workspace, document_id: str) -> dict[int, tuple[str, str]]:
    """Return ``{page_no: (raw_text, structured_markdown)}`` from current extraction."""
    try:
        extracted = documents.extract_document(workspace, document_id)
    except Exception:
        return {}
    pages: dict[int, tuple[str, str]] = {}
    for page in extracted.get("pages") or []:
        try:
            page_no = int(page.get("page") or 0)
        except (TypeError, ValueError):
            continue
        if page_no <= 0:
            continue
        raw_text = str(page.get("text") or "")
        md_text = str(page.get("markdown") or page.get("structured_markdown") or "")
        pages[page_no] = (raw_text, md_text)
    return pages


def _matches_page(excerpt: str, raw_text: str, md_text: str) -> bool:
    if not excerpt:
        return False
    norm_excerpt = _normalize_ws(excerpt)
    if not norm_excerpt:
        return False
    for candidate_text in (raw_text, md_text):
        if not candidate_text:
            continue
        if excerpt in candidate_text or norm_excerpt in _normalize_ws(candidate_text):
            return True
    if md_text:
        plain_md = document_analysis.markdown_plain_text(md_text)
        if plain_md and norm_excerpt in _normalize_ws(plain_md):
            return True
    return False


def _verify_citation(
    citation: Mapping[str, Any],
    *,
    document_id: str,
    source_sha1: str,
    pages_by_no: Mapping[int, tuple[str, str]],
) -> SupportingExcerpt:
    cid = str(citation.get("id") or "").strip()
    raw_page = citation.get("page")
    page_no: int | None = None
    if raw_page is not None:
        try:
            page_no = int(raw_page)
        except (TypeError, ValueError):
            page_no = None

    if str(citation.get("kind") or "").strip() == "visual":
        description = str(
            citation.get("description") or citation.get("excerpt") or ""
        ).strip()
        tile_raw = citation.get("tile_order")
        tile_order = int(tile_raw) if isinstance(tile_raw, int) else None
        return SupportingExcerpt(
            document_id=document_id,
            citation_id=cid,
            page=page_no,
            resolved_page=page_no,
            tile_order=tile_order,
            text=description,
            source_sha1=str(citation.get("source_sha1") or source_sha1),
            evidence_kind="visual_description",
            anchor_status="visual",
        )

    excerpt = str(citation.get("excerpt") or "").strip()
    evidence_kind = (
        "model_generated_transcription"
        if citation.get("evidence_kind") == "model_generated_transcription"
        else "verbatim_text"
    )
    cit_sha1 = str(citation.get("source_sha1") or source_sha1)

    if not pages_by_no:
        # No extracted text layer (e.g., pure visual transcript or unextracted).
        if evidence_kind == "model_generated_transcription" and excerpt:
            return SupportingExcerpt(
                document_id=document_id,
                citation_id=cid,
                page=page_no,
                resolved_page=page_no,
                text=excerpt,
                source_sha1=cit_sha1,
                evidence_kind=evidence_kind,
                anchor_status="verified",
            )
        return SupportingExcerpt(
            document_id=document_id,
            citation_id=cid,
            page=page_no,
            text=excerpt,
            source_sha1=cit_sha1,
            evidence_kind=evidence_kind,
            anchor_status="missing_page",
        )

    if page_no is not None and page_no in pages_by_no:
        raw_text, md_text = pages_by_no[page_no]
        start = citation.get("start_character")
        end = citation.get("end_character")
        origin = str(citation.get("origin") or "")
        span_target = md_text if origin == "structured_markdown" and md_text else raw_text
        if (
            isinstance(start, int)
            and isinstance(end, int)
            and 0 <= start < end <= len(span_target)
        ):
            span_slice = span_target[start:end]
            stored_hash = str(citation.get("stored_excerpt_hash") or "")
            plain_slice = (
                document_analysis.markdown_plain_text(span_slice) or span_slice
                if origin == "structured_markdown"
                else span_slice
            )
            if (
                _normalize_ws(span_slice) == _normalize_ws(excerpt)
                or _normalize_ws(plain_slice) == _normalize_ws(excerpt)
                or (
                    stored_hash
                    and hashlib.sha1(span_slice.encode("utf-8")).hexdigest() == stored_hash
                )
            ):
                return SupportingExcerpt(
                    document_id=document_id,
                    citation_id=cid,
                    page=page_no,
                    resolved_page=page_no,
                    text=excerpt,
                    source_sha1=cit_sha1,
                    evidence_kind=evidence_kind,
                    anchor_status="verified",
                )
        if _matches_page(excerpt, raw_text, md_text):
            # Found on the same page even if offsets shifted.
            anchor_status = "moved" if isinstance(start, int) and isinstance(end, int) else "verified"
            return SupportingExcerpt(
                document_id=document_id,
                citation_id=cid,
                page=page_no,
                resolved_page=page_no,
                text=excerpt,
                source_sha1=cit_sha1,
                evidence_kind=evidence_kind,
                anchor_status=anchor_status,
            )

    # Search other pages in deterministic page order to detect moved citations.
    for other_page in sorted(pages_by_no):
        if other_page == page_no:
            continue
        raw_text, md_text = pages_by_no[other_page]
        if _matches_page(excerpt, raw_text, md_text):
            return SupportingExcerpt(
                document_id=document_id,
                citation_id=cid,
                page=page_no,
                resolved_page=other_page,
                text=excerpt,
                source_sha1=cit_sha1,
                evidence_kind=evidence_kind,
                anchor_status="moved",
            )

    if page_no is None or page_no not in pages_by_no:
        return SupportingExcerpt(
            document_id=document_id,
            citation_id=cid,
            page=page_no,
            text=excerpt,
            source_sha1=cit_sha1,
            evidence_kind=evidence_kind,
            anchor_status="missing_page",
        )

    return SupportingExcerpt(
        document_id=document_id,
        citation_id=cid,
        page=page_no,
        text=excerpt,
        source_sha1=cit_sha1,
        evidence_kind=evidence_kind,
        anchor_status="unanchored",
    )


def _resolve_citations(
    workspace: Workspace,
    document_id: str,
    source_sha1: str,
    citations: Iterable[Mapping[str, Any]],
    wanted_ids: Iterable[str] | None,
) -> tuple[tuple[SupportingExcerpt, ...], list[str]]:
    by_id: dict[str, Mapping[str, Any]] = {}
    ordered_ids: list[str] = []
    for raw in citations or ():
        if not isinstance(raw, Mapping):
            continue
        cid = str(raw.get("id") or "").strip()
        if cid and cid not in by_id:
            by_id[cid] = raw
            ordered_ids.append(cid)

    target_ids = list(dict.fromkeys(wanted_ids)) if wanted_ids is not None else ordered_ids
    if not target_ids:
        return (), []

    pages_by_no = _extract_pages_by_number(workspace, document_id)
    excerpts: list[SupportingExcerpt] = []
    omissions: list[str] = []
    for cid in target_ids:
        raw = by_id.get(cid)
        if raw is None:
            omissions.append(f"Citation '{cid}' referenced by reading is missing from citation table.")
            continue
        verified = _verify_citation(
            raw,
            document_id=document_id,
            source_sha1=source_sha1,
            pages_by_no=pages_by_no,
        )
        if verified.anchor_status == "unanchored":
            omissions.append(
                f"Citation '{cid}' on page {verified.page} could not be anchored in current extracted text."
            )
        elif verified.anchor_status == "missing_page":
            omissions.append(
                f"Citation '{cid}' references page {verified.page}, which is missing from current extracted text."
            )
        excerpts.append(verified)
    return tuple(excerpts), omissions


# --------------------------------------------------------------------------- #
# Fallback retrieval (raw pages or search excerpts)
# --------------------------------------------------------------------------- #


def _fallback_raw_pages(
    workspace: Workspace,
    document_id: str,
    source_sha1: str,
    *,
    max_characters: int | None,
    purpose: str,
) -> tuple[tuple[SupportingExcerpt, ...], bool, list[str]]:
    context = document_context.get_document_context(
        workspace,
        document_id,
        "pages",
        pages=None,
        max_characters=max_characters or _DEFAULT_RAW_PAGE_CHARACTERS,
        purpose=purpose,
        stage=purpose,
        record_activity=False,
    )
    excerpts: list[SupportingExcerpt] = []
    for page in context.get("page_items") or []:
        text = str(page.get("text") or "").strip()
        if not text:
            continue
        page_no = int(page.get("page") or 0) or None
        origin = str(page.get("origin") or "")
        excerpts.append(
            SupportingExcerpt(
                document_id=document_id,
                citation_id=f"page:{page_no or 0}",
                page=page_no,
                resolved_page=page_no,
                text=text,
                source_sha1=str(context.get("source_sha1") or source_sha1),
                evidence_kind=(
                    "model_generated_transcription"
                    if origin == "vision_transcript"
                    else "raw_page"
                ),
                anchor_status="raw_page",
            )
        )
    trimmed = bool(context.get("trimmed"))
    omissions: list[str] = []
    if trimmed:
        omissions.append("Fallback raw pages were truncated to fit the character budget.")
    if not excerpts:
        omissions.append("No readable text pages were available for fallback.")
    return tuple(excerpts), trimmed, omissions


def _fallback_search_excerpts(
    workspace: Workspace,
    document_id: str,
    source_sha1: str,
    *,
    query: str | None,
    max_characters: int | None,
    purpose: str,
) -> tuple[tuple[SupportingExcerpt, ...], bool, list[str]]:
    clean_query = str(query or "").strip()
    if not clean_query:
        return (), False, ["Excerpt fallback requested without an excerpt_query."]
    context = document_context.get_document_context(
        workspace,
        document_id,
        "search_excerpts",
        query=clean_query,
        max_characters=max_characters or document_context.MAX_EXCERPT_CHARACTERS,
        purpose=purpose,
        stage=purpose,
        record_activity=False,
    )
    content = str(context.get("content") or "").strip()
    if not content:
        return (), False, ["No matching source excerpts were found for fallback."]
    citations = context.get("citations") or []
    excerpts: list[SupportingExcerpt] = []
    if citations:
        for idx, cit in enumerate(citations, start=1):
            text = str(cit.get("excerpt") or "").strip()
            if not text:
                continue
            page_no = int(cit.get("page") or 0) or None
            excerpts.append(
                SupportingExcerpt(
                    document_id=document_id,
                    citation_id=str(cit.get("id") or f"excerpt:{idx}"),
                    page=page_no,
                    resolved_page=page_no,
                    text=text,
                    source_sha1=str(cit.get("source_sha1") or source_sha1),
                    evidence_kind="search_excerpt",
                    anchor_status="search_excerpt",
                )
            )
    if not excerpts:
        pages = context.get("pages") or []
        excerpts.append(
            SupportingExcerpt(
                document_id=document_id,
                citation_id="excerpt:1",
                page=int(pages[0]) if pages else None,
                resolved_page=int(pages[0]) if pages else None,
                text=content,
                source_sha1=str(context.get("source_sha1") or source_sha1),
                evidence_kind="search_excerpt",
                anchor_status="search_excerpt",
            )
        )
    trimmed = bool(context.get("trimmed"))
    omissions = ["Fallback excerpts were truncated to fit the character budget."] if trimmed else []
    return tuple(excerpts), trimmed, omissions


# --------------------------------------------------------------------------- #
# Citation-paired budgeting for structured readings
# --------------------------------------------------------------------------- #


def _serialized_size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str))


def _apply_paired_budget(
    reading: dict[str, Any],
    excerpts: tuple[SupportingExcerpt, ...],
    *,
    include_excerpts: bool,
    max_characters: int | None,
) -> tuple[dict[str, Any], tuple[SupportingExcerpt, ...], bool, list[str]]:
    """Enforce ``max_characters`` while keeping included claims paired with their excerpts."""
    if max_characters is None:
        return reading, (excerpts if include_excerpts else ()), False, []

    excerpt_by_id = {ex.citation_id: ex for ex in excerpts}

    def total_size(r: Mapping[str, Any], ex_list: Iterable[SupportingExcerpt]) -> int:
        size = _serialized_size(r)
        if include_excerpts:
            size += sum(_serialized_size(ex.to_dict()) for ex in ex_list)
        return size

    def used_excerpts(r: Mapping[str, Any]) -> tuple[SupportingExcerpt, ...]:
        if not include_excerpts:
            return ()
        needed_ids: list[str] = []
        for value in r.values():
            if isinstance(value, str):
                for cid in _referenced_citations_in_text(value):
                    if cid not in needed_ids:
                        needed_ids.append(cid)
            else:
                for cid in _collect_citation_ids_from_points(value):
                    if cid not in needed_ids:
                        needed_ids.append(cid)
        if not needed_ids:
            return excerpts
        return tuple(excerpt_by_id[cid] for cid in needed_ids if cid in excerpt_by_id)

    current_excerpts = used_excerpts(reading)
    if total_size(reading, current_excerpts) <= max_characters:
        return reading, current_excerpts, False, []

    omissions: list[str] = []
    # Trim list-valued reading fields from lowest-priority tails first so that
    # every retained claim stays paired with all of its supporting excerpts.
    trimmed_reading: dict[str, Any] = {}
    for key, value in reading.items():
        if isinstance(value, list):
            trimmed_reading[key] = list(value)
        else:
            trimmed_reading[key] = value

    trim_order = ("uncertainties", "outlook", "developments", "risk_drivers")
    for field_name in trim_order:
        if field_name not in trimmed_reading or not isinstance(trimmed_reading[field_name], list):
            continue
        dropped = 0
        while trimmed_reading[field_name] and total_size(trimmed_reading, used_excerpts(trimmed_reading)) > max_characters:
            trimmed_reading[field_name].pop()
            dropped += 1
        if dropped:
            omissions.append(
                f"Omitted {dropped} '{field_name}' item(s) and their exclusive excerpts to fit budget ({max_characters} chars)."
            )
        if total_size(trimmed_reading, used_excerpts(trimmed_reading)) <= max_characters:
            return trimmed_reading, used_excerpts(trimmed_reading), True, omissions

    # If still over budget (e.g., edited Markdown or large single executive_summary),
    # trim prose fields cleanly and keep only fitting excerpts.
    for key in list(trimmed_reading):
        val = trimmed_reading[key]
        if isinstance(val, str) and len(val) > 200:
            remaining = max(120, max_characters - 200)
            trimmed_reading[key] = val[:remaining]
            omissions.append(f"Truncated '{key}' to fit budget ({max_characters} chars).")
            if total_size(trimmed_reading, used_excerpts(trimmed_reading)) <= max_characters:
                return trimmed_reading, used_excerpts(trimmed_reading), True, omissions

    fitting_excerpts: list[SupportingExcerpt] = []
    used_chars = _serialized_size(trimmed_reading)
    omitted_excerpts = 0
    for ex in used_excerpts(trimmed_reading):
        sz = _serialized_size(ex.to_dict())
        if used_chars + sz <= max_characters:
            fitting_excerpts.append(ex)
            used_chars += sz
        else:
            omitted_excerpts += 1
    if omitted_excerpts:
        omissions.append(
            f"Omitted {omitted_excerpts} supporting excerpt(s) to fit budget ({max_characters} chars); "
            "resolved citations remain available for source verification."
        )
    return trimmed_reading, tuple(fitting_excerpts), True, omissions


# --------------------------------------------------------------------------- #
# Public read-only entry point
# --------------------------------------------------------------------------- #


def _effective_edits_sha1(review: Mapping[str, Any]) -> str:
    payload = {
        "summary_override": review.get("summary_override"),
        "audit_notes_override": review.get("audit_notes_override"),
    }
    return hashlib.sha1(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _is_active_reading_current(
    workspace: Workspace,
    document: Mapping[str, Any],
    active: Mapping[str, Any],
    descriptor: ReadProfileDescriptor,
    *,
    required_version: str | None,
) -> tuple[bool, str | None]:
    if not descriptor.is_compatible(active, required_version=required_version):
        return False, "incompatible_profile"
    if str(active.get("source_sha1") or "") != str(document.get("sha1") or ""):
        return False, "stale_reading"
    extraction_path = workspace.root / "Documents" / ".extracted" / f"{document['id']}.json"
    extraction: dict[str, Any] = {}
    try:
        loaded = json.loads(extraction_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            extraction = loaded
    except (OSError, json.JSONDecodeError):
        extraction = {}
    expected_prompt_version = required_version or descriptor.default_version
    expected_cache = document_analysis.cache_identity(
        str(document.get("sha1") or ""),
        document_analysis.extracted_text_sha(extraction) if extraction else "",
        prompt_version=expected_prompt_version,
        prepared_media_set_hash=str(active.get("prepared_media_set_hash") or ""),
    )
    if str(active.get("cache_identity") or "") != expected_cache:
        return False, "stale_reading"
    return True, None


def _resolve_one_document(
    workspace: Workspace,
    document: Mapping[str, Any],
    request: DocumentIntelligenceRequest,
    descriptor: ReadProfileDescriptor,
    *,
    budget_remaining: int | None,
) -> DocumentIntelligenceItem:
    doc_id = str(document["id"])
    title = documents.display_name(document, doc_id)
    source_sha1 = str(document.get("sha1") or "")

    analysis = document_analysis.load_analysis(
        workspace, doc_id, document=dict(document), with_status=True
    )
    generated = analysis.get("generated")
    effective = analysis.get("effective")
    candidate = analysis.get("candidate")
    review = analysis.get("review") or {}
    status = analysis.get("status") or {}

    review_state = str(review.get("review_state") or "not_applicable")
    review_revision = int(review.get("revision") or 0)
    has_overrides = document_analysis.has_material_override(generated, review)
    pending_candidate_id = str(candidate.get("id") or "") if isinstance(candidate, Mapping) else None
    pending_candidate_id = pending_candidate_id or None
    edits_sha1 = _effective_edits_sha1(review)

    coverage = (effective or {}).get("coverage") if isinstance(effective, Mapping) else {}
    coverage = coverage if isinstance(coverage, Mapping) else {}
    coverage_state = str(coverage.get("state") or "none")
    analyzed_pages = tuple(int(p) for p in coverage.get("analyzed_pages") or [])
    omitted_pages = tuple(int(p) for p in coverage.get("omitted_pages") or [])

    fallback_reason: str | None = None
    if not generated or not effective:
        fallback_reason = (
            "pending_candidate_unaccepted" if pending_candidate_id else "missing_reading"
        )
    else:
        is_current, invalid_reason = _is_active_reading_current(
            workspace,
            document,
            generated,
            descriptor,
            required_version=request.required_profile_version,
        )
        if not is_current:
            if pending_candidate_id and invalid_reason == "stale_reading":
                fallback_reason = "stale_active_reading_with_pending_candidate"
            else:
                fallback_reason = invalid_reason
        elif request.require_reviewed and review_state != "reviewed":
            fallback_reason = "review_required"
        elif request.require_complete_coverage and coverage_state != "complete":
            fallback_reason = "partial_coverage_blocked"

    if fallback_reason is None and generated and effective:
        extracted = descriptor.extract(
            effective,
            generated,
            include=request.include,
            has_overrides=has_overrides,
        )
        include_excerpts = "supporting_excerpts" in request.include
        # Resolve citations referenced by the extracted fields (or all citations
        # when edited text has no inline markers).
        wanted_cids = list(extracted.citation_ids) if extracted.citation_ids else None
        all_excerpts, citation_omissions = _resolve_citations(
            workspace,
            doc_id,
            source_sha1,
            effective.get("citations") or (),
            wanted_cids,
        )
        # If human edits removed structured claims and no inline citations exist,
        # optionally retrieve source passages via excerpt_query.
        search_omissions: list[str] = []
        if extracted.human_edited and not all_excerpts and request.excerpt_query:
            all_excerpts, _, search_omissions = _fallback_search_excerpts(
                workspace,
                doc_id,
                source_sha1,
                query=request.excerpt_query,
                max_characters=budget_remaining,
                purpose=request.purpose,
            )

        paired_reading, paired_excerpts, trimmed, budget_omissions = _apply_paired_budget(
            extracted.fields,
            all_excerpts,
            include_excerpts=include_excerpts,
            max_characters=budget_remaining,
        )
        omissions = [
            *extracted.omissions,
            *citation_omissions,
            *search_omissions,
            *budget_omissions,
        ]
        if coverage_state == "partial" and omitted_pages:
            omissions.append(
                f"Active reading has partial coverage; omitted pages: {list(omitted_pages)}."
            )
        if pending_candidate_id:
            omissions.append(
                f"Pending candidate '{pending_candidate_id}' is awaiting acceptance; "
                "using compatible current active reading."
            )

        return DocumentIntelligenceItem(
            document_id=doc_id,
            title=title,
            source_sha1=source_sha1,
            mode="edited_reading" if extracted.human_edited else "reading",
            profile=str(generated.get("reading_profile") or descriptor.profile_id),
            profile_version=str(
                generated.get("reading_profile_version")
                or generated.get("prompt_version")
                or ""
            ) or None,
            analysis_id=str(generated.get("id") or "") or None,
            analysis_content_sha1=str(generated.get("content_sha1") or "") or None,
            validity_state="current",
            review_state=review_state,
            review_revision=review_revision,
            has_overrides=has_overrides,
            human_edited=extracted.human_edited,
            superseded_structured_fields=extracted.superseded_structured_fields,
            pending_candidate_id=pending_candidate_id,
            coverage_state=coverage_state,
            analyzed_pages=analyzed_pages,
            omitted_pages=omitted_pages,
            reading=paired_reading,
            supporting_excerpts=paired_excerpts,
            all_verified_excerpts=tuple(ex for ex in all_excerpts if ex.grounds_source_figures),
            fallback_reason=None,
            omissions=tuple(omissions),
            trimmed=trimmed,
            effective_edits_sha1=edits_sha1,
        )

    # Fallback path: never generate, never silently accept a pending candidate.
    omissions = [f"Reading unavailable for profile '{request.profile}': {fallback_reason}."]
    if pending_candidate_id:
        omissions.append(
            f"Pending candidate '{pending_candidate_id}' is awaiting auditor acceptance and was not consumed."
        )

    excerpts: tuple[SupportingExcerpt, ...] = ()
    trimmed = False
    mode = "unavailable"
    if request.fallback == "raw_pages":
        excerpts, trimmed, fb_omissions = _fallback_raw_pages(
            workspace,
            doc_id,
            source_sha1,
            max_characters=budget_remaining,
            purpose=request.purpose,
        )
        omissions.extend(fb_omissions)
        mode = "fallback_raw_pages" if excerpts else "unavailable"
    elif request.fallback == "excerpts":
        excerpts, trimmed, fb_omissions = _fallback_search_excerpts(
            workspace,
            doc_id,
            source_sha1,
            query=request.excerpt_query,
            max_characters=budget_remaining,
            purpose=request.purpose,
        )
        omissions.extend(fb_omissions)
        mode = "fallback_excerpts" if excerpts else "unavailable"

    blocker = (
        CANDIDATE_PENDING_ACCEPTANCE
        if pending_candidate_id
        and fallback_reason
        in {"pending_candidate_unaccepted", "stale_active_reading_with_pending_candidate"}
        else None
    )

    return DocumentIntelligenceItem(
        document_id=doc_id,
        title=title,
        source_sha1=source_sha1,
        mode=mode,
        profile=request.profile,
        profile_version=(
            str((generated or {}).get("reading_profile_version") or (generated or {}).get("prompt_version") or "")
            or None
        ),
        analysis_id=str((generated or {}).get("id") or "") or None,
        analysis_content_sha1=str((generated or {}).get("content_sha1") or "") or None,
        validity_state=(
            str(status.get("analysis_validity_state") or "") or None
            if generated
            else None
        ),
        review_state=review_state,
        review_revision=review_revision,
        has_overrides=has_overrides,
        human_edited=False,
        superseded_structured_fields=False,
        pending_candidate_id=pending_candidate_id,
        coverage_state=coverage_state if generated else "none",
        analyzed_pages=analyzed_pages if generated else (),
        omitted_pages=omitted_pages if generated else (),
        reading={},
        supporting_excerpts=excerpts,
        all_verified_excerpts=tuple(ex for ex in excerpts if ex.grounds_source_figures),
        fallback_reason=fallback_reason,
        blocker=blocker,
        omissions=tuple(omissions),
        trimmed=trimmed,
        effective_edits_sha1=edits_sha1,
    )


def read_document_intelligence(
    workspace: Workspace,
    request: DocumentIntelligenceRequest,
) -> DocumentIntelligenceResult:
    """Resolve read-only document intelligence for the requested documents."""
    descriptor = READ_PROFILES.get(request.profile)
    docs_by_id = {str(item.get("id")): item for item in workspace.documents}
    missing = [doc_id for doc_id in request.document_ids if doc_id not in docs_by_id]
    if missing:
        raise WorkspaceError(f"Document '{missing[0]}' not found.")

    items: list[DocumentIntelligenceItem] = []
    omissions: list[str] = []
    any_trimmed = False
    remaining = request.max_characters

    for doc_id in request.document_ids:
        if remaining is not None and remaining <= 0:
            omissions.append(
                f"Document '{doc_id}' omitted because total character budget ({request.max_characters}) was exhausted."
            )
            any_trimmed = True
            continue
        item = _resolve_one_document(
            workspace,
            docs_by_id[doc_id],
            request,
            descriptor,
            budget_remaining=remaining,
        )
        items.append(item)
        if item.trimmed:
            any_trimmed = True
        if remaining is not None:
            consumed = _serialized_size(item.reading) + sum(
                _serialized_size(ex.to_dict()) for ex in item.supporting_excerpts
            )
            remaining = max(0, remaining - consumed)

    return DocumentIntelligenceResult(
        profile=request.profile,
        items=tuple(items),
        omissions=tuple(omissions),
        trimmed=any_trimmed,
    )


# --------------------------------------------------------------------------- #
# ContextResolver candidate builder (strict reading vs. source separation)
# --------------------------------------------------------------------------- #


def document_intelligence_candidates(
    workspace: Workspace,
    request: DocumentIntelligenceRequest,
) -> tuple[tuple[ContextCandidate, ...], tuple[ContextCandidate, ...], DocumentIntelligenceResult]:
    """Build separated ``(reading_candidates, source_evidence_candidates, result)``.

    ``reading_candidates`` carry representation ``"summary"`` (generated or
    human-edited analysis prose/structure) and must be placed in a context
    source separate from verbatim source evidence.

    ``source_evidence_candidates`` carry representation ``"excerpt"`` (for
    verified reading-cited passages) or ``"raw_pages"`` (for fallback pages)
    and never contain generated reading prose.
    """
    result = read_document_intelligence(workspace, request)
    reading_candidates: list[ContextCandidate] = []
    evidence_candidates: list[ContextCandidate] = []

    for item in result.items:
        if item.mode in {"reading", "edited_reading"}:
            reading_payload = {
                "document_id": item.document_id,
                "title": item.title,
                "origin": "human_edited" if item.human_edited else "generated_reading",
                "reading_profile": item.profile,
                "reading_profile_version": item.profile_version,
                "analysis_id": item.analysis_id,
                "review_state": item.review_state,
                "human_edited": item.human_edited,
                "coverage_state": item.coverage_state,
                **({"omitted_pages": list(item.omitted_pages)} if item.omitted_pages else {}),
                **({"omissions": list(item.omissions)} if item.omissions else {}),
                "reading": item.reading,
            }
            reading_candidates.append(
                ContextCandidate(
                    source_ref=f"document_reading:{item.document_id}",
                    source=item.dependency_record(),
                    representations={"summary": reading_payload},
                    metadata={
                        "document_id": item.document_id,
                        "profile": item.profile,
                        "analysis_id": item.analysis_id or "",
                        "source_sha1": item.source_sha1,
                        "review_state": item.review_state,
                        "human_edited": item.human_edited,
                        "coverage_state": item.coverage_state,
                    },
                )
            )
            for idx, ex in enumerate(item.supporting_excerpts):
                if not ex.grounds_source_figures:
                    continue
                ref_cid = ex.citation_id or f"c{idx + 1}"
                excerpt_payload = {
                    "document_id": item.document_id,
                    "title": item.title,
                    "citation_id": ref_cid,
                    "page": ex.resolved_page or ex.page,
                    "text": ex.text,
                    "evidence_kind": ex.evidence_kind,
                    "anchor_status": ex.anchor_status,
                    **({"tile_order": ex.tile_order} if ex.tile_order is not None else {}),
                }
                evidence_candidates.append(
                    ContextCandidate(
                        source_ref=f"document:{item.document_id}:citation:{ref_cid}",
                        source={
                            "document_id": item.document_id,
                            "citation_id": ref_cid,
                            "page": ex.resolved_page or ex.page,
                            "source_sha1": ex.source_sha1,
                        },
                        representations={"excerpt": excerpt_payload},
                        metadata={
                            "document_id": item.document_id,
                            "citation_id": ref_cid,
                            "page": ex.resolved_page or ex.page or 0,
                            "source_sha1": ex.source_sha1,
                            "evidence_kind": ex.evidence_kind,
                            "anchor_status": ex.anchor_status,
                        },
                    )
                )
        elif item.mode == "fallback_raw_pages":
            for ex in item.supporting_excerpts:
                page_no = int(ex.page or 0)
                evidence_candidates.append(
                    ContextCandidate(
                        source_ref=f"document:{item.document_id}:page:{page_no:05d}",
                        source={"page": page_no, "text": ex.text},
                        representations={
                            "raw_pages": {
                                "document_id": item.document_id,
                                "title": item.title,
                                "page": page_no,
                                "text": ex.text,
                            }
                        },
                        metadata={
                            "document_id": item.document_id,
                            "page": page_no,
                            "source_sha1": ex.source_sha1,
                            "fallback_reason": item.fallback_reason or "",
                        },
                    )
                )
        elif item.mode == "fallback_excerpts":
            for idx, ex in enumerate(item.supporting_excerpts, start=1):
                evidence_candidates.append(
                    ContextCandidate(
                        source_ref=f"document:{item.document_id}:excerpt:{idx:04d}",
                        source={
                            "document_id": item.document_id,
                            "page": ex.page,
                            "text": ex.text,
                        },
                        representations={
                            "excerpt": {
                                "document_id": item.document_id,
                                "title": item.title,
                                "citation_id": ex.citation_id,
                                "page": ex.page,
                                "text": ex.text,
                                "evidence_kind": ex.evidence_kind,
                                "anchor_status": ex.anchor_status,
                            }
                        },
                        metadata={
                            "document_id": item.document_id,
                            "page": ex.page or 0,
                            "source_sha1": ex.source_sha1,
                            "fallback_reason": item.fallback_reason or "",
                        },
                    )
                )

    return tuple(reading_candidates), tuple(evidence_candidates), result


__all__ = [
    "CANDIDATE_PENDING_ACCEPTANCE",
    "DocumentIntelligenceItem",
    "DocumentIntelligenceRequest",
    "DocumentIntelligenceResult",
    "READ_PROFILES",
    "ReadProfileDescriptor",
    "ReadProfileExtraction",
    "ReadProfileRegistry",
    "SupportingExcerpt",
    "document_intelligence_candidates",
    "read_document_intelligence",
]
