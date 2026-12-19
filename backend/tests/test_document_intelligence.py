"""Unit tests for the shared read-only document intelligence provider (Item 1)."""

from __future__ import annotations

import json
import pytest

from app import document_analysis, documents, workspaces
from app.agent.context.document_intelligence import (
    DocumentIntelligenceRequest,
    READ_PROFILES,
    document_intelligence_candidates,
    read_document_intelligence,
)


def _save_planning_reading(
    ws: workspaces.Workspace,
    doc_id: str,
    *,
    action: str = "analyze",
    risk_drivers: list[dict] | None = None,
    citations: list[dict] | None = None,
    coverage: dict | None = None,
    summary_markdown: str | None = None,
    audit_notes_markdown: str | None = None,
    extra_planning_reading: dict | None = None,
) -> dict:
    doc = next(d for d in ws.documents if d["id"] == doc_id)
    extracted = documents.extract_document(ws, doc_id)
    text_p1 = extracted["pages"][0]["text"]
    default_excerpt = text_p1.splitlines()[0]
    start = text_p1.find(default_excerpt)
    cits = citations if citations is not None else [
        {
            "id": "c1",
            "page": 1,
            "excerpt": default_excerpt,
            "start_character": start,
            "end_character": start + len(default_excerpt),
            "source_sha1": doc["sha1"],
        }
    ]
    drivers = (
        risk_drivers
        if risk_drivers is not None
        else [
            {
                "driver": "Energy and freight cost surge",
                "possible_exposure": "If imported inputs rely on sea lanes, landed costs could rise.",
                "planning_question": "Which activities depend on imported inputs or shipping routes?",
                "citation_ids": [cits[0]["id"]],
            }
        ]
    )
    planning_reading = {
        "executive_summary": {
            "text": "Policy rate held at 11% amid external cost pressures.",
            "citation_ids": [cits[0]["id"]],
        },
        "developments": [
            {
                "text": "Freight and insurance costs rose sharply.",
                "citation_ids": [cits[0]["id"]],
            }
        ],
        "outlook": [
            {
                "text": "Inflation projected within 5-7% in FY27.",
                "citation_ids": [cits[0]["id"]],
            }
        ],
        "uncertainties": [
            {
                "text": "El Nino weather shocks could disrupt supply.",
                "citation_ids": [cits[0]["id"]],
            }
        ],
        "risk_drivers": drivers,
        **(extra_planning_reading or {}),
    }
    notes_md = (
        audit_notes_markdown
        if audit_notes_markdown is not None
        else (
            "- "
            + f"{drivers[0]['possible_exposure']} {drivers[0]['planning_question']} [{cits[0]['id']}]"
            if drivers
            else "No specific planning implications identified."
        )
    )
    return document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "abstract_markdown": f"Policy rate held at 11% [{cits[0]['id']}]",
            "summary_markdown": summary_markdown
            or f"## Executive summary\n\nPolicy rate held at 11% [{cits[0]['id']}]",
            "audit_notes_markdown": notes_md,
            "citations": cits,
            "planning_reading": planning_reading,
        },
        action=action,
        coverage=coverage,
        provider="fake",
        model="fake-model",
    )


def _seed_plan_doc(
    name: str = "sbp_release.txt",
    content: bytes = (
        b"Policy rate held at 11 percent in August 2026.\n"
        b"Freight and insurance costs increased due to regional disruptions.\n"
        b"Inflation is expected to remain in the 5 to 7 percent range in FY27.\n"
        b"El Nino flooding poses downside risks to agriculture."
    ),
) -> tuple[workspaces.Workspace, str]:
    ws = workspaces.create_workspace("Plan Intel Test", kind="audit_plan")
    doc = documents.add_document(ws, name, content)
    return ws.reload(), doc["id"]


