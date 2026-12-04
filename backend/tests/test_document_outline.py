"""Tests for Stage D (3.1): deterministic document outlines and ``documents.outline_ready``."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app import document_analysis, document_outline, documents, llm, workspaces
from app.agent import runner
from app.agent.capabilities import documents as document_capabilities
from conftest import wait_run


def test_outline_promotion_and_library_level_inheritance():
    """Bold numbered clauses promote and inherit sibling library heading levels."""
    extracted = {
        "source_sha1": "src-1",
        "extracted_text_sha1": "txt-1",
        "layout_version": 2,
        "pages": [
            {
                "page": 1,
                "text": "Policy overview",
                "markdown": (
                    "# Policy Title\n\n"
                    "### 6. Roles & Responsibilities\n\n"
                    "##### 6.1. Board of Directors\n\n"
                    "Board oversight duties.\n\n"
                    "**6.5. Risk & Credit Policy**\n\n"
                    "Promoted bold sub-clause should inherit H5 from sibling 6.1.\n\n"
                    "**7. Approvals**\n\n"
                    "Promoted bold top clause should inherit H3 from sibling 6.\n\n"
                    "**15 March 2024**\n\n"
                    "**Not a numbered heading**\n\n"
                    "**2024 Annual Review**"
                ),
            }
        ],
    }
    outline = document_outline.build_outline(extracted, document_id="doc-1")
    assert outline["fallback"] is False
    headings = [(h["level"], h["text"]) for h in outline["headings"]]
    assert headings == [
        (1, "Policy Title"),
        (3, "6. Roles & Responsibilities"),
        (5, "6.1. Board of Directors"),
        (5, "6.5. Risk & Credit Policy"),
        (3, "7. Approvals"),
    ]
    by_title = {s["title"]: s for s in outline["sections"]}
    assert by_title["6.5. Risk & Credit Policy"]["heading_path"] == [
        "Policy Title",
        "6. Roles & Responsibilities",
        "6.5. Risk & Credit Policy",
    ]
    assert by_title["7. Approvals"]["heading_path"] == [
        "Policy Title",
        "7. Approvals",
    ]
    # Every heading carries an exact non-negative character offset inside page Markdown.
    md = extracted["pages"][0]["markdown"]
    for heading in outline["headings"]:
        offset = heading["text_offset"]
        assert offset >= 0
        assert heading["text"] in md[offset : offset + len(heading["text"]) + 20]


def test_outline_drops_contents_page_running_titles_and_noise_callouts():
    """TOC headings, repeated running titles (>=3 pages), and Note: callouts are dropped."""
    extracted = {
        "source_sha1": "src-2",
        "extracted_text_sha1": "txt-2",
        "layout_version": 2,
        "pages": [
            {
                "page": 1,
                "text": "Table of Contents\n1. Scope ........ 2\n2. Controls ........ 3",
                "markdown": (
                    "## Table of Contents\n\n"
                    "### 1. Scope .......... 2\n\n"
                    "### 2. Controls .......... 3\n"
                ),
            },
            {
                "page": 2,
                "text": "Standard Operating Procedure\n1. Scope",
                "markdown": (
                    "### Standard Operating Procedure\n\n"
                    "## 1. Scope\n\n"
                    "Scope prose.\n\n"
                    "#### Note: Business should ensure timely review.\n"
                ),
            },
            {
                "page": 3,
                "text": "Standard Operating Procedure\n2. Controls",
                "markdown": (
                    "### Standard Operating Procedure\n\n"
                    "## 2. Controls\n\n"
                    "#### & payments.\n\n"
                    "Control prose.\n"
                ),
            },
            {
                "page": 4,
                "text": "Standard Operating Procedure\n3. Governance",
                "markdown": (
                    "### Standard Operating Procedure\n\n"
                    "## 3. Governance\n\n"
                    "Governance prose.\n"
                ),
            },
        ],
    }
    outline = document_outline.build_outline(extracted, document_id="doc-2")
    assert outline["contents_pages"] == [1]
    assert [h["text"] for h in outline["headings"]] == [
        "1. Scope",
        "2. Controls",
        "3. Governance",
    ]


def test_outline_detects_embedded_documents_from_page_restarts():
    """Printed 'Page X of Y' restarts split embedded documents accurately."""
    pages = [
        {"page": 1, "text": "SUMMARY OF CHANGES", "markdown": "# SUMMARY OF CHANGES\n"},
    ]
    for pno in range(2, 12):
        pages.append(
            {
                "page": pno,
                "text": f"Summary of Proposed Changes Page {pno} of 11\nRow {pno}",
                "markdown": f"Row {pno} details.",
            }
        )
    pages.append(
        {
            "page": 12,
            "text": "Policy for Outsourcing Arrangements\nMay 2023",
            "markdown": "# Policy for Outsourcing Arrangements\n",
        }
    )
    pages.append(
        {
            "page": 13,
            "text": "Secretary's Department\nBoard Extract",
            "markdown": "## Secretary's Department\n",
        }
    )
    for idx, pno in enumerate(range(14, 45), start=2):
        pages.append(
            {
                "page": pno,
                "text": f"Policy for Outsourcing Arrangements Page {idx} of 33\nBody {pno}",
                "markdown": f"Body {pno}",
            }
        )
    pages.append(
        {
            "page": 45,
            "text": "",
            "transcript": {
                "markdown": "## Policy Signoffs\n\nSigned by committee.",
                "model": "vision-test",
                "profile_hash": "p",
            },
        }
    )
    outline = document_outline.build_outline(
        {"source_sha1": "s", "extracted_text_sha1": "t", "layout_version": 2, "pages": pages},
        document_id="doc-policy",
    )
    assert outline["embedded_documents"] == [
        {
            "index": 1,
            "title": "SUMMARY OF CHANGES",
            "start_page": 1,
            "end_page": 11,
            "printed_total_pages": 11,
        },
        {
            "index": 2,
            "title": "Policy for Outsourcing Arrangements",
            "start_page": 12,
            "end_page": 45,
            "printed_total_pages": 33,
        },
    ]
    # Transcribed scanned page 45 heading is included in the outline too.
    assert any(h["page"] == 45 and h["text"] == "Policy Signoffs" for h in outline["headings"])


def test_outline_page_group_fallback_when_no_headings_exist():
    """Documents without headings fall back to deterministic fixed page groups."""
    extracted = {
        "source_sha1": "s",
        "extracted_text_sha1": "t",
        "layout_version": 2,
        "pages": [
            {"page": pno, "text": f"Plain body paragraph on page {pno}."}
            for pno in range(1, 13)
        ],
    }
    outline = document_outline.build_outline(extracted, document_id="doc-plain")
    assert outline["fallback"] is True
    assert outline["headings"] == []
    assert [
        (s["id"], s["title"], s["start_page"], s["end_page"], s["fallback"])
        for s in outline["sections"]
    ] == [
        ("S-0001", "Pages 1-5", 1, 5, True),
        ("S-0002", "Pages 6-10", 6, 10, True),
        ("S-0003", "Pages 11-12", 11, 12, True),
    ]


def test_outline_bookmark_cross_check_reports_agreement_without_enforcing():
    extracted = {
        "source_sha1": "s",
        "extracted_text_sha1": "t",
        "layout_version": 2,
        "pages": [
            {"page": 1, "text": "Intro", "markdown": "# 1. Introduction\n"},
            {"page": 2, "text": "Scope", "markdown": "# 2. Scope\n"},
        ],
    }
    bookmarks = [
        {"title": "1. Introduction", "level": 1, "page": 1},
        {"title": "2. Scope", "level": 1, "page": 2},
        {"title": "Image0001_00001", "level": 2, "page": 1},
    ]
    outline = document_outline.build_outline(
        extracted, document_id="doc-bm", bookmarks=bookmarks
    )
    assert len(outline["headings"]) == 2
    assert outline["bookmark_agreement"] == {
        "total": 3,
        "matched": 2,
        "recall": round(2 / 3, 4),
    }


def test_documents_outline_ready_capability_runs_deterministically_and_reuses(
    monkeypatch,
):
    """documents.outline_ready builds Documents/.outline/<id>.json with 0 model calls."""
    def _forbid_llm(*_args, **_kwargs):
        raise AssertionError("documents.outline_ready must never invoke a model")

    monkeypatch.setattr(llm, "chat", _forbid_llm)
    ws = workspaces.create_workspace("Outline workflow test")
    doc = documents.add_document(
        ws,
        "policy.md",
        (
            b"# Outsourcing Policy\n\n"
            b"## 1. Objective\n\nEstablish controls over outsourcing.\n\n"
            b"## 2. Approvals\n\nBoard approval is required.\n"
        ),
        category="policy",
    )
    scope = {"document_ids": [doc["id"]]}

    # Before extraction, text_ready is missing; outline_ready waits on text_ready.
    run = runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": "Build document outline",
            "goal_template": "document_analysis",
            "requested_outcomes": ["documents.outline_ready"],
            "target_refs": [f"document:{doc['id']}"],
        },
        context={"document_ids": [doc["id"]], "action": "analyze"},
    )
    finished = wait_run(ws, run["id"])
    assert finished["status"] == "completed"
    assert int(finished.get("usage", {}).get("llm_calls") or 0) == 0

    loaded = workspaces.load_workspace(ws.id)
    out_path = document_outline.outline_path(loaded, doc["id"])
    assert out_path.exists()
    outline = document_outline.load_outline(loaded, doc["id"])
    assert outline is not None
    assert [h["text"] for h in outline["headings"]] == [
        "Outsourcing Policy",
        "1. Objective",
        "2. Approvals",
    ]
    assert document_capabilities._outline_ready(loaded, scope).state == "satisfied"
    assert document_capabilities._outline_units(loaded, scope) == []

    # Transcript change invalidates outline freshness via transcript_sha1.
    extracted = documents.cached_extraction(loaded, doc["id"])
    assert extracted is not None
    mutated = {
        **extracted,
        "pages": [
            {
                **extracted["pages"][0],
                "transcript": {
                    "markdown": "## 3. Signoffs",
                    "model": "v",
                    "profile_hash": "h",
                },
            }
        ],
    }
    assert document_outline.is_current(loaded, doc["id"], mutated) is False

    # Replacing or removing the document cleans up the outline sidecar.
    documents.remove_document(loaded, doc["id"])
    assert not out_path.exists()


def test_test_workspace_three_pdfs_match_contents_pages_70_of_70():
    """Verify the three Test workspace PDFs' outlines match their contents pages (eval §7.5)."""
    repo_root = Path(__file__).resolve().parents[2]
    extracted_dir = (
        repo_root / "Workspaces" / "Users" / "local" / "Workspaces" / "test" / "Documents" / ".extracted"
    )
    toc_pages = {
        "7a0bca313c": [2],
        "b77932e5fb": [3],
        "e78fb19bff": [14, 15],
    }
    if not all((extracted_dir / f"{did}.json").exists() for did in toc_pages):
        pytest.skip("Local Test workspace extractions not present")

    total_toc = 0
    total_hits = 0
    for did, tpages in toc_pages.items():
        extracted = json.loads((extracted_dir / f"{did}.json").read_text(encoding="utf-8"))
        if int(extracted.get("layout_version") or 0) < 2:
            pytest.skip("Test workspace PDFs have not been upgraded to layout_version=2")
        outline = document_outline.build_outline(extracted, document_id=did)
        h_norm = [
            re.sub(r"[^a-z0-9]+", " ", str(h["text"]).casefold()).strip()
            for h in outline["headings"]
        ]
        by_page = {int(p["page"]): p for p in extracted["pages"]}
        entries: list[str] = []
        for tp in tpages:
            for line in str(by_page[tp].get("text") or "").splitlines():
                m = re.match(r"^\s*(.+?)\s*(?:\.\s*){3,}\s*(\d+)\s*$", line)
                if m:
                    label = re.sub(r"\s+", " ", m.group(1)).strip()
                    if label:
                        entries.append(label)
        for label in entries:
            lnorm = re.sub(r"[^a-z0-9]+", " ", label.casefold()).strip()
            ltoks = set(lnorm.split())
            if any(
                lnorm in hn
                or hn in lnorm
                or (ltoks and len(ltoks & set(hn.split())) / len(ltoks) >= 0.75)
                for hn in h_norm
            ):
                total_hits += 1
        total_toc += len(entries)

        if did == "e78fb19bff":
            assert len(outline["embedded_documents"]) == 2
            assert outline["embedded_documents"][0]["start_page"] == 1
            assert outline["embedded_documents"][0]["end_page"] == 11
            assert outline["embedded_documents"][1]["start_page"] == 12
            assert outline["embedded_documents"][1]["end_page"] == 45

    assert total_toc == 70
    assert total_hits == 70


