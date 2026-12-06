"""Requirements extracted from a document, and the passages that may answer them.

Stage I (Phase 5) of ``docs/document-analysis-implementation-plan.md``, as it
stands since framework 4d. A regulation's requirements are read from its
durable section notes (Phase 3) — :func:`requirements_from_section_notes` —
and become the items of a requirement register
(``requirement_registers.from_document``). A gap assessment then judges each
against clauses retrieved from the policies and procedures the auditor names
(:func:`retrieve_candidates_for_requirement`, Phase 4) and writes the verdict
into a coverage column of that register.

What a verdict was judged against is :func:`targets_digest`: the target
documents' source, extracted text and section notes as they stand. A cell
judged against another digest is stale and is assessed again.

The requirement mappings that held verdicts before registers did — one file
per basis, under ``Files/Requirement mappings`` and before that
``Documents/.requirements`` — migrate into registers on first read
(``workspaces._migrate_requirement_mappings``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence

from . import document_analysis, document_outline, document_search, documents
from .workspaces import Workspace, WorkspaceError

VERDICTS: tuple[str, ...] = ("covered", "partly_covered", "not_found")
DEFAULT_TOP_K_PER_DOCUMENT = 4
DEFAULT_MAX_CHARACTERS_PER_DOCUMENT = 3_500


def _document_by_id(workspace: Workspace, document_id: str) -> dict | None:
    return next(
        (item for item in workspace.documents if str(item.get("id")) == str(document_id)),
        None,
    )


def _heading_for_citation(
    outline: Mapping[str, object] | None,
    citation: Mapping[str, object] | None,
    fallback_heading_path: Sequence[str],
) -> list[str]:
    if (
        isinstance(outline, Mapping)
        and not outline.get("fallback")
        and isinstance(citation, Mapping)
    ):
        try:
            page_no = int(citation.get("page") or 0)
        except (TypeError, ValueError):
            page_no = 0
        raw_start = citation.get("start_character")
        raw_end = citation.get("end_character")
        if page_no >= 1 and raw_start is not None and raw_end is not None:
            try:
                start = int(raw_start)
                end = int(raw_end)
            except (TypeError, ValueError):
                start, end = -1, -1
            if 0 <= start < end:
                best_score: tuple[int, int, int] | None = None
                best_path: list[str] | None = None
                for sec in outline.get("sections") or []:
                    if not isinstance(sec, Mapping):
                        continue
                    if sec.get("fallback") or sec.get("front_matter"):
                        continue
                    sp = int(sec.get("start_page") or 0)
                    ep = int(sec.get("end_page") or sp)
                    if not (sp <= page_no <= ep):
                        continue
                    lo = int(sec["start_offset"]) if page_no == sp and sec.get("start_offset") is not None else 0
                    hi = int(sec["end_offset"]) if page_no == ep and sec.get("end_offset") is not None else max(end, lo + 1)
                    overlap = min(hi, end) - max(lo, start)
                    if overlap <= 0:
                        continue
                    title = str(sec.get("title") or "").strip()
                    path = [
                        str(part).strip()
                        for part in (sec.get("heading_path") or ([title] if title else []))
                        if str(part).strip()
                    ]
                    if not path:
                        continue
                    score = (len(path), overlap, -(hi - lo))
                    if best_score is None or score > best_score:
                        best_score = score
                        best_path = path
                if best_path:
                    return best_path
    return [str(part).strip() for part in fallback_heading_path if str(part).strip()]


def requirement_key_for(
    unit_text_sha: str,
    *,
    actor: str,
    action: str,
    timing_or_frequency: str = "",
    threshold: str = "",
    citation_ids: Sequence[str] = (),
) -> str:
    payload = {
        "unit_text_sha": str(unit_text_sha or "").strip().lower(),
        "actor": " ".join(str(actor or "").split()),
        "action": " ".join(str(action or "").split()),
        "timing_or_frequency": " ".join(str(timing_or_frequency or "").split()),
        "threshold": " ".join(str(threshold or "").split()),
        "citation_ids": sorted(
            {str(cid).strip() for cid in citation_ids if str(cid).strip()}
        ),
    }
    return hashlib.sha1(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:12]


def requirements_from_section_notes(
    workspace: Workspace, source_document_id: str
) -> list[dict]:
    """Return every requirement from ``source_document_id``'s durable section notes in source order.

    Only notes confirmed against the document's current version are read — the
    same set the basis hashes (``section_notes_index_sha``). A replacement keeps
    the previous version's notes for reuse, and a requirement drawn from one
    could be an obligation the current regulation no longer states.
    """
    notes = document_analysis.current_section_notes(workspace, source_document_id)
    if not notes:
        return []
    outline = document_outline.load_outline(workspace, source_document_id)
    if outline is None:
        cached = documents.cached_extraction(workspace, source_document_id)
        if cached is not None:
            outline = document_outline.build_outline(
                cached, document_id=source_document_id
            )

    output: list[dict] = []
    seen_keys: set[str] = set()
    for note in notes:
        unit_text_sha = str(note.get("unit_text_sha") or "").strip().lower()
        note_heading = [
            str(part).strip()
            for part in (note.get("heading_path") or [])
            if str(part).strip()
        ]
        citations_by_id: dict[str, dict] = {}
        citations_by_ci: dict[str, str] = {}
        for raw_cit in note.get("citations") or []:
            if not isinstance(raw_cit, Mapping):
                continue
            cid = str(raw_cit.get("id") or "").strip()
            if cid and cid not in citations_by_id:
                citations_by_id[cid] = dict(raw_cit)
                citations_by_ci[cid.casefold()] = cid

        for req in note.get("requirements") or []:
            if not isinstance(req, Mapping):
                continue
            actor = str(req.get("actor") or "").strip()
            action = str(req.get("action") or "").strip()
            if not action:
                continue
            timing = str(req.get("timing_or_frequency") or "").strip()
            threshold = str(req.get("threshold") or "").strip()
            evidence_expected = str(req.get("evidence_expected") or "").strip()

            raw_cids: list[str] = []
            for value in (req.get("citation_ids") or []):
                text = str(value or "").strip()
                if text:
                    raw_cids.append(text)
            primary_cid = str(req.get("citation_id") or "").strip()
            if primary_cid:
                raw_cids.append(primary_cid)

            resolved_cids: list[str] = []
            resolved_citations: list[dict] = []
            for cid in raw_cids:
                canonical = citations_by_ci.get(cid.casefold())
                if canonical and canonical not in resolved_cids:
                    resolved_cids.append(canonical)
                    cit = citations_by_id[canonical]
                    resolved_citations.append(
                        {
                            "id": canonical,
                            "page": int(cit.get("page") or 1),
                            "excerpt": str(cit.get("excerpt") or ""),
                            **(
                                {
                                    "start_character": int(cit["start_character"]),
                                    "end_character": int(cit["end_character"]),
                                }
                                if cit.get("start_character") is not None
                                and cit.get("end_character") is not None
                                else {}
                            ),
                            **(
                                {"origin": str(cit["origin"])}
                                if cit.get("origin")
                                else {}
                            ),
                            **(
                                {
                                    "evidence_kind": str(cit["evidence_kind"]),
                                    "auditor_confirmed": bool(
                                        cit.get("auditor_confirmed", False)
                                    ),
                                }
                                if cit.get("evidence_kind")
                                else {}
                            ),
                        }
                    )

            req_key = requirement_key_for(
                unit_text_sha,
                actor=actor,
                action=action,
                timing_or_frequency=timing,
                threshold=threshold,
                citation_ids=resolved_cids or raw_cids,
            )
            if req_key in seen_keys:
                # Disambiguate rare duplicate requirement wording in the same unit.
                suffix = 2
                while f"{req_key}_{suffix}" in seen_keys:
                    suffix += 1
                req_key = f"{req_key}_{suffix}"
            seen_keys.add(req_key)

            heading_path = _heading_for_citation(
                outline,
                resolved_citations[0] if resolved_citations else None,
                note_heading,
            )
            pages = sorted(
                {int(cit["page"]) for cit in resolved_citations if int(cit.get("page") or 0) >= 1}
            ) or [int(p) for p in (note.get("pages") or []) if int(p or 0) >= 1]

            output.append(
                {
                    "requirement_key": req_key,
                    "requirement_index": len(output) + 1,
                    "unit_text_sha": unit_text_sha,
                    "heading_path": heading_path,
                    "pages": pages,
                    "actor": actor,
                    "action": action,
                    "timing_or_frequency": timing,
                    "threshold": threshold,
                    "evidence_expected": evidence_expected,
                    "source_citations": resolved_citations,
                }
            )
    return output


def _document_content_sha(workspace: Workspace, document_id: str) -> str:
    cached = documents.cached_extraction(workspace, document_id)
    if cached is None:
        return ""
    return document_analysis.extracted_text_sha(cached)


def _target_entry(document_id: str, source_sha1: str, extracted: str, notes: str) -> dict:
    return {
        "document_id": str(document_id),
        "source_sha1": str(source_sha1 or ""),
        "extracted_text_sha1": str(extracted or ""),
        "section_notes_sha1": str(notes or ""),
    }


def _digest(entries: list[dict]) -> str | None:
    if not entries:
        return None
    ordered = sorted(entries, key=lambda entry: entry["document_id"])
    return hashlib.sha1(
        json.dumps(ordered, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def targets_digest(workspace: Workspace, target_document_ids: Sequence[str]) -> str | None:
    """What a gap assessment's verdicts are judged against: each target's
    source, extracted text and section notes as they stand. ``None`` when a
    target is gone or none is named."""

    entries = []
    for target in sorted({str(value).strip() for value in target_document_ids if str(value).strip()}):
        document = _document_by_id(workspace, target)
        if document is None:
            return None
        entries.append(_target_entry(
            target,
            str(document.get("sha1") or ""),
            _document_content_sha(workspace, target),
            document_analysis.section_notes_index_sha(workspace, target),
        ))
    return _digest(entries)


def stored_targets_digest(target_documents: Sequence[Mapping[str, object]]) -> str | None:
    """:func:`targets_digest` from what a requirement mapping recorded of its
    targets, so a migrated verdict that is still current stays current."""

    return _digest([
        _target_entry(
            str(entry.get("document_id") or ""),
            str(entry.get("source_sha1") or ""),
            str(entry.get("extracted_text_sha1") or ""),
            str(entry.get("section_notes_sha1") or ""),
        )
        for entry in target_documents
        if isinstance(entry, Mapping) and entry.get("document_id")
    ])


def requirement_search_query(requirement: Mapping[str, object]) -> str:
    """Build a focused retrieval query from one typed regulatory requirement."""
    parts: list[str] = []
    heading_path = [
        str(part).strip()
        for part in (requirement.get("heading_path") or [])
        if str(part).strip()
    ]
    if heading_path:
        leaf = heading_path[-1]
        if len(leaf) <= 100:
            parts.append(leaf)
    for field in ("action", "threshold", "timing_or_frequency", "evidence_expected", "actor"):
        value = str(requirement.get(field) or "").strip()
        if value:
            parts.append(value)
    query = " ".join(parts).strip()
    return query[:500] if len(query) > 500 else query


def retrieve_candidates_for_requirement(
    workspace: Workspace,
    requirement: Mapping[str, object],
    target_document_ids: Sequence[str],
    *,
    top_k_per_document: int = DEFAULT_TOP_K_PER_DOCUMENT,
    max_characters_per_document: int = DEFAULT_MAX_CHARACTERS_PER_DOCUMENT,
) -> list[dict]:
    """Retrieve up to ``top_k_per_document`` candidate clauses per target document."""
    query = requirement_search_query(requirement)
    if not query:
        return []
    known = {str(doc.get("id")): doc for doc in workspace.documents}
    candidates: list[dict] = []
    counter = 0
    for target_id in sorted(
        {str(tid).strip() for tid in target_document_ids if str(tid).strip()}
    ):
        doc = known.get(target_id)
        if doc is None:
            continue
        try:
            found = document_search.search(
                workspace,
                query,
                document_ids=[target_id],
                top_k=max(1, int(top_k_per_document)),
                max_characters=max(500, int(max_characters_per_document)),
                build_missing=True,
            )
        except WorkspaceError:
            continue
        for item in found.get("results") or []:
            counter += 1
            candidate: dict[str, object] = {
                "candidate_id": f"T{counter}",
                "document_id": target_id,
                # The name prose gives the document, which the verdict repeats:
                # handed the intake slug, it wrote "the outsourcing-policy".
                "title": documents.prose_name(workspace, doc, target_id),
                "category": str(doc.get("category") or ""),
                "page": int(item.get("page") or 1),
                "start_character": int(item.get("start_character") or 0),
                "end_character": int(item.get("end_character") or 0),
                "heading_path": list(item.get("heading_path") or []),
                "excerpt": str(item.get("excerpt") or ""),
                "origin": str(item.get("origin") or "extracted_text"),
                "source_origin": str(item.get("source_origin") or item.get("origin") or "extracted_text"),
                "citation_id": str(item.get("citation_id") or ""),
                "citation": dict(item.get("citation") or {}),
            }
            if item.get("note_text"):
                candidate["note_text"] = str(item["note_text"])
            if item.get("note_kind"):
                candidate["note_kind"] = str(item["note_kind"])
            if item.get("evidence_kind"):
                candidate["evidence_kind"] = str(item["evidence_kind"])
                candidate["auditor_confirmed"] = bool(item.get("auditor_confirmed", False))
            candidates.append(candidate)
    return candidates
