"""Rebuildable local hybrid indexes for extracted engagement documents."""

from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import re
import threading
import time
import uuid
from array import array
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from . import embedding, stage_status
from .evidence import document_anchor
from .workspaces import Workspace, WorkspaceError, write_json_atomic

SEARCH_CHUNKER_VERSION = "outline-section-v1"
SEARCH_CHUNK_CHARACTERS = 1_600
SEARCH_OVERLAP_CHARACTERS = 200
TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", re.I)
_HEADING_PREFIX_RE = re.compile(r"^(?:#{1,6}\s+|[-*+]\s+)+")
_INLINE_MD_RE = re.compile(r"(\*\*|__|\*|_|`)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
#: Reciprocal rank fusion. A chunk scores ``1 / (RRF_K + rank)`` in each ranking
#: it appears in, and the two are added. 60 is the constant the method was
#: published with and the one most systems use; it keeps one list's top rank
#: from swamping the other list's evidence.
RRF_K = 60
#: Only the top of each ranking votes. Below this, a keyword score is a stray
#: shared word and a cosine is mostly hash collisions, and letting them vote
#: would let a long tail of near-zero matches outrank a chunk one list put
#: near the top.
RRF_DEPTH = 50


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


# One daemon worker serves every workspace in this local process. Keeping both
# document and embedding concurrency at one avoids a large upload monopolising
# CPU or memory while the auditor continues working elsewhere in the app.
INDEX_DOCUMENT_PACE_SECONDS = _env_float("DOCUMENT_INDEX_PACE_SECONDS", 0.15)
INDEX_EMBEDDING_BATCH_SIZE = _env_int("DOCUMENT_INDEX_EMBEDDING_BATCH_SIZE", 16)
INDEX_EMBEDDING_BATCH_PAUSE_SECONDS = _env_float("DOCUMENT_INDEX_BATCH_PAUSE_SECONDS", 0.01)
_index_queue: queue.Queue[tuple[Workspace, dict]] = queue.Queue()
_queue_lock = threading.RLock()
_queued_documents: set[tuple[str, str]] = set()
_active_job_ids: set[str] = set()
_worker: threading.Thread | None = None


def _normalized(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(float(value) * float(value) for value in vector))
    return [float(value) / norm for value in vector] if norm else [0.0 for value in vector]


def _root(workspace: Workspace, document_id: str) -> Path:
    return workspace.root / "Documents" / ".search" / document_id


def _manifest_path(workspace: Workspace, document_id: str) -> Path:
    return _root(workspace, document_id) / "manifest.json"


def _chunks_path(workspace: Workspace, document_id: str) -> Path:
    return _root(workspace, document_id) / "chunks.jsonl"


def _vectors_path(workspace: Workspace, document_id: str) -> Path:
    return _root(workspace, document_id) / "vectors.f32"


def _jobs_root(workspace: Workspace) -> Path:
    return workspace.root / "Documents" / ".search" / "jobs"


def _job_path(workspace: Workspace, job_id: str) -> Path:
    return _jobs_root(workspace) / f"{job_id}.json"


def _queue_key(workspace: Workspace, document_id: str) -> tuple[str, str]:
    return str(workspace.root.resolve()), document_id


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(str(text or "").casefold())


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


_EMBEDDING_FIELDS = (
    "embedding_model_sha256", "embedding_model", "embedding_dimension", "tokenizer_version",
)


def _embedding_identity() -> dict:
    backend = embedding.get_backend()
    return {
        "embedding_model_sha256": getattr(backend, "model_sha256", None),
        "embedding_model": getattr(backend, "model_id", None),
        "embedding_dimension": getattr(backend, "dimension", 0) if backend else 0,
        "tokenizer_version": getattr(backend, "tokenizer_version", "audit-tokenizer-v1"),
    }


def _manifest_identity(
    text_sha1: str,
    analysis_content_sha1: str = "",
    transcript_sha1: str = "",
    outline_identity: str = "",
    section_notes_sha1: str = "",
    *,
    embedding_fields: Mapping[str, object] | None = None,
) -> dict:
    fields = _embedding_identity() if embedding_fields is None else {
        key: embedding_fields.get(key) for key in _EMBEDDING_FIELDS
    }
    identity = {
        "extracted_text_sha1": text_sha1,
        **fields,
        "search_chunker_version": SEARCH_CHUNKER_VERSION,
        "analysis_content_sha1": analysis_content_sha1,
    }
    if transcript_sha1:
        identity["transcript_sha1"] = transcript_sha1
    if outline_identity:
        identity["outline_identity"] = outline_identity
    if section_notes_sha1:
        identity["section_notes_sha1"] = section_notes_sha1
    return identity


def index_identity(
    text_sha1: str,
    analysis_content_sha1: str = "",
    transcript_sha1: str = "",
    outline_identity: str = "",
    section_notes_sha1: str = "",
    *,
    embedding_fields: Mapping[str, object] | None = None,
) -> str:
    return hashlib.sha1(
        json.dumps(
            _manifest_identity(
                text_sha1,
                analysis_content_sha1,
                transcript_sha1,
                outline_identity,
                section_notes_sha1,
                embedding_fields=embedding_fields,
            ),
            sort_keys=True,
        ).encode()
    ).hexdigest()


def _matching_text(excerpt: str, heading_path: Sequence[str] | None) -> str:
    """Return text used for lexical/vector matching with heading path prepended.

    The heading path is used for matching only and is never stored as part of
    the chunk's excerpt or offsets.
    """
    parts = [str(part).strip() for part in (heading_path or []) if str(part).strip()]
    if not parts:
        return excerpt
    prefix = " > ".join(parts)
    return f"{prefix}\n{excerpt}" if excerpt else prefix


def _clean_heading_line(text: str) -> str:
    cleaned = _HTML_TAG_RE.sub("", str(text or ""))
    cleaned = _HEADING_PREFIX_RE.sub("", cleaned.strip())
    cleaned = cleaned.rstrip("#").strip()
    cleaned = _INLINE_MD_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_bare_heading(slice_text: str, title: str) -> bool:
    lines = [line.strip() for line in str(slice_text or "").splitlines() if line.strip()]
    if not lines or len(lines) > 1:
        return False
    cleaned_line = _clean_heading_line(lines[0])
    cleaned_title = _clean_heading_line(title)
    return bool(cleaned_line and cleaned_title and cleaned_line.casefold() == cleaned_title.casefold())


def _chunk_span(
    page_no: int,
    page_text: str,
    lo: int,
    hi: int,
    *,
    origin: str,
    analysis_id: str | None,
    heading_path: list[str],
    section_id: str | None,
    size: int,
    overlap: int,
    output: list[dict],
) -> None:
    if hi <= lo or not page_text[lo:hi].strip():
        return
    start = lo
    while start < hi:
        hard_end = min(hi, start + size)
        end = hard_end
        if hard_end < hi:
            para = page_text.rfind("\n\n", start, hard_end)
            sent = page_text.rfind(". ", start, hard_end)
            boundary = max(para, sent)
            if boundary > start + size // 2:
                end = boundary + (
                    2 if page_text[boundary : boundary + 2] in {"\n\n", ". "} else 1
                )
            else:
                newline = page_text.rfind("\n", start, hard_end)
                if newline > start + size // 2:
                    end = newline + 1
        exact = page_text[start:end]
        if exact.strip():
            terms = _tokens(_matching_text(exact, heading_path))
            chunk: dict[str, object] = {
                "chunk_id": f"DC-{len(output) + 1:06d}",
                "page": page_no,
                "start_character": start,
                "end_character": end,
                "text_sha1": hashlib.sha1(exact.encode()).hexdigest(),
                "token_count": len(terms),
                "term_frequencies": dict(Counter(terms)),
                "origin": origin,
                "analysis_id": analysis_id,
                "heading_path": list(heading_path),
            }
            if section_id:
                chunk["section_id"] = section_id
            output.append(chunk)
        if end >= hi:
            break
        start = max(start + 1, end - overlap)


def _normalized_index_pages(extracted: Mapping[str, object]) -> list[tuple[int, str, str, str | None]]:
    """Return ``(page_no, text, origin, analysis_id)`` entries from an indexed or raw extraction."""
    from . import documents

    entries: list[tuple[int, str, str, str | None]] = []
    for page in extracted.get("pages") or []:
        if not isinstance(page, Mapping):
            continue
        page_no = int(page.get("page") or 0)
        if page_no < 1:
            continue
        if "origin" in page and page.get("origin"):
            text = str(page.get("text") or "")
            if text:
                entries.append((page_no, text, str(page["origin"]), page.get("analysis_id")))
            continue
        markdown = str(page.get("markdown") or "")
        text = str(page.get("text") or "")
        transcript_md = documents.page_transcript_markdown(page)
        if documents.is_visual_layout_page(page) and transcript_md:
            entries.append((page_no, transcript_md, "model_transcript", None))
            continue
        if markdown.strip():
            entries.append((page_no, markdown, "structured_markdown", None))
        elif text:
            entries.append((page_no, text, "extracted_text", None))
        if transcript_md:
            entries.append((page_no, transcript_md, "model_transcript", None))
    return entries


_CANONICAL_ORIGINS = frozenset({"structured_markdown", "extracted_text", "model_transcript"})


def search_chunks(
    extracted: Mapping[str, object],
    max_characters: int = SEARCH_CHUNK_CHARACTERS,
    overlap: int = SEARCH_OVERLAP_CHARACTERS,
    outline: Mapping[str, object] | None = None,
) -> list[dict]:
    """Create page-contained chunks following outline section boundaries.

    When ``outline`` supplies sections, chunks never cross section boundaries
    and each chunk's ``heading_path`` is prepended to its text for matching
    (``token_count`` / ``term_frequencies``) only. Stored ``start_character``,
    ``end_character``, and ``text_sha1`` always resolve against the exact page
    text without the heading prefix.
    """
    output: list[dict] = []
    size = max(128, int(max_characters))
    overlap = min(size // 3, max(0, int(overlap)))
    entries = _normalized_index_pages(extracted)
    if not entries:
        return output

    raw_sections = (
        list(outline.get("sections") or [])
        if isinstance(outline, Mapping) and not outline.get("fallback")
        else []
    )
    if not raw_sections:
        for page_no, text, origin, analysis_id in entries:
            _chunk_span(
                page_no,
                text,
                0,
                len(text),
                origin=origin,
                analysis_id=analysis_id,
                heading_path=[],
                section_id=None,
                size=size,
                overlap=overlap,
                output=output,
            )
        return output

    # Pick the single canonical layer per page that document_outline indexed
    # against (``document_outline._canonical_page_text``): stored Markdown when
    # present, else the extracted text unless it is too short to be the page's
    # text and a transcript exists (``documents.page_effective_text``). Keep any
    # additional layers on the same page (e.g. a transcript beside text or a
    # legacy vision_transcript blob) separate so outline offsets are never
    # applied to a different text layer.
    from . import documents

    layers_by_page: dict[int, dict[str, int]] = {}
    for idx, (page_no, _text, origin, _analysis_id) in enumerate(entries):
        if origin in _CANONICAL_ORIGINS:
            layers_by_page.setdefault(page_no, {}).setdefault(origin, idx)
    canonical_index_by_page: dict[int, int] = {}
    for page_no, layers in layers_by_page.items():
        if "structured_markdown" in layers:
            chosen = layers["structured_markdown"]
        elif "extracted_text" in layers and (
            "model_transcript" not in layers
            or len(entries[layers["extracted_text"]][1].strip())
            >= documents.MIN_TEXT_CHARACTERS
        ):
            chosen = layers["extracted_text"]
        else:
            chosen = layers.get("model_transcript", layers.get("extracted_text"))
        canonical_index_by_page[page_no] = chosen

    canonical_by_page: dict[int, tuple[str, str, str | None]] = {
        page_no: (entries[idx][1], entries[idx][2], entries[idx][3])
        for page_no, idx in canonical_index_by_page.items()
    }
    canonical_indices = set(canonical_index_by_page.values())
    extra_entries = [
        entry for idx, entry in enumerate(entries) if idx not in canonical_indices
    ]

    # Map outline sections to per-page spans on the canonical layer.
    spans_by_page: dict[int, list[dict]] = {}
    for index, raw_sec in enumerate(raw_sections, start=1):
        if not isinstance(raw_sec, Mapping):
            continue
        start_page = int(raw_sec.get("start_page") or 0)
        end_page = int(raw_sec.get("end_page") or start_page)
        if start_page < 1 or end_page < start_page:
            continue
        start_off = raw_sec.get("start_offset")
        end_off = raw_sec.get("end_offset")
        is_synthetic = bool(raw_sec.get("fallback") or raw_sec.get("front_matter"))
        title = str(raw_sec.get("title") or "").strip()
        heading_path = (
            []
            if is_synthetic
            else [
                str(part).strip()
                for part in (raw_sec.get("heading_path") or ([title] if title else []))
                if str(part).strip()
            ]
        )
        section_id = (
            None
            if is_synthetic
            else (str(raw_sec.get("id") or f"S-{index:04d}").strip() or None)
        )
        for pno in range(start_page, end_page + 1):
            if pno not in canonical_by_page:
                continue
            page_text, origin, analysis_id = canonical_by_page[pno]
            lo = (
                max(0, min(len(page_text), int(start_off)))
                if pno == start_page and start_off is not None
                else 0
            )
            hi = (
                max(lo, min(len(page_text), int(end_off)))
                if pno == end_page and end_off is not None
                else len(page_text)
            )
            if hi <= lo:
                continue
            spans_by_page.setdefault(pno, []).append(
                {
                    "lo": lo,
                    "own_lo": lo,
                    "hi": hi,
                    "heading_path": heading_path,
                    "section_id": section_id,
                    "title": title,
                    "origin": origin,
                    "analysis_id": analysis_id,
                }
            )

    for pno in sorted(canonical_by_page):
        page_text, origin, analysis_id = canonical_by_page[pno]
        raw_page_spans = sorted(
            spans_by_page.get(pno) or [], key=lambda item: (item["lo"], item["hi"])
        )

        # Coalesce bare parent heading-only spans onto their immediate contiguous
        # child section on the same page so a heading with no body prose never
        # becomes a tiny high-BM25 chunk ahead of its actual sub-sections.
        merged_spans: list[dict] = []
        i = 0
        while i < len(raw_page_spans):
            cur = dict(raw_page_spans[i])
            if (
                i + 1 < len(raw_page_spans)
                and cur["heading_path"]
                and cur["hi"] == raw_page_spans[i + 1]["lo"]
                and len(raw_page_spans[i + 1]["heading_path"]) > len(cur["heading_path"])
                and raw_page_spans[i + 1]["heading_path"][: len(cur["heading_path"])]
                == cur["heading_path"]
                and _is_bare_heading(page_text[cur["own_lo"] : cur["hi"]], cur["title"])
            ):
                nxt = dict(raw_page_spans[i + 1])
                nxt["lo"] = cur["lo"]
                raw_page_spans[i + 1] = nxt
                i += 1
                continue
            merged_spans.append(cur)
            i += 1

        # Emit every span plus any uncovered non-whitespace gaps in page order
        # so zero text on any page can be silently omitted.
        cursor = 0
        for span in merged_spans:
            lo = max(cursor, int(span["lo"]))
            hi = int(span["hi"])
            if lo > cursor and page_text[cursor:lo].strip():
                _chunk_span(
                    pno,
                    page_text,
                    cursor,
                    lo,
                    origin=origin,
                    analysis_id=analysis_id,
                    heading_path=[],
                    section_id=None,
                    size=size,
                    overlap=overlap,
                    output=output,
                )
            if hi > lo:
                _chunk_span(
                    pno,
                    page_text,
                    lo,
                    hi,
                    origin=str(span["origin"]),
                    analysis_id=span["analysis_id"],
                    heading_path=list(span["heading_path"]),
                    section_id=span["section_id"],
                    size=size,
                    overlap=overlap,
                    output=output,
                )
                cursor = hi
        if cursor < len(page_text) and page_text[cursor:].strip():
            _chunk_span(
                pno,
                page_text,
                cursor,
                len(page_text),
                origin=origin,
                analysis_id=analysis_id,
                heading_path=[],
                section_id=None,
                size=size,
                overlap=overlap,
                output=output,
            )

    for page_no, text, origin, analysis_id in extra_entries:
        _chunk_span(
            page_no,
            text,
            0,
            len(text),
            origin=origin,
            analysis_id=analysis_id,
            heading_path=[],
            section_id=None,
            size=size,
            overlap=overlap,
            output=output,
        )

    return output


_NOTE_CITATION_MARKER_RE = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9._:-]{0,31})\]")
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_DEFAULT_EMPTY_NOTE_PREFIX = (
    "no specific drafting or control-design observations were identified"
)


