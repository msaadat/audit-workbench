"""Local document storage, extraction, model context, chat, and provenance."""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
import uuid
import zipfile
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader

from . import debug_store, llm, telemetry_db
from .agent import prompts
from .evidence import document_anchor
from .workspaces import Workspace, WorkspaceError, write_json_atomic

_log = logging.getLogger(__name__)

DOCUMENT_SUFFIXES = {
    ".pdf", ".txt", ".md", ".markdown", ".docx", ".html", ".htm",
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
#: Mirrors ``intake.DOCUMENT_CATEGORIES``. Kept as a literal rather than an
#: import so ``documents`` stays a leaf module that upload validation can reach
#: without pulling in intake; ``test_document_categories.py`` fails if the two
#: drift.
CATEGORIES = {"regulation", "policy", "minutes", "background", "evidence"}


def display_name(document: object, fallback: str = "") -> str:
    """The name a reader — or a model reading a document — recognises.

    ``source`` is the file as it arrived, "Minutes of Meeting - CFO.docx".
    ``title`` is a slug derived from it at intake, and anything handed the slug
    quotes it back: findings once read "the documents titled
    `minutes_of_meeting_head_procurment`".
    """
    record = document if isinstance(document, Mapping) else {}
    return str(record.get("source") or record.get("title") or fallback or "")


def reference_name(document: object, fallback: str = "") -> str:
    """The name prose refers to a document by: its file name without the
    extension, and with its separators read as spaces when it has no spaces
    of its own — "branch-cash-policy.txt" is "branch cash policy".

    A finding is report prose and names no file; handed the file name, a
    drafting model quotes it.
    """
    name = display_name(document, fallback).strip()
    stem = re.sub(r"\.[A-Za-z][A-Za-z0-9]{0,4}$", "", name) or name
    if " " not in stem:
        stem = re.sub(r"[-_]+", " ", stem).strip() or stem
    return stem


_TITLE_WORDS = re.compile(r"[A-Za-z][A-Za-z'&-]*")
_TITLE_FILLER = {"a", "an", "and", "for", "in", "of", "on", "the", "to", "with", "or", "by"}


def stated_title(workspace: Workspace, document: Mapping[str, Any] | None) -> str:
    """The title a document gives itself on its first line, or ``""``.

    A file named "cloud-onboarding-sop.txt" reads in prose as "cloud
    onboarding sop"; its first line says "Cloud Onboarding Standard Operating
    Procedure". The line is taken only when it reads as a title — short, not
    a sentence, its words capitalized — and shares a word with the file name,
    so a running head ("Confidential", "Page 1 of 3") is never taken for one.
    """

    if not isinstance(document, Mapping) or not document.get("id"):
        return ""
    extracted = cached_extraction(workspace, str(document["id"]))
    pages = (extracted or {}).get("pages") or []
    first = pages[0] if pages and isinstance(pages[0], Mapping) else None
    text, _origin = page_effective_text(first)
    line = next((value.strip(" #*\t") for value in text.splitlines() if value.strip(" #*\t")), "")
    words = _TITLE_WORDS.findall(line)
    if not line or len(line) > 100 or not 2 <= len(words) <= 14 or line[-1] in ".:;,":
        return ""
    significant = [word for word in words if word.lower() not in _TITLE_FILLER]
    capitalized = all(word[0].isupper() for word in significant)
    if not significant or not words[0][0].isupper() or not (capitalized or len(words) <= 8):
        return ""
    stem = {word.lower() for word in _TITLE_WORDS.findall(reference_name(document))}
    if not stem & {word.lower() for word in significant}:
        return ""
    return line


def prose_name(workspace: Workspace, document: Mapping[str, Any] | None, fallback: str = "") -> str:
    """The name report prose gives a document: its own title, else its file
    name read as words (:func:`reference_name`)."""

    return stated_title(workspace, document) or reference_name(document, fallback)


MIN_TEXT_CHARACTERS = 40
#: Fraction of a PDF page covered by picture/diagram regions above which the
#: page is treated as visual-layout (e.g. swimlane flowcharts) and routed to
#: vision transcription when a vision model is configured.
DOCUMENT_VISUAL_PICTURE_SHARE = 0.25


def is_visual_layout_page(page: Mapping[str, Any]) -> bool:
    """Return True when a PDF page's layout is dominated by pictures or diagrams."""
    try:
        share = float(page.get("picture_share") or 0.0)
    except (TypeError, ValueError):
        return False
    return share >= DOCUMENT_VISUAL_PICTURE_SHARE
#: Bumped when the structured/layout view's rendering changes.
#: - v1 added ``layout_text`` for PDFs.
#: - v2 adds structured ``markdown``, ``regions``, ``picture_share``, and
#:   ``headings`` for PDFs (PyMuPDF4LLM) and ``markdown`` + ``headings`` for
#:   DOCX (MarkItDown), leaving ``text`` and ``extracted_text_sha1`` untouched.
#: Existing extractions below this version are upgraded lazily by
#: :func:`ensure_structure`.
LAYOUT_VERSION = 2
ASSISTANT_DOCUMENT_CONTEXT_MAX_CHARACTERS = 80_000


def extractor_mode() -> str:
    """Return ``'legacy'`` or ``'auto'`` from ``DOCUMENT_EXTRACTOR``."""
    raw = str(os.environ.get("DOCUMENT_EXTRACTOR") or "auto").strip().lower()
    return "legacy" if raw == "legacy" else "auto"


def _load_pymupdf4llm():
    """Return ``(pymupdf, pymupdf4llm)`` when auto mode is on and installed."""
    if extractor_mode() == "legacy":
        return None
    try:
        import pymupdf
        try:
            import pymupdf.layout  # noqa: F401 — activates layout regions
        except ImportError:
            pass
        import pymupdf4llm
    except ImportError:
        return None
    return pymupdf, pymupdf4llm


def _load_markitdown():
    """Return ``MarkItDown`` class when auto mode is on and installed."""
    if extractor_mode() == "legacy":
        return None
    try:
        from markitdown import MarkItDown
    except ImportError:
        return None
    return MarkItDown


_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_BOLD_LINE_RE = re.compile(r"^(?:[-*+]\s+)?\*\*(.+?)\*\*\s*$")
# A clause number followed by a capitalised title: ``1.1 Scope``, ``6.5. Risk``,
# ``4. PROCEDURES``, ``XI. Governance``, ``1 Introduction``. Each number part is
# at most two digits, so years (``2024 Annual Report``), amounts and dotted
# dates (``30.06.2025``) never qualify, and the title must start with a capital,
# so ``1.5 million customers`` does not either.
_NUMBERED_CLAUSE_RE = re.compile(
    r"^(?:\d{1,2}(?:\.\d{1,2})+\.?|\d{1,2}\.?|[IVXLCDM]{1,6}\.)\s+[A-Z(\"'“]"
)
_DATE_LEAD_RE = re.compile(
    r"^\d{1,2}\.?\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)\b",
    re.IGNORECASE,
)
_INLINE_EMPHASIS_RE = re.compile(r"(\*\*|__|\*|_|`)")


def _clean_heading_text(raw: str) -> str:
    text = _INLINE_EMPHASIS_RE.sub("", str(raw or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _promoted_heading_level(text: str) -> int:
    token = text.split(None, 1)[0].rstrip(".")
    if token.replace(".", "").isdigit():
        return min(6, 2 + token.count("."))
    return 2


def extract_markdown_headings(markdown: str) -> list[dict]:
    """Extract headings from page Markdown, keeping library levels plus clause promotion.

    Library ``#`` headings retain their exact level. A standalone bold line or
    bold list item beginning with a clause number (e.g. ``4. Procedures``,
    ``6.5. Risk & Credit Policy``, ``XI. Scope``) is promoted as a heading
    (eval §5.2, §7.6). Content inside fenced code blocks or PyMuPDF4LLM
    picture-text comments is ignored.
    """
    headings: list[dict] = []
    in_fence = False
    in_picture = False
    for raw_line in str(markdown or "").splitlines():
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
                headings.append({"text": text, "level": len(atx.group(1))})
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
                headings.append(
                    {"text": text, "level": _promoted_heading_level(text)}
                )
    return headings


_PAGE_NUMBER_ONLY_RE = re.compile(
    r"^(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?$", re.IGNORECASE
)


_NUMBER_RE = re.compile(r"\d{1,5}")


def _header_footer_text(text: str) -> str:
    cleaned = _INLINE_EMPHASIS_RE.sub("", str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip().casefold()


def _strip_running_headers_footers(chunks: list[Mapping]) -> list[str]:
    """Strip true running ``page-header`` / ``page-footer`` spans without dropping unique headings.

    ``pymupdf-layout`` occasionally labels a unique top-of-page chapter heading
    (e.g. ``4. PROCEDURES FOR MANAGEMENT OF OUTSOURCING ARRANGEMENTS``) as
    ``page-header``, so a box is stripped only when it is evidently running:

    - its text repeats exactly on at least two pages;
    - it differs from page to page only by a number that tracks the page
      (``Page 3 of 51`` on page 3, ``Page 4 of 51`` on page 4, or a printed page
      number offset by front matter) — two pages sharing the same
      printed-minus-physical offset for the same template;
    - or it is a standalone page number.

    Varying numbers that do not track the page, such as ``CHAPTER 4`` on page
    12 and ``CHAPTER 5`` on page 20, are headings and are kept.
    """
    exact_pages: dict[str, set[int]] = {}
    offset_pages: dict[tuple[str, int], set[int]] = {}
    per_chunk: list[list[tuple[int, int, str, str, str, set[int]]]] = []
    for idx, chunk in enumerate(chunks, 1):
        meta = chunk.get("metadata") or {}
        page_no = int(
            (meta.get("page_number") or meta.get("page") or idx)
            if isinstance(meta, Mapping)
            else idx
        )
        text = str(chunk.get("text") or "")
        entries: list[tuple[int, int, str, str, str, set[int]]] = []
        for box in chunk.get("page_boxes") or []:
            if not isinstance(box, Mapping):
                continue
            if str(box.get("class") or "") not in {"page-header", "page-footer"}:
                continue
            pos = box.get("pos")
            if not isinstance(pos, (list, tuple)) or len(pos) < 2:
                continue
            start, end = int(pos[0]), int(pos[1])
            if start < 0 or end <= start or end > len(text):
                continue
            snippet = text[start:end].strip()
            if not snippet:
                continue
            exact = _header_footer_text(snippet)
            template = _NUMBER_RE.sub("#", exact)
            offsets = {int(n) - page_no for n in _NUMBER_RE.findall(exact)}
            entries.append((start, end, snippet, exact, template, offsets))
            exact_pages.setdefault(exact, set()).add(page_no)
            for offset in offsets:
                offset_pages.setdefault((template, offset), set()).add(page_no)
        per_chunk.append(entries)

    cleaned_texts: list[str] = []
    for chunk, entries in zip(chunks, per_chunk):
        text = str(chunk.get("text") or "")
        drop_spans = sorted(
            (
                (start, end)
                for start, end, snippet, exact, template, offsets in entries
                if len(exact_pages.get(exact, ())) >= 2
                or any(
                    len(offset_pages.get((template, offset), ())) >= 2
                    for offset in offsets
                )
                or _PAGE_NUMBER_ONLY_RE.match(_clean_heading_text(snippet))
            ),
            reverse=True,
        )
        for start, end in drop_spans:
            text = text[:start] + text[end:]
        cleaned_texts.append(re.sub(r"\n{3,}", "\n\n", text).strip())
    return cleaned_texts


def _structured_pdf_pages(path: Path) -> dict[int, dict] | None:
    """Run PyMuPDF4LLM with layout boxes over ``path``, returning per-page dicts."""
    loaded = _load_pymupdf4llm()
    if loaded is None:
        return None
    pymupdf, pymupdf4llm = loaded
    page_areas: dict[int, float] = {}
    pdf_doc = pymupdf.open(str(path))
    try:
        for idx, page in enumerate(pdf_doc, 1):
            rect = page.rect
            page_areas[idx] = max(1.0, float(rect.width) * float(rect.height))
    finally:
        pdf_doc.close()
    raw_chunks = [
        chunk
        for chunk in (
            pymupdf4llm.to_markdown(
                str(path),
                page_chunks=True,
                use_ocr=False,
            )
            or []
        )
        if isinstance(chunk, Mapping)
    ]
    cleaned_markdowns = _strip_running_headers_footers(raw_chunks)
    by_page: dict[int, dict] = {}
    for idx, (chunk, markdown) in enumerate(
        zip(raw_chunks, cleaned_markdowns), 1
    ):
        meta = chunk.get("metadata") or {}
        page_no = int(
            meta.get("page_number") or meta.get("page") or idx
        )
        page_area = page_areas.get(page_no, 1.0)
        regions: list[dict] = []
        picture_area = 0.0
        for box in chunk.get("page_boxes") or []:
            if not isinstance(box, Mapping):
                continue
            raw_bbox = box.get("bbox")
            if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) < 4:
                continue
            x0, y0, x1, y1 = (float(raw_bbox[i]) for i in range(4))
            area = max(0.0, (x1 - x0) * (y1 - y0))
            area_share = round(min(1.0, area / page_area), 4)
            region_class = str(box.get("class") or "")
            regions.append(
                {
                    "class": region_class,
                    "bbox": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
                    "area_share": area_share,
                }
            )
            if region_class == "picture":
                picture_area += area_share
        by_page[page_no] = {
            "markdown": markdown,
            "regions": regions,
            "picture_share": round(min(1.0, picture_area), 4),
            "headings": extract_markdown_headings(markdown),
        }
    return by_page


def _structured_docx(path: Path) -> dict | None:
    """Run MarkItDown on ``path``, returning ``markdown`` and ``headings``."""
    markitdown_cls = _load_markitdown()
    if markitdown_cls is None:
        return None
    result = markitdown_cls().convert(str(path))
    markdown = str(getattr(result, "text_content", "") or "").strip()
    return {
        "markdown": markdown,
        "headings": extract_markdown_headings(markdown),
    }


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha1_bytes(content: bytes) -> str:
    return hashlib.sha1(content).hexdigest()


def _documents_dir(workspace: Workspace) -> Path:
    """Where this workspace's documents live, named without touching the disk.

    Naming a path is not creating one. Readiness asks for this path once per
    document per capability — thousands of times to render one record view —
    and a ``mkdir`` here made every one of those a write syscall against a
    directory that already existed. Callers that are about to write into the
    directory use :func:`_ensure_documents_dir` instead.
    """
    return workspace.root / "Documents"


def _ensure_documents_dir(workspace: Workspace) -> Path:
    """:func:`_documents_dir`, created if a write is about to land in it."""
    path = _documents_dir(workspace)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _document(workspace: Workspace, doc_id: str) -> dict:
    doc = next((item for item in workspace.documents if item.get("id") == doc_id), None)
    if doc is None:
        raise WorkspaceError(f"Document '{doc_id}' not found.")
    return doc


def document_path(workspace: Workspace, document: dict) -> Path:
    root = _documents_dir(workspace).resolve()
    path = (root / str(document.get("file") or "")).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise WorkspaceError("The document file is missing or unsafe.")
    return path


def cache_path(workspace: Workspace, doc_id: str) -> Path:
    return _documents_dir(workspace) / ".extracted" / f"{doc_id}.json"


# Readiness asks whether each document has usable text several times over per
# pass — once to decide it is analyzable, again for chunking, again for
# classification text — and each ask opened and parsed the whole extraction,
# page text included. A caller that writes no extraction in its span may
# memoize that for its duration. Reentrant, like the classification scope.
_extraction_cache: ContextVar[dict | None] = ContextVar("documents_request_cache", default=None)


@contextmanager
def request_cache_scope():
    if _extraction_cache.get() is not None:
        yield
        return
    token = _extraction_cache.set({})
    try:
        yield
    finally:
        _extraction_cache.reset(token)


def cached_extraction(workspace: Workspace, doc_id: str) -> dict | None:
    """Return the cached extraction for the document's current source, or None.

    Read-only: unlike :func:`extract_document` this never extracts, writes, or
    touches the workspace. Deterministic capability readiness and unit expansion
    need to know what text already exists without producing it as a side effect
    of asking.

    Inside a :func:`request_cache_scope` the payload is shared rather than
    copied — it carries every page of extracted text, and duplicating that for
    each of the thousands of asks would cost more than the read it saves. The
    read-only contract above is what makes that safe; callers treat the result
    as immutable.
    """
    cache = _extraction_cache.get()
    key = (str(workspace.root), str(doc_id))
    if cache is not None and key in cache:
        return cache[key]
    payload = _read_extraction(workspace, doc_id)
    if cache is not None:
        cache[key] = payload
    return payload


def is_sub_document(document: Mapping[str, Any] | None) -> bool:
    """True when ``document`` is a page-range sub-document split from a parent pack."""
    return bool(isinstance(document, Mapping) and str(document.get("parent_id") or "").strip())


def sub_document_pages(document: Mapping[str, Any] | None) -> list[int] | None:
    """Sorted physical 1-based page numbers owned by a sub-document, or None."""
    if not is_sub_document(document):
        return None
    raw = document.get("page_range") or document.get("pages")
    if isinstance(raw, list):
        return sorted({int(p) for p in raw if int(p) >= 1})
    return None


def sub_document_ids(workspace: Workspace, parent_id: str) -> list[str]:
    """Sub-document IDs belonging to ``parent_id``, in page order."""
    children = [
        doc
        for doc in workspace.documents
        if str(doc.get("parent_id") or "") == str(parent_id)
    ]
    children.sort(
        key=lambda item: (
            min(sub_document_pages(item) or [0]),
            str(item.get("id") or ""),
        )
    )
    return [str(item.get("id")) for item in children]


def is_segmented_parent(workspace: Workspace, doc_id: str) -> bool:
    """True when ``doc_id`` has been segmented into 2+ child sub-documents."""
    return bool(sub_document_ids(workspace, doc_id))


def remove_sub_document_sidecars(workspace: Workspace, sub_id: str) -> None:
    """Remove per-sub-document sidecars without deleting the parent's source file."""
    from . import (
        document_analysis,
        document_classification,
        document_outline,
        document_search,
    )

    cache_path(workspace, sub_id).unlink(missing_ok=True)
    document_analysis.remove_sidecars(workspace, sub_id)
    document_classification.remove_sidecars(workspace, sub_id)
    document_outline.remove_sidecars(workspace, sub_id)
    document_search.remove_sidecars(workspace, sub_id)


def _slice_sub_document_extraction(
    sub_doc: Mapping[str, Any], parent_extracted: Mapping[str, Any]
) -> dict:
    """Project a parent extraction onto a sub-document's physical page range."""
    allowed = set(sub_document_pages(sub_doc) or [])
    pages = [
        dict(page)
        for page in parent_extracted.get("pages") or []
        if isinstance(page, Mapping)
        and (not allowed or int(page.get("page") or 0) in allowed)
    ]
    digest = hashlib.sha1()
    for page in pages:
        digest.update(f"\n\fPAGE:{int(page.get('page') or 0)}\n".encode())
        digest.update(str(page.get("text") or "").encode("utf-8"))
    sliced = {
        **dict(parent_extracted),
        "document_id": str(sub_doc.get("id") or ""),
        "parent_document_id": str(sub_doc.get("parent_id") or ""),
        "pages": pages,
        "extracted_text_sha1": digest.hexdigest(),
    }
    t_sha = transcript_sha1(sliced)
    if t_sha:
        sliced["transcript_sha1"] = t_sha
    else:
        sliced.pop("transcript_sha1", None)
    return sliced


def _read_extraction(workspace: Workspace, doc_id: str) -> dict | None:
    document = next(
        (item for item in workspace.documents if item.get("id") == doc_id), None
    )
    if document is None:
        return None
    if is_sub_document(document):
        parent_id = str(document.get("parent_id") or "")
        parent_extracted = _read_extraction(workspace, parent_id)
        if parent_extracted is None:
            return None
        return _slice_sub_document_extraction(document, parent_extracted)
    path = cache_path(workspace, doc_id)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("source_sha1") != document.get("sha1"):
        return None
    return payload


def page_transcript_markdown(page: Mapping[str, object] | None) -> str:
    """Return the persisted model-generated transcript Markdown for one page, or ''."""
    if not isinstance(page, Mapping):
        return ""
    transcript = page.get("transcript")
    if not isinstance(transcript, Mapping):
        return ""
    return str(transcript.get("markdown") or "").strip()


def page_has_transcript(page: Mapping[str, object] | None) -> bool:
    return bool(page_transcript_markdown(page))


def page_is_blank_transcript(page: Mapping[str, object] | None) -> bool:
    """Whether a page was explicitly settled as blank by intake transcription."""
    if not isinstance(page, Mapping):
        return False
    transcript = page.get("transcript")
    return isinstance(transcript, Mapping) and bool(transcript.get("blank"))


def page_transcription_settled(page: Mapping[str, object] | None) -> bool:
    """Whether intake transcription already settled this page (text or blank).

    Unlike :func:`page_has_transcript` (which is true only for non-empty
    Markdown and drives text consumers), this is also true for genuinely blank
    separator pages so they are never re-sent to the vision model on later runs.
    """
    return page_has_transcript(page) or page_is_blank_transcript(page)


def page_effective_text(page: Mapping[str, object] | None) -> tuple[str, str]:
    """Return ``(text, origin)`` for one page, preferring usable extracted text."""
    if not isinstance(page, Mapping):
        return "", "extracted_text"
    raw = str(page.get("text") or "")
    transcript = page_transcript_markdown(page)
    if len(raw.strip()) >= MIN_TEXT_CHARACTERS or not transcript:
        return raw, "extracted_text"
    return transcript, "model_transcript"


def transcript_sha1(extracted: Mapping[str, object] | None) -> str:
    """Hash of persisted per-page transcripts in an extraction, or '' when none exist.

    Kept separate from ``extracted_text_sha1`` so adding or updating a scanned
    page's transcript never invalidates hashes keyed on raw extracted text,
    while still triggering search-index updates.
    """
    if not isinstance(extracted, Mapping):
        return ""
    entries: list[tuple[int, str]] = []
    for page in extracted.get("pages") or []:
        if not isinstance(page, Mapping):
            continue
        markdown = page_transcript_markdown(page)
        if markdown:
            entries.append((int(page.get("page") or 0), markdown))
    if not entries:
        return ""
    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha1()
    for page_no, markdown in entries:
        digest.update(f"\n\fTRANSCRIPT:{page_no}\n".encode("utf-8"))
        digest.update(markdown.encode("utf-8"))
    return digest.hexdigest()


def save_page_transcript(
    workspace: Workspace,
    doc_id: str,
    page: int,
    transcript: Mapping[str, object],
) -> dict:
    """Persist one page's model transcript inside ``Documents/.extracted/<id>.json``.

    Holds the per-document lock and reloads from disk so parallel page
    transcriptions on the same PDF never clobber each other. Raw ``text`` and
    ``extracted_text_sha1`` stay untouched.
    """
    from . import document_analysis

    page_no = int(page)
    blank = bool(transcript.get("blank") or transcript.get("blank_page"))
    markdown = str(transcript.get("markdown") or "").strip()
    if not markdown and not blank:
        raise WorkspaceError("Page transcript markdown cannot be blank.")
    record = {
        "markdown": "" if blank and not markdown else markdown,
        **({"blank": True} if blank and not markdown else {}),
        "model": str(transcript.get("model") or ""),
        "profile_hash": str(transcript.get("profile_hash") or ""),
        "generated_at": str(transcript.get("generated_at") or utcnow()),
        "auditor_confirmed": False,
        **(
            {"agent_run_id": str(transcript["agent_run_id"])}
            if transcript.get("agent_run_id")
            else {}
        ),
        **(
            {"unit_id": str(transcript["unit_id"])}
            if transcript.get("unit_id")
            else {}
        ),
        **(
            {"prepared_media_set_hash": str(transcript["prepared_media_set_hash"])}
            if transcript.get("prepared_media_set_hash")
            else {}
        ),
    }
    with document_analysis.document_lock(workspace, doc_id):
        payload = _read_extraction(workspace, doc_id)
        if payload is None:
            raise WorkspaceError(
                f"Document '{doc_id}' has no cached extraction to attach a transcript to."
            )
        pages = [dict(item) for item in payload.get("pages") or []]
        updated_page = False
        for item in pages:
            if int(item.get("page") or 0) == page_no:
                item["transcript"] = record
                updated_page = True
                break
        if not updated_page:
            raise WorkspaceError(
                f"Document '{doc_id}' does not have page {page_no}."
            )
        updated = {
            **payload,
            "pages": pages,
            "transcript_sha1": transcript_sha1({"pages": pages}),
        }
        write_json_atomic(cache_path(workspace, doc_id), updated)
        cache = _extraction_cache.get()
        if cache is not None:
            cache[(str(workspace.root), str(doc_id))] = updated
        return updated


def _validate_upload(filename: str, category: str) -> tuple[str, str, str]:
    source = Path(filename or "document").name
    suffix = Path(source).suffix.lower()
    if suffix not in DOCUMENT_SUFFIXES:
        raise WorkspaceError(f"Unsupported document type '{suffix or '<none>'}'.")
    # Unset is the normal state on arrival. What a document is to this
    # engagement is read from its opening page after import, so an upload that
    # names no category is stating the truth rather than omitting a field.
    category = str(category or "").lower()
    if category and category not in CATEGORIES:
        raise WorkspaceError("Unknown document category.")
    return source, suffix, category


def document_by_source(workspace: Workspace, filename: str) -> dict | None:
    source = Path(filename or "document").name.casefold()
    return next(
        (doc for doc in workspace.documents if str(doc.get("source") or "").casefold() == source),
        None,
    )


def add_document(
    workspace: Workspace,
    filename: str,
    content: bytes,
    *,
    category: str = "",
    note: str = "",
    replace: bool = False,
) -> dict:
    source, suffix, category = _validate_upload(filename, category)
    existing = document_by_source(workspace, source)
    if existing is not None:
        if not replace:
            raise WorkspaceError(
                f"Document '{source}' already exists. Confirm replacement to overwrite it."
            )
        return replace_document(workspace, existing["id"], source, content)

    sha1 = _sha1_bytes(content)
    doc_id = uuid.uuid4().hex[:10]
    target = _ensure_documents_dir(workspace) / f"{doc_id}{suffix}"
    target.write_bytes(content)
    doc = {
        "id": doc_id,
        "file": target.name,
        "source": source,
        "source_id": None,
        "relative_path": None,
        "title": Path(source).stem,
        "category": category,
        "pages": None,
        "sha1": sha1,
        "text_state": "image_only" if suffix in IMAGE_SUFFIXES else "pending",
        "note": str(note or ""),
        "created": utcnow(),
        "updated": None,
        "created_by": "user",
        "agent_run_id": None,
    }
    workspace.documents.append(doc)
    workspace.save()
    extract_document(workspace, doc_id)
    from . import document_analysis
    document_analysis.update_status(workspace, doc_id, search_index_state="pending")
    return _document(workspace, doc_id)


def replace_document(workspace: Workspace, doc_id: str, filename: str, content: bytes) -> dict:
    """Replace a document's content in place after the caller confirms it.

    The stable document ID lets existing links resolve to the current file while
    their stored source hash continues to reveal that the evidence has changed.
    """
    from . import (
        document_analysis,
        document_outline,
        document_search,
        document_segmentation,
    )
    with document_analysis.document_lock(workspace, doc_id):
        doc = _document(workspace, doc_id)
        source, suffix, _ = _validate_upload(filename, str(doc.get("category") or ""))
        target = _ensure_documents_dir(workspace) / f"{doc_id}{suffix}"
        temporary = _ensure_documents_dir(workspace) / f".{doc_id}.upload{suffix}"
        temporary.write_bytes(content)
        old_path = None
        try:
            old_path = document_path(workspace, doc)
        except WorkspaceError:
            pass
        temporary.replace(target)
        if old_path is not None and old_path != target:
            old_path.unlink(missing_ok=True)
        cache_path(workspace, doc_id).unlink(missing_ok=True)
        document_outline.remove_sidecars(workspace, doc_id)
        document_segmentation.remove_sidecars(workspace, doc_id)
        for child_id in sub_document_ids(workspace, doc_id):
            remove_sub_document_sidecars(workspace, child_id)
        workspace.documents = [
            item
            for item in workspace.documents
            if str(item.get("parent_id") or "") != str(doc_id)
        ]
        doc.update(
            file=target.name,
            source=source,
            pages=None,
            sha1=_sha1_bytes(content),
            text_state="image_only" if suffix in IMAGE_SUFFIXES else "pending",
            updated=utcnow(),
        )
        doc.pop("version", None)
        doc.pop("supersedes", None)
        workspace.save()
        document_analysis.invalidate_for_replacement(
            workspace, doc_id, preserve_for_reextract=True
        )
        document_search.invalidate(workspace, doc_id)
        extracted = extract_document(workspace, doc_id, force=True)
        # Durable section notes are kept. They are keyed by their unit's text,
        # so a unit whose text the new version leaves unchanged reuses its note
        # (citations re-resolved where the text now sits) and a changed unit
        # simply has no note. Which units survive cannot be decided here: the
        # upload-time extraction has neither the structured Markdown nor the
        # transcripts the units are built from. The next analysis prunes the
        # notes of units the document no longer has (eval §5.10).
        if str((extracted or {}).get("state") or "") == "failed":
            document_analysis.prune_section_notes(workspace, doc_id)
        return _document(workspace, doc_id)


def update_document(workspace: Workspace, doc_id: str, changes: dict) -> dict:
    doc = _document(workspace, doc_id)
    allowed = {"title", "category", "note"}
    if set(changes) - allowed:
        raise WorkspaceError("Unknown document field.")
    if "category" in changes and changes["category"] not in CATEGORIES:
        raise WorkspaceError("Unknown document category.")
    for key in allowed & set(changes):
        doc[key] = str(changes[key] or "")
    workspace.save()
    return doc


def remove_document(workspace: Workspace, doc_id: str) -> None:
    doc = _document(workspace, doc_id)
    if is_sub_document(doc):
        remove_sub_document_sidecars(workspace, doc_id)
        workspace.documents.remove(doc)
        workspace.save()
        return
    try:
        document_path(workspace, doc).unlink(missing_ok=True)
    except WorkspaceError:
        pass
    cache_path(workspace, doc_id).unlink(missing_ok=True)
    from . import (
        document_analysis,
        document_classification,
        document_outline,
        document_search,
        document_segmentation,
    )
    for child_id in sub_document_ids(workspace, doc_id):
        remove_sub_document_sidecars(workspace, child_id)
    workspace.documents = [
        item
        for item in workspace.documents
        if str(item.get("parent_id") or "") != str(doc_id)
    ]
    document_analysis.remove_sidecars(workspace, doc_id)
    document_classification.remove_sidecars(workspace, doc_id)
    document_outline.remove_sidecars(workspace, doc_id)
    document_search.remove_sidecars(workspace, doc_id)
    document_segmentation.remove_sidecars(workspace, doc_id)
    workspace.documents.remove(doc)
    workspace.save()
    # The import ledger would otherwise keep calling this file "unchanged" and
    # never offer it again.
    from . import intake

    intake.forget_target(workspace, "document", doc_id)


def _layout_text(page) -> str:
    """One PDF page as it is laid out: a table's columns stay in columns.

    The plain extraction puts every cell of a table on its own line and drops
    the empty ones, so a statement line reading ``279,000.00  95,959,000.00``
    no longer says whether 279,000.00 sat under Debit or under Credit — and
    measured on nineteen nostro statements, six of fifty-three amounts were read
    onto the wrong side. Position is the only thing that says, and this keeps
    it. Vertical spacing is dropped, a page-wide indent is trimmed, and nothing
    else is touched, because a cell's horizontal position *is* the column.

    Kept beside ``text`` rather than replacing it: chunking, search,
    categorization and every hash downstream are keyed to the plain text, and
    the reader is the one consumer that needs columns.
    """

    try:
        raw = page.extract_text(
            extraction_mode="layout", layout_mode_space_vertically=False
        )
    except Exception:
        return ""
    lines = [line.rstrip() for line in (raw or "").splitlines() if line.strip()]
    if not lines:
        return ""
    indent = min(len(line) - len(line.lstrip(" ")) for line in lines)
    return "\n".join(line[indent:] for line in lines)


def _pdf_pages(path: Path) -> list[dict]:
    reader = PdfReader(str(path))
    pages = []
    for number, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        layout = _layout_text(page) if text else ""
        images = 0
        try:
            resources = page.get("/Resources") or {}
            xobjects = resources.get("/XObject") or {}
            xobjects = xobjects.get_object() if hasattr(xobjects, "get_object") else xobjects
            images = sum(
                1 for value in xobjects.values()
                if str((value.get_object() if hasattr(value, "get_object") else value).get("/Subtype")) == "/Image"
            )
        except Exception:
            images = 0
        entry = {
            "page": number,
            "text": text,
            "characters": len(text),
            "embedded_images": images,
            "image_only": len(text) < MIN_TEXT_CHARACTERS and images > 0,
            "no_usable_text_no_image": (
                len(text) < MIN_TEXT_CHARACTERS and images == 0
            ),
        }
        if layout:
            entry["layout_text"] = layout
        pages.append(entry)
    return pages


STRUCTURE_FIELDS = ("markdown", "regions", "picture_share", "headings")
_EMPTY_STRUCTURE = {"markdown": "", "regions": [], "picture_share": 0.0, "headings": []}


def _structure_target_version(suffix: str) -> int:
    """The layout version this install can produce for a source suffix."""
    if suffix == ".pdf":
        return LAYOUT_VERSION if _load_pymupdf4llm() is not None else 1
    if suffix == ".docx":
        return LAYOUT_VERSION if _load_markitdown() is not None else 0
    return 0


def extraction_needs_structure(payload: Mapping | None) -> bool:
    """True when :func:`ensure_structure` would do work on this extraction.

    A structured pass that failed for the current target version is recorded
    as ``structure_error`` and is not retried until the source or
    :data:`LAYOUT_VERSION` changes, so readiness cannot loop on a PDF the
    layout model cannot open.
    """
    if payload is None or payload.get("state") == "failed":
        return False
    suffix = str(payload.get("source_suffix") or "").lower()
    target = _structure_target_version(suffix)
    if target <= int(payload.get("layout_version") or 0):
        return False
    error = payload.get("structure_error")
    if isinstance(error, Mapping) and int(error.get("layout_version") or 0) >= target:
        return False
    return True


def document_needs_structure(workspace: Workspace, doc_id: str) -> bool:
    return extraction_needs_structure(cached_extraction(workspace, doc_id))


def ensure_structure(workspace: Workspace, doc_id: str) -> dict | None:
    """Lazily upgrade a cached PDF or DOCX extraction to :data:`LAYOUT_VERSION`.

    Adds ``layout_text`` (v1, PDFs) and structured ``markdown``, ``regions``,
    ``picture_share``, and ``headings`` (v2, PDFs via PyMuPDF4LLM and DOCX via
    MarkItDown) beside existing ``text`` and ``transcript`` fields without
    modifying ``text``, ``extracted_text_sha1``, ``transcript_sha1``, or search
    index state. A payload already at the target version, an unsupported
    suffix, or one whose structured pass already failed for this version is
    returned unchanged. A failure is logged and recorded as
    ``structure_error`` so it is not retried on every call.
    """
    from . import document_analysis

    doc = next(
        (item for item in workspace.documents if str(item.get("id")) == str(doc_id)),
        None,
    )
    if is_sub_document(doc):
        parent_id = str(doc.get("parent_id") or "")
        parent_payload = ensure_structure(workspace, parent_id)
        if parent_payload is None:
            return None
        return _slice_sub_document_extraction(doc, parent_payload)

    payload = _read_extraction(workspace, doc_id)
    if not extraction_needs_structure(payload):
        return payload

    with document_analysis.document_lock(workspace, doc_id):
        payload = _read_extraction(workspace, doc_id)
        if not extraction_needs_structure(payload):
            return payload
        suffix = str(payload.get("source_suffix") or "").lower()
        target_version = _structure_target_version(suffix)
        doc = _document(workspace, doc_id)
        path = document_path(workspace, doc)
        current_version = int(payload.get("layout_version") or 0)
        error: str | None = None
        if suffix == ".pdf":
            layouts: dict[int, str] = {}
            if current_version < 1:
                try:
                    reader = PdfReader(str(path))
                    layouts = {
                        number: _layout_text(page)
                        for number, page in enumerate(reader.pages, 1)
                    }
                except Exception:
                    layouts = {}
            structured: dict[int, dict] | None = None
            if target_version >= 2:
                try:
                    structured = _structured_pdf_pages(path)
                except Exception as failure:
                    error = f"{type(failure).__name__}: {failure}"
                    _log.warning(
                        "Structured PDF extraction failed for document %s: %s",
                        doc_id,
                        error,
                        exc_info=True,
                    )
            achieved_version = (
                2 if structured is not None else max(current_version, 1)
            )
            new_pages: list[dict] = []
            for page in payload.get("pages") or []:
                page_no = int(page.get("page") or 0)
                updated_page = dict(page)
                if (
                    current_version < 1
                    and updated_page.get("text")
                    and layouts.get(page_no)
                    and not updated_page.get("layout_text")
                ):
                    updated_page["layout_text"] = layouts[page_no]
                if structured is not None:
                    updated_page.update(structured.get(page_no) or _EMPTY_STRUCTURE)
                new_pages.append(updated_page)
        else:
            docx_struct: dict | None = None
            try:
                docx_struct = _structured_docx(path)
            except Exception as failure:
                error = f"{type(failure).__name__}: {failure}"
                _log.warning(
                    "Structured DOCX extraction failed for document %s: %s",
                    doc_id,
                    error,
                    exc_info=True,
                )
            achieved_version = LAYOUT_VERSION if docx_struct is not None else current_version
            new_pages = [
                {**dict(page), **docx_struct}
                if idx == 0 and docx_struct is not None
                else dict(page)
                for idx, page in enumerate(payload.get("pages") or [])
            ]
        upgraded = {
            key: value for key, value in payload.items() if key != "structure_error"
        }
        upgraded["pages"] = new_pages
        if achieved_version:
            upgraded["layout_version"] = achieved_version
        if achieved_version < target_version:
            upgraded["structure_error"] = {
                "layout_version": target_version,
                "error": error or "The structured extractor returned nothing.",
                "at": utcnow(),
            }
        write_json_atomic(cache_path(workspace, doc_id), upgraded)
        cache = _extraction_cache.get()
        if cache is not None:
            cache[(str(workspace.root), str(doc_id))] = upgraded
        return upgraded


#: Backward-compatible alias for :func:`ensure_structure`.
ensure_layout = ensure_structure


#: Read as text a person wrote: one page, its Markdown the text.
TEXT_SUFFIXES = {".txt", ".md", ".markdown"}
HTML_SUFFIXES = {".html", ".htm"}


def html_to_markdown(source: str) -> str:
    """An HTML page as Markdown: headings as ``#`` lines, paragraphs, list
    items, table rows as ``|`` rows; scripts, styles and navigation chrome
    dropped. Standard library only, so a saved regulation or an intranet
    policy page reads like any other document, its headings outlined."""

    from html.parser import HTMLParser

    blocks = {"p", "div", "section", "article", "br", "tr", "li", "dd", "dt",
              "blockquote", "pre", "table", "ul", "ol", "dl", "main", "header", "footer"}
    skipped = {"script", "style", "noscript", "template", "svg", "nav", "head"}

    class _Reader(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.lines: list[str] = []
            self.current: list[str] = []
            self.prefix = ""
            self.skip = 0
            self.cells: list[str] | None = None

        def flush(self) -> None:
            text = " ".join("".join(self.current).split())
            if text:
                self.lines.append(self.prefix + text)
            self.current, self.prefix = [], ""

        def handle_starttag(self, tag, attrs):
            if tag in skipped:
                self.skip += 1
                return
            if self.skip:
                return
            if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                self.flush()
                self.prefix = "#" * int(tag[1]) + " "
            elif tag == "li":
                self.flush()
                self.prefix = "- "
            elif tag == "tr":
                self.flush()
                self.cells = []
            elif tag in {"td", "th"} and self.cells is not None:
                self.current = []
            elif tag in blocks:
                self.flush()

        def handle_endtag(self, tag):
            if tag in skipped:
                self.skip = max(0, self.skip - 1)
                return
            if self.skip:
                return
            if tag in {"td", "th"} and self.cells is not None:
                self.cells.append(" ".join("".join(self.current).split()))
                self.current = []
            elif tag == "tr" and self.cells is not None:
                if any(self.cells):
                    self.lines.append("| " + " | ".join(self.cells) + " |")
                self.cells, self.current = None, []
            elif tag in blocks or tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                self.flush()

        def handle_data(self, data):
            if not self.skip:
                self.current.append(data)

    reader = _Reader()
    reader.feed(source)
    reader.close()
    reader.flush()
    out: list[str] = []
    for line in reader.lines:
        table_row = line.startswith("| ")
        continues = table_row and bool(out) and out[-1].startswith("| ")
        if out and not continues:
            out.append("")
        elif continues and (len(out) < 2 or not out[-2].startswith("| ")):
            # The first row is the table's head, as Markdown needs it.
            out.append("|" + " --- |" * out[-1].count(" | ") + " --- |")
        out.append(line)
    return "\n".join(out).strip()


def text_page(path: Path) -> dict:
    """The one page of a text-born document: plain text, Markdown or HTML."""

    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() in HTML_SUFFIXES:
        text = html_to_markdown(text)
    return {"page": 1, "text": text, "characters": len(text.strip()),
            "embedded_images": 0, "image_only": False}


def _docx_page(path: Path) -> list[dict]:
    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
        paragraphs = []
        for paragraph in (node for node in root.iter() if node.tag.endswith("}p")):
            text = "".join(node.text or "" for node in paragraph.iter() if node.tag.endswith("}t")).strip()
            if text:
                paragraphs.append(text)
        text = "\n\n".join(paragraphs)
        images = sum(1 for name in archive.namelist() if name.startswith("word/media/"))
    return [{"page": 1, "text": text, "characters": len(text), "embedded_images": images,
             "image_only": len(text) < MIN_TEXT_CHARACTERS and images > 0}]


def extract_document(workspace: Workspace, doc_id: str, *, force: bool = False) -> dict:
    doc = _document(workspace, doc_id)
    if is_sub_document(doc):
        parent_id = str(doc.get("parent_id") or "")
        parent_extracted = extract_document(workspace, parent_id, force=force)
        return _slice_sub_document_extraction(doc, parent_extracted)
    cache = cache_path(workspace, doc_id)
    previous_transcripts: dict[int, dict] = {}
    previous_structure: dict[int, dict] = {}
    previous_layout: dict = {}
    if cache.exists():
        try:
            payload = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("source_sha1") == doc.get("sha1"):
                if not force:
                    return payload
                for prev_page in payload.get("pages") or []:
                    if isinstance(prev_page, dict) and isinstance(
                        prev_page.get("transcript"), dict
                    ):
                        pno = int(prev_page.get("page") or 0)
                        if pno >= 1:
                            previous_transcripts[pno] = dict(prev_page["transcript"])
                # The structured view is a pure function of the unchanged
                # source, and costs the layout model ~0.5–0.8 s a page, so a
                # forced re-extraction keeps it rather than discarding it.
                if int(payload.get("layout_version") or 0) >= 2:
                    previous_layout["layout_version"] = int(payload["layout_version"])
                    for prev_page in payload.get("pages") or []:
                        if isinstance(prev_page, dict):
                            fields = {
                                key: prev_page[key]
                                for key in STRUCTURE_FIELDS
                                if key in prev_page
                            }
                            if fields:
                                previous_structure[int(prev_page.get("page") or 0)] = fields
                if isinstance(payload.get("structure_error"), dict):
                    previous_layout["structure_error"] = dict(payload["structure_error"])
        except (OSError, json.JSONDecodeError):
            pass
    path = document_path(workspace, doc)
    suffix = path.suffix.lower()
    try:
        if suffix == ".pdf":
            pages = _pdf_pages(path)
        elif suffix in TEXT_SUFFIXES | HTML_SUFFIXES:
            pages = [text_page(path)]
        elif suffix == ".docx":
            pages = _docx_page(path)
        elif suffix in IMAGE_SUFFIXES:
            from . import document_media

            try:
                frames = document_media.image_frame_count(path)
            except document_media.MediaPreparationError:
                # Extraction records the structural visual source without
                # decoding its bytes. Deterministic media preparation owns the
                # typed corrupt/unsupported verdict at execution time.
                frames = 1
            pages = [
                {
                    "page": page,
                    "text": "",
                    "characters": 0,
                    "embedded_images": 1,
                    "image_only": True,
                }
                for page in range(1, frames + 1)
            ]
        else:
            raise WorkspaceError(f"Unsupported document type '{suffix}'.")
        image_only_count = sum(bool(page["image_only"]) for page in pages)
        usable_text_count = sum(
            int(page.get("characters") or 0) >= MIN_TEXT_CHARACTERS
            for page in pages
        )
        visually_routable_count = sum(
            bool(page.get("image_only"))
            or (
                suffix == ".pdf"
                and int(page.get("characters") or 0) < MIN_TEXT_CHARACTERS
                and int(page.get("embedded_images") or 0) == 0
            )
            for page in pages
        )
        state = (
            "image_only"
            if pages and not usable_text_count and visually_routable_count
            else "partial"
            if visually_routable_count
            else "extracted"
        )
        if not pages:
            state = "failed"
        payload = {
            "document_id": doc_id,
            "source_sha1": doc["sha1"],
            "source_suffix": suffix,
            "state": state,
            "pages": pages,
            "extracted_at": utcnow(),
            "error": None,
        }
        # Extraction stays fast (pypdf / stdlib): it runs inside the upload
        # request. The structured view is added afterwards by
        # :func:`ensure_structure`, from the workflow's ``documents.text_ready``
        # stage on the run's own thread.
        if suffix == ".pdf":
            payload["layout_version"] = 1
        if previous_layout and suffix in {".pdf", ".docx"}:
            for page in pages:
                page.update(previous_structure.get(int(page.get("page") or 0), {}))
            if "layout_version" in previous_layout:
                payload["layout_version"] = previous_layout["layout_version"]
            if "structure_error" in previous_layout:
                payload["structure_error"] = previous_layout["structure_error"]
    except Exception as error:
        payload = {
            "document_id": doc_id,
            "source_sha1": doc.get("sha1"),
            "source_suffix": suffix,
            "state": "failed",
            "pages": [],
            "extracted_at": utcnow(),
            "error": str(error),
        }
    digest = hashlib.sha1()
    for page in payload.get("pages") or []:
        digest.update(f"\n\fPAGE:{int(page.get('page') or 0)}\n".encode())
        digest.update(str(page.get("text") or "").encode("utf-8"))
    payload["extracted_text_sha1"] = digest.hexdigest()
    if previous_transcripts and payload.get("state") != "failed":
        for page in payload.get("pages") or []:
            pno = int(page.get("page") or 0)
            if pno in previous_transcripts:
                page["transcript"] = previous_transcripts[pno]
        preserved_sha1 = transcript_sha1(payload)
        if preserved_sha1:
            payload["transcript_sha1"] = preserved_sha1
    write_json_atomic(cache, payload)
    active_cache = _extraction_cache.get()
    if active_cache is not None:
        active_cache[(str(workspace.root), str(doc_id))] = payload
    doc.update(pages=len(payload["pages"]) or None, text_state=payload["state"])
    workspace.save()
    from . import document_analysis
    document_analysis.repair_status(workspace, doc_id)
    current_analysis = document_analysis.generated_record(workspace, doc_id)
    has_derived_text = bool(
        (current_analysis or {}).get("derived_text_markdown")
    ) or bool(payload.get("transcript_sha1"))
    document_analysis.update_status(
        workspace,
        doc_id,
        search_index_state=(
            "pending"
            if payload["state"] != "image_only" or has_derived_text
            else "unsupported"
        ),
    )
    return payload


def preview(workspace: Workspace, doc_id: str, pages: list[int] | None = None) -> dict:
    doc = _document(workspace, doc_id)
    extracted = extract_document(workspace, doc_id)
    selected = _select_pages(extracted, pages)
    return {"document": doc, "pages": selected, "state": extracted["state"], "error": extracted.get("error")}


def _select_pages(extracted: dict, pages: list[int] | None) -> list[dict]:
    available = {int(page["page"]): page for page in extracted.get("pages") or []}
    requested = sorted(set(int(page) for page in (available.keys() if pages is None else pages)))
    if not requested:
        raise WorkspaceError("Select at least one document page.")
    missing = [page for page in requested if page not in available]
    if missing:
        raise WorkspaceError(f"Document page {missing[0]} does not exist.")
    return [available[page] for page in requested]


def prompt_content(
    workspace: Workspace,
    source_ref: str,
    pages: list[int] | None = None,
    *,
    max_characters: int | None = None,
) -> dict:
    """Return bounded, prompt-ready document content and source provenance."""
    source_ref = str(source_ref or "")
    if source_ref.startswith("pack:"):
        from . import methodology
        parts = source_ref.split(":", 2)
        if len(parts) != 3:
            raise WorkspaceError("Invalid methodology-pack reference.")
        pack = methodology.get_pack(workspace, parts[1], parts[2])
        text = str(pack.get("markdown") or "")
        selected = _select_pages({"pages": [{"page": 1, "text": text, "characters": len(text), "embedded_images": 0, "image_only": False}]}, pages)
        doc = {"id": source_ref, "sha1": pack["sha1"]}
    elif source_ref.startswith("intake:"):
        from . import intake
        parts = source_ref.split(":")
        if len(parts) != 3:
            raise WorkspaceError("Invalid intake document reference.")
        batch = intake.load_batch(workspace, parts[1])
        item = next((entry for entry in batch["items"] if entry.get("id") == parts[2]), None)
        if item is None:
            raise WorkspaceError("Intake document reference not found.")
        path = intake.staging_path(workspace, batch, item)
        temp_doc = {"id": source_ref, "sha1": item.get("sha1"), "file": path.name}
        # Staging extraction is isolated from imported-document caches.
        suffix = path.suffix.lower()
        if suffix == ".pdf": selected = _select_pages({"pages": _pdf_pages(path)}, pages)
        elif suffix == ".docx": selected = _select_pages({"pages": _docx_page(path)}, pages)
        elif suffix in TEXT_SUFFIXES | HTML_SUFFIXES:
            selected = _select_pages({"pages": [text_page(path)]}, pages)
        else:
            selected = _select_pages({"pages": [{"page": 1, "text": "", "characters": 0, "embedded_images": 1, "image_only": True}]}, pages)
        doc = temp_doc
    else:
        doc = _document(workspace, source_ref)
        selected = _select_pages(extract_document(workspace, doc["id"]), pages)
    prepared = [{**page, "text": page.get("text") or ""} for page in selected]
    content_pages: list[dict] = []
    truncated_pages: list[int] = []
    omitted_pages: list[int] = []
    remaining = None if max_characters is None else max(0, int(max_characters))
    for page in prepared:
        text = str(page.get("text") or "")
        page_number = int(page["page"])
        if not text:
            omitted_pages.append(page_number)
            continue
        if remaining is None or len(text) <= remaining:
            content_pages.append(page)
            if remaining is not None:
                remaining -= len(text)
            continue
        if remaining > 0:
            content_pages.append({**page, "text": text[:remaining]})
            truncated_pages.append(page_number)
            remaining = 0
        else:
            omitted_pages.append(page_number)
    included = [int(page["page"]) for page in content_pages]
    omitted_pages.extend(
        int(page["page"]) for page in prepared
        if int(page["page"]) not in included and int(page["page"]) not in omitted_pages
    )
    return {
        "source_ref": source_ref,
        "document_id": doc["id"],
        "source_sha1": doc.get("sha1"),
        "pages": content_pages,
        "truncated_pages": truncated_pages,
        "omitted_pages": sorted(set(omitted_pages)),
    }


def _fair_character_allocations(lengths: list[int], budget: int) -> list[int]:
    """Share a fixed prompt budget across documents, redistributing spare room."""
    allocations = [0] * len(lengths)
    remaining_lengths = [max(0, int(value)) for value in lengths]
    active = {index for index, value in enumerate(remaining_lengths) if value > 0}
    remaining_budget = max(0, int(budget))
    while active and remaining_budget:
        share = max(1, remaining_budget // len(active))
        progressed = False
        for index in list(active):
            amount = min(share, remaining_lengths[index], remaining_budget)
            allocations[index] += amount
            remaining_lengths[index] -= amount
            remaining_budget -= amount
            progressed = progressed or amount > 0
            if remaining_lengths[index] == 0:
                active.remove(index)
            if remaining_budget == 0:
                break
        if not progressed:
            break
    return allocations


def assistant_document_context(
    workspace: Workspace,
    document_ids: list[str],
    *,
    max_characters: int = ASSISTANT_DOCUMENT_CONTEXT_MAX_CHARACTERS,
) -> dict:
    """Build bounded prompt context for attached documents."""
    unique_ids = list(dict.fromkeys(str(value or "").strip() for value in document_ids))
    unique_ids = [value for value in unique_ids if value]
    docs = [_document(workspace, document_id) for document_id in unique_ids]
    extracted = [extract_document(workspace, doc["id"]) for doc in docs]
    lengths = [sum(len(str(page.get("text") or "")) for page in item.get("pages") or []) for item in extracted]
    allocations = _fair_character_allocations(lengths, max_characters)
    prompt_documents = []
    manifest = []
    for doc, item, allocation in zip(docs, extracted, allocations, strict=True):
        included = prompt_content(
            workspace, doc["id"], pages=None, max_characters=allocation,
        )
        total_pages = [int(page["page"]) for page in item.get("pages") or []]
        included_pages = [int(page["page"]) for page in included["pages"]]
        entry = {
            "document_id": doc["id"], "title": doc.get("title") or doc.get("source") or doc["id"],
            "source": doc.get("source") or "", "source_sha1": included.get("source_sha1"),
            "pages": included["pages"],
        }
        prompt_documents.append(entry)
        omitted = sorted(set(total_pages) - set(included_pages))
        manifest.append({
            "document_id": doc["id"], "title": entry["title"], "total_pages": len(total_pages),
            "included_pages": included_pages, "truncated_pages": included["truncated_pages"],
            "omitted_pages": omitted, "characters_included": sum(
                len(str(page.get("text") or "")) for page in included["pages"]
            ),
            "trimmed": bool(included["truncated_pages"] or omitted),
            "text_state": doc.get("text_state") or item.get("state"),
        })
    return {
        "documents": prompt_documents, "manifest": manifest,
        "trimmed": any(item["trimmed"] for item in manifest),
        "character_budget": max_characters,
    }


def assistant_document_citations(
    workspace: Workspace,
    citations: list[dict],
    context: dict,
) -> list[dict]:
    """Validate model citations against the exact document text it received."""
    included_text = {
        (str(doc["document_id"]), int(page["page"])): str(page.get("text") or "")
        for doc in context.get("documents") or [] for page in doc.get("pages") or []
    }
    anchors = []
    seen = set()
    for citation in citations or []:
        document_id = str(citation.get("document_id") or "")
        try:
            page = int(citation.get("page"))
        except (TypeError, ValueError):
            continue
        allowed_text = included_text.get((document_id, page))
        if allowed_text is None or (document_id, page) in seen:
            continue
        excerpt = str(citation.get("excerpt") or "").strip()
        if not excerpt or excerpt not in allowed_text:
            excerpt = allowed_text[:240].strip()
        doc = _document(workspace, document_id)
        anchors.append(document_anchor(doc, page, excerpt, generated_by="assistant-chat"))
        seen.add((document_id, page))
    return anchors


def _citation_text(value: object) -> str:
    """Text as a citation is matched: case, quotes, dashes and spacing folded."""
    text = str(value or "").lower()
    for source, target in (("\u2018", "'"), ("\u2019", "'"), ("\u201c", '"'), ("\u201d", '"'),
                           ("\u2013", "-"), ("\u2014", "-"), ("\u00ad", "")):
        text = text.replace(source, target)
    return " ".join(text.split())


def _citation_document(workspace: Workspace, value: object) -> dict | None:
    """The document a citation names, by id or, failing that, by its title."""
    name = str(value or "").strip()
    if not name:
        return None
    for doc in workspace.documents:
        if str(doc.get("id")) == name:
            return doc
    folded = _citation_text(name).replace("_", " ")
    for doc in workspace.documents:
        for label in (doc.get("title"), doc.get("source")):
            label_text = _citation_text(label).replace("_", " ")
            if label_text and (label_text == folded or label_text.rsplit(".", 1)[0] == folded):
                return doc
    return None


def chat_citations(workspace: Workspace, citations: list[dict]) -> list[dict]:
    """Anchors for the pages a chat agent's reply cites, where the excerpt is there.

    Unlike :func:`assistant_document_citations`, the agent was not handed fixed
    pages: it searched and read, so a citation is checked against the page's
    own extracted text instead, and one whose excerpt is not on that page is
    dropped rather than pointed somewhere it does not say.
    """
    anchors: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for number, citation in enumerate(citations or [], start=1):
        doc = _citation_document(workspace, citation.get("document_id"))
        try:
            page = int(citation.get("page"))
        except (TypeError, ValueError):
            continue
        excerpt = " ".join(str(citation.get("excerpt") or "").split())
        if doc is None or not excerpt or (str(doc["id"]), page) in seen:
            continue
        extracted = cached_extraction(workspace, str(doc["id"])) or {}
        found = next(
            (item for item in extracted.get("pages") or []
             if isinstance(item, Mapping) and int(item.get("page") or 0) == page),
            None,
        )
        if found is None:
            continue
        texts = (
            page_effective_text(found)[0], str(found.get("markdown") or ""),
            page_transcript_markdown(found),
        )
        needle = _citation_text(excerpt)
        if not any(needle in _citation_text(text) for text in texts if text):
            continue
        try:
            anchor = document_anchor(doc, page, excerpt[:400], generated_by="assistant-chat")
            # Preserve the original slot even if an earlier excerpt failed verification.
            anchors.append({**anchor, "chat_marker": f"c{number}"})
        except (WorkspaceError, ValueError):
            continue
        seen.add((str(doc["id"]), page))
    return anchors


def append_activity(workspace: Workspace, **fields) -> dict:
    event = {"id": f"AI-{uuid.uuid4().hex[:10].upper()}", "at": utcnow(), **fields}
    handle = telemetry_db.connect(workspace.root)
    handle.execute(
        "INSERT INTO activity_events(at, payload) VALUES(?, ?)",
        (event["at"], telemetry_db.dumps(event)),
    )
    handle.commit()
    return event


def activities(workspace: Workspace, cursor: int = 0, limit: int = 100, document_id: str | None = None) -> dict:
    """One page of the AI activity feed, oldest first.

    Paging used to read and split the whole log to hand back a hundred rows.
    The document filter still applies to the page rather than to the query,
    which is the behaviour the tab was built against.
    """
    cursor = max(0, int(cursor or 0))
    limit = min(250, max(1, int(limit or 100)))
    handle = telemetry_db.connect(workspace.root)
    total = handle.execute("SELECT COUNT(*) FROM activity_events").fetchone()[0]
    items = [
        telemetry_db.loads(row["payload"], {})
        for row in handle.execute(
            "SELECT payload FROM activity_events ORDER BY seq LIMIT ? OFFSET ?",
            (limit, cursor),
        )
    ]
    next_cursor = cursor + len(items) if cursor + len(items) < total else None
    if document_id:
        items = [item for item in items if document_id in (item.get("document_ids") or [])]
    return {"items": items, "next_cursor": next_cursor}


def document_chat(workspace: Workspace, doc_id: str, question: str, pages: list[int] | None,
                  *, run_id: str | None = None, model_adapter=None) -> dict:
    question = str(question or "").strip()
    if not question:
        raise WorkspaceError("A document question is required.")
    doc = _document(workspace, doc_id)
    from . import document_context
    context_mode = "pages" if pages else "search_excerpts"
    context = document_context.get_document_context(
        workspace, doc_id, context_mode, query=question if not pages else None,
        pages=pages, purpose="document_qa", run_id=run_id, stage="document_qa",
        record_activity=False,
    )
    if context_mode == "pages":
        included_pages = context.get("page_items") or []
    else:
        included_pages = [
            {"page": citation["page"], "text": citation["excerpt"]}
            for citation in context.get("citations") or []
        ]
    included = {"pages": included_pages}
    if not included["pages"]:
        raise WorkspaceError("The selected document pages contain no extractable text.")
    system = """[agent:document_qa]\nAnswer only from the included pages. Return one JSON object only, with `answer` as a string and `citations` as an array of objects. Each citation object has `page` as an integer and `excerpt` as a short verbatim string. If the answer is absent, say so. Do not invent facts. Do not return prose outside the JSON object or a Markdown fence."""
    page_text = "\n\n".join(f"--- Page {page['page']} ---\n{page['text']}" for page in included["pages"])
    user = f"Question: {question}\n\nIncluded document pages:\n{page_text}"
    if model_adapter is not None and len(system) + len(user) > 30_000:
        raise WorkspaceError(
            "The document Q&A context exceeds the 30,000-character workflow budget."
        )
    profile = llm.agent_status()
    response_text = ""
    try:
        parsed = None
        attempt_user = user
        last_error = ""
        for attempt in range(1, 3):
            with debug_store.trace_context(
                workspace_id=workspace.id, workspace_root=str(workspace.root), run_id=run_id, stage="document_qa",
                purpose="document_qa", document_ids=[doc_id],
                artifact_refs=[f"document_qa:{doc_id}"],
            ):
                messages = [
                    {"role": "system", "content": system},
                    {"role": "user", "content": attempt_user},
                ]
                message = (
                    model_adapter(messages, {
                        "document_ids": [doc_id],
                        "artifact_refs": [f"document_qa:{doc_id}"],
                        "context_metrics": {
                            "worker_kind": "document_qa_execution",
                            "character_budget": 30_000,
                            "total_characters": len(system) + len(attempt_user),
                            "section_characters": {
                                "system": len(system), "question_and_pages": len(attempt_user),
                            },
                            "estimated_tokens": max(1, (len(system) + len(attempt_user)) // 4),
                            "context_reducer_ran": False,
                        },
                        "retry_number": attempt,
                    })
                    if model_adapter is not None
                    else llm.chat(messages, profile="agent")
                )
            response_text = message.get("content") or ""
            try:
                candidate = prompts.parse_json_object(response_text)
                prompts.validate_json_shape(
                    candidate, object_arrays=("citations",), string_fields=("answer",)
                )
                parsed = candidate
                break
            except (ValueError, json.JSONDecodeError) as error:
                last_error = str(error)
                attempt_user = (
                    f"{user}\n\nYour previous response could not be used: {last_error}. "
                    "Return exactly one JSON object with a string `answer` and an array of "
                    "citation objects containing integer `page` and string `excerpt`."
                )
        if parsed is None:
            raise WorkspaceError(
                f"The document answer did not satisfy the structured response contract: {last_error}"
            )
        answer = str(parsed.get("answer") or "")
        allowed_pages = {page["page"]: page for page in included["pages"]}
        anchors = []
        for citation in parsed.get("citations") or []:
            if not isinstance(citation.get("excerpt"), str):
                continue
            try: page = int(citation.get("page"))
            except (TypeError, ValueError): continue
            if page not in allowed_pages: continue
            excerpt = str(citation.get("excerpt") or "").strip()
            if excerpt and excerpt not in allowed_pages[page]["text"]:
                excerpt = ""
            if not excerpt:
                excerpt = allowed_pages[page]["text"][:240].strip()
            anchors.append(document_anchor(doc, page, excerpt, generated_by=run_id or "doc-chat"))
        result = {"answer": answer, "citations": anchors}
        disposition = "generated"
    except Exception:
        disposition = "fallback"
        raise
    finally:
        append_activity(
            workspace, run_id=run_id, stage="document_qa", task=None, purpose="document_qa",
            provider=profile.get("provider"), model=profile.get("model"), vision_used=False,
            prompt_version=hashlib.sha1(system.encode()).hexdigest(), template_versions=[], knowledge_packs=[],
            document_ids=[doc_id], page_ranges=[page["page"] for page in included["pages"]], source_hashes=[doc["sha1"]],
            response_at=utcnow(), response_hash=hashlib.sha1(response_text.encode()).hexdigest() if response_text else None,
            artifact_ref=f"document_qa:{doc_id}", disposition=disposition,
            representation="raw_pages" if pages else "excerpt",
            search_query_hash=hashlib.sha1(question.encode()).hexdigest() if not pages else None,
            characters_supplied=context.get("characters", 0), cache_hit=not bool(pages),
            retrieval_duration_ms=context.get("retrieval_duration_ms"), model_duration_ms=None,
            context_outcome=context.get("outcome"),
        )
    return result