def test_analysis_units_pack_sections_without_splitting_whole_sections():
    """Stage E (3.2): consecutive sections pack up to limit; a fitting section stays whole."""
    p1 = (
        "## 1. Objective\n\n"
        + ("Objective prose line. " * 4)
        + "\n\n## 2. Scope\n\n"
        + ("Scope prose line. " * 4)
        + "\n\n## 3. Roles\n\n"
        + ("Roles prose line. " * 6)
    )
    extracted = {"source_sha1": "s", "extracted_text_sha1": "t", "layout_version": 2, "pages": [{"page": 1, "text": p1, "markdown": p1}]}
    outline = document_outline.build_outline(extracted, document_id="doc-pack")
    # Limit fits sections 1+2 together (~220 chars) and section 3 alone (~140 chars),
    # but NOT 1+2+3 (~360 chars). Section 3 must stay whole in unit 2.
    units = document_analysis.analysis_units(outline, extracted, max_characters=260)
    assert len(units) == 2
    assert units[0]["section_titles"] == ["1. Objective", "2. Scope"]
    assert units[1]["section_titles"] == ["3. Roles"]
    assert units[1]["heading_path"] == ["3. Roles"]
    # Contiguous sections 1 and 2 on page 1 coalesce into ONE segment with no duplicate page marker.
    assert len(units[0]["segments"]) == 1
    assert "[[page 1]]" not in units[0]["text"]
    assert units[0]["text"] + units[1]["text"] == p1

    # Citations in unit 2 resolve to exact mid-page character offsets on page 1.
    validated = document_analysis.validate_citations(
        [{"id": "c1", "page": 1, "excerpt": "Roles prose line."}],
        [units[1]],
        "sha-sec",
    )
    assert len(validated) == 1
    assert p1[validated[0]["start_character"] : validated[0]["end_character"]] == "Roles prose line."
    assert validated[0]["start_character"] == p1.index("Roles prose line.")


