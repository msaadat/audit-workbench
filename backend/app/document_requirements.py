"""Durable cross-document requirement mapping (regulation -> policy -> procedure).

Stage I (Phase 5) of ``docs/document-analysis-implementation-plan.md``.

Each mapping compares every extracted requirement from a source document's
durable section notes (Phase 3) against retrieved clauses in selected target
policy/procedure documents (Phase 4). Verdicts persist incrementally, one
mapping per basis — the source and target section-note/content hashes plus
worker/prompt/profile identity — so an interrupted run resumes from the
remaining requirements and a repeat request against unchanged inputs answers
from disk with zero model calls.

Each mapping is a native file (framework 4a′): ``workspace.requirement_mappings``,
a row in the workspace database whose id is the basis, and its verdicts at
``Files/Requirement mappings/<source> against <targets>.json``. Writing one
changes the workspace in memory; the caller's save commits it with the
revision. ``Documents/.requirements/<basis>.json``, where mappings used to
live, migrates on first read.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence

from . import document_analysis, document_outline, document_search, documents
from .workspaces import Workspace, WorkspaceError, requirement_mapping_title

REQUIREMENT_MAPPING_SCHEMA_VERSION = 1
VERDICTS: tuple[str, ...] = ("covered", "partly_covered", "not_found")
DEFAULT_TOP_K_PER_DOCUMENT = 4
DEFAULT_MAX_CHARACTERS_PER_DOCUMENT = 3_500
_BASIS_RE = re.compile(r"^[0-9a-f]{12,64}$")

#: Fields of a stored mapping that belong to the file rather than the mapping.
_FILE_FIELDS = ("id", "title", "path", "content_type", "created", "updated")


def _validated_basis(basis: str) -> str:
    cleaned = str(basis or "").strip().lower()
    if not _BASIS_RE.fullmatch(cleaned):
        raise WorkspaceError("Invalid requirement mapping basis.")
    return cleaned


def _stored(workspace: Workspace, basis: str) -> dict | None:
    return next(
        (item for item in workspace.requirement_mappings if str(item.get("id")) == basis), None
    )


def _as_mapping(stored: Mapping) -> dict:
    """A stored mapping as callers know it: the mapping, its file aside."""

    record = {key: value for key, value in stored.items() if key not in _FILE_FIELDS}
    record["path"] = stored.get("path")
    return record


def _current_schema(record: Mapping | None) -> bool:
    return (
        record is not None
        and int(record.get("schema_version") or 0) == REQUIREMENT_MAPPING_SCHEMA_VERSION
    )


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


def mapping_basis(
    workspace: Workspace,
    source_document_id: str,
    target_document_ids: Sequence[str],
    *,
    worker_id: str = "documents.requirement_mapping",
    worker_hash: str = "",
    prompt_hash: str = "",
    model_profile_hash: str = "",
    model: str = "",
) -> dict:
    """Compute the deterministic storage basis for one regulator -> targets mapping."""
    source_doc = _document_by_id(workspace, source_document_id)
    if source_doc is None:
        raise WorkspaceError(f"Source document '{source_document_id}' not found.")
    unique_targets = sorted(
        {
            str(tid).strip()
            for tid in target_document_ids
            if str(tid).strip() and str(tid).strip() != str(source_document_id)
        }
    )
    if not unique_targets:
        raise WorkspaceError("Select at least one target policy or procedure document.")
    target_entries: list[dict] = []
    for tid in unique_targets:
        tdoc = _document_by_id(workspace, tid)
        if tdoc is None:
            raise WorkspaceError(f"Target document '{tid}' not found.")
        target_entries.append(
            {
                "document_id": tid,
                "title": str(tdoc.get("title") or tdoc.get("source") or tid),
                "category": str(tdoc.get("category") or ""),
                "source_sha1": str(tdoc.get("sha1") or ""),
                "extracted_text_sha1": _document_content_sha(workspace, tid),
                "section_notes_sha1": document_analysis.section_notes_index_sha(
                    workspace, tid
                ),
            }
        )
    source_notes_sha1 = document_analysis.section_notes_index_sha(
        workspace, source_document_id
    )
    basis_input = {
        "schema_version": REQUIREMENT_MAPPING_SCHEMA_VERSION,
        "source_document_id": str(source_document_id),
        "source_sha1": str(source_doc.get("sha1") or ""),
        "source_section_notes_sha1": source_notes_sha1,
        "targets": [
            {
                "document_id": item["document_id"],
                "source_sha1": item["source_sha1"],
                "extracted_text_sha1": item["extracted_text_sha1"],
                "section_notes_sha1": item["section_notes_sha1"],
            }
            for item in target_entries
        ],
        "worker_id": str(worker_id or ""),
        "worker_hash": str(worker_hash or ""),
        "prompt_hash": str(prompt_hash or ""),
        "model_profile_hash": str(model_profile_hash or ""),
    }
    basis = hashlib.sha1(
        json.dumps(basis_input, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": REQUIREMENT_MAPPING_SCHEMA_VERSION,
        "basis": basis,
        "source_document_id": str(source_document_id),
        "source_title": str(
            source_doc.get("title") or source_doc.get("source") or source_document_id
        ),
        "source_category": str(source_doc.get("category") or ""),
        "source_sha1": str(source_doc.get("sha1") or ""),
        "source_section_notes_sha1": source_notes_sha1,
        "target_document_ids": unique_targets,
        "target_documents": target_entries,
        "worker_id": str(worker_id or ""),
        "worker_hash": str(worker_hash or ""),
        "prompt_hash": str(prompt_hash or ""),
        "model_profile_hash": str(model_profile_hash or ""),
        "model": str(model or ""),
    }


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
                "title": str(item.get("title") or doc.get("title") or doc.get("source") or target_id),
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


def load_mapping(workspace: Workspace, basis: str) -> dict | None:
    try:
        cleaned = _validated_basis(basis)
    except WorkspaceError:
        return None
    stored = _stored(workspace, cleaned)
    return _as_mapping(stored) if _current_schema(stored) else None


def save_verdict(
    workspace: Workspace,
    basis_meta: Mapping[str, object],
    verdict_entry: Mapping[str, object],
    *,
    total_requirements: int | None = None,
) -> dict:
    """Upsert one requirement verdict into its basis' mapping, in memory.

    The caller's save commits it — the executor's ``mutate`` does, under the
    workspace write lock, so two verdicts of one mapping never race.
    """
    basis = _validated_basis(str(basis_meta.get("basis") or ""))
    req_key = str(verdict_entry.get("requirement_key") or "").strip()
    if not req_key:
        raise WorkspaceError("Requirement verdict requires a requirement_key.")
    existing = _stored(workspace, basis)
    verdicts = dict((existing or {}).get("verdicts") or {})
    verdicts[req_key] = dict(verdict_entry)
    record = {
        **{key: value for key, value in basis_meta.items() if key not in _FILE_FIELDS},
        "schema_version": REQUIREMENT_MAPPING_SCHEMA_VERSION,
        "basis": basis,
        "total_requirements": int(
            total_requirements
            if total_requirements is not None
            else ((existing or {}).get("total_requirements") or len(verdicts))
        ),
        "updated_at": documents.utcnow(),
        "verdicts": verdicts,
    }
    if existing is None:
        stored = {"id": basis, "title": requirement_mapping_title(record), **record}
        workspace.requirement_mappings.append(stored)
    else:
        # The file keeps its title and path: the title names what the mapping
        # was first written against, and a basis never changes its documents.
        kept = {key: existing[key] for key in _FILE_FIELDS if key in existing}
        existing.clear()
        existing.update({**record, **kept})
        stored = existing
    return _as_mapping(stored)


def delete_mapping(workspace: Workspace, basis: str) -> bool:
    """Remove a mapping and save; whether there was one."""
    stored = _stored(workspace, _validated_basis(basis))
    if stored is None:
        return False
    workspace.requirement_mappings.remove(stored)
    workspace.save()
    return True


def remove_mappings_for_document(workspace: Workspace, document_id: str) -> int:
    """Remove, in memory, the mappings whose source or target document was
    deleted; the caller saves."""
    doc_id = str(document_id)
    doomed = [
        item
        for item in workspace.requirement_mappings
        if doc_id == str(item.get("source_document_id") or "")
        or doc_id in {str(target) for target in item.get("target_document_ids") or []}
    ]
    for item in doomed:
        workspace.requirement_mappings.remove(item)
    return len(doomed)


def is_mapping_current(workspace: Workspace, record: Mapping[str, object]) -> bool:
    """Whether every document and section-note digest this mapping read is still live."""
    source_id = str(record.get("source_document_id") or "")
    source_doc = _document_by_id(workspace, source_id)
    if source_doc is None:
        return False
    if str(source_doc.get("sha1") or "") != str(record.get("source_sha1") or ""):
        return False
    if document_analysis.section_notes_index_sha(workspace, source_id) != str(
        record.get("source_section_notes_sha1") or ""
    ):
        return False
    for target in record.get("target_documents") or []:
        if not isinstance(target, Mapping):
            continue
        tid = str(target.get("document_id") or "")
        tdoc = _document_by_id(workspace, tid)
        if tdoc is None:
            return False
        if str(tdoc.get("sha1") or "") != str(target.get("source_sha1") or ""):
            return False
        if document_analysis.section_notes_index_sha(workspace, tid) != str(
            target.get("section_notes_sha1") or ""
        ):
            return False
    return True


def mapping_summary(
    workspace: Workspace,
    record: Mapping[str, object],
    *,
    include_rows: bool = False,
) -> dict:
    verdicts_map = record.get("verdicts") or {}
    rows = sorted(
        (dict(item) for item in verdicts_map.values() if isinstance(item, Mapping)),
        key=lambda item: (
            int(item.get("requirement_index") or 0),
            str(item.get("requirement_key") or ""),
        ),
    )
    counts = {"covered": 0, "partly_covered": 0, "not_found": 0}
    for row in rows:
        verdict = str(row.get("verdict") or "")
        if verdict in counts:
            counts[verdict] += 1
    total = max(int(record.get("total_requirements") or 0), len(rows))
    judged = len(rows)
    pending = max(0, total - judged)
    payload: dict[str, object] = {
        "basis": str(record.get("basis") or ""),
        "source_document_id": str(record.get("source_document_id") or ""),
        "source_title": str(record.get("source_title") or ""),
        "source_category": str(record.get("source_category") or ""),
        "target_document_ids": list(record.get("target_document_ids") or []),
        "target_documents": [
            {
                "document_id": str(item.get("document_id") or ""),
                "title": str(item.get("title") or ""),
                "category": str(item.get("category") or ""),
            }
            for item in (record.get("target_documents") or [])
            if isinstance(item, Mapping)
        ],
        "model": str(record.get("model") or ""),
        "path": record.get("path"),
        "updated_at": str(record.get("updated_at") or ""),
        "current": is_mapping_current(workspace, record),
        "total_requirements": total,
        "judged": judged,
        "pending": pending,
        "complete": total > 0 and pending == 0,
        "counts": counts,
    }
    if include_rows:
        payload["rows"] = rows
    return payload


def list_mappings(
    workspace: Workspace,
    *,
    source_document_id: str | None = None,
    current_only: bool = False,
    include_rows: bool = False,
) -> list[dict]:
    items: list[dict] = []
    for stored in sorted(workspace.requirement_mappings, key=lambda item: str(item.get("id"))):
        if not _current_schema(stored):
            continue
        record = _as_mapping(stored)
        if source_document_id and str(record.get("source_document_id") or "") != str(
            source_document_id
        ):
            continue
        summary = mapping_summary(workspace, record, include_rows=include_rows)
        if current_only and not summary["current"]:
            continue
        items.append(summary)
    items.sort(
        key=lambda item: (
            not bool(item.get("current")),
            str(item.get("updated_at") or ""),
            str(item.get("basis") or ""),
        ),
        reverse=False,
    )
    # Sort current first, then newest updated_at first.
    items.sort(
        key=lambda item: (
            1 if item.get("current") else 0,
            str(item.get("updated_at") or ""),
            str(item.get("basis") or ""),
        ),
        reverse=True,
    )
    return items


def rcm_mapping_criteria_summary(
    workspace: Workspace, *, max_characters: int = 16_000
) -> list[dict]:
    """Return compact, cited regulatory requirement mappings for ``planning.rcm``.

    Prioritizes uncovered and partly-covered regulatory obligations first (the
    highest-signal compliance gaps for the Risk & Control Matrix), followed by
    covered obligations, each carrying both source regulation citations and
    target policy/SOP citations within a strict character budget.
    """
    mappings = list_mappings(workspace, current_only=True, include_rows=True)
    if not mappings:
        return []
    # A re-run under another model or prompt files a new basis beside the old
    # one, and both stay current (only the documents are checked), so the same
    # regulation against the same targets can appear twice. Keep one per
    # pairing: a complete mapping before a partial one, then the newest.
    chosen: dict[tuple[str, tuple[str, ...]], dict] = {}
    for item in mappings:
        key = (
            str(item.get("source_document_id") or ""),
            tuple(sorted(str(t) for t in item.get("target_document_ids") or [])),
        )
        rank = (bool(item.get("complete")), str(item.get("updated_at") or ""))
        held = chosen.get(key)
        if held is None or rank > (bool(held.get("complete")), str(held.get("updated_at") or "")):
            chosen[key] = item
    mappings = [item for item in mappings if chosen.get((
        str(item.get("source_document_id") or ""),
        tuple(sorted(str(t) for t in item.get("target_document_ids") or [])),
    )) is item]
    verdict_priority = {"not_found": 0, "partly_covered": 1, "covered": 2}
    summaries: list[dict] = []
    used_chars = 0
    for item in mappings:
        rows = sorted(
            item.get("rows") or [],
            key=lambda row: (
                verdict_priority.get(str(row.get("verdict") or ""), 3),
                int(row.get("requirement_index") or 0),
            ),
        )
        compact_rows: list[dict] = []
        omitted = 0
        if used_chars >= max_characters:
            # Over budget: still say the mapping exists and how much of it was
            # left out, rather than dropping it from the list unseen.
            omitted = len(rows)
            rows = []
        for row in rows:
            src_cits = [
                f"p.{int(c.get('page') or 1)}"
                for c in (row.get("source_citations") or [])[:3]
                if isinstance(c, Mapping)
            ]
            tgt_cits = [
                f"{c.get('title') or c.get('document_id')} p.{int(c.get('page') or 1)}"
                for c in (row.get("target_citations") or [])[:3]
                if isinstance(c, Mapping)
            ]
            entry = {
                "requirement_index": int(row.get("requirement_index") or 0),
                "heading_path": list(row.get("heading_path") or []),
                "actor": str(row.get("actor") or ""),
                "action": str(row.get("action") or "")[:320],
                "verdict": str(row.get("verdict") or ""),
                "gap": str(row.get("gap") or "")[:240],
                "source_pages": src_cits,
                "target_references": tgt_cits,
            }
            size = len(json.dumps(entry, ensure_ascii=False))
            if used_chars + size > max_characters and compact_rows:
                omitted += 1
                continue
            compact_rows.append(entry)
            used_chars += size
        summaries.append(
            {
                "basis": item["basis"],
                "source_document_id": item["source_document_id"],
                "source_title": item["source_title"],
                "target_documents": item["target_documents"],
                "counts": item["counts"],
                "total_requirements": item["total_requirements"],
                "rows_included": len(compact_rows),
                "rows_omitted": omitted,
                "requirements": compact_rows,
            }
        )
    return summaries