def test_read_only_active_reading_scoping_and_multiple_views():
    ws, doc1 = _seed_plan_doc("sbp_1.txt")
    doc2 = documents.add_document(
        ws, "unrelated.txt", b"Unrelated internal memo about office parking."
    )["id"]
    ws = ws.reload()
    _save_planning_reading(ws, doc1)
    rev_before = ws.reload().revision
    index_before = document_analysis.load_index(ws, doc1)
    review_before = document_analysis.load_review(ws, doc1)

    # Consumer A asks only for a short executive summary of doc1.
    short = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc1,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary",),
        ),
    )
    assert len(short.items) == 1
    item_a = short.items[0]
    assert item_a.document_id == doc1
    assert item_a.mode == "reading"
    assert set(item_a.reading.keys()) == {"executive_summary"}
    assert item_a.supporting_excerpts == ()
    assert len(item_a.all_verified_excerpts) == 1
    assert doc2 not in short.by_document()

    # Consumer B asks for full cited details and supporting excerpts.
    detailed = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc1,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=(
                "executive_summary",
                "developments",
                "outlook",
                "uncertainties",
                "risk_drivers",
                "supporting_excerpts",
            ),
        ),
    )
    item_b = detailed.items[0]
    assert item_b.mode == "reading"
    assert item_b.profile == document_analysis.ANNUAL_PLANNING
    assert item_b.profile_version == document_analysis.PLAN_PROMPT_VERSION
    assert item_b.review_state == "needs_review"
    assert len(item_b.reading["risk_drivers"]) == 1
    assert len(item_b.supporting_excerpts) == 1
    assert item_b.supporting_excerpts[0].anchor_status == "verified"
    assert item_b.supporting_excerpts[0].evidence_kind == "verbatim_text"

    # Strictly read-only: no workspace revision or sidecar mutations.
    assert ws.reload().revision == rev_before
    assert document_analysis.load_index(ws, doc1) == index_before
    assert document_analysis.load_review(ws, doc1) == review_before

    # Unknown document IDs and unsupported fields fail closed.
    with pytest.raises(workspaces.WorkspaceError, match="not found"):
        read_document_intelligence(
            ws,
            DocumentIntelligenceRequest(
                document_ids=("missing_doc",),
                profile=document_analysis.ANNUAL_PLANNING,
                include=("executive_summary",),
            ),
        )
    with pytest.raises(ValueError, match="not supported"):
        DocumentIntelligenceRequest(
            document_ids=(doc1,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("nonexistent_field",),
        )


def test_pending_candidate_is_never_silently_consumed():
    ws, doc_id = _seed_plan_doc()
    first = _save_planning_reading(ws, doc_id, action="analyze")
    active_id = first["effective"]["id"]

    # Refresh creates a candidate while keeping the current active reading active.
    refreshed = _save_planning_reading(
        ws,
        doc_id,
        action="refresh",
        extra_planning_reading={
            "executive_summary": {
                "text": "Candidate summary that must not be consumed before acceptance.",
                "citation_ids": ["c1"],
            }
        },
    )
    cand_id = refreshed["candidate"]["id"]
    assert cand_id != active_id

    # Compatible current active reading is still used; pending candidate is only noted.
    res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary", "supporting_excerpts"),
        ),
    )
    item = res.items[0]
    assert item.mode == "reading"
    assert item.analysis_id == active_id
    assert item.pending_candidate_id == cand_id
    assert "Candidate summary" not in item.reading["executive_summary"]["text"]
    assert any(cand_id in msg for msg in item.omissions)

    # Now make the active reading stale (different source_sha1) while the candidate is fresh.
    active_path = ws.root / "Documents" / ".analysis" / doc_id / "generated" / f"{active_id}.json"
    active_data = json.loads(active_path.read_text(encoding="utf-8"))
    active_data["source_sha1"] = "old_sha1_value"
    active_path.write_text(json.dumps(active_data), encoding="utf-8")

    stale_res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary", "supporting_excerpts"),
            fallback="raw_pages",
        ),
    )
    stale_item = stale_res.items[0]
    assert stale_item.mode == "fallback_raw_pages"
    assert stale_item.fallback_reason == "stale_active_reading_with_pending_candidate"
    assert stale_item.blocker == "candidate_pending_acceptance"
    assert stale_res.blockers() == [
        {
            "document_id": doc_id,
            "blocker": "candidate_pending_acceptance",
            "fallback_reason": "stale_active_reading_with_pending_candidate",
            "pending_candidate_id": cand_id,
        }
    ]
    assert stale_item.pending_candidate_id == cand_id
    assert stale_item.reading == {}
    assert len(stale_item.supporting_excerpts) == 1
    assert stale_item.supporting_excerpts[0].anchor_status == "raw_page"