def test_analysis_units_split_oversize_section_at_subheadings_then_paragraphs():
    """Stage E (3.2): oversize parent splits at sub-headings; oversize leaf splits at paragraphs."""
    p1 = (
        "## 4. Procedures\n\n"
        "Introductory procedure overview.\n\n"
        "### 4.1 New Arrangements\n\n"
        + ("Approval check alpha. " * 5)
        + "\n\n### 4.2 Insourcing\n\n"
        + ("Insourcing review beta. " * 5)
    )
    p2 = (
        "## 5. Long Leaf Appendix\n\n"
        + ("Paragraph one content for appendix testing. " * 4)
        + "\n\n"
        + ("Paragraph two content for appendix testing. " * 4)
        + "\n\n"
        + ("Paragraph three content for appendix testing. " * 4)
    )
    extracted = {
        "source_sha1": "s",
        "extracted_text_sha1": "t",
        "layout_version": 2,
        "pages": [
            {"page": 1, "text": p1, "markdown": p1},
            {"page": 2, "text": p2, "markdown": p2},
        ],
    }
    outline = document_outline.build_outline(extracted, document_id="doc-oversize")
    # Section 4 (~320 chars) exceeds limit=220 -> splits at sub-heading 4.2 (4 + 4.1 in unit 1, 4.2 in unit 2).
    # Section 5 (~550 chars, leaf) exceeds limit=220 -> splits cleanly at \n\n paragraphs.
    units = document_analysis.analysis_units(outline, extracted, max_characters=220)
    assert all(len(u["text"]) <= 220 for u in units)
    # First unit holds 4 + 4.1; second unit holds 4.2 intact (heading_path preserved!).
    assert "### 4.1 New Arrangements" in units[0]["text"]
    assert "### 4.2 Insourcing" not in units[0]["text"]
    assert "### 4.2 Insourcing" in units[1]["text"]
    assert units[1]["heading_path"] == ["4. Procedures", "4.2 Insourcing"]
    # Leaf section 5 splits cleanly across remaining units without dropping text.
    sec5_units = [u for u in units if 2 in u["pages"]]
    assert len(sec5_units) >= 3
    assert all(u["heading_path"] == ["5. Long Leaf Appendix"] for u in sec5_units)
    assert "".join(u["text"] for u in sec5_units) == p2


