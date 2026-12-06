"""Multi-voucher pack boundary detection and sub-document materialization (V3).

Before typing, multi-page evidence files are checked for internal document
boundaries (e.g. a 4-page pack combining a payment voucher, vendor invoice,
goods receipt note, and purchase order). Boundaries come first from cheap,
exact deterministic signals:

1. A recognizable voucher title line that changes from page to page
   (``PAYMENT VOUCHER``, ``TAX INVOICE``, ``GOODS RECEIPT NOTE``,
   ``PURCHASE ORDER``, etc.);
2. A change in the voucher's own primary identifier on the top lines
   (``INV2024105``, ``VINV105-2024``, ``GRN2024105``, ``PO2024105``, ...);
3. Top-level PDF bookmarks, when present.

Only when those signals disagree or are absent on a multi-page evidence file
does a single bounded model call (``documents.segment_pack``) propose the
boundaries from each page's opening lines. A file that resolves to one part is
handled identically to today with no sub-documents created.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from . import document_analysis, documents
from .workspaces import Workspace, WorkspaceError, write_json_atomic

SEGMENTATION_VERSION = 1
DIRNAME = Path("Documents") / ".segments"

_TITLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Payment Voucher", re.compile(r"\bpayment\s+voucher\b", re.I)),
    ("Receipt Voucher", re.compile(r"\breceipt\s+voucher\b", re.I)),
    ("Journal Voucher", re.compile(r"\bjournal\s+voucher\b", re.I)),
    ("Tax Invoice", re.compile(r"\btax\s+invoice\b", re.I)),
    ("Commercial Invoice", re.compile(r"\bcommercial\s+invoice\b", re.I)),
    ("Vendor Invoice", re.compile(r"\bvendor\s+invoice\b", re.I)),
    ("Credit Note", re.compile(r"\bcredit\s+note\b", re.I)),
    ("Debit Note", re.compile(r"\bdebit\s+note\b", re.I)),
    ("Goods Receipt Note", re.compile(r"\b(?:goods\s+receipt(?:\s+note)?|grn\s*/\s*receipt(?:\s+number)?|signed\s+receipt)\b", re.I)),
    ("Delivery Note", re.compile(r"\bdelivery\s+(?:note|challan|receipt)\b", re.I)),
    ("Purchase Order", re.compile(r"\bpurchase\s+order\b", re.I)),
    ("Purchase Requisition", re.compile(r"\bpurchase\s+requisition\b", re.I)),
    ("Bank Statement", re.compile(r"\b(?:bank|account)\s+statement\b", re.I)),
    ("Remittance Advice", re.compile(r"\bremittance\s+advice\b", re.I)),
    ("Wire Transfer", re.compile(r"\b(?:wire\s+transfer|payment\s+instruction|swift\s+advice)\b", re.I)),
    ("Dealing Ticket", re.compile(r"\bdealing\s+ticket\b", re.I)),
    ("Expense Claim", re.compile(r"\b(?:expense|travel)\s+claim\b", re.I)),
    ("Invoice", re.compile(r"^(?:#{1,6}\s+)?(?:\*\*)?\s*invoice\s*(?:\*\*)?$", re.I)),
)

# Labeled primary identifier on the top lines of a voucher (the voucher's own
# number, NOT a cross-reference line further down).
_LABELED_PRIMARY_ID_RE = re.compile(
    r"(?:voucher\s*(?:ref(?:erence)?|no\.?|number|id)|"
    r"vendor\s+invoice(?:\s*(?:no\.?|number|ref(?:erence)?|id))?|"
    r"invoice\s*(?:no\.?|number|ref(?:erence)?|id)|"
    r"order\s*(?:ref(?:erence)?|no\.?|number|id)|"
    r"grn\s*/\s*receipt\s*(?:no\.?|number|id)|"
    r"grn\s*(?:no\.?|number|ref(?:erence)?|id)|"
    r"receipt\s*(?:no\.?|number|ref(?:erence)?|id)|"
    r"requisition\s*(?:id|no\.?|number|ref(?:erence)?)|"
    r"claim\s*(?:id|no\.?|number|ref(?:erence)?)|"
    r"ticket\s*(?:id|no\.?|number|ref(?:erence)?)|"
    r"document\s*(?:id|no\.?|number|ref(?:erence)?))"
    r"\s*[:#-]?\s*([A-Z0-9][A-Z0-9._/-]{3,32})\b",
    re.I,
)
_STANDALONE_VOUCHER_ID_RE = re.compile(
    r"\b((?:PV|VINV|INV|GRN|PO|PR|REQ|JV|DN|CN|CHQ|TXN|PMT|REC|EXP|CLM)[-_]?\d{3,}[A-Z0-9_-]*)\b"
)
_CROSS_REF_PREFIX_RE = re.compile(
    r"^(?:purchase\s+(?:order|ref(?:erence)?)|vendor\s+ref(?:erence)?|po\s*(?:no\.?|number|ref)?|requisition)\b",
    re.I,
)
_PAGE_OF_RE = re.compile(r"\bpage\s+(\d{1,4})\s*(?:of|/)\s*(\d{1,4})\b", re.I)
_MD_STRIP_RE = re.compile(r"^(?:#{1,6}\s+|[-*+]\s+)|(\*\*|__|`)")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def segment_path(workspace: Workspace, document_id: str) -> Path:
    root = Path(os.path.normpath(workspace.root / DIRNAME))
    path = Path(os.path.normpath(root / f"{str(document_id)}.json"))
    if not path.is_relative_to(root):
        raise WorkspaceError("Unsafe document segmentation reference.")
    return path


def remove_sidecars(workspace: Workspace, document_id: str) -> None:
    try:
        segment_path(workspace, document_id).unlink(missing_ok=True)
    except WorkspaceError:
        pass


def segmentation_identity(extracted: Mapping[str, object]) -> str:
    """Content-addressed freshness key for one document's segmentation decision."""
    payload = {
        "segmentation_version": SEGMENTATION_VERSION,
        "extracted_text_sha1": document_analysis.extracted_text_sha(dict(extracted)),
        "transcript_sha1": documents.transcript_sha1(extracted),
        "layout_version": int(extracted.get("layout_version") or 0),
    }
    return hashlib.sha1(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def load_segmentation(workspace: Workspace, document_id: str) -> dict | None:
    try:
        path = segment_path(workspace, document_id)
    except WorkspaceError:
        return None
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
    existing = load_segmentation(workspace, document_id)
    if not existing:
        return False
    return (
        int(existing.get("segmentation_version") or 0) == SEGMENTATION_VERSION
        and str(existing.get("segmentation_identity") or "")
        == segmentation_identity(extracted)
    )


def _clean_line(line: str) -> str:
    cleaned = _MD_STRIP_RE.sub("", str(line or "").strip())
    return re.sub(r"\s+", " ", cleaned).strip()


def _page_lines(page: Mapping[str, object], limit: int = 8) -> list[str]:
    text, _origin = documents.page_effective_text(page)
    if not text.strip():
        text = str(page.get("markdown") or "")
    lines: list[str] = []
    for raw in str(text or "").splitlines():
        cleaned = _clean_line(raw)
        if not cleaned or cleaned.startswith("<!--"):
            continue
        lines.append(cleaned)
        if len(lines) >= limit:
            break
    return lines


def _extract_page_title(lines: Sequence[str], repeated_lines: set[str]) -> str:
    for line in lines[:5]:
        if len(line) > 90:
            continue
        if line.casefold() in repeated_lines:
            # Skip company letterheads repeated across pages unless it is itself
            # a recognizable voucher title.
            matched_known = any(pat.search(line) for _, pat in _TITLE_PATTERNS)
            if not matched_known:
                continue
        for label, pattern in _TITLE_PATTERNS:
            if pattern.search(line):
                return label
    return ""


def _extract_primary_id(lines: Sequence[str]) -> str:
    for idx, line in enumerate(lines[:6]):
        # Skip obvious cross-reference lines below line 1 (e.g. "Purchase order PO2024105"
        # printed on line 2 of a Goods Receipt Note whose line 1 is its own GRN number).
        if idx > 0 and _CROSS_REF_PREFIX_RE.match(line):
            continue
        labeled = _LABELED_PRIMARY_ID_RE.search(line)
        if labeled:
            candidate = labeled.group(1).strip().upper()
            if any(ch.isdigit() for ch in candidate):
                return candidate
        if idx < 3:
            standalone = _STANDALONE_VOUCHER_ID_RE.search(line)
            if standalone:
                return standalone.group(1).strip().upper()
    return ""


def _page_of_marker(page: Mapping[str, object]) -> tuple[int, int] | None:
    text, _origin = documents.page_effective_text(page)
    match = _PAGE_OF_RE.search(str(text or ""))
    if not match:
        return None
    current, total = int(match.group(1)), int(match.group(2))
    if current >= 1 and total >= current:
        return current, total
    return None


def _parts_from_starts(
    all_pages: list[int],
    starts: set[int],
    titles_by_page: Mapping[int, str],
) -> list[dict]:
    if not all_pages:
        return []
    ordered_starts = sorted({all_pages[0], *(p for p in starts if p in all_pages)})
    parts: list[dict] = []
    for idx, start_page in enumerate(ordered_starts):
        next_start = ordered_starts[idx + 1] if idx + 1 < len(ordered_starts) else None
        group = [
            p
            for p in all_pages
            if p >= start_page and (next_start is None or p < next_start)
        ]
        if not group:
            continue
        title = ""
        for pno in group:
            if titles_by_page.get(pno):
                title = str(titles_by_page[pno])
                break
        parts.append({"pages": group, "title": title})
    return parts


def page_openings_for_model(
    extracted: Mapping[str, object],
    *,
    max_lines: int = 8,
    max_line_chars: int = 160,
) -> list[dict]:
    """Bounded per-page opening lines sent to the fallback segmentation model call."""
    openings: list[dict] = []
    for page in sorted(
        (p for p in extracted.get("pages") or [] if isinstance(p, Mapping)),
        key=lambda item: int(item.get("page") or 0),
    ):
        page_no = int(page.get("page") or 0)
        if page_no < 1:
            continue
        lines = [line[:max_line_chars] for line in _page_lines(page, limit=max_lines)]
        openings.append(
            {
                "page": page_no,
                "blank": documents.page_is_blank_transcript(page) or not bool(lines),
                "opening_lines": lines,
            }
        )
    return openings


def detect_boundaries(
    extracted: Mapping[str, object],
    *,
    bookmarks: Sequence[Mapping[str, object]] | None = None,
) -> dict:
    """Detect voucher boundaries inside an evidence file using deterministic signals.

    Returns ``{"parts": [...], "method": ..., "needs_model": bool, "reason": ...}``.
    When ``needs_model`` is True, deterministic signals either disagreed or were
    absent, so the caller should run the bounded ``documents.segment_pack``
    model worker with :func:`page_openings_for_model`.
    """
    raw_pages = sorted(
        (p for p in extracted.get("pages") or [] if isinstance(p, Mapping)),
        key=lambda item: int(item.get("page") or 0),
    )
    all_pages = [int(p.get("page") or 0) for p in raw_pages if int(p.get("page") or 0) >= 1]
    readable_pages = [
        p
        for p in raw_pages
        if int(p.get("page") or 0) >= 1
        and not documents.page_is_blank_transcript(p)
        and bool(_page_lines(p, limit=1))
    ]
    if len(all_pages) < 2 or len(readable_pages) < 2:
        first_title = ""
        if readable_pages:
            first_title = _extract_page_title(_page_lines(readable_pages[0]), set())
        return {
            "parts": [{"pages": all_pages, "title": first_title}] if all_pages else [],
            "method": "single_page",
            "needs_model": False,
            "reason": "single_readable_page",
            "signals": {},
        }

    lines_by_page = {int(p["page"]): _page_lines(p, limit=8) for p in readable_pages}
    line_page_counts: Counter[str] = Counter()
    for pno, lines in lines_by_page.items():
        for unique_line in {ln.casefold() for ln in lines[:3]}:
            line_page_counts[unique_line] += 1
    repeated_lines = {ln for ln, count in line_page_counts.items() if count >= 2}

    titles_by_page: dict[int, str] = {}
    ids_by_page: dict[int, str] = {}
    page_of_by_page: dict[int, tuple[int, int]] = {}
    readable_numbers = [int(p["page"]) for p in readable_pages]

    for p in readable_pages:
        pno = int(p["page"])
        lines = lines_by_page[pno]
        title = _extract_page_title(lines, repeated_lines)
        if title:
            titles_by_page[pno] = title
        vid = _extract_primary_id(lines)
        if vid:
            ids_by_page[pno] = vid
        marker = _page_of_marker(p)
        if marker is not None:
            page_of_by_page[pno] = marker

    # Signal 1: title lines across pages.
    title_signal_active = False
    title_starts: set[int] = set()
    if len(titles_by_page) >= 2:
        title_signal_active = True
        prev_title = ""
        prev_id = ""
        for pno in readable_numbers:
            cur_title = titles_by_page.get(pno, "")
            cur_id = ids_by_page.get(pno, "")
            if not cur_title:
                continue
            if prev_title:
                if cur_title != prev_title:
                    title_starts.add(pno)
                elif cur_id and prev_id and cur_id != prev_id:
                    title_starts.add(pno)
            prev_title = cur_title
            if cur_id:
                prev_id = cur_id

    # Signal 2: primary voucher identifiers across pages.
    id_signal_active = False
    id_starts: set[int] = set()
    if len(ids_by_page) >= 2:
        id_signal_active = True
        prev_id = ""
        for pno in readable_numbers:
            cur_id = ids_by_page.get(pno, "")
            if not cur_id:
                continue
            if prev_id and cur_id != prev_id:
                id_starts.add(pno)
            prev_id = cur_id

    # Signal 3: top-level PDF bookmarks.
    bookmark_signal_active = False
    bookmark_starts: set[int] = set()
    bookmark_titles: dict[int, str] = {}
    top_bookmarks = [
        item
        for item in bookmarks or ()
        if isinstance(item, Mapping)
        and int(item.get("level") or 1) == 1
        and int(item.get("page") or 0) in set(all_pages)
    ]
    distinct_bm_pages = sorted({int(item["page"]) for item in top_bookmarks})
    if len(distinct_bm_pages) >= 2:
        bookmark_signal_active = True
        for item in top_bookmarks:
            pno = int(item["page"])
            if pno > all_pages[0]:
                bookmark_starts.add(pno)
            if pno not in bookmark_titles and str(item.get("title") or "").strip():
                bookmark_titles[pno] = str(item["title"]).strip()

    # Single-document pagination check ("Page 1 of 3", "Page 2 of 3", ...).
    monotonic_single_doc = False
    if len(page_of_by_page) >= 2:
        totals = {total for _, total in page_of_by_page.values()}
        printed_seq = [page_of_by_page[p][0] for p in readable_numbers if p in page_of_by_page]
        if (
            len(totals) == 1
            and next(iter(totals)) >= len(readable_numbers)
            and printed_seq == sorted(printed_seq)
            and len(set(printed_seq)) == len(printed_seq)
        ):
            monotonic_single_doc = True

    active: dict[str, set[int]] = {}
    if title_signal_active:
        active["titles"] = title_starts
    if id_signal_active:
        active["identifiers"] = id_starts
    if bookmark_signal_active:
        active["bookmarks"] = bookmark_starts

    merged_titles = {**bookmark_titles, **titles_by_page}

    if len(active) >= 2:
        unique_sets = {frozenset(values) for values in active.values()}
        if len(unique_sets) == 1:
            chosen = next(iter(active.values()))
            return {
                "parts": _parts_from_starts(all_pages, chosen, merged_titles),
                "method": "deterministic",
                "needs_model": False,
                "reason": "signals_agree",
                "signals": {k: sorted(v) for k, v in active.items()},
            }
        return {
            "parts": [],
            "method": "model_required",
            "needs_model": True,
            "reason": "signals_disagree",
            "signals": {k: sorted(v) for k, v in active.items()},
        }

    if len(active) == 1:
        sig_name, sig_starts = next(iter(active.items()))
        full_coverage = (
            sig_name == "bookmarks"
            or (sig_name == "titles" and len(titles_by_page) == len(readable_numbers))
            or (sig_name == "identifiers" and len(ids_by_page) == len(readable_numbers))
            or monotonic_single_doc
        )
        if full_coverage:
            return {
                "parts": _parts_from_starts(all_pages, sig_starts, merged_titles),
                "method": "deterministic",
                "needs_model": False,
                "reason": f"signal_{sig_name}",
                "signals": {sig_name: sorted(sig_starts)},
            }
        return {
            "parts": [],
            "method": "model_required",
            "needs_model": True,
            "reason": "incomplete_deterministic_signal",
            "signals": {sig_name: sorted(sig_starts)},
        }

    # No deterministic title/ID/bookmark signals fired across pages.
    if monotonic_single_doc or (len(titles_by_page) == 1 and readable_numbers[0] in titles_by_page and not ids_by_page and len(all_pages) <= 3 and any(p in page_of_by_page for p in readable_numbers)):
        return {
            "parts": [{"pages": all_pages, "title": merged_titles.get(all_pages[0], "")}],
            "method": "deterministic",
            "needs_model": False,
            "reason": "single_document_pagination",
            "signals": {},
        }

    return {
        "parts": [],
        "method": "model_required",
        "needs_model": True,
        "reason": "no_deterministic_signals",
        "signals": {},
    }


def validate_model_parts(
    raw_parts: Sequence[Mapping[str, object]],
    all_pages: Sequence[int],
) -> list[dict]:
    """Validate model-proposed page ranges cover ``all_pages`` contiguously with no gaps/overlaps."""
    ordered = sorted({int(p) for p in all_pages if int(p) >= 1})
    if not ordered:
        raise WorkspaceError("Cannot segment a document with no pages.")
    if not raw_parts:
        raise WorkspaceError("Segmentation proposal must return at least one part.")

    normalized: list[dict] = []
    covered: list[int] = []
    for index, raw in enumerate(raw_parts):
        if not isinstance(raw, Mapping):
            raise WorkspaceError(f"parts[{index}] must be an object.")
        if raw.get("pages") is not None and isinstance(raw.get("pages"), (list, tuple)):
            part_pages = sorted({int(p) for p in raw["pages"]})
        else:
            start_page = int(raw.get("start_page") or 0)
            end_page = int(raw.get("end_page") or 0)
            if start_page < 1 or end_page < start_page:
                raise WorkspaceError(
                    f"parts[{index}] has invalid page range {start_page}..{end_page}."
                )
            part_pages = [p for p in ordered if start_page <= p <= end_page]
        if not part_pages:
            raise WorkspaceError(f"parts[{index}] covers no document pages.")
        title = str(raw.get("title") or "").strip()
        normalized.append({"pages": part_pages, "title": title})
        covered.extend(part_pages)

    if len(covered) != len(set(covered)):
        raise WorkspaceError("Segmentation parts cannot overlap pages.")
    if sorted(covered) != ordered:
        raise WorkspaceError(
            "Segmentation parts must cover every page of the document without gaps."
        )
    normalized.sort(key=lambda item: item["pages"][0])
    return normalized


def sub_document_id(parent_id: str, pages: Sequence[int]) -> str:
    ordered = sorted({int(p) for p in pages if int(p) >= 1})
    if not ordered:
        raise WorkspaceError("Sub-document requires at least one page.")
    if len(ordered) == 1:
        return f"{parent_id}__p{ordered[0]}"
    return f"{parent_id}__p{ordered[0]}_{ordered[-1]}"


def _page_range_label(pages: Sequence[int]) -> str:
    ordered = sorted({int(p) for p in pages if int(p) >= 1})
    if not ordered:
        return ""
    if len(ordered) == 1:
        return f"p. {ordered[0]}"
    return f"pp. {ordered[0]}-{ordered[-1]}"


def apply_segmentation(
    workspace: Workspace,
    parent_id: str,
    extracted: Mapping[str, object],
    parts: Sequence[Mapping[str, object]],
    *,
    method: str = "deterministic",
    reason: str = "",
) -> dict:
    """Persist segmentation metadata and materialize sub-documents when split into 2+ parts."""
    from . import document_classification

    parent = next(
        (doc for doc in workspace.documents if str(doc.get("id")) == str(parent_id)),
        None,
    )
    if parent is None:
        raise WorkspaceError(f"Document '{parent_id}' not found.")
    if documents.is_sub_document(parent):
        raise WorkspaceError("Cannot segment a sub-document.")

    all_pages = sorted(
        {
            int(p.get("page") or 0)
            for p in extracted.get("pages") or []
            if isinstance(p, Mapping) and int(p.get("page") or 0) >= 1
        }
    )
    validated_parts = validate_model_parts(parts, all_pages)

    # Remove any previous sub-documents of this parent before writing new ones.
    existing_children = [
        str(doc.get("id"))
        for doc in workspace.documents
        if str(doc.get("parent_id") or "") == str(parent_id)
    ]
    sub_ids: list[str] = []
    part_records: list[dict] = []

    if len(validated_parts) >= 2:
        desired_ids: set[str] = set()
        new_docs_by_id: dict[str, dict] = {}
        parent_title = str(parent.get("title") or parent.get("source") or parent_id)
        parent_source = str(parent.get("source") or parent_title)
        parent_cat = str(parent.get("category") or "evidence")

        for idx, part in enumerate(validated_parts, start=1):
            pages = list(part["pages"])
            sid = sub_document_id(str(parent_id), pages)
            desired_ids.add(sid)
            sub_ids.append(sid)
            part_title = str(part.get("title") or "").strip()
            range_label = _page_range_label(pages)
            display_title = (
                f"{parent_title} — {part_title} ({range_label})"
                if part_title
                else f"{parent_title} — Part {idx} ({range_label})"
            )
            new_docs_by_id[sid] = {
                "id": sid,
                "file": parent["file"],
                "source": f"{parent_source} ({range_label})",
                "relative_path": parent.get("relative_path"),
                "title": display_title,
                "category": parent_cat,
                "note": parent.get("note") or "",
                "size": parent.get("size"),
                "sha1": parent.get("sha1"),
                "pages": len(pages),
                "page_range": pages,
                "parent_id": str(parent_id),
                "part_index": idx,
                "part_title": part_title,
                "text_state": parent.get("text_state") or "extracted",
                "uploaded_at": documents.utcnow(),
            }
            part_records.append(
                {
                    "index": idx,
                    "pages": pages,
                    "title": part_title,
                    "sub_document_id": sid,
                }
            )

        # Drop stale children no longer present, update or append current children.
        obsolete = [cid for cid in existing_children if cid not in desired_ids]
        for cid in obsolete:
            documents.remove_sub_document_sidecars(workspace, cid)
        existing_by_id = {
            str(doc.get("id")): idx for idx, doc in enumerate(workspace.documents)
        }
        workspace.documents = [
            doc for doc in workspace.documents if str(doc.get("id")) not in set(obsolete)
        ]
        existing_by_id = {
            str(doc.get("id")): idx for idx, doc in enumerate(workspace.documents)
        }
        for sid in sub_ids:
            entry = new_docs_by_id[sid]
            if sid in existing_by_id:
                existing_entry = workspace.documents[existing_by_id[sid]]
                # Preserve existing uploaded_at / note / category overrides on idempotent re-run.
                entry["uploaded_at"] = existing_entry.get("uploaded_at") or entry["uploaded_at"]
                workspace.documents[existing_by_id[sid]] = entry
            else:
                workspace.documents.append(entry)
        workspace.save()

        for sid in sub_ids:
            if not document_classification.category(workspace, sid):
                document_classification.assign_category(
                    workspace,
                    sid,
                    parent_cat,
                    assigned_by="segmentation",
                    confidence="high",
                    rationale=f"Inherited from segmented evidence pack '{parent_title}'.",
                )
    else:
        if existing_children:
            for cid in existing_children:
                documents.remove_sub_document_sidecars(workspace, cid)
            workspace.documents = [
                doc
                for doc in workspace.documents
                if str(doc.get("parent_id") or "") != str(parent_id)
            ]
            workspace.save()
        part_records = [
            {
                "index": 1,
                "pages": list(validated_parts[0]["pages"]),
                "title": str(validated_parts[0].get("title") or ""),
                "sub_document_id": None,
            }
        ]

    # A master only grows, so a pack read as one voucher before it was split
    # keeps its reading in that type's vocabulary. Rebuilding the vocabulary
    # drops it, because a split parent is no longer transaction evidence;
    # recorded here so the run can say which type needs it.
    superseded_type = ""
    if len(sub_ids) >= 2:
        from . import document_masters

        prior_type = document_classification.document_type(workspace, str(parent_id))
        if prior_type and document_masters.has_read(workspace, prior_type, str(parent_id)):
            superseded_type = prior_type

    record = {
        "segmentation_version": SEGMENTATION_VERSION,
        "document_id": str(parent_id),
        "source_sha1": str(parent.get("sha1") or ""),
        "extracted_text_sha1": document_analysis.extracted_text_sha(dict(extracted)),
        "transcript_sha1": documents.transcript_sha1(extracted),
        "layout_version": int(extracted.get("layout_version") or 0),
        "segmentation_identity": segmentation_identity(extracted),
        "method": str(method),
        "reason": str(reason),
        "segmented": len(sub_ids) >= 2,
        "parts": part_records,
        "sub_document_ids": sub_ids,
        "superseded_reading_type": superseded_type or None,
        "updated_at": utcnow(),
    }
    path = segment_path(workspace, str(parent_id))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, record)
    return record