def _normalize_citation_ids(
    raw_ids: object, citations_by_ci: Mapping[str, str]
) -> list[str]:
    if isinstance(raw_ids, str):
        items = [raw_ids]
    elif isinstance(raw_ids, Sequence):
        items = list(raw_ids)
    else:
        items = []
    out: list[str] = []
    for raw in items:
        key = str(raw or "").strip().casefold()
        canonical = citations_by_ci.get(key)
        if canonical and canonical not in out:
            out.append(canonical)
    return out


def _extract_inline_citations(
    text: str, citations_by_ci: Mapping[str, str]
) -> tuple[str, list[str]]:
    found: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        canonical = citations_by_ci.get(match.group(1).strip().casefold())
        if not canonical:
            return match.group(0)
        if canonical not in found:
            found.append(canonical)
        return ""

    stripped = _NOTE_CITATION_MARKER_RE.sub(_replace, str(text or ""))
    cleaned = re.sub(r"[ \t]+", " ", stripped)
    cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned).strip()
    return cleaned, found


def _merge_citation_ids(*groups: Sequence[str]) -> list[str]:
    out: list[str] = []
    for group in groups:
        for cid in group:
            if cid and cid not in out:
                out.append(cid)
    return out


def _split_note_blocks(raw_notes: str) -> list[str]:
    blocks: list[str] = []
    for paragraph in re.split(r"\n\s*\n", str(raw_notes or "").strip()):
        lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
        if not lines:
            continue
        if len(lines) > 1 and all(_BULLET_LINE_RE.match(line) for line in lines):
            for line in lines:
                blocks.append(_BULLET_LINE_RE.sub("", line).strip())
        else:
            joined = " ".join(_BULLET_LINE_RE.sub("", line).strip() for line in lines)
            if joined:
                blocks.append(joined)
    return blocks