def test_analysis_units_keys_stay_stable_when_outline_heuristics_shift_no_text():
    """Stage E (3.2): unit_text_sha and unit_key depend only on text, not outline quirks or ordinals."""
    p1 = (
        "## 1. Governance\n\n"
        "Board approves policy annually.\n\n"
        "**1.1 Sub-clause**\n\n"
        "Committee reviews exceptions quarterly."
    )
    p2 = (
        "## 2. Monitoring\n\n"
        "Ongoing monitoring occurs monthly with documented KPIs."
    )
    extracted = {
        "source_sha1": "s",
        "extracted_text_sha1": "t",
        "layout_version": 2,
        "pages": [
            {"page": 1, "text": p1, "markdown": p1},
            {"page": 2, "text": p2, "markdown": p2},
        ],
    }
    outline_a = document_outline.build_outline(extracted, document_id="doc-stable")
    units_a = document_analysis.analysis_units(outline_a, extracted, max_characters=140)
    assert len(units_a) == 2

    # Case 1: drop the internal 1.1 sub-heading from outline_a without moving unit 1's outer boundary.
    outline_b = {
        **outline_a,
        "sections": [
            {
                "id": "S-0001",
                "title": "1. Governance",
                "level": 2,
                "heading_path": ["1. Governance"],
                "start_page": 1,
                "end_page": 1,
                "start_offset": 0,
                "end_offset": len(p1),
            },
            outline_a["sections"][-1],
        ],
    }
    units_b = document_analysis.analysis_units(outline_b, extracted, max_characters=140)
    assert len(units_b) == 2
    assert units_b[0]["text"] == units_a[0]["text"]
    assert units_b[0]["unit_text_sha"] == units_a[0]["unit_text_sha"]
    assert units_b[0]["unit_key"] == units_a[0]["unit_key"]
    assert units_b[1]["unit_text_sha"] == units_a[1]["unit_text_sha"]
    assert units_b[1]["unit_key"] == units_a[1]["unit_key"]

    # Case 2: force section 1 to split into two units (shifting section 2's ordinal AC-0002 -> AC-0003).
    # Section 2's text did not change, so its unit_text_sha and unit_key stay identical!
    units_c = document_analysis.analysis_units(outline_a, extracted, max_characters=90)
    assert len(units_c) == 3
    assert units_c[-1]["id"] == "AC-0003"
    assert units_c[-1]["unit_text_sha"] == units_a[-1]["unit_text_sha"]
    assert units_c[-1]["unit_key"] == units_a[-1]["unit_key"]