def test_human_edited_reading_never_restores_superseded_structured_claims():
    ws, doc_id = _seed_plan_doc()
    saved = _save_planning_reading(ws, doc_id)
    review_rev = saved["review_revision"]

    document_analysis.patch_review(
        ws,
        doc_id,
        {
            "review_revision": review_rev,
            "summary_markdown": "Auditor edited summary: rate stayed at 11% with focus on shipping. [c1]",
            "audit_notes_markdown": "- Auditor edited implication on shipping exposure. [c1]",
        },
    )

    res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary", "risk_drivers", "supporting_excerpts"),
        ),
    )
    item = res.items[0]
    assert item.mode == "edited_reading"
    assert item.human_edited is True
    assert item.has_overrides is True
    assert item.superseded_structured_fields is True
    # Superseded structured fields MUST NOT be restored from generated record.
    assert "executive_summary" not in item.reading
    assert "risk_drivers" not in item.reading
    assert "Auditor edited summary" in item.reading["summary_markdown"]
    assert "Auditor edited implication" in item.reading["audit_notes_markdown"]
    # Cited source excerpt referenced in edited text is still resolved.
    assert len(item.supporting_excerpts) == 1
    assert item.supporting_excerpts[0].citation_id == "c1"


def test_missing_incompatible_review_required_and_partial_coverage_states():
    ws, doc_id = _seed_plan_doc()

    # 1. Missing reading -> fallback raw_pages vs fallback none.
    missing_raw = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary", "supporting_excerpts"),
            fallback="raw_pages",
        ),
    )
    assert missing_raw.items[0].mode == "fallback_raw_pages"
    assert missing_raw.items[0].fallback_reason == "missing_reading"

    missing_none = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary",),
            fallback="none",
        ),
    )
    assert missing_none.items[0].mode == "unavailable"
    assert missing_none.items[0].fallback_reason == "missing_reading"

    # 2. Save a partial-coverage annual_planning reading.
    _save_planning_reading(
        ws,
        doc_id,
        coverage={"state": "partial", "analyzed_pages": [1], "omitted_pages": [2, 3]},
    )

    # Incompatible profile request (asking for audit_engagement on an annual_planning reading).
    incompat = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.AUDIT_ENGAGEMENT,
            include=("summary_markdown",),
            fallback="none",
        ),
    )
    assert incompat.items[0].mode == "unavailable"
    assert incompat.items[0].fallback_reason == "incompatible_profile"

    # require_reviewed blocks unreviewed reading.
    unreviewed = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary",),
            require_reviewed=True,
            fallback="none",
        ),
    )
    assert unreviewed.items[0].mode == "unavailable"
    assert unreviewed.items[0].fallback_reason == "review_required"

    # Mark reviewed -> now partial coverage still blocks when require_complete_coverage=True.
    document_analysis.set_review_state(ws, doc_id, "reviewed")
    blocked_partial = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary",),
            require_reviewed=True,
            require_complete_coverage=True,
            fallback="none",
        ),
    )
    assert blocked_partial.items[0].mode == "unavailable"
    assert blocked_partial.items[0].fallback_reason == "partial_coverage_blocked"

    # Allowing partial coverage supplies the reading and explicitly reports omitted pages.
    allowed_partial = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary",),
            require_reviewed=True,
            require_complete_coverage=False,
        ),
    )
    assert allowed_partial.items[0].mode == "reading"
    assert allowed_partial.items[0].review_state == "reviewed"
    assert allowed_partial.items[0].coverage_state == "partial"
    assert allowed_partial.items[0].omitted_pages == (2, 3)
    assert any("omitted pages" in msg for msg in allowed_partial.items[0].omissions)


def test_no_applicable_exposure_returns_empty_list_never_neutral_observation():
    ws, doc_id = _seed_plan_doc()
    _save_planning_reading(
        ws,
        doc_id,
        risk_drivers=[],
        audit_notes_markdown="No specific planning implications identified.",
    )
    res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("risk_drivers", "audit_notes_markdown"),
        ),
    )
    item = res.items[0]
    assert item.mode == "reading"
    assert item.reading["risk_drivers"] == []
    assert item.reading["audit_notes_markdown"] == ""