def _section_note_entries(
    note: Mapping[str, object], citations_by_ci: Mapping[str, str]
) -> list[tuple[str, str, list[str]]]:
    """Extract indexable ``(note_kind, text, citation_ids)`` items from one section note."""
    entries: list[tuple[str, str, list[str]]] = []
    all_citation_ids = list(dict.fromkeys(citations_by_ci.values()))

    # Plan points have individual anchors. Index each with only its own
    # citations and skip the duplicate Markdown review projection.
    planning = note.get("planning_reading")
    if isinstance(planning, Mapping):
        summary = planning["executive_summary"]
        points = [summary, *planning["developments"], *planning["outlook"], *planning["uncertainties"]]
        for point in points:
            ids = _normalize_citation_ids(point["citation_ids"], citations_by_ci)
            entries.append(("purpose" if point is summary else "note", point["text"], ids))
        for driver in planning["risk_drivers"]:
            ids = _normalize_citation_ids(driver["citation_ids"], citations_by_ci)
            text = " ".join(driver[key] for key in ("driver", "possible_exposure", "planning_question"))
            entries.append(("note", text, ids))
        return entries

    for req in note.get("requirements") or []:
        if not isinstance(req, Mapping):
            continue
        actor_clean, actor_inline = _extract_inline_citations(
            str(req.get("actor") or ""), citations_by_ci
        )
        action_clean, action_inline = _extract_inline_citations(
            str(req.get("action") or ""), citations_by_ci
        )
        if not action_clean:
            continue
        lead = f"{actor_clean}: {action_clean}" if actor_clean else action_clean
        parts = [lead]
        detail_inline: list[str] = []
        for field_key, label in (
            ("timing_or_frequency", "Timing"),
            ("threshold", "Threshold"),
            ("evidence_expected", "Evidence"),
        ):
            val_clean, val_inline = _extract_inline_citations(
                str(req.get(field_key) or ""), citations_by_ci
            )
            if val_clean:
                parts.append(f"{label}: {val_clean}")
            detail_inline.extend(val_inline)
        cids = _merge_citation_ids(
            _normalize_citation_ids(req.get("citation_ids"), citations_by_ci),
            _normalize_citation_ids(req.get("citation_id"), citations_by_ci),
            action_inline,
            actor_inline,
            detail_inline,
        )
        entries.append(("requirement", "; ".join(parts), cids))

    raw_notes = str(note.get("notes") or "").strip()
    if raw_notes and not raw_notes.casefold().startswith(_DEFAULT_EMPTY_NOTE_PREFIX):
        _, note_wide_cids = _extract_inline_citations(raw_notes, citations_by_ci)
        for block in _split_note_blocks(raw_notes):
            cleaned, block_cids = _extract_inline_citations(block, citations_by_ci)
            if not cleaned or cleaned.casefold().startswith(_DEFAULT_EMPTY_NOTE_PREFIX):
                continue
            cids = _merge_citation_ids(block_cids, note_wide_cids, all_citation_ids[:1])
            entries.append(("note", cleaned, cids))

    raw_purpose = str(note.get("purpose") or "").strip()
    if raw_purpose:
        purpose_clean, purpose_cids = _extract_inline_citations(
            raw_purpose, citations_by_ci
        )
        if purpose_clean:
            cids = _merge_citation_ids(purpose_cids, all_citation_ids[:1])
            entries.append(("purpose", purpose_clean, cids))

    for exc in note.get("exceptions") or []:
        if not isinstance(exc, Mapping):
            continue
        cond, cond_cids = _extract_inline_citations(
            str(exc.get("condition") or ""), citations_by_ci
        )
        handling, handling_cids = _extract_inline_citations(
            str(exc.get("approval_or_handling") or ""), citations_by_ci
        )
        body = f"{cond} — {handling}" if cond and handling else (cond or handling)
        if not body:
            continue
        cids = _merge_citation_ids(
            _normalize_citation_ids(exc.get("citation_ids"), citations_by_ci),
            _normalize_citation_ids(exc.get("citation_id"), citations_by_ci),
            cond_cids,
            handling_cids,
        )
        entries.append(("exception", body, cids))

    for role_item in note.get("roles") or []:
        if not isinstance(role_item, Mapping):
            continue
        role, role_cids = _extract_inline_citations(
            str(role_item.get("role") or ""), citations_by_ci
        )
        resp, resp_cids = _extract_inline_citations(
            str(role_item.get("responsibilities") or ""), citations_by_ci
        )
        body = f"{role}: {resp}" if role and resp else (role or resp)
        if not body:
            continue
        cids = _merge_citation_ids(
            _normalize_citation_ids(role_item.get("citation_ids"), citations_by_ci),
            _normalize_citation_ids(role_item.get("citation_id"), citations_by_ci),
            role_cids,
            resp_cids,
        )
        entries.append(("role", body, cids))

    for term_item in note.get("defined_terms") or []:
        if not isinstance(term_item, Mapping):
            continue
        term, term_cids = _extract_inline_citations(
            str(term_item.get("term") or ""), citations_by_ci
        )
        defn, defn_cids = _extract_inline_citations(
            str(term_item.get("definition") or ""), citations_by_ci
        )
        body = f"{term}: {defn}" if term and defn else (term or defn)
        if not body:
            continue
        cids = _merge_citation_ids(
            _normalize_citation_ids(term_item.get("citation_ids"), citations_by_ci),
            _normalize_citation_ids(term_item.get("citation_id"), citations_by_ci),
            term_cids,
            defn_cids,
        )
        entries.append(("defined_term", body, cids))

    for xref in note.get("cross_references") or []:
        if not isinstance(xref, Mapping):
            continue
        target, target_cids = _extract_inline_citations(
            str(xref.get("target") or ""), citations_by_ci
        )
        context, ctx_cids = _extract_inline_citations(
            str(xref.get("context") or ""), citations_by_ci
        )
        body = f"{target}: {context}" if target and context else (target or context)
        if not body:
            continue
        cids = _merge_citation_ids(
            _normalize_citation_ids(xref.get("citation_ids"), citations_by_ci),
            _normalize_citation_ids(xref.get("citation_id"), citations_by_ci),
            target_cids,
            ctx_cids,
        )
        entries.append(("cross_reference", body, cids))

    return entries


