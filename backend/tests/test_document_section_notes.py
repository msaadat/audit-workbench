"""Tests for Stage F (3.3): durable, typed section notes and cross-run reuse."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import document_analysis, document_outline, documents, llm, workspaces
from app.agent import runner
from app.agent.capabilities import documents as document_capabilities
from app.agent.workers import WorkerResponseValidationError
from app.agent.workers import documents as document_workers
from app.agent.workflows import documents as documents_workflow
from conftest import FakeAgentLLM, wait_run


MAP_TAG = "agent:document_analysis_map"
REDUCE_TAG = "agent:document_analysis_reduce"
CLASSIFY_TAG = "agent:document_classification"


def _two_section_policy_bytes(sec1_body: str, sec2_body: str) -> bytes:
    """Build a Markdown policy whose two sections always split into two distinct units."""
    # Each section is ~15k chars (> half of ANALYSIS_CHUNK_CHARACTERS=24k) so
    # analysis_units packs Section 1 and Section 2 into two separate units while
    # keeping each section whole.
    pad1 = "\n\n".join(
        f"Clause 1.{i}: Governance requirement paragraph {i} — {sec1_body}"
        for i in range(1, 145)
    )
    pad2 = "\n\n".join(
        f"Clause 2.{i}: Monitoring requirement paragraph {i} — {sec2_body}"
        for i in range(1, 145)
    )
    text = f"## 1. Governance\n\n{pad1}\n\n## 2. Monitoring\n\n{pad2}\n"
    return text.encode("utf-8")


def _typed_note_for_user(user: str) -> dict:
    source = user.split("RAW SOURCE CHUNK:\n", 1)[-1].strip()
    first_line = next(
        (line.strip() for line in source.splitlines() if line.strip() and not line.startswith("#")),
        source[:80].strip(),
    )
    excerpt = first_line[:120]
    page_line = user.split("\nPAGE", 1)[1].splitlines()[0]
    page = int(page_line.split(":", 1)[1].strip().split("-", 1)[0].split("(", 1)[0].strip())
    return {
        "purpose": "Establishes documented governance and monitoring requirements [c1].",
        "requirements": [
            {
                "actor": "Board Risk Committee",
                "action": "Review and approve outsourcing arrangements prior to onboarding",
                "timing_or_frequency": "Prior to engagement",
                "threshold": "Material outsourcing",
                "evidence_expected": "Signed BRCC approval minutes and risk assessment",
                "citation_ids": ["c1"],
            }
        ],
        "defined_terms": [
            {
                "term": "Material Outsourcing",
                "definition": "Arrangements whose disruption has a significant business impact.",
                "citation_ids": ["c1"],
            }
        ],
        "roles": [
            {
                "role": "Risk Management",
                "responsibilities": "Performs periodic vendor risk assessments.",
                "citation_ids": ["c1"],
            }
        ],
        "cross_references": [
            {
                "target": "BPRD Circular No. 06 of 2019",
                "context": "Governing regulatory framework.",
                "citation_ids": ["c1"],
            }
        ],
        "exceptions": [
            {
                "condition": "Emergency business continuity override",
                "approval_or_handling": "Requires CEO and CRO joint sign-off within 48 hours.",
                "citation_ids": ["c1"],
            }
        ],
        "governance": {
            "issuer": "Risk & Credit Policy",
            "owner": "Centralized Procurement",
            "version": "2.0",
            "status": "Final",
            "approval_date": "2024-04-01",
            "effective_date": "2024-04-01",
            "review_date": "2027-03-31",
            "citation_ids": ["c1"],
        },
        "notes": "Verify signed approval minutes and periodic monitoring logs [c1].",
        "citations": [{"id": "c1", "page": page, "excerpt": excerpt}],
    }


def _reduce_from_user(user: str) -> dict:
    raw = user.split("GENERATED CHUNK ANALYSES:\n", 1)[1].split("\n\nYour previous", 1)[0]
    items = json.loads(raw)
    cids = [
        str(c["id"])
        for item in items
        for c in item.get("citations") or []
        if c.get("id")
    ]
    markers = " ".join(f"[{cid}]" for cid in cids[:4])
    return {
        "summary_markdown": f"## Summary\n\nConsolidated policy obligations {markers}.",
        "audit_notes_markdown": f"## Audit Notes\n\nInspect governance and monitoring records {markers}.",
    }


def _install_fake(monkeypatch, *, map_handler=None) -> FakeAgentLLM:
    fake = FakeAgentLLM(
        {
            CLASSIFY_TAG: lambda _u: {
                "category": "policy",
                "confidence": "high",
                "rationale": "Policy document.",
            },
            MAP_TAG: map_handler or _typed_note_for_user,
            REDUCE_TAG: _reduce_from_user,
        }
    )
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "local", "model": "test"},
    )
    return fake


def test_section_note_storage_round_trip_and_cache_key_isolation():
    """Notes persist under Documents/.analysis/<id>/sections/<unit_text_sha>.json keyed by hash."""
    ws = workspaces.create_workspace("Section note round trip")
    doc = documents.add_document(ws, "policy.md", b"# Policy\n\nRule text.\n", category="policy")
    unit_sha = "a" * 40
    key_v1 = document_analysis.section_note_cache_key(
        unit_text_sha=unit_sha,
        worker_id="documents.analysis_chunk",
        worker_hash="sha256:w1",
        prompt_hash="sha256:p1",
        model_profile_hash="sha256:m1",
    )
    key_v2 = document_analysis.section_note_cache_key(
        unit_text_sha=unit_sha,
        worker_id="documents.analysis_chunk",
        worker_hash="sha256:w1",
        prompt_hash="sha256:p2",
        model_profile_hash="sha256:m1",
    )
    assert key_v1 != key_v2

    saved = document_analysis.save_section_note(
        ws,
        doc["id"],
        {
            "unit_text_sha": unit_sha,
            "cache_key": key_v1,
            "source_sha1": doc["sha1"],
            "chunk_id": "AC-0001",
            "pages": [1],
            "purpose": "Defines approval thresholds [ac01-c1].",
            "requirements": [
                {
                    "actor": "CFO",
                    "action": "Approve spend above PKR 5M",
                    "timing_or_frequency": "Prior to PO",
                    "threshold": "PKR 5M",
                    "evidence_expected": "Signed approval memo",
                    "citation_ids": ["ac01-c1"],
                    "citation_id": "ac01-c1",
                }
            ],
            "summary_markdown": "## Policy\n\nDefines approval thresholds [ac01-c1].",
            "audit_notes_markdown": "Obtain signed memos [ac01-c1].",
            "citations": [{"id": "ac01-c1", "page": 1, "excerpt": "Rule text."}],
        },
    )
    note_file = document_analysis.section_note_path(ws, doc["id"], unit_sha)
    assert note_file.exists()
    assert note_file.parent.name == "sections"

    loaded = document_analysis.load_section_note(
        ws, doc["id"], unit_sha, cache_key=key_v1, source_sha1=doc["sha1"]
    )
    assert loaded is not None
    assert loaded["purpose"] == saved["purpose"]
    assert loaded["requirements"][0]["evidence_expected"] == "Signed approval memo"
    assert document_analysis.list_section_notes(ws, doc["id"]) == [loaded]

    # Prompt, model, or source change misses the cache key cleanly.
    assert document_analysis.load_section_note(ws, doc["id"], unit_sha, cache_key=key_v2) is None
    assert (
        document_analysis.load_section_note(
            ws, doc["id"], unit_sha, cache_key=key_v1, source_sha1="different-sha"
        )
        is None
    )


def test_typed_section_note_validation_repair_soft_size_and_reprefix():
    """Typed notes validate excerpts, warn (never fail) over soft size, and reprefix cleanly."""
    chunk_text = "Board approval is required annually for all material outsourcing arrangements."
    request = SimpleNamespace(
        context=SimpleNamespace(
            items=(
                SimpleNamespace(
                    source_id=document_workers.DOCUMENT_CHUNK_SOURCE_ID,
                    content={
                        "id": "AC-0002",
                        "unit_text_sha": "b" * 40,
                        "pages": [4],
                        "page": 4,
                        "start_character": 0,
                        "end_character": len(chunk_text),
                        "text": chunk_text,
                        "heading_path": ["6. Governance"],
                        "section_ids": ["S-0006"],
                        "section_titles": ["6. Governance"],
                    },
                ),
                SimpleNamespace(
                    source_id=document_workers.DOCUMENT_METADATA_SOURCE_ID,
                    content={"document_id": "doc-1", "source_sha1": "src-sha-1"},
                ),
            )
        )
    )

    # 1. Valid typed note exceeding soft size target succeeds with soft_size_warning.
    long_action = "Obtain annual board approval for material outsourcing. " * 260
    raw_large = json.dumps(
        {
            "purpose": "Governs annual board review of material outsourcing [c1].",
            "requirements": [
                {
                    "actor": "Board of Directors",
                    "action": long_action,
                    "timing_or_frequency": "Annually",
                    "threshold": "Material outsourcing",
                    "evidence_expected": "Board resolution minutes",
                    "citation_id": "c1",
                }
            ],
            "defined_terms": [],
            "roles": [],
            "cross_references": [],
            "exceptions": [],
            "governance": {"owner": "Risk Policy", "citation_ids": ["c1"]},
            "notes": "Confirm annual review minutes exist [c1].",
            "citations": [{"id": "c1", "page": 4, "excerpt": chunk_text[:45]}],
        }
    )
    parsed = document_workers._chunk_response_schema(raw_large)
    validated = document_workers.validate_chunk_proposal(parsed, request)
    assert validated["note_format"] == "typed"
    assert validated["citations"][0]["id"] == "ac02-c1"
    assert validated["requirements"][0]["citation_ids"] == ["ac02-c1"]
    assert validated["requirements"][0]["citation_id"] == "ac02-c1"
    assert validated["requirements"][0]["evidence_expected"] == "Board resolution minutes"
    assert "soft_size_warning" in validated
    assert "[ac02-c1]" in validated["summary_markdown"]

    # 2. Re-prefixing a reused note shifted from AC-0002 -> AC-0005 updates every reference.
    shifted = document_workers.reprefix_section_note(validated, "AC-0005")
    assert shifted["chunk_id"] == "AC-0005"
    assert shifted["citations"][0]["id"] == "ac05-c1"
    assert shifted["requirements"][0]["citation_ids"] == ["ac05-c1"]
    assert shifted["governance"]["citation_ids"] == ["ac05-c1"]
    assert "[ac05-c1]" in shifted["purpose"]
    assert "[ac05-c1]" in shifted["summary_markdown"]
    assert "[ac02-c1]" not in shifted["summary_markdown"]

    # 3. Requirement referencing a dropped/invented excerpt fails validation for repair.
    bad_raw = json.dumps(
        {
            "purpose": "States annual board approval [c1].",
            "requirements": [
                {
                    "actor": "Board",
                    "action": "Approve annually",
                    "citation_ids": ["c2"],
                }
            ],
            "citations": [
                {"id": "c1", "page": 4, "excerpt": chunk_text[:30]},
                {"id": "c2", "page": 4, "excerpt": "Invented sentence not in chunk"},
            ],
        }
    )
    with pytest.raises(WorkerResponseValidationError, match="dropped citation"):
        document_workers.validate_chunk_proposal(
            document_workers._chunk_response_schema(bad_raw), request
        )


def test_section_notes_reuse_unchanged_units_and_remap_only_changed_unit(monkeypatch):
    """Unchanged re-runs make 0 map calls; editing 1 of 2 sections re-maps only that unit."""
    ws = workspaces.create_workspace("Section note reuse and delta")
    v1_bytes = _two_section_policy_bytes(
        "Board approves policy annually.",
        "Risk monitors critical providers quarterly.",
    )
    doc = documents.add_document(ws, "policy.md", v1_bytes, category="policy")
    fake = _install_fake(monkeypatch)

    # Run 1: maps both section units and persists durable typed notes.
    run1 = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze policy v1",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{doc['id']}"],
            },
            context={"document_ids": [doc["id"]], "action": "analyze"},
        )["id"],
    )
    assert run1["status"] == "completed", [
        (st["capability"], [(u["id"], u.get("status"), u.get("error")) for u in st.get("units") or []])
        for st in run1.get("workflow", {}).get("stages") or []
    ]
    map_calls_after_run1 = len([c for c in fake.calls if c["tag"] == MAP_TAG])
    assert map_calls_after_run1 == 2

    loaded = workspaces.load_workspace(ws.id)
    v1_notes = document_analysis.list_section_notes(loaded, doc["id"])
    assert len(v1_notes) == 2
    assert all(note["note_format"] == "typed" for note in v1_notes)
    assert all(note["requirements"] for note in v1_notes)

    # Run 2: forced refresh with unchanged document reuses both durable notes (0 new map calls!).
    run2 = wait_run(
        loaded,
        runner.start_command_run(
            loaded,
            "auto",
            {
                "source": "tab_button",
                "text": "Refresh unchanged policy",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{doc['id']}"],
                "generation_mode": "force",
            },
            context={"document_ids": [doc["id"]], "action": "refresh"},
        )["id"],
    )
    assert run2["status"] == "completed"
    assert len([c for c in fake.calls if c["tag"] == MAP_TAG]) == map_calls_after_run1

    # Edit ONLY Section 2 and replace the document.
    v2_bytes = _two_section_policy_bytes(
        "Board approves policy annually.",
        "Risk monitors critical providers monthly with formal SLA scorecards.",
    )
    documents.replace_document(
        workspaces.load_workspace(ws.id), doc["id"], "policy-v2.md", v2_bytes
    )
    reloaded = workspaces.load_workspace(ws.id)
    # Replacement keeps both notes: which units survive is only known once the
    # new version's units are built, so the next analysis decides.
    v1_shas = {note["unit_text_sha"] for note in v1_notes}
    assert {
        note["unit_text_sha"]
        for note in document_analysis.list_section_notes(reloaded, doc["id"])
    } == v1_shas

    # Run 3: re-analyzing v2 maps ONLY the edited Section 2 (exactly 1 new MAP_TAG call!).
    run3 = wait_run(
        reloaded,
        runner.start_command_run(
            reloaded,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze policy v2",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{doc['id']}"],
                "generation_mode": "force",
            },
            context={"document_ids": [doc["id"]], "action": "refresh"},
        )["id"],
    )
    assert run3["status"] == "completed"
    assert len([c for c in fake.calls if c["tag"] == MAP_TAG]) == map_calls_after_run1 + 1
    # The analysis pruned Section 2's v1 note: one reused note, one new one.
    v2_notes = document_analysis.list_section_notes(workspaces.load_workspace(ws.id), doc["id"])
    assert len(v2_notes) == 2
    assert len({note["unit_text_sha"] for note in v2_notes} & v1_shas) == 1
    # The reused note is now confirmed against v2, so search may index it.
    v2_sha = next(
        d["sha1"] for d in workspaces.load_workspace(ws.id).documents if d["id"] == doc["id"]
    )
    assert {note["source_sha1"] for note in v2_notes} == {v2_sha}

    # Replacing with a completely different document leaves no note any of its
    # units can use; removing the document deletes the folder.
    documents.replace_document(
        workspaces.load_workspace(ws.id),
        doc["id"],
        "different.md",
        b"# Completely Different Document\n\nUnrelated treasury limits.\n",
    )
    replaced = workspaces.load_workspace(ws.id)
    new_shas = {
        spec["unit_text_sha"]
        for spec in document_capabilities.chunk_specs(
            replaced, doc["id"], {"document_ids": [doc["id"]]}
        )
    }
    assert not new_shas & {
        note["unit_text_sha"]
        for note in document_analysis.list_section_notes(replaced, doc["id"])
    }

    notes_dir = document_analysis.section_notes_dir(workspaces.load_workspace(ws.id), doc["id"])
    documents.remove_document(workspaces.load_workspace(ws.id), doc["id"])
    assert not notes_dir.exists()


def test_reused_note_citations_follow_the_unit_to_its_current_page():
    """A note is keyed by its unit's text, not its place: reuse re-resolves where
    each citation now sits, and a citation that no longer resolves refuses reuse."""
    from app.agent.documents_execution import DocumentWorkflowExecution

    text = "## 3. Payments\n\nThe Treasurer approves every payment above 50,000.\n"
    note = {
        "chunk_id": "AC-0001",
        "summary_markdown": "## 3. Payments\n\nApproval above 50,000. [ac1-c1]",
        "citations": [
            {
                "id": "ac1-c1",
                "page": 4,
                "excerpt": "The Treasurer approves every payment above 50,000.",
                "start_character": 17,
                "end_character": 68,
            }
        ],
    }
    # The same text, now on page 6 of a replacement version.
    chunk = document_analysis.analysis_chunks(
        {"pages": [{"page": 6, "text": text, "origin": "extracted_text"}]}
    )[0]
    relocated = DocumentWorkflowExecution._relocated_note(note, chunk, "new-sha")
    assert relocated is not None
    assert relocated["citations"][0]["page"] == 6
    assert relocated["citations"][0]["id"] == "ac1-c1"
    assert relocated["citations"][0]["source_sha1"] == "new-sha"
    assert relocated["pages"] == [6]

    stale = {
        **note,
        "citations": [{**note["citations"][0], "excerpt": "Text this unit does not hold."}],
    }
    assert DocumentWorkflowExecution._relocated_note(stale, chunk, "new-sha") is None