def test_citation_verification_handles_moved_visual_missing_page_and_unanchored():
    ws, doc_id = _seed_plan_doc(
        content=(
            b"Policy rate held at 11 percent in August 2026.\n"
            b"Freight and insurance costs increased due to regional disruptions."
        )
    )
    doc = next(d for d in ws.documents if d["id"] == doc_id)
    citations = [
        # Moved offset on page 1 (wrong start/end, text still present)
        {
            "id": "c1",
            "page": 1,
            "excerpt": "Policy rate held at 11 percent in August 2026.",
            "start_character": 10,
            "end_character": 20,
            "source_sha1": doc["sha1"],
        },
        # Visual citation
        {
            "id": "c2",
            "kind": "visual",
            "page": 1,
            "tile_order": 0,
            "description": "Bar chart showing CPI projection 5-7% in FY27.",
            "source_sha1": doc["sha1"],
        },
        # Missing page citation (page 9 does not exist)
        {
            "id": "c3",
            "page": 9,
            "excerpt": "Ghost text on page 9.",
            "source_sha1": doc["sha1"],
        },
        # Unanchored text on page 1 (hallucinated quote not in page text)
        {
            "id": "c4",
            "page": 1,
            "excerpt": "Fabricated quote claiming 99 percent inflation.",
            "source_sha1": doc["sha1"],
        },
    ]
    _save_planning_reading(
        ws,
        doc_id,
        citations=citations,
        extra_planning_reading={
            "executive_summary": {"text": "Rate held at 11%.", "citation_ids": ["c1", "c2"]},
            "developments": [{"text": "Missing page claim.", "citation_ids": ["c3"]}],
            "outlook": [{"text": "Unanchored claim.", "citation_ids": ["c4"]}],
        },
    )

    res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary", "developments", "outlook", "supporting_excerpts"),
        ),
    )
    item = res.items[0]
    by_cid = {ex.citation_id: ex for ex in item.supporting_excerpts}
    assert by_cid["c1"].anchor_status == "moved"
    assert by_cid["c1"].grounds_source_figures is True
    assert by_cid["c2"].anchor_status == "visual"
    assert by_cid["c2"].evidence_kind == "visual_description"
    assert by_cid["c2"].tile_order == 0
    assert by_cid["c3"].anchor_status == "missing_page"
    assert by_cid["c3"].grounds_source_figures is False
    assert by_cid["c4"].anchor_status == "unanchored"
    assert by_cid["c4"].grounds_source_figures is False

    # Context candidates exclude unanchored/missing citations from source evidence
    # and keep readings strictly separated from source excerpts.
    reading_cands, evidence_cands, _ = document_intelligence_candidates(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary", "developments", "outlook", "supporting_excerpts"),
        ),
    )
    assert len(reading_cands) == 1
    assert "summary" in reading_cands[0].representations
    assert reading_cands[0].representations["summary"]["origin"] == "generated_reading"
    ev_cids = {c.metadata["citation_id"] for c in evidence_cands}
    assert ev_cids == {"c1", "c2"}


def test_paired_budget_trims_claims_and_preserves_verified_excerpts():
    ws, doc_id = _seed_plan_doc()
    doc = next(d for d in ws.documents if d["id"] == doc_id)
    extracted = documents.extract_document(ws, doc_id)
    lines = extracted["pages"][0]["text"].splitlines()
    citations = [
        {"id": f"c{idx + 1}", "page": 1, "excerpt": line, "source_sha1": doc["sha1"]}
        for idx, line in enumerate(lines)
    ]
    _save_planning_reading(
        ws,
        doc_id,
        citations=citations,
        extra_planning_reading={
            "executive_summary": {"text": "Rate held at 11%.", "citation_ids": ["c1"]},
            "developments": [{"text": "Freight costs rose.", "citation_ids": ["c2"]}],
            "outlook": [{"text": "Inflation 5-7% in FY27.", "citation_ids": ["c3"]}],
            "uncertainties": [{"text": "El Nino flooding risks.", "citation_ids": ["c4"]}],
        },
    )

    res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=(
                "executive_summary",
                "developments",
                "outlook",
                "uncertainties",
                "risk_drivers",
                "supporting_excerpts",
            ),
            max_characters=750,
        ),
    )
    item = res.items[0]
    assert item.trimmed is True
    assert item.omissions
    # Every verified citation on the reading remains available in all_verified_excerpts
    # even when prompt budget trimmed lower-priority items.
    assert {ex.citation_id for ex in item.all_verified_excerpts} == {"c1", "c2", "c3", "c4"}
    assert len(item.supporting_excerpts) < len(item.all_verified_excerpts)