def _resolve_citation_span(
    citation: Mapping[str, object],
    pages_by_key: Mapping[tuple[int, str], tuple[str, str | None]],
    pages_by_no: Mapping[int, list[tuple[str, str, str | None]]],
) -> tuple[int, int, int, str, str, str | None] | None:
    """Resolve a section-note citation back to an exact span in ``indexed_payload``."""
    from . import document_analysis

    try:
        page_no = int(citation.get("page") or 0)
    except (TypeError, ValueError):
        return None
    if page_no < 1 or page_no not in pages_by_no:
        return None

    cit_origin = str(citation.get("origin") or "").strip()
    if cit_origin == "structured_markdown":
        preferred = ("structured_markdown", "extracted_text", "model_transcript")
    elif str(citation.get("evidence_kind") or "") == "model_generated_transcription":
        preferred = ("model_transcript", "structured_markdown", "extracted_text")
    else:
        preferred = ("extracted_text", "structured_markdown", "model_transcript")

    candidates: list[tuple[str, str, str | None]] = []
    seen_origins: set[str] = set()
    for origin in preferred:
        hit = pages_by_key.get((page_no, origin))
        if hit is not None:
            candidates.append((origin, hit[0], hit[1]))
            seen_origins.add(origin)
    for origin, text, analysis_id in pages_by_no.get(page_no, ()):
        if origin not in seen_origins:
            candidates.append((origin, text, analysis_id))
            seen_origins.add(origin)

    raw_start = citation.get("start_character")
    raw_end = citation.get("end_character")
    stored_hash = str(citation.get("stored_excerpt_hash") or "").strip()
    excerpt_hash = str(citation.get("excerpt_hash") or "").strip()
    excerpt = str(citation.get("excerpt") or "").strip()

    if raw_start is not None and raw_end is not None:
        try:
            start = int(raw_start)
            end = int(raw_end)
        except (TypeError, ValueError):
            start, end = -1, -1
        if 0 <= start < end:
            for origin, page_text, analysis_id in candidates:
                if end > len(page_text):
                    continue
                stored = page_text[start:end]
                if not stored.strip():
                    continue
                digest = hashlib.sha1(stored.encode()).hexdigest()
                if (
                    (not stored_hash and not excerpt_hash)
                    or (stored_hash and digest == stored_hash)
                    or (excerpt_hash and digest == excerpt_hash)
                    or (
                        origin == "structured_markdown"
                        and excerpt_hash
                        and hashlib.sha1(
                            document_analysis.markdown_plain_text(stored).encode()
                        ).hexdigest()
                        == excerpt_hash
                    )
                ):
                    return page_no, start, end, stored, origin, analysis_id

    if not excerpt:
        return None
    for origin, page_text, analysis_id in candidates:
        idx = page_text.find(excerpt)
        if idx >= 0:
            end = idx + len(excerpt)
            return page_no, idx, end, page_text[idx:end], origin, analysis_id
    for origin, page_text, analysis_id in candidates:
        if origin != "structured_markdown":
            continue
        needle, _ = document_analysis.normalized_index(excerpt, markdown=True)
        if len(needle) < 6:
            continue
        haystack, positions = document_analysis.normalized_index(
            page_text, markdown=True
        )
        idx = haystack.find(needle)
        if idx >= 0:
            start = positions[idx]
            end = positions[idx + len(needle) - 1] + 1
            stored = page_text[start:end]
            if stored.strip():
                return page_no, start, end, stored, origin, analysis_id
    return None


def _outline_lookup_by_page(
    outline: Mapping[str, object] | None,
    pages_by_no: Mapping[int, list[tuple[str, str, str | None]]],
) -> dict[int, list[tuple[int, int, list[str], str | None]]]:
    if not isinstance(outline, Mapping) or outline.get("fallback"):
        return {}
    by_page: dict[int, list[tuple[int, int, list[str], str | None]]] = {}
    for index, raw_sec in enumerate(outline.get("sections") or [], start=1):
        if not isinstance(raw_sec, Mapping):
            continue
        if raw_sec.get("fallback") or raw_sec.get("front_matter"):
            continue
        start_page = int(raw_sec.get("start_page") or 0)
        end_page = int(raw_sec.get("end_page") or start_page)
        if start_page < 1 or end_page < start_page:
            continue
        title = str(raw_sec.get("title") or "").strip()
        heading_path = [
            str(part).strip()
            for part in (raw_sec.get("heading_path") or ([title] if title else []))
            if str(part).strip()
        ]
        if not heading_path:
            continue
        section_id = str(raw_sec.get("id") or f"S-{index:04d}").strip() or None
        start_off = raw_sec.get("start_offset")
        end_off = raw_sec.get("end_offset")
        for pno in range(start_page, end_page + 1):
            page_entries = pages_by_no.get(pno) or []
            if not page_entries:
                continue
            page_len = max(len(text) for _, text, _ in page_entries)
            lo = (
                max(0, min(page_len, int(start_off)))
                if pno == start_page and start_off is not None
                else 0
            )
            hi = (
                max(lo, min(page_len, int(end_off)))
                if pno == end_page and end_off is not None
                else page_len
            )
            if hi > lo:
                by_page.setdefault(pno, []).append((lo, hi, heading_path, section_id))
    return by_page


def _heading_for_span(
    outline_by_page: Mapping[int, list[tuple[int, int, list[str], str | None]]],
    page_no: int,
    start: int,
    end: int,
    fallback_heading_path: Sequence[str],
    fallback_section_id: str | None,
) -> tuple[list[str], str | None]:
    best_score: tuple[int, int, int] | None = None
    best_result: tuple[list[str], str | None] | None = None
    for lo, hi, heading_path, section_id in outline_by_page.get(page_no, ()):
        overlap = min(hi, end) - max(lo, start)
        if overlap <= 0:
            continue
        # Prefer deeper, tighter outline sections covering the cited span.
        score = (len(heading_path), overlap, -(hi - lo))
        if best_score is None or score > best_score:
            best_score = score
            best_result = (list(heading_path), section_id)
    if best_result is not None:
        return best_result
    cleaned_fallback = [
        str(part).strip() for part in fallback_heading_path if str(part).strip()
    ]
    return cleaned_fallback, fallback_section_id


