"""Deterministic document outlines built from extracted page structure.

Produces one durable sidecar per document at ``Documents/.outline/<id>.json``
with zero model calls:

- ``headings``: cleaned ``[{text, level, page, text_offset}]`` entries;
- ``sections``: contiguous heading spans with ``heading_path`` and page ranges
  (falling back to fixed page groups when a document carries no headings);
- ``embedded_documents``: physical page ranges detected from printed
  ``Page X of Y`` numbering restarts;
- ``bookmarks`` and ``bookmark_agreement``: informational cross-check against
  PDF outline bookmarks when present (never enforced).

Freshness is keyed on ``extracted_text_sha1`` + ``transcript_sha1`` +
``layout_version`` + ``OUTLINE_VERSION`` so any new extraction, transcription,
or layout upgrade refreshes the outline without changing existing text hashes.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from . import document_analysis, documents
from .workspaces import Workspace, write_json_atomic

OUTLINE_VERSION = 1
FALLBACK_PAGES_PER_SECTION = 5
RUNNING_TITLE_MIN_PAGES = 3

_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BOLD_LINE_RE = re.compile(
    r"^(?:[-*+]\s+)?(?:\*\*|__)(.+?)(?:\*\*|__)\s*$"
)
_NUMBERED_CLAUSE_RE = re.compile(
    r"^(?:\d{1,2}(?:\.\d{1,2})+\.?|\d{1,2}\.?|[IVXLCDM]{1,6}\.)\s+[A-Z(\"'“]"
)
_ROMAN_CLAUSE_RE = re.compile(r"^[IVXLCDM]{1,6}\.\s+[A-Z(\"'“]")
_DATE_LEAD_RE = re.compile(
    r"^\d{1,2}\.?\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)\b",
    re.IGNORECASE,
)
_INLINE_EMPHASIS_RE = re.compile(r"(\*\*|__|\*|_|`)")
_FOOTNOTE_SUP_RE = re.compile(r"<sup\b[^>]*>.*?</sup>", re.IGNORECASE)
_INLINE_HTML_TAG_RE = re.compile(r"</?(?:u|sub|b|i|em|strong)\b[^>]*>", re.IGNORECASE)
_CONTENTS_HEADING_RE = re.compile(
    r"^(?:table\s+of\s+contents|contents|index\s+of\s+contents)$", re.IGNORECASE
)
_TOC_DOT_LEADER_RE = re.compile(r"(?:\.\s*){3,}\s*\d+\s*$")
_NOTE_CALLOUT_RE = re.compile(r"^note\s*:", re.IGNORECASE)
_WRAPPED_FRAGMENT_RE = re.compile(r"^[&,\-–—;:]")
_PAGE_OF_RE = re.compile(r"\bPage\s+(\d{1,4})\s+of\s+(\d{1,4})\b", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)


def outline_dir(workspace: Workspace) -> Path:
    return workspace.root / "Documents" / ".outline"


def outline_path(workspace: Workspace, document_id: str) -> Path:
    return outline_dir(workspace) / f"{document_id}.json"


def remove_sidecars(workspace: Workspace, document_id: str) -> None:
    outline_path(workspace, document_id).unlink(missing_ok=True)


def outline_identity(extracted: Mapping[str, object]) -> str:
    """Content-addressed freshness key for one document's outline."""
    payload = {
        "outline_version": OUTLINE_VERSION,
        "extracted_text_sha1": document_analysis.extracted_text_sha(dict(extracted)),
        "transcript_sha1": documents.transcript_sha1(extracted),
        "layout_version": int(extracted.get("layout_version") or 0),
    }
    return hashlib.sha1(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def load_outline(workspace: Workspace, document_id: str) -> dict | None:
    path = outline_path(workspace, document_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def is_current(
    workspace: Workspace,
    document_id: str,
    extracted: Mapping[str, object] | None,
) -> bool:
    if not isinstance(extracted, Mapping):
        return False
    if str(extracted.get("state") or "") == "failed":
        return False
    existing = load_outline(workspace, document_id)
    if not existing:
        return False
    return (
        int(existing.get("outline_version") or 0) == OUTLINE_VERSION
        and str(existing.get("outline_identity") or "") == outline_identity(extracted)
    )


def _clean_heading_text(raw: str) -> str:
    text = _FOOTNOTE_SUP_RE.sub("", str(raw or ""))
    text = _INLINE_HTML_TAG_RE.sub("", text)
    text = _INLINE_EMPHASIS_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _promoted_level(text: str) -> int:
    token = text.split(None, 1)[0].rstrip(".")
    if token.replace(".", "").isdigit():
        return min(6, 2 + token.count("."))
    return 2


def _clause_depth(text: str) -> int | None:
    """Return numeric clause depth (1 for ``4.``, 2 for ``6.5.``, 3 for ``4.8.1``) or 0 for Roman."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    if _ROMAN_CLAUSE_RE.match(cleaned):
        return 0
    if not _NUMBERED_CLAUSE_RE.match(cleaned) or _DATE_LEAD_RE.match(cleaned):
        return None
    token = cleaned.split(None, 1)[0].rstrip(".")
    if token.replace(".", "").isdigit():
        return 1 + token.count(".")
    return None


def _canonical_page_text(page: Mapping[str, object]) -> str:
    if documents.is_visual_layout_page(page) and documents.page_has_transcript(page):
        return documents.page_transcript_markdown(page)
    markdown = str(page.get("markdown") or "")
    if markdown.strip():
        return markdown
    text, _origin = documents.page_effective_text(page)
    return text


def _scan_markdown_headings(page_text: str) -> list[dict]:
    """Extract headings with character offsets and promoted flags from one page's text."""
    results: list[dict] = []
    in_fence = False
    in_picture = False
    offset = 0
    for raw_line in str(page_text or "").splitlines(keepends=True):
        line_offset = offset
        offset += len(raw_line)
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if "<!-- Start of picture text -->" in stripped:
            in_picture = True
            continue
        if "<!-- End of picture text -->" in stripped:
            in_picture = False
            continue
        if in_picture or not stripped or stripped.startswith("|"):
            continue
        atx = _ATX_HEADING_RE.match(stripped)
        if atx:
            text = _clean_heading_text(atx.group(2))
            if text:
                results.append(
                    {
                        "text": text,
                        "level": len(atx.group(1)),
                        "text_offset": line_offset,
                        "promoted": False,
                    }
                )
            continue
        bold = _BOLD_LINE_RE.match(stripped)
        if bold:
            text = _clean_heading_text(bold.group(1))
            if (
                text
                and len(text) <= 140
                and _NUMBERED_CLAUSE_RE.match(text)
                and not _DATE_LEAD_RE.match(text)
            ):
                results.append(
                    {
                        "text": text,
                        "level": _promoted_level(text),
                        "text_offset": line_offset,
                        "promoted": True,
                    }
                )
    return results


def _page_headings(page: Mapping[str, object], page_text: str) -> list[dict]:
    """Resolve one page's headings with offsets and library-vs-promoted provenance."""
    scanned = _scan_markdown_headings(page_text)
    stored = page.get("headings")
    if not isinstance(stored, list) or not stored:
        return scanned

    # Match stored page headings against scanned lines in order so we recover
    # exact text offsets and whether each entry came from an ATX library heading
    # or from bold-clause promotion, while also respecting pre-supplied headings
    # in synthetic tests whose page text may not carry Markdown syntax.
    used_scanned: set[int] = set()
    resolved: list[dict] = []
    cursor = 0
    for raw in stored:
        if not isinstance(raw, Mapping):
            continue
        cleaned = _clean_heading_text(str(raw.get("text") or ""))
        if not cleaned:
            continue
        level = max(1, min(6, int(raw.get("level") or 2)))
        matched_idx: int | None = None
        for idx in range(len(scanned)):
            if idx in used_scanned:
                continue
            if scanned[idx]["text"].casefold() == cleaned.casefold():
                matched_idx = idx
                break
        if matched_idx is not None:
            used_scanned.add(matched_idx)
            entry = scanned[matched_idx]
            resolved.append(
                {
                    "text": cleaned,
                    "level": level,
                    "text_offset": int(
                        raw["text_offset"]
                        if raw.get("text_offset") is not None
                        else entry["text_offset"]
                    ),
                    "promoted": bool(
                        raw["promoted"]
                        if "promoted" in raw
                        else entry["promoted"]
                    ),
                }
            )
            cursor = max(cursor, int(entry["text_offset"]))
            continue

        # Fallback: locate the heading text directly inside page_text.
        found = page_text.find(cleaned, cursor)
        if found < 0:
            found = page_text.casefold().find(cleaned.casefold(), cursor)
        text_offset = (
            int(raw["text_offset"])
            if raw.get("text_offset") is not None
            else (found if found >= 0 else 0)
        )
        if found >= 0:
            cursor = found + len(cleaned)
        resolved.append(
            {
                "text": cleaned,
                "level": level,
                "text_offset": text_offset,
                "promoted": bool(raw.get("promoted", False)),
            }
        )
    return resolved


def _is_contents_page(
    page_text: str,
    page_headings: Sequence[Mapping[str, object]],
    raw_text: str = "",
) -> bool:
    if any(_CONTENTS_HEADING_RE.match(str(h.get("text") or "")) for h in page_headings):
        return True
    for candidate in (page_text, raw_text):
        if not candidate:
            continue
        dot_lines = sum(
            1 for line in str(candidate).splitlines() if _TOC_DOT_LEADER_RE.search(line)
        )
        if dot_lines >= 3:
            return True
    return False


def _detect_embedded_documents(
    pages: Sequence[Mapping[str, object]],
    headings: Sequence[Mapping[str, object]],
    total_pages: int,
) -> list[dict]:
    """Detect embedded sub-documents from printed ``Page X of Y`` numbering restarts."""
    markers: list[tuple[int, int, int]] = []
    for page in pages:
        page_no = int(page.get("page") or 0)
        if page_no < 1:
            continue
        raw = str(page.get("text") or "") or _canonical_page_text(page)
        match = _PAGE_OF_RE.search(raw)
        if match:
            printed = int(match.group(1))
            printed_total = int(match.group(2))
            if printed >= 1 and printed_total >= printed:
                markers.append((page_no, printed, printed_total))
    if len(markers) < 2:
        return []

    series: list[tuple[int, list[tuple[int, int]]]] = []
    for phys_page, printed, printed_total in markers:
        if not series:
            series.append((printed_total, [(phys_page, printed)]))
            continue
        prev_total, prev_entries = series[-1]
        prev_phys, prev_printed = prev_entries[-1]
        if printed_total != prev_total or printed <= prev_printed:
            series.append((printed_total, [(phys_page, printed)]))
        else:
            prev_entries.append((phys_page, printed))

    if len(series) < 2:
        return []

    headings_by_page: dict[int, list[str]] = {}
    for heading in headings:
        headings_by_page.setdefault(int(heading["page"]), []).append(str(heading["text"]))

    embedded: list[dict] = []
    for idx, (printed_total, entries) in enumerate(series):
        first_phys, first_printed = entries[0]
        last_phys, last_printed = entries[-1]
        start_page = max(1, first_phys - (first_printed - 1))
        end_page = min(total_pages, last_phys + max(0, printed_total - last_printed))
        if idx == 0 and start_page <= 3:
            start_page = 1
        if idx > 0:
            prev_end = int(embedded[-1]["end_page"])
            if start_page <= prev_end:
                start_page = prev_end + 1
            elif start_page - (prev_end + 1) <= 2:
                # Attach 1–2 unnumbered cover/insert pages directly before the
                # restarted numbering (e.g. cover + BOD extract before Page 2 of 33).
                start_page = prev_end + 1
        if idx < len(series) - 1:
            next_first_phys = series[idx + 1][1][0][0]
            end_page = min(end_page, max(start_page, next_first_phys - 1))
        elif total_pages - end_page <= 2:
            end_page = total_pages

        title = f"Part {idx + 1}"
        for pno in range(start_page, end_page + 1):
            if headings_by_page.get(pno):
                title = headings_by_page[pno][0]
                break
        embedded.append(
            {
                "index": idx + 1,
                "title": title,
                "start_page": start_page,
                "end_page": end_page,
                "printed_total_pages": printed_total,
            }
        )
    return embedded


def extract_pdf_bookmarks(path: Path) -> list[dict]:
    """Read PDF outline bookmarks when available, returning ``[{title, level, page}]``."""
    if not path.exists():
        return []
    try:
        import pymupdf  # type: ignore[import-not-found]

        doc = pymupdf.open(str(path))
        try:
            raw_toc = doc.get_toc() or []
        finally:
            doc.close()
        bookmarks = [
            {
                "title": re.sub(r"\s+", " ", str(item[1] or "")).strip(),
                "level": max(1, int(item[0] or 1)),
                "page": int(item[2] or 0),
            }
            for item in raw_toc
            if isinstance(item, (list, tuple)) and len(item) >= 3 and str(item[1] or "").strip()
        ]
        return bookmarks
    except Exception:
        pass

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        output: list[dict] = []

        def _walk(items, level: int) -> None:
            for item in items:
                if isinstance(item, list):
                    _walk(item, level + 1)
                    continue
                title = re.sub(r"\s+", " ", str(getattr(item, "title", "") or "")).strip()
                if not title:
                    continue
                try:
                    page_num = reader.get_destination_page_number(item) + 1
                except Exception:
                    page_num = 0
                output.append({"title": title, "level": level, "page": page_num})

        _walk(reader.outline or [], 1)
        return output
    except Exception:
        return []


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(str(text or "").casefold()))


def bookmark_agreement(
    headings: Sequence[Mapping[str, object]],
    bookmarks: Sequence[Mapping[str, object]],
) -> dict:
    """Compute informational agreement between PDF bookmarks and extracted headings."""
    valid_bookmarks = [
        item
        for item in bookmarks or []
        if isinstance(item, Mapping) and str(item.get("title") or "").strip()
    ]
    if not valid_bookmarks:
        return {"total": 0, "matched": 0, "recall": None}

    matched = 0
    for bm in valid_bookmarks:
        bm_title = str(bm.get("title") or "").strip()
        bm_page = int(bm.get("page") or 0)
        bm_fold = bm_title.casefold()
        bm_tokens = _tokens(bm_title)
        hit = False
        for heading in headings:
            h_page = int(heading.get("page") or 0)
            if bm_page >= 1 and abs(h_page - bm_page) > 1:
                continue
            h_title = str(heading.get("text") or "").strip()
            h_fold = h_title.casefold()
            if bm_fold in h_fold or h_fold in bm_fold:
                hit = True
                break
            h_tokens = _tokens(h_title)
            if bm_tokens and h_tokens:
                overlap = len(bm_tokens & h_tokens) / min(len(bm_tokens), len(h_tokens))
                if overlap >= 0.5:
                    hit = True
                    break
        if hit:
            matched += 1
    return {
        "total": len(valid_bookmarks),
        "matched": matched,
        "recall": round(matched / len(valid_bookmarks), 4),
    }


def _fallback_sections(
    page_numbers: list[int],
    page_texts: Mapping[int, str],
    pages_per_section: int = FALLBACK_PAGES_PER_SECTION,
) -> list[dict]:
    """Partition heading-free documents into fixed page groups."""
    if not page_numbers:
        return []
    step = max(1, int(pages_per_section))
    sections: list[dict] = []
    for idx in range(0, len(page_numbers), step):
        group = page_numbers[idx : idx + step]
        start_page, end_page = group[0], group[-1]
        title = (
            f"Page {start_page}"
            if start_page == end_page
            else f"Pages {start_page}-{end_page}"
        )
        sections.append(
            {
                "id": f"S-{len(sections) + 1:04d}",
                "title": title,
                "level": 1,
                "heading_path": [title],
                "start_page": start_page,
                "end_page": end_page,
                "start_offset": 0,
                "end_offset": len(page_texts.get(end_page, "")),
                "fallback": True,
            }
        )
    return sections


def build_outline(
    extracted: Mapping[str, object],
    *,
    document_id: str = "",
    bookmarks: Sequence[Mapping[str, object]] | None = None,
    pages_per_section: int = FALLBACK_PAGES_PER_SECTION,
) -> dict:
    """Build a deterministic outline structure from one extracted document payload."""
    pages = sorted(
        (dict(p) for p in extracted.get("pages") or [] if isinstance(p, Mapping)),
        key=lambda item: int(item.get("page") or 0),
    )
    page_numbers = [int(p.get("page") or 0) for p in pages if int(p.get("page") or 0) >= 1]
    total_pages = max(page_numbers) if page_numbers else 0
    page_texts: dict[int, str] = {}

    raw_candidates: list[dict] = []
    contents_pages: set[int] = set()
    for page in pages:
        page_no = int(page.get("page") or 0)
        if page_no < 1:
            continue
        text = _canonical_page_text(page)
        page_texts[page_no] = text
        found = _page_headings(page, text)
        if _is_contents_page(text, found, str(page.get("text") or "")):
            contents_pages.add(page_no)
        for item in found:
            raw_candidates.append(
                {
                    "text": item["text"],
                    "level": int(item["level"]),
                    "page": page_no,
                    "text_offset": int(item["text_offset"]),
                    "promoted": bool(item.get("promoted", False)),
                }
            )

    # Count distinct pages per normalized heading text to drop repeated running titles.
    pages_by_title: dict[str, set[int]] = {}
    for item in raw_candidates:
        key = str(item["text"]).casefold()
        pages_by_title.setdefault(key, set()).add(int(item["page"]))
    running_titles = {
        key
        for key, page_set in pages_by_title.items()
        if len(page_set) >= RUNNING_TITLE_MIN_PAGES
    }

    cleaned_internal: list[dict] = []
    for item in raw_candidates:
        text = str(item["text"]).strip()
        page_no = int(item["page"])
        if not text:
            continue
        if _CONTENTS_HEADING_RE.match(text):
            continue
        if page_no in contents_pages and _TOC_DOT_LEADER_RE.search(text):
            continue
        if text.casefold() in running_titles:
            continue
        if _NOTE_CALLOUT_RE.match(text) or _WRAPPED_FRAGMENT_RE.match(text):
            continue
        cleaned_internal.append(item)

    # Levels come from the library; promoted bold clauses inherit the library's
    # level for sibling clauses of the same numbering depth when present.
    library_levels_by_depth: dict[int, Counter[int]] = {}
    for item in cleaned_internal:
        if item["promoted"]:
            continue
        depth = _clause_depth(str(item["text"]))
        if depth is not None:
            library_levels_by_depth.setdefault(depth, Counter())[int(item["level"])] += 1

    for item in cleaned_internal:
        if not item["promoted"]:
            continue
        depth = _clause_depth(str(item["text"]))
        if depth is not None and depth in library_levels_by_depth:
            item["level"] = library_levels_by_depth[depth].most_common(1)[0][0]

    headings = [
        {
            "text": str(item["text"]),
            "level": int(item["level"]),
            "page": int(item["page"]),
            "text_offset": int(item["text_offset"]),
        }
        for item in cleaned_internal
    ]

    embedded_documents = _detect_embedded_documents(pages, headings, total_pages)

    sections: list[dict] = []
    fallback = False
    if not headings:
        fallback = True
        sections = _fallback_sections(
            page_numbers, page_texts, pages_per_section=pages_per_section
        )
    else:
        first = headings[0]
        first_page = int(first["page"])
        first_offset = int(first["text_offset"])
        leading_chars = sum(
            len(page_texts.get(pno, "").strip())
            for pno in page_numbers
            if pno < first_page
        ) + len(page_texts.get(first_page, "")[:first_offset].strip())
        if (first_page > 1 or first_offset > 0) and leading_chars >= documents.MIN_TEXT_CHARACTERS:
            fm_end_page = first_page - 1 if first_offset == 0 else first_page
            fm_end_offset = (
                len(page_texts.get(fm_end_page, ""))
                if first_offset == 0
                else first_offset
            )
            sections.append(
                {
                    "id": "S-0001",
                    "title": "Front matter",
                    "level": 0,
                    "heading_path": ["Front matter"],
                    "start_page": page_numbers[0] if page_numbers else 1,
                    "end_page": max(page_numbers[0] if page_numbers else 1, fm_end_page),
                    "start_offset": 0,
                    "end_offset": fm_end_offset,
                    "front_matter": True,
                }
            )

        stack: list[tuple[int, str]] = []
        for idx, heading in enumerate(headings):
            level = int(heading["level"])
            title = str(heading["text"])
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            heading_path = [entry[1] for entry in stack]
            start_page = int(heading["page"])
            start_offset = int(heading["text_offset"])
            if idx + 1 < len(headings):
                nxt = headings[idx + 1]
                nxt_page = int(nxt["page"])
                nxt_offset = int(nxt["text_offset"])
                if nxt_page == start_page:
                    end_page = start_page
                    end_offset = nxt_offset
                elif nxt_offset == 0:
                    end_page = max(start_page, nxt_page - 1)
                    end_offset = len(page_texts.get(end_page, ""))
                else:
                    end_page = nxt_page
                    end_offset = nxt_offset
            else:
                end_page = total_pages or start_page
                end_offset = len(page_texts.get(end_page, ""))

            sections.append(
                {
                    "id": f"S-{len(sections) + 1:04d}",
                    "title": title,
                    "level": level,
                    "heading_path": heading_path,
                    "start_page": start_page,
                    "end_page": end_page,
                    "start_offset": start_offset,
                    "end_offset": end_offset,
                }
            )

    normalized_bookmarks = [
        {
            "title": str(item.get("title") or "").strip(),
            "level": max(1, int(item.get("level") or 1)),
            "page": int(item.get("page") or 0),
        }
        for item in bookmarks or []
        if isinstance(item, Mapping) and str(item.get("title") or "").strip()
    ]

    return {
        "outline_version": OUTLINE_VERSION,
        "document_id": document_id,
        "source_sha1": str(extracted.get("source_sha1") or ""),
        "extracted_text_sha1": document_analysis.extracted_text_sha(dict(extracted)),
        "transcript_sha1": documents.transcript_sha1(extracted),
        "layout_version": int(extracted.get("layout_version") or 0),
        "outline_identity": outline_identity(extracted),
        "page_count": total_pages,
        "fallback": fallback,
        "contents_pages": sorted(contents_pages),
        "headings": headings,
        "sections": sections,
        "embedded_documents": embedded_documents,
        "bookmarks": normalized_bookmarks,
        "bookmark_agreement": bookmark_agreement(headings, normalized_bookmarks),
    }


def ensure_outline(
    workspace: Workspace, document_id: str, *, force: bool = False
) -> dict | None:
    """Build and persist ``Documents/.outline/<document_id>.json`` when missing or stale."""
    extracted = documents.cached_extraction(workspace, document_id)
    if extracted is None or str(extracted.get("state") or "") == "failed":
        return None
    if not force and is_current(workspace, document_id, extracted):
        return load_outline(workspace, document_id)

    with document_analysis.document_lock(workspace, document_id):
        extracted = documents.cached_extraction(workspace, document_id)
        if extracted is None or str(extracted.get("state") or "") == "failed":
            return None
        if not force and is_current(workspace, document_id, extracted):
            return load_outline(workspace, document_id)

        bookmarks: list[dict] = []
        if str(extracted.get("source_suffix") or "").lower() == ".pdf":
            doc = next(
                (item for item in workspace.documents if str(item.get("id")) == document_id),
                None,
            )
            if doc is not None:
                try:
                    pdf_path = documents.document_path(workspace, doc)
                except Exception:
                    pdf_path = None
                if pdf_path is not None and pdf_path.exists():
                    bookmarks = extract_pdf_bookmarks(pdf_path)

        outline = build_outline(
            extracted, document_id=document_id, bookmarks=bookmarks
        )
        write_json_atomic(outline_path(workspace, document_id), outline)
        return outline


def compact_outline_for_merge(
    outline: Mapping[str, object] | None,
    *,
    max_headings: int = 200,
    max_characters: int = 7_500,
) -> dict[str, object] | None:
    """Return a compact, headings-only outline projection for merge and reduction prompts.

    Carries document page count, embedded-document ranges, contents pages, and
    heading titles with levels and pages (or fallback page-group spans when no
    headings were detected). Trims trailing entries within ``max_characters``
    and records any omission count so the outline fits its preset budget
    without ever dropping silently.
    """
    if not isinstance(outline, Mapping):
        return None
    page_count = int(outline.get("page_count") or 0)
    fallback = bool(outline.get("fallback"))
    embedded = [
        {
            "title": str(item.get("title") or "").strip(),
            "start_page": int(item.get("start_page") or 0),
            "end_page": int(item.get("end_page") or 0),
            # The outline stores this as ``printed_total_pages``.
            **(
                {
                    "printed_total": int(
                        item.get("printed_total_pages") or item.get("printed_total")
                    )
                }
                if item.get("printed_total_pages") or item.get("printed_total")
                else {}
            ),
        }
        for item in outline.get("embedded_documents") or []
        if isinstance(item, Mapping)
    ]
    contents_pages = [
        int(page) for page in outline.get("contents_pages") or [] if int(page or 0) > 0
    ]
    payload: dict[str, object] = {
        "page_count": page_count,
        "fallback": fallback,
    }
    if embedded:
        payload["embedded_documents"] = embedded
    if contents_pages:
        payload["contents_pages"] = contents_pages

    raw_headings = [
        {
            "level": max(1, int(item.get("level") or 1)),
            "text": str(item.get("text") or "").strip(),
            "page": int(item.get("page") or 0),
        }
        for item in outline.get("headings") or []
        if isinstance(item, Mapping) and str(item.get("text") or "").strip()
    ]
    if raw_headings:
        kept: list[dict[str, object]] = []
        omitted = 0
        for idx, entry in enumerate(raw_headings):
            if len(kept) >= max_headings:
                omitted = len(raw_headings) - len(kept)
                break
            candidate = {**payload, "headings": [*kept, entry]}
            if len(json.dumps(candidate, separators=(",", ":"), ensure_ascii=False)) > max_characters:
                omitted = len(raw_headings) - len(kept)
                break
            kept.append(entry)
        payload["headings"] = kept
        if omitted:
            payload["headings_omitted"] = omitted
        return payload

    raw_sections = [
        {
            "title": str(item.get("title") or "").strip(),
            "start_page": int(item.get("start_page") or 0),
            "end_page": int(item.get("end_page") or 0),
        }
        for item in outline.get("sections") or []
        if isinstance(item, Mapping) and str(item.get("title") or "").strip()
    ]
    if not raw_sections and page_count <= 0:
        return None
    kept_sections: list[dict[str, object]] = []
    omitted_sections = 0
    for entry in raw_sections:
        if len(kept_sections) >= max_headings:
            omitted_sections = len(raw_sections) - len(kept_sections)
            break
        candidate = {**payload, "sections": [*kept_sections, entry]}
        if len(json.dumps(candidate, separators=(",", ":"), ensure_ascii=False)) > max_characters:
            omitted_sections = len(raw_sections) - len(kept_sections)
            break
        kept_sections.append(entry)
    payload["sections"] = kept_sections
    if omitted_sections:
        payload["sections_omitted"] = omitted_sections
    return payload


def _common_path_prefix(paths: Sequence[Sequence[str]]) -> tuple[str, ...]:
    cleaned = [
        tuple(str(part).strip() for part in path if str(part).strip())
        for path in paths
        if path
    ]
    if not cleaned:
        return ()
    prefix = list(cleaned[0])
    for path in cleaned[1:]:
        limit = min(len(prefix), len(path))
        idx = 0
        while idx < limit and prefix[idx] == path[idx]:
            idx += 1
        prefix = prefix[:idx]
        if not prefix:
            break
    return tuple(prefix)


def chunk_outline_path(
    chunk: Mapping[str, object],
    outline: Mapping[str, object] | None = None,
) -> tuple[str, ...]:
    """Resolve the outline heading path for one chunk or section-note analysis."""
    direct = [
        str(part).strip()
        for part in chunk.get("heading_path") or []
        if str(part or "").strip()
    ]
    if direct:
        return tuple(direct)
    if not isinstance(outline, Mapping) or bool(outline.get("fallback")):
        return ()
    sections = [
        item for item in outline.get("sections") or [] if isinstance(item, Mapping)
    ]
    if not sections:
        return ()
    by_id = {str(item.get("id") or ""): item for item in sections if item.get("id")}
    section_ids = [
        str(sid).strip() for sid in chunk.get("section_ids") or [] if str(sid or "").strip()
    ]
    if section_ids:
        matched_paths = [
            list(by_id[sid].get("heading_path") or [])
            for sid in section_ids
            if sid in by_id and by_id[sid].get("heading_path")
        ]
        if matched_paths:
            common = _common_path_prefix(matched_paths)
            if common:
                return common
            return tuple(
                str(part).strip() for part in matched_paths[0] if str(part or "").strip()
            )
    pages = sorted({int(p) for p in chunk.get("pages") or [] if int(p or 0) > 0})
    if not pages:
        return ()
    first_page = pages[0]
    page_paths = [
        list(item.get("heading_path") or [])
        for item in sections
        if item.get("heading_path")
        and int(item.get("start_page") or 0) <= first_page <= int(item.get("end_page") or 0)
    ]
    if not page_paths:
        page_set = set(pages)
        page_paths = [
            list(item.get("heading_path") or [])
            for item in sections
            if item.get("heading_path")
            and any(
                int(item.get("start_page") or 0) <= p <= int(item.get("end_page") or 0)
                for p in page_set
            )
        ]
    if not page_paths:
        return ()
    common = _common_path_prefix(page_paths)
    if common:
        return common
    return tuple(str(part).strip() for part in page_paths[0] if str(part or "").strip())