def test_audit_engagement_profile_descriptor_works_through_same_interface():
    ws = workspaces.create_workspace("Audit Intel Test", kind="audit")
    doc = documents.add_document(
        ws, "policy.txt", b"Approval matrix requires CFO sign-off above $50,000."
    )
    ws = ws.reload()
    extracted = documents.extract_document(ws, doc["id"])
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "abstract_markdown": "CFO sign-off required above $50,000. [c1]",
            "summary_markdown": "## Policy\n\nCFO sign-off required above $50,000. [c1]",
            "audit_notes_markdown": "- Threshold enforcement should be tested. [c1]",
            "citations": [
                {
                    "id": "c1",
                    "page": 1,
                    "excerpt": "Approval matrix requires CFO sign-off above $50,000.",
                    "source_sha1": doc["sha1"],
                }
            ],
        },
        provider="fake",
        model="fake-model",
    )

    assert READ_PROFILES.get(document_analysis.AUDIT_ENGAGEMENT) is not None
    res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc["id"],),
            profile=document_analysis.AUDIT_ENGAGEMENT,
            include=("abstract", "audit_notes_markdown", "supporting_excerpts"),
        ),
    )
    item = res.items[0]
    assert item.mode == "reading"
    assert "CFO sign-off" in item.reading["abstract"]
    assert "Threshold enforcement" in item.reading["audit_notes_markdown"]
    assert len(item.supporting_excerpts) == 1
    assert item.supporting_excerpts[0].anchor_status == "verified"


def test_structured_markdown_page_citations_and_unchanged_review_overrides(monkeypatch):
    """Regression from real FM Plan PDF (PR-10-August-2026-1):
    1. PDF extraction stores structured markdown under page['markdown'] (not
       'structured_markdown'); citations with origin='structured_markdown' must
       anchor against page['markdown'] via stored_excerpt_hash / plain text.
    2. Saving review state with verbatim-identical summary_override /
       audit_notes_override must NOT discard structured planning_reading.
    """
    ws, doc_id = _seed_plan_doc(
        content=b"Raw text layer with line-\nbreaks that differ from markdown."
    )
    doc = next(d for d in ws.documents if d["id"] == doc_id)
    md_excerpt = "Evolving **El Niño** conditions and floods could adversely affect the economy."
    plain_excerpt = "Evolving El Niño conditions and floods could adversely affect the economy."
    md_page = f"Intro paragraph.\n\n{md_excerpt}\n\nClosing."
    start = md_page.find(md_excerpt)
    end = start + len(md_excerpt)

    orig_extract = documents.extract_document

    def fake_extract(workspace, did):
        res = orig_extract(workspace, did)
        if did == doc_id:
            res = dict(res)
            pages = [dict(p) for p in res["pages"]]
            pages[0]["markdown"] = md_page
            res["pages"] = pages
        return res

    monkeypatch.setattr(documents, "extract_document", fake_extract)

    import hashlib

    cit = {
        "id": "ac01-c10",
        "page": 1,
        "origin": "structured_markdown",
        "excerpt": plain_excerpt,
        "start_character": start,
        "end_character": end,
        "stored_excerpt_hash": hashlib.sha1(md_excerpt.encode("utf-8")).hexdigest(),
        "source_sha1": doc["sha1"],
    }
    saved = _save_planning_reading(ws, doc_id, citations=[cit])

    # Persist verbatim-identical summary/notes alongside marking reviewed (as UI review save does).
    document_analysis.patch_review(
        ws,
        doc_id,
        {
            "review_revision": saved["review_revision"],
            "summary_markdown": saved["generated"]["summary_markdown"],
            "audit_notes_markdown": saved["generated"]["audit_notes_markdown"],
            "review_state": "reviewed",
        },
    )

    res = read_document_intelligence(
        ws,
        DocumentIntelligenceRequest(
            document_ids=(doc_id,),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary", "risk_drivers", "supporting_excerpts"),
        ),
    )
    item = res.items[0]
    assert item.mode == "reading"
    assert item.review_state == "reviewed"
    assert item.human_edited is False
    assert item.has_overrides is False
    assert len(item.reading["risk_drivers"]) == 1
    assert len(item.supporting_excerpts) == 1
    assert item.supporting_excerpts[0].citation_id == "ac01-c10"
    assert item.supporting_excerpts[0].anchor_status == "verified"
    assert item.omissions == ()