def section_note_chunks(
    extracted: Mapping[str, object],
    section_notes: Sequence[Mapping[str, object]],
    *,
    outline: Mapping[str, object] | None = None,
) -> list[dict]:
    """Build ``origin: "section_note"`` search chunks anchored to cited source spans.

    Each indexed requirement, note, purpose, exception, role, defined term, or
    cross-reference from a durable section note is matched by its own note text
    (with its section heading path prepended for matching only), while its
    ``page``, ``start_character``, ``end_character``, ``text_sha1``, and
    ``source_origin`` point back to the verbatim source span of the citation it
    carries.
    """
    if not section_notes:
        return []
    entries = _normalized_index_pages(extracted)
    if not entries:
        return []
    pages_by_key: dict[tuple[int, str], tuple[str, str | None]] = {}
    pages_by_no: dict[int, list[tuple[str, str, str | None]]] = {}
    for page_no, text, origin, analysis_id in entries:
        pages_by_key.setdefault((page_no, origin), (text, analysis_id))
        pages_by_no.setdefault(page_no, []).append((origin, text, analysis_id))
    outline_by_page = _outline_lookup_by_page(outline, pages_by_no)

    output: list[dict] = []
    seen_keys: set[tuple[str, int, int, int, str]] = set()
    for note in section_notes:
        if not isinstance(note, Mapping):
            continue
        citations_by_id: dict[str, Mapping[str, object]] = {}
        citations_by_ci: dict[str, str] = {}
        for cit in note.get("citations") or []:
            if not isinstance(cit, Mapping):
                continue
            cid = str(cit.get("id") or "").strip()
            if cid and cid not in citations_by_id:
                citations_by_id[cid] = cit
                citations_by_ci[cid.casefold()] = cid
        if not citations_by_id:
            continue
        note_heading_path = [
            str(part).strip()
            for part in (note.get("heading_path") or [])
            if str(part).strip()
        ]
        note_section_ids = [
            str(sid).strip()
            for sid in (note.get("section_ids") or [])
            if str(sid).strip()
        ]
        fallback_section_id = (
            note_section_ids[0] if len(note_section_ids) == 1 else None
        )
        unit_text_sha = str(note.get("unit_text_sha") or "").strip()

        for note_kind, note_text, candidate_cids in _section_note_entries(
            note, citations_by_ci
        ):
            if not note_text.strip() or not candidate_cids:
                continue
            resolved: tuple[str, int, int, int, str, str, str | None] | None = None
            for cid in candidate_cids:
                cit = citations_by_id.get(cid)
                if cit is None:
                    continue
                span = _resolve_citation_span(cit, pages_by_key, pages_by_no)
                if span is not None:
                    resolved = (cid, *span)
                    break
            if resolved is None:
                continue
            resolved_cid, page_no, start, end, stored, source_origin, analysis_id = (
                resolved
            )
            dedup_key = (note_kind, page_no, start, end, note_text.casefold())
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            heading_path, section_id = _heading_for_span(
                outline_by_page,
                page_no,
                start,
                end,
                note_heading_path,
                fallback_section_id,
            )
            terms = _tokens(_matching_text(note_text, heading_path))
            if not terms:
                continue
            chunk: dict[str, object] = {
                "chunk_id": f"DN-{len(output) + 1:06d}",
                "page": page_no,
                "start_character": start,
                "end_character": end,
                "text_sha1": hashlib.sha1(stored.encode()).hexdigest(),
                "token_count": len(terms),
                "term_frequencies": dict(Counter(terms)),
                "origin": "section_note",
                "source_origin": source_origin,
                "analysis_id": analysis_id,
                "heading_path": heading_path,
                "note_unit_sha": unit_text_sha,
                "note_kind": note_kind,
                "note_citation_id": resolved_cid,
                "note_text": note_text,
            }
            if section_id:
                chunk["section_id"] = section_id
            output.append(chunk)
    return output


def _resolve(extracted: Mapping[str, object], chunk: Mapping[str, object]) -> str | None:
    from . import documents

    target_page = int(chunk["page"])
    target_origin = str(
        chunk.get("source_origin") or chunk.get("origin") or "extracted_text"
    )
    for value in extracted.get("pages") or []:
        if not isinstance(value, Mapping) or int(value.get("page") or 0) != target_page:
            continue
        if "origin" in value and value.get("origin"):
            if str(value.get("origin")) != target_origin:
                continue
            text = str(value.get("text") or "")
        elif target_origin == "structured_markdown":
            text = str(value.get("markdown") or "")
        elif target_origin == "model_transcript":
            text = documents.page_transcript_markdown(value)
        elif target_origin == "extracted_text":
            text = str(value.get("text") or "")
        else:
            continue
        excerpt = text[int(chunk["start_character"]) : int(chunk["end_character"])]
        if hashlib.sha1(excerpt.encode()).hexdigest() == chunk.get("text_sha1"):
            return excerpt
    return None


def _index_payload(extracted: dict, analysis: dict | None) -> dict:
    from . import documents

    pages: list[dict] = []
    has_page_transcripts = False
    for page in extracted.get("pages") or []:
        page_no = int(page.get("page") or 1)
        markdown = str(page.get("markdown") or "")
        text = str(page.get("text") or "")
        transcript_md = documents.page_transcript_markdown(page)
        if markdown.strip():
            pages.append(
                {
                    **dict(page),
                    "page": page_no,
                    "text": markdown,
                    "characters": len(markdown),
                    "origin": "structured_markdown",
                    "analysis_id": None,
                }
            )
        elif text:
            pages.append(
                {
                    **dict(page),
                    "page": page_no,
                    "text": text,
                    "characters": len(text),
                    "origin": "extracted_text",
                    "analysis_id": None,
                }
            )
        if transcript_md:
            has_page_transcripts = True
            pages.append(
                {
                    "page": page_no,
                    "text": transcript_md,
                    "characters": len(transcript_md),
                    "origin": "model_transcript",
                    "analysis_id": None,
                }
            )
    # Legacy one-blob fallback for analyses generated before per-page intake
    # transcription existed; skipped once the extraction carries per-page
    # transcripts so scanned pages are never indexed twice.
    derived = str((analysis or {}).get("derived_text_markdown") or "").strip()
    if derived and not has_page_transcripts:
        citation_pages = [
            int(item.get("page") or 0)
            for item in (analysis or {}).get("citations") or []
            if int(item.get("page") or 0) > 0
        ]
        pages.append(
            {
                "page": min(citation_pages) if citation_pages else 1,
                "text": derived,
                "characters": len(derived),
                "origin": "vision_transcript",
                "analysis_id": (analysis or {}).get("id"),
            }
        )
    return {**dict(extracted), "pages": pages}


def _resolve_outline(workspace: Workspace, document_id: str, extracted: dict) -> dict:
    """Return the persisted outline when current, else compute it deterministically in memory."""
    from . import document_outline

    if document_outline.is_current(workspace, document_id, extracted):
        loaded = document_outline.load_outline(workspace, document_id)
        if loaded is not None:
            return loaded
    return document_outline.build_outline(extracted, document_id=document_id)


def _current_analysis(
    workspace: Workspace, document: dict
) -> dict | None:
    from . import document_analysis

    detail = document_analysis.load_analysis(
        workspace, str(document["id"]), document=document
    )
    if detail["status"]["analysis_validity_state"] != "current":
        return None
    effective = detail.get("effective")
    return dict(effective) if isinstance(effective, dict) else None


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    temporary.replace(path)


def _read_chunks(path: Path) -> list[dict]:
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, json.JSONDecodeError):
        return []