def test_analysis_units_name_no_single_path_for_sibling_sections():
    """A unit packing sibling sections has no shared heading path to report."""
    p1 = (
        "## 1. Objective\n\n"
        + ("Objective prose line. " * 4)
        + "\n\n## 2. Scope\n\n"
        + ("Scope prose line. " * 4)
    )
    extracted = {"source_sha1": "s", "extracted_text_sha1": "t", "layout_version": 2, "pages": [{"page": 1, "text": p1, "markdown": p1}]}
    outline = document_outline.build_outline(extracted, document_id="doc-siblings")
    units = document_analysis.analysis_units(outline, extracted, max_characters=4000)
    assert len(units) == 1
    assert units[0]["section_titles"] == ["1. Objective", "2. Scope"]
    # Not ["1. Objective"]: half the unit sits under "2. Scope".
    assert units[0]["heading_path"] == []


def test_analysis_units_keep_a_page_outside_every_section_in_page_order():
    """A page no outline section covers is placed where it falls, not at the end."""
    body = "Clause text that the analysis must read in order. " * 3
    pages = [
        {"page": 1, "text": "## 1. Purpose\n\n" + body, "markdown": "## 1. Purpose\n\n" + body},
        {"page": 2, "text": body, "markdown": body},
        {"page": 3, "text": "## 2. Scope\n\n" + body, "markdown": "## 2. Scope\n\n" + body},
    ]
    extracted = {"source_sha1": "s", "extracted_text_sha1": "t", "layout_version": 2, "pages": pages}
    outline = {
        "sections": [
            {"id": "S-0001", "title": "1. Purpose", "level": 2, "heading_path": ["1. Purpose"],
             "start_page": 1, "end_page": 1, "start_offset": 0, "end_offset": len(pages[0]["markdown"])},
            {"id": "S-0002", "title": "2. Scope", "level": 2, "heading_path": ["2. Scope"],
             "start_page": 3, "end_page": 3, "start_offset": 0, "end_offset": len(pages[2]["markdown"])},
        ]
    }
    units = document_analysis.analysis_units(outline, extracted, max_characters=len(body) + 40)
    order = [page for unit in units for page in unit["pages"]]
    assert order == [1, 2, 3]


def test_merge_outline_keeps_an_embedded_documents_printed_total():
    """``build_outline`` stores the total as ``printed_total_pages``; the compact
    outline handed to every merge call must carry it."""
    outline = {
        "page_count": 45,
        "embedded_documents": [
            {"title": "Policy", "start_page": 12, "end_page": 45, "printed_total_pages": 33},
        ],
        "headings": [{"text": "1. Purpose", "level": 2, "page": 12}],
    }
    compact = document_outline.compact_outline_for_merge(outline)
    assert compact["embedded_documents"][0]["printed_total"] == 33
