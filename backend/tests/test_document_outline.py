"""Tests for Stage D (3.1): deterministic document outlines and ``documents.outline_ready``."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app import document_outline, documents, llm, workspaces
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