def build_index(workspace: Workspace, document_id: str) -> dict:
    """Build one index locally. This function never invokes the chat model."""
    from . import document_analysis, document_outline, documents
    document = next((item for item in workspace.documents if item.get("id") == document_id), None)
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    with document_analysis.document_lock(workspace, document_id):
        analysis = _current_analysis(workspace, document)
        derived_text = str(
            (analysis or {}).get("derived_text_markdown") or ""
        ).strip()
        cached = documents.cached_extraction(workspace, document_id)
        cached_transcript_sha = documents.transcript_sha1(cached)
        if (
            document.get("text_state") == "image_only"
            and not derived_text
            and not cached_transcript_sha
        ):
            manifest = {"schema_version": 1, "document_id": document_id,
                        "source_sha1": document.get("sha1"), "state": "unsupported",
                        "error": "No extractable text; OCR is not available."}
            write_json_atomic(_manifest_path(workspace, document_id), manifest)
            document_analysis.update_status(workspace, document_id, search_index_state="unsupported")
            return manifest
        document_analysis.update_status(workspace, document_id, search_index_state="indexing")
        extracted = documents.extract_document(workspace, document_id)
        if extracted.get("state") == "failed":
            raise WorkspaceError(extracted.get("error") or "Document extraction failed.")
        text_sha = document_analysis.extracted_text_sha(extracted)
        analysis_content_sha1 = document_analysis.derived_text_index_sha(analysis)
        t_sha1 = documents.transcript_sha1(extracted)
        outline = _resolve_outline(workspace, document_id, extracted)
        outline_id = document_outline.outline_identity(extracted)
        section_notes = document_analysis.current_section_notes(workspace, document_id)
        notes_sha1 = document_analysis.section_notes_index_sha(workspace, document_id)
        indexed_payload = _index_payload(extracted, analysis)
        source_chunks = search_chunks(indexed_payload, outline=outline)
        note_chunks = section_note_chunks(
            indexed_payload, section_notes, outline=outline
        )
        chunks = [*source_chunks, *note_chunks]
        if not chunks:
            manifest = {"schema_version": 1, "document_id": document_id,
                        "source_sha1": document.get("sha1"),
                        **_manifest_identity(text_sha, analysis_content_sha1, t_sha1, outline_id, notes_sha1),
                        "identity": index_identity(text_sha, analysis_content_sha1, t_sha1, outline_id, notes_sha1),
                        "state": "unsupported",
                        "chunk_count": 0, "section_note_chunk_count": 0,
                        "error": "The document contains no searchable text."}
            write_json_atomic(_manifest_path(workspace, document_id), manifest)
            document_analysis.update_status(workspace, document_id, search_index_state="unsupported")
            return manifest
        texts = [
            _matching_text(
                str(chunk.get("note_text") or "")
                if chunk.get("origin") == "section_note"
                else (_resolve(indexed_payload, chunk) or ""),
                chunk.get("heading_path"),
            )
            for chunk in chunks
        ]
        backend = embedding.get_backend()
        try:
            vectors = []
            if backend:
                for start in range(0, len(texts), INDEX_EMBEDDING_BATCH_SIZE):
                    batch = texts[start:start + INDEX_EMBEDDING_BATCH_SIZE]
                    vectors.extend(_normalized(vector) for vector in backend.encode(batch))
                    if start + INDEX_EMBEDDING_BATCH_SIZE < len(texts) and INDEX_EMBEDDING_BATCH_PAUSE_SECONDS:
                        time.sleep(INDEX_EMBEDDING_BATCH_PAUSE_SECONDS)
        except Exception as error:
            vectors = []
            vector_error = str(error)
        else:
            vector_error = None
        root = _root(workspace, document_id); root.mkdir(parents=True, exist_ok=True)
        _write_jsonl(_chunks_path(workspace, document_id), chunks)
        vector_tmp = _vectors_path(workspace, document_id).with_name(f".vectors.{uuid.uuid4().hex}.tmp")
        with vector_tmp.open("wb") as handle:
            for vector in vectors:
                array("f", vector).tofile(handle)
        vector_tmp.replace(_vectors_path(workspace, document_id))
        manifest = {"schema_version": 1, "document_id": document_id,
                    "source_sha1": document.get("sha1"),
                    **_manifest_identity(text_sha, analysis_content_sha1, t_sha1, outline_id, notes_sha1),
                    "identity": index_identity(text_sha, analysis_content_sha1, t_sha1, outline_id, notes_sha1),
                    "state": "ready",
                    "chunk_count": len(chunks),
                    "section_note_chunk_count": len(note_chunks),
                    "vector_count": len(vectors),
                    "created_at": documents.utcnow(), "error": vector_error,
                    "lexical_only": not bool(vectors)}
        write_json_atomic(_manifest_path(workspace, document_id), manifest)
        document_analysis.update_status(workspace, document_id, search_index_state="ready")
        return manifest


def manifest_state(workspace: Workspace, document_id: str) -> dict:
    from . import document_analysis, document_outline, documents
    document = next((item for item in workspace.documents if item.get("id") == document_id), None)
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    manifest = _read_json(_manifest_path(workspace, document_id))
    if not manifest:
        analysis = _current_analysis(workspace, document)
        cached = documents.cached_extraction(workspace, document_id)
        return {
            "document_id": document_id,
            "state": (
                "unsupported"
                if document.get("text_state") == "image_only"
                and not str(
                    (analysis or {}).get("derived_text_markdown") or ""
                ).strip()
                and not documents.transcript_sha1(cached)
                else "pending"
            ),
        }
    extracted = documents.extract_document(workspace, document_id)
    analysis = _current_analysis(workspace, document)
    derived_sha = document_analysis.derived_text_index_sha(analysis)
    t_sha1 = documents.transcript_sha1(extracted)
    notes_sha1 = document_analysis.section_notes_index_sha(workspace, document_id)
    state = manifest.get("state") or "pending"
    if state == "unsupported" and not manifest.get("identity"):
        if (
            manifest.get("source_sha1") != document.get("sha1")
            or document.get("text_state") != "image_only"
            or bool(derived_sha)
            or bool(t_sha1)
            or bool(notes_sha1)
        ):
            state = "stale"
        return {**manifest, "state": state}
    outline_id = document_outline.outline_identity(extracted)
    expected = index_identity(
        document_analysis.extracted_text_sha(extracted),
        derived_sha,
        t_sha1,
        outline_id,
        notes_sha1,
    )
    if manifest.get("source_sha1") != document.get("sha1"):
        return {**manifest, "state": "stale"}
    if manifest.get("identity") != expected:
        # Stale only because the embedding model changed: the chunks still
        # address today's text, and only the vectors are from another model.
        # Said apart so search can keep matching keywords while it re-embeds.
        built_with = index_identity(
            document_analysis.extracted_text_sha(extracted),
            derived_sha,
            t_sha1,
            outline_id,
            notes_sha1,
            embedding_fields=manifest,
        )
        reason = "embedding_model" if manifest.get("identity") == built_with else "content"
        return {**manifest, "state": "stale", "stale_reason": reason}
    return {**manifest, "state": state}


def _load_vectors(path: Path, count: int, dimension: int) -> list[list[float]]:
    if not count or not dimension or not path.exists():
        return []
    values = array("f")
    try:
        with path.open("rb") as handle:
            values.fromfile(handle, count * dimension)
    except (OSError, EOFError):
        return []
    return [list(values[index:index + dimension]) for index in range(0, len(values), dimension)]


def _bm25(query_terms: list[str], term_frequencies: dict[str, int], length: int,
          document_frequencies: Counter, corpus_size: int, average_length: float) -> float:
    score, k1, b = 0.0, 1.5, .75
    for term in set(query_terms):
        tf = int(term_frequencies.get(term) or 0)
        if not tf:
            continue
        df = document_frequencies[term]
        idf = math.log(1 + (corpus_size - df + .5) / (df + .5))
        score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * length / max(1.0, average_length)))
    return score


def fuse_rankings(candidates: list[dict], *, vector_weight: float = 1.0) -> list[dict]:
    """Order search candidates by reciprocal rank fusion, best first.

    Each candidate carries ``keyword_score`` (BM25 plus the identifier boost)
    and ``vector_score`` (cosine). The two are ranked separately and combined
    by rank, not by value: adding raw scores let BM25, which runs into the
    tens, drown a cosine that never exceeds one, so the vector side moved
    nothing (evaluation §3.2). ``vector_weight`` is the backend's
    ``rank_fusion_weight``: 1 for a sentence model, 0 for the hashing fallback,
    whose ranking cost literal queries and so only breaks ties.

    One literal guarantee sits above the fusion: a chunk containing the whole
    query as written comes before any chunk that does not. A pasted clause or
    a circular number is the query an auditor most expects to land first, and
    rank fusion alone can let a chunk second in both lists overtake one first
    in one list and twentieth in the other.

    Ties go to the better vector rank, then to document, page and offset, so the
    same query over the same index always returns the same list. Sets ``score``,
    ``keyword_rank`` and ``vector_rank`` (``None`` where the chunk was outside
    that ranking's top ``RRF_DEPTH``) on each candidate, and drops candidates
    neither ranking reached.
    """

    def ranks(key: str) -> dict[int, int]:
        eligible = [index for index, item in enumerate(candidates) if item[key] > 0]
        eligible.sort(key=lambda index: (-candidates[index][key], _position(candidates[index])))
        return {index: rank for rank, index in enumerate(eligible[:RRF_DEPTH], 1)}

    keyword_ranks = ranks("keyword_score")
    vector_ranks = ranks("vector_score")
    fused = []
    for index, item in enumerate(candidates):
        keyword_rank = keyword_ranks.get(index)
        vector_rank = vector_ranks.get(index)
        if keyword_rank is None and vector_rank is None:
            continue
        score = sum(
            weight / (RRF_K + rank)
            for rank, weight in ((keyword_rank, 1.0), (vector_rank, vector_weight))
            if rank is not None
        )
        fused.append({**item, "score": score, "keyword_rank": keyword_rank, "vector_rank": vector_rank})
    fused.sort(key=lambda item: (
        not item.get("exact_match"),
        -item["score"],
        # Where the fused scores tie — and at weight 0 every candidate the
        # keywords missed ties at nothing — the vector ranking still orders
        # them, so the hashing fallback's synonyms ("purchase" for
        # "procurement") keep finding a page no keyword reaches.
        item["vector_rank"] if item["vector_rank"] is not None else RRF_DEPTH + 1,
        _position(item),
    ))
    return fused


def _position(item: Mapping) -> tuple:
    return (
        item["document_id"],
        item["page"],
        item["start_character"],
        1 if item.get("origin") == "section_note" else 0,
    )


def search(workspace: Workspace, query: str, *, document_ids: list[str] | None = None,
           pages: list[int] | None = None,
           top_k: int = 6, max_characters: int = 8_000, build_missing: bool = True) -> dict:
    recover_indexing(workspace)
    started = time.monotonic(); query = str(query or "").strip()
    if not query:
        raise WorkspaceError("Enter document text to search for.")
    allowed_pages = {int(page) for page in pages} if pages is not None else None
    scope = list(dict.fromkeys(str(value) for value in (document_ids or [doc["id"] for doc in workspace.documents])))
    known = {doc["id"]: doc for doc in workspace.documents}
    missing = [value for value in scope if value not in known]
    if missing:
        raise WorkspaceError(f"Document '{missing[0]}' not found.")
    indexes = []
    vectors_pending: list[str] = []
    for document_id in scope:
        state = manifest_state(workspace, document_id)
        if state["state"] == "stale" and state.get("stale_reason") == "embedding_model":
            # A new embedding model re-embeds every chunk, about a tenth of a
            # second each — minutes for a workspace, too long to hold a search
            # for. The chunks are current, so they are searched by keyword now
            # and re-embedded in the background; their old vectors are from
            # another model and are not compared with this query's.
            if not is_indexing(workspace, document_id):
                enqueue_indexing(workspace, [document_id], reason="embedding_model_changed")
            chunks = _read_chunks(_chunks_path(workspace, document_id))
            if chunks:
                indexes.append((document_id, {**state, "vector_count": 0}, chunks))
                vectors_pending.append(document_id)
            continue
        if (build_missing and state["state"] in {"pending", "stale", "failed"}
                and not is_indexing(workspace, document_id)):
            try:
                build_index(workspace, document_id); state = manifest_state(workspace, document_id)
            except Exception:
                state = {**state, "state": "failed"}
        if state["state"] != "ready":
            continue
        chunks = _read_chunks(_chunks_path(workspace, document_id))
        if chunks:
            indexes.append((document_id, state, chunks))
    all_chunks = [chunk for _, _, chunks in indexes for chunk in chunks]
    query_terms = _tokens(query)
    document_frequencies = Counter(term for chunk in all_chunks for term in set((chunk.get("term_frequencies") or {}).keys()))
    # Keep BM25 length normalization calibrated per layer so short typed
    # section notes (~30 tokens) neither receive an artificial length boost
    # over 200-token source chunks nor skew source-chunk scores.
    source_layer_chunks = [c for c in all_chunks if c.get("origin") != "section_note"]
    note_layer_chunks = [c for c in all_chunks if c.get("origin") == "section_note"]
    source_average_length = sum(int(chunk.get("token_count") or 0) for chunk in source_layer_chunks) / max(1, len(source_layer_chunks))
    note_average_length = sum(int(chunk.get("token_count") or 0) for chunk in note_layer_chunks) / max(1, len(note_layer_chunks))
    backend = embedding.get_backend()
    query_vector = _normalized(embedding.encode_query(backend, query)) if backend else None
    candidates = []
    from . import document_analysis, documents
    for document_id, manifest, chunks in indexes:
        extracted = documents.extract_document(workspace, document_id)
        analysis = _current_analysis(workspace, known[document_id])
        indexed_payload = _index_payload(extracted, analysis)
        dimension = int(manifest.get("embedding_dimension") or 0)
        vectors = _load_vectors(_vectors_path(workspace, document_id), int(manifest.get("vector_count") or 0), dimension)
        for index, chunk in enumerate(chunks):
            if allowed_pages is not None and int(chunk["page"]) not in allowed_pages:
                continue
            stored = _resolve(indexed_payload, chunk)
            if stored is None:
                continue
            origin = str(chunk.get("origin") or "extracted_text")
            source_origin = str(chunk.get("source_origin") or origin)
            # Offsets address the stored layer; the excerpt is shown to the
            # auditor and carried into anchors, so a Markdown span is given as
            # the text it reads as (stage C), not as ``|**CFO**|<br>``.
            excerpt = (
                document_analysis.markdown_plain_text(stored)
                if source_origin == "structured_markdown"
                else stored
            )
            if not excerpt.strip():
                continue
            heading_path = list(chunk.get("heading_path") or [])
            average_length = (
                note_average_length
                if origin == "section_note"
                else source_average_length
            )
            lexical = _bm25(query_terms, chunk.get("term_frequencies") or {}, int(chunk.get("token_count") or 0),
                            document_frequencies, len(all_chunks), average_length)
            vector_score = sum(a * b for a, b in zip(query_vector, vectors[index])) if query_vector and index < len(vectors) else 0.0
            match_text = (
                str(chunk.get("note_text") or "")
                if origin == "section_note"
                else excerpt
            )
            folded = _matching_text(match_text, heading_path).casefold()
            exact_match = query.casefold() in folded
            identifiers = [term for term in query_terms if any(char.isdigit() for char in term) or len(term) >= 8]
            identifier_boost = .35 * sum(term in folded for term in identifiers)
            # The keyword ranking's own evidence: BM25 and a named identifier.
            # Both are lexical, so they share a scale; the vector side is
            # ranked on its own and the two meet by rank in ``fuse_rankings``.
            keyword_score = lexical + identifier_boost + (1.5 if exact_match else 0.0)
            if keyword_score > 0 or vector_score > 0:
                candidate = {"document_id": document_id, "page": int(chunk["page"]),
                             "start_character": int(chunk["start_character"]), "end_character": int(chunk["end_character"]),
                             "excerpt": excerpt, "lexical_score": lexical,
                             "keyword_score": keyword_score,
                             "vector_score": vector_score,
                             "exact_match": exact_match,
                             "origin": origin,
                             "source_origin": source_origin,
                             "analysis_id": chunk.get("analysis_id"),
                             "heading_path": heading_path,
                             "_stored": stored}
                if chunk.get("section_id"):
                    candidate["section_id"] = chunk["section_id"]
                if origin == "section_note":
                    candidate["note_text"] = str(chunk.get("note_text") or "")
                    if chunk.get("note_kind"):
                        candidate["note_kind"] = chunk["note_kind"]
                    if chunk.get("note_citation_id"):
                        candidate["note_citation_id"] = chunk["note_citation_id"]
                    if chunk.get("note_unit_sha"):
                        candidate["note_unit_sha"] = chunk["note_unit_sha"]
                candidates.append(candidate)
    candidates = fuse_rankings(
        candidates,
        vector_weight=float(getattr(backend, "rank_fusion_weight", 1.0)) if backend else 0.0,
    )
    selected, used, total, trimmed = [], set(), 0, False
    for result in candidates:
        overlap_key = (
            result["document_id"],
            result["page"],
            result.get("source_origin") or result["origin"],
        )
        ranges = [
            item
            for item in selected
            if (
                item["document_id"],
                item["page"],
                item.get("source_origin") or item["origin"],
            )
            == overlap_key
        ]
        if any(result["start_character"] < item["end_character"] and item["start_character"] < result["end_character"] for item in ranges):
            continue
        remaining = max_characters - total
        if remaining <= 0 or len(selected) >= min(20, max(1, int(top_k))):
            trimmed = True
            break
        stored = result.pop("_stored")
        effective_source_origin = str(result.get("source_origin") or result["origin"])
        if len(result["excerpt"]) > remaining:
            trimmed = True
            # Truncate the stored span so the offsets keep addressing it; a
            # Markdown span's readable text is never longer than the span.
            stored = stored[:remaining]
            result["end_character"] = result["start_character"] + len(stored)
            result["excerpt"] = (
                document_analysis.markdown_plain_text(stored)
                if effective_source_origin == "structured_markdown"
                else stored
            )
        document = known[result["document_id"]]
        anchor = document_anchor(document, result["page"], result["excerpt"], generated_by="document-search")
        if effective_source_origin in {"vision_transcript", "model_transcript"}:
            anchor.update(
                evidence_kind="model_generated_transcription",
                analysis_id=result.get("analysis_id"),
                auditor_confirmed=False,
            )
            result.update(
                evidence_kind="model_generated_transcription",
                auditor_confirmed=False,
            )
        result.update(title=document.get("title") or document.get("source"), citation_id=anchor["id"], citation=anchor)
        selected.append(result); total += len(result["excerpt"]); used.add(result["document_id"])
    return {"results": selected, "trimmed": trimmed,
            "query_scope": scope, "indexed_documents": len(indexes),
            "vectors_pending": vectors_pending,
            "characters": total, "duration_ms": round((time.monotonic() - started) * 1000, 2),
            "embedding": embedding.status()}


def _ensure_worker() -> None:
    global _worker
    with _queue_lock:
        if _worker is not None and _worker.is_alive():
            return
        _worker = threading.Thread(target=_index_worker, name="document-search-indexer", daemon=True)
        _worker.start()


def _index_worker() -> None:
    from . import document_analysis
    from .documents import utcnow

    while True:
        workspace, job = _index_queue.get()
        job_id = str(job["id"])
        try:
            job.update(state="indexing", started_at=job.get("started_at") or utcnow())
            write_json_atomic(_job_path(workspace, job_id), job)
            for position, document_id in enumerate(job["document_ids"]):
                job["active_document_id"] = document_id
                write_json_atomic(_job_path(workspace, job_id), job)
                current_workspace = workspace
                try:
                    # Reload the durable definition for every item. API
                    # requests use separate Workspace objects, so this keeps a
                    # long queue from indexing a source that was replaced or
                    # deleted after the upload response returned.
                    current_workspace = Workspace(workspace.root)
                    manifest = build_index(current_workspace, document_id)
                    job["results"].append({
                        "document_id": document_id,
                        "state": manifest.get("state"),
                        "chunk_count": int(manifest.get("chunk_count") or 0),
                    })
                except Exception as error:
                    job["errors"].append({"document_id": document_id, "error": str(error)})
                    try:
                        current_workspace = Workspace(workspace.root)
                        if any(str(item.get("id")) == document_id for item in current_workspace.documents):
                            document_analysis.update_status(current_workspace, document_id, search_index_state="failed")
                    except Exception:
                        pass
                finally:
                    with _queue_lock:
                        _queued_documents.discard(_queue_key(workspace, document_id))
                    job["active_document_id"] = None
                    write_json_atomic(_job_path(workspace, job_id), job)
                    # The indexer is the one writer that is neither a request
                    # nor a run, so it announces its own writes.
                    stage_status.mark_dirty(workspace)
                if position + 1 < len(job["document_ids"]) and INDEX_DOCUMENT_PACE_SECONDS:
                    time.sleep(INDEX_DOCUMENT_PACE_SECONDS)
            job.update(
                state="completed_with_issues" if job["errors"] else "completed",
                completed_at=utcnow(), active_document_id=None,
            )
            write_json_atomic(_job_path(workspace, job_id), job)
        except Exception as error:
            active_document_id = job.get("active_document_id")
            job["errors"].append({
                "document_id": active_document_id,
                "error": f"Index worker error: {error}",
            })
            job.update(state="completed_with_issues", completed_at=utcnow(), active_document_id=None)
            try:
                write_json_atomic(_job_path(workspace, job_id), job)
            except Exception:
                pass
        finally:
            with _queue_lock:
                _active_job_ids.discard(job_id)
                for document_id in job.get("document_ids") or []:
                    _queued_documents.discard(_queue_key(workspace, str(document_id)))
            _index_queue.task_done()


def enqueue_indexing(workspace: Workspace, document_ids: list[str], *, reason: str = "upload") -> dict:
    """Queue local indexing and return immediately.

    Jobs are persisted before they are handed to the single paced worker. A
    repeated enqueue while a document is already queued is safely coalesced.
    """
    from . import document_analysis
    from .documents import utcnow

    requested = list(dict.fromkeys(str(value) for value in document_ids if str(value)))
    known = {str(document.get("id")) for document in workspace.documents}
    missing = [document_id for document_id in requested if document_id not in known]
    if missing:
        raise WorkspaceError(f"Document '{missing[0]}' not found.")
    accepted = []
    with _queue_lock:
        for document_id in requested:
            key = _queue_key(workspace, document_id)
            if key not in _queued_documents:
                _queued_documents.add(key)
                accepted.append(document_id)
        job = {
            "id": f"DI-{uuid.uuid4().hex[:12].upper()}",
            "document_ids": accepted,
            "requested_document_ids": requested,
            "coalesced_document_ids": [value for value in requested if value not in accepted],
            "reason": reason,
            "state": "queued" if accepted else "completed",
            "created_at": utcnow(),
            "started_at": None,
            "completed_at": None if accepted else utcnow(),
            "active_document_id": None,
            "results": [],
            "errors": [],
        }
        write_json_atomic(_job_path(workspace, job["id"]), job)
        if accepted:
            _active_job_ids.add(job["id"])
            for document_id in accepted:
                document_analysis.update_status(workspace, document_id, search_index_state="indexing")
            _index_queue.put((workspace, job))
    if accepted:
        _ensure_worker()
    # The worker owns and mutates its copy while API serialization reads this
    # stable snapshot.
    return json.loads(json.dumps(job))


def reindex_job(workspace: Workspace, document_ids: list[str]) -> dict:
    """Compatibility entry point for an explicit, now-background reindex."""
    return enqueue_indexing(workspace, document_ids, reason="manual_reindex")


def is_indexing(workspace: Workspace, document_id: str) -> bool:
    with _queue_lock:
        return _queue_key(workspace, document_id) in _queued_documents


def recover_indexing(workspace: Workspace) -> None:
    """Resume unfinished persisted jobs after an application restart."""
    root = _jobs_root(workspace)
    if not root.exists():
        return
    remaining: list[str] = []
    for path in sorted(root.glob("*.json")):
        job = _read_json(path)
        if job.get("state") not in {"queued", "indexing"}:
            continue
        with _queue_lock:
            if str(job.get("id")) in _active_job_ids:
                continue
        finished = {
            str(item.get("document_id"))
            for item in [*(job.get("results") or []), *(job.get("errors") or [])]
        }
        remaining.extend(
            str(value) for value in (job.get("document_ids") or [])
            if str(value) not in finished
        )
        job.update(state="interrupted", completed_at=None, active_document_id=None)
        write_json_atomic(path, job)
    if remaining:
        enqueue_indexing(workspace, remaining, reason="restart_recovery")


def queue_status(workspace: Workspace) -> dict:
    recover_indexing(workspace)
    jobs = []
    root = _jobs_root(workspace)
    if root.exists():
        for path in root.glob("*.json"):
            job = _read_json(path)
            if job.get("state") in {"queued", "indexing"}:
                jobs.append(job)
    jobs.sort(key=lambda value: str(value.get("created_at") or ""))
    total = sum(len(job.get("document_ids") or []) for job in jobs)
    completed = sum(len(job.get("results") or []) + len(job.get("errors") or []) for job in jobs)
    active = next((job.get("active_document_id") for job in jobs if job.get("active_document_id")), None)
    return {
        "state": "indexing" if jobs else "idle",
        "job_count": len(jobs),
        "total_documents": total,
        "completed_documents": completed,
        "remaining_documents": max(0, total - completed),
        "active_document_id": active,
        "pace_seconds": INDEX_DOCUMENT_PACE_SECONDS,
    }


def remove_sidecars(workspace: Workspace, document_id: str) -> None:
    import shutil
    with _queue_lock:
        # Queue items are immutable, so the worker will still encounter this
        # ID, notice that the source is gone, and record an issue. Removing the
        # key now prevents a deleted document from keeping the UI in indexing.
        _queued_documents.discard(_queue_key(workspace, document_id))
    shutil.rmtree(_root(workspace, document_id), ignore_errors=True)


def invalidate(workspace: Workspace, document_id: str) -> None:
    from . import document_analysis
    manifest = _read_json(_manifest_path(workspace, document_id))
    if manifest:
        manifest["state"] = "stale"
        write_json_atomic(_manifest_path(workspace, document_id), manifest)
    document_analysis.update_status(workspace, document_id, search_index_state="pending")
