import json
import time

import hashlib
import pytest
from fastapi.testclient import TestClient

from app import assistant, document_analysis, document_context, document_outline, document_search, documents, embedding, llm, workspaces
from app.agent import prompts, runner, store
from app.agent.context import adapters
from app.main import create_app
from conftest import wait_run


def test_local_hybrid_index_resolves_exact_page_text_without_model(monkeypatch):
    ws = workspaces.create_workspace("Local document search")
    first = documents.add_document(
        ws, "policy.txt",
        b"Section PR-204 requires dual approval for purchases above USD 25,000.\n\nEmergency purchases follow section PR-310.",
        category="policy",
    )
    second = documents.add_document(ws, "minutes.txt", b"The committee discussed office repairs.")

    manifest = document_search.build_index(ws, first["id"])
    document_search.build_index(ws, second["id"])
    result = document_search.search(ws, "PR-204 USD 25,000", top_k=3)

    assert manifest["state"] == "ready"
    assert result["results"][0]["document_id"] == first["id"]
    assert "dual approval" in result["results"][0]["excerpt"]
    assert result["results"][0]["citation"]["source_sha1"] == first["sha1"]
    assert embedding.status()["dimension"] == 384


def test_lexical_search_survives_missing_embedding_runtime():
    ws = workspaces.create_workspace("Lexical document search")
    doc = documents.add_document(ws, "policy.txt", b"Control code ZX-991 requires a quarterly certification.")
    original = embedding.get_backend()
    try:
        embedding.set_backend(None, "model unavailable")
        manifest = document_search.build_index(ws, doc["id"])
        result = document_search.search(ws, "ZX-991 certification", document_ids=[doc["id"]])
    finally:
        embedding.set_backend(original)
    assert manifest["lexical_only"] is True
    assert result["results"][0]["page"] == 1


def test_image_only_visual_transcription_is_indexed_locally_with_origin():
    ws = workspaces.create_workspace("Visual transcription search")
    doc = documents.add_document(ws, "org-chart.png", b"not-readable-as-an-image")
    extracted = documents.extract_document(ws, doc["id"])
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "derived_text_markdown": (
                "The procurement manager reports to the chief financial officer."
            ),
            "summary_markdown": "Organization reporting lines.",
            "audit_notes_markdown": "Confirm against the approved organization register.",
            "citations": [
                {
                    "id": "V1",
                    "page": 1,
                    "evidence_kind": "visual",
                    "description": "Procurement manager below CFO.",
                    "source_sha1": doc["sha1"],
                }
            ],
            "vision_used": True,
            "prepared_media_set_hash": f"sha256:{'4' * 64}",
        },
        provider="local",
        model="vision-test",
        coverage={
            "state": "complete",
            "analyzed_pages": [1],
            "text_analyzed_pages": [],
            "vision_analyzed_pages": [1],
            "omitted_pages": [],
            "omissions": [],
        },
    )
    original = embedding.get_backend()
    try:
        embedding.set_backend(None, "test lexical path")
        manifest = document_search.build_index(ws, doc["id"])
        result = document_search.search(
            ws,
            "procurement manager chief financial officer",
            document_ids=[doc["id"]],
        )
    finally:
        embedding.set_backend(original)

    assert manifest["state"] == "ready"
    assert result["results"][0]["origin"] == "vision_transcript"
    assert result["results"][0]["citation"]["evidence_kind"] == (
        "model_generated_transcription"
    )
    assert result["results"][0]["citation"]["auditor_confirmed"] is False


def test_local_vector_signal_handles_audit_concept_synonyms():
    ws = workspaces.create_workspace("Semantic document search")
    relevant = documents.add_document(ws, "procurement.txt", b"Every purchase must receive approval before commitment.")
    documents.add_document(ws, "facilities.txt", b"The office lease describes parking and maintenance.")
    result = document_search.search(ws, "procurement authorization requirement", top_k=2)
    assert result["results"][0]["document_id"] == relevant["id"]
    assert result["results"][0]["vector_score"] > 0


def test_analysis_chunks_are_complete_and_non_overlapping():
    text = "A" * 120 + "\n\n" + "B" * 120
    chunks = document_analysis.analysis_chunks({"pages": [{"page": 1, "text": text}]}, max_characters=100)
    assert "".join(chunk["text"] for chunk in chunks) == text
    assert [(chunk["start_character"], chunk["end_character"]) for chunk in chunks] == [
        (chunks[0]["start_character"], chunks[0]["end_character"]),
        *[(chunks[index - 1]["end_character"], chunks[index]["end_character"]) for index in range(1, len(chunks))],
    ]


def test_document_analysis_metadata_excludes_internal_storage_paths():
    # The map worker owns this projection now (Phase 9). Metadata is a fallible
    # classification hint, never citation evidence, and it never carries the
    # internal storage filename.
    from app.agent.workers import documents as document_workers

    metadata = document_workers.document_metadata(
        {
            "id": "doc-1", "file": "doc-1.docx", "source": "Procurement SOP.docx",
            "relative_path": "Planning/Policies/Procurement SOP.docx",
            "title": "procurement_sop", "category": "policy",
            "note": "Current extract", "sha1": "abc123",
        }
    )

    assert metadata == {
        "document_id": "doc-1",
        "title": "procurement_sop",
        "original_filename": "Procurement SOP.docx",
        "category": "policy",
        "folder_context": "Planning/Policies",
        "user_note": "Current extract",
    }
    assert "doc-1.docx" not in json.dumps(metadata)


def test_analysis_overrides_candidate_and_replacement_staleness():
    ws = workspaces.create_workspace("Persistent document analysis")
    doc = documents.add_document(ws, "policy.txt", b"Approvals are required before payment.")
    extracted = documents.extract_document(ws, doc["id"])
    first = document_analysis.persist_analysis(
        ws, doc, extracted,
        {"summary_markdown": "Generated summary", "audit_notes_markdown": "Generated notes", "citations": []},
        provider="local", model="test",
    )
    edited = document_analysis.patch_review(ws, doc["id"], {
        "review_revision": first["review_revision"], "summary_markdown": "Auditor summary", "review_state": "reviewed",
    })
    candidate = document_analysis.persist_analysis(
        ws, doc, extracted,
        {"summary_markdown": "Candidate summary", "audit_notes_markdown": "Candidate notes", "citations": []},
        provider="local", model="new", action="refresh",
    )

    assert candidate["effective"]["summary_markdown"] == "Auditor summary"
    assert candidate["candidate"]["summary_markdown"] == "Candidate summary"
    with pytest.raises(workspaces.WorkspaceError, match="reload"):
        document_analysis.patch_review(ws, doc["id"], {"review_revision": first["review_revision"], "summary_markdown": "lost update"})

    accepted = document_analysis.accept_candidate(ws, doc["id"], {
        "index_revision": candidate["index_revision"], "review_revision": candidate["review_revision"],
    })
    assert accepted["generated"]["summary_markdown"] == "Candidate summary"
    assert accepted["effective"]["summary_markdown"] == "Auditor summary"

    replaced = documents.add_document(ws, "policy.txt", b"A different replacement policy.", replace=True)
    stale = document_analysis.load_analysis(ws, doc["id"], document=replaced)
    assert stale["status"]["analysis_validity_state"] == "stale"
    assert document_analysis.compact_artifact(ws, doc["id"]) is None

    context = document_context.apm_document_context(ws, doc["id"])
    assert context["outcome"] == "supplied"
    assert "Auditor summary" in context["content"]
    assert context["analysis_validity_state"] == "stale"
    candidate = adapters.apm_document_candidates(ws)[0]
    assert candidate.representations["summary"] == context["content"]
    assert candidate.metadata["analysis_validity_state"] == "stale"


def test_broker_refuses_unscoped_large_attachment_without_prefix():
    ws = workspaces.create_workspace("Attachment scope")
    doc = documents.add_document(ws, "large.txt", b"X" * 40_000)
    result = document_context.get_document_context(
        ws, doc["id"], "full", max_characters=32_000, record_activity=False,
    )
    attached = document_context.assistant_attachments(ws, [doc["id"]], max_characters=80_000)

    assert result["outcome"] == "scope_required"
    assert result["content"] == ""
    assert attached["documents"] == []
    assert attached["manifest"][0]["characters_included"] == 0
    assert attached["scope_required"] is True


def _document_workflow_run(ws, document_ids, *, action="analyze"):
    """Start the declared document workflow the way the Documents tab does."""

    from app.agent.workflows import documents as documents_workflow

    return runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": f"Analyze {len(document_ids)} selected document(s).",
            "goal_template": "document_analysis",
            "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
            "target_refs": [f"document:{value}" for value in document_ids],
            "generation_mode": "force" if action == "refresh" else "reuse_existing",
        },
        context={"document_ids": list(document_ids), "action": action},
    )


# Every document run names what each document *is* before mapping it. These
# hand-rolled fakes dispatch on the prompt tag rather than asserting a single
# one, so the classification pass is answered and the assertion that follows
# still pins the map call it cares about.
CATEGORY_TAG = "agent:document_category"
CATEGORY_REPLY = {
    "category": "policy",
    "confidence": "high",
    "rationale": "It states a requirement rather than recording a transaction.",
}
CLASSIFY_TAG = "agent:document_classification"
CLASSIFICATION_REPLY = {
    "document_type": "other",
    "document_type_other": "Test fixture document",
    "confidence": "low",
    "rationale": "A fixture document with no catalogued form.",
}

def test_durable_document_analysis_run_persists_valid_citations(monkeypatch):
    ws = workspaces.create_workspace("Durable document analysis")
    source = "Invoices require finance director approval before payment."
    doc = documents.add_document(ws, "policy.txt", source.encode())

    def fake_chat(messages, **_kwargs):
        tag = messages[0]["content"].split("]", 1)[0].lstrip("[")
        if tag == CATEGORY_TAG:
            return {"content": json.dumps(CATEGORY_REPLY)}
        if tag == CLASSIFY_TAG:
            return {"content": json.dumps(CLASSIFICATION_REPLY)}
        assert tag == "agent:document_analysis_map"
        payload = {
            "summary_markdown": "Invoices require approval. [1]",
            "audit_notes_markdown": "The policy states a requirement; operation is not demonstrated.",
            "citations": [{"id": "1", "page": 1, "excerpt": source}],
        }
        return {"content": json.dumps(payload)}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "agent_status", lambda: {"configured": True, "provider": "local", "model": "test"})
    finished = wait_run(ws, _document_workflow_run(ws, [doc["id"]])["id"])

    assert finished["status"] == "completed"
    analysis = document_analysis.load_analysis(ws, doc["id"])
    assert analysis["effective"]["citations"][0]["excerpt_hash"]
    assert analysis["status"]["analysis_coverage_state"] == "complete"
    # The artifact carries the workflow provenance an interrupted commit is
    # reconciled against.
    assert analysis["generated"]["agent_run_id"] == finished["id"]
    assert analysis["generated"]["content_sha1"]


def test_durable_document_analysis_persists_freeform_long_markdown(monkeypatch):
    ws = workspaces.create_workspace("Freeform document narrative")
    source = "Invoices require finance director approval before payment."
    doc = documents.add_document(ws, "policy.txt", source.encode(), category="policy")
    paragraph = " ".join(
        [
            "The supplied policy describes the approval requirement and its place "
            "in the payment process. [C1]"
        ]
        * 7
    )
    summary = (
        "## Purpose and applicability\n\n"
        + paragraph
        + "\n\n## Approval requirements\n\n"
        + paragraph
        + "\n\n- Finance director approval precedes payment. [C1]"
    )
    notes = (
        "## Audit notes\n\n### Operating evidence\n\n"
        "The supplied text states a requirement only. [C1]\n\n"
        "**Why it matters:** Operation requires separate evidence. [C1]\n\n"
        "**Follow-up:** Obtain approved transactions for testing. [C1]"
    )

    def fake_chat(messages, **kwargs):
        tag = messages[0]["content"].split("]", 1)[0].lstrip("[")
        if tag == CLASSIFY_TAG:
            return {"content": json.dumps(CLASSIFICATION_REPLY)}
        assert tag == "agent:document_analysis_map"
        assert "tools" not in kwargs
        payload = {
            "summary_markdown": summary,
            "audit_notes_markdown": notes,
            "citations": [{"id": "C1", "page": 1, "excerpt": source}],
        }
        return {"content": json.dumps(payload)}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "local", "model": "test"},
    )
    finished = wait_run(ws, _document_workflow_run(ws, [doc["id"]])["id"])

    assert finished["status"] == "completed"
    analysis = document_analysis.load_analysis(ws, doc["id"])
    summary = analysis["effective"]["summary_markdown"]
    notes = analysis["effective"]["audit_notes_markdown"]
    assert len(summary) > 1024
    assert summary.startswith("## Purpose and applicability\n\n")
    assert "\n\n## Approval requirements\n\n" in summary
    assert notes.startswith("## Audit notes\n\n### Operating evidence\n\n")


def test_document_analysis_retries_blank_notes_and_persists_complete_output(monkeypatch):
    ws = workspaces.create_workspace("Document analysis retry")
    source = "Invoices require finance director approval before payment."
    doc = documents.add_document(ws, "policy.txt", source.encode(), category="policy")
    calls = 0

    def fake_chat(messages, **_kwargs):
        nonlocal calls
        tag = messages[0]["content"].split("]", 1)[0].lstrip("[")
        if tag == CLASSIFY_TAG:
            # Not counted: the retry this test pins is the map worker's, and
            # counting the classification pass would shift every branch below.
            return {"content": json.dumps(CLASSIFICATION_REPLY)}
        calls += 1
        if calls == 1:
            payload = {
                "summary_markdown": "Invoices require approval.",
                "audit_notes_markdown": "",
                "citations": [{"id": "C1", "page": 1, "excerpt": source}],
            }
        else:
            assert "audit_notes_markdown" in messages[-1]["content"]
            payload = {
                "summary_markdown": "Invoices require approval. [C1]",
                "audit_notes_markdown": "Obtain evidence that the approval operated. [C1]",
                "citations": [{"id": "C1", "page": 1, "excerpt": source}],
            }
        return {"content": json.dumps(payload)}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm, "agent_status",
        lambda: {"configured": True, "provider": "local", "model": "test"},
    )
    finished = wait_run(ws, _document_workflow_run(ws, [doc["id"]])["id"])

    assert finished["status"] == "completed"
    assert calls == 2
    analysis = document_analysis.load_analysis(ws, doc["id"])
    assert analysis["effective"]["audit_notes_markdown"].startswith("Obtain evidence")


def test_document_inventory_and_search_api():
    client = TestClient(create_app())
    workspace_id = client.post("/api/workspaces", json={"name": "Search API"}).json()["id"]
    base = f"/api/workspaces/{workspace_id}"
    uploaded = client.post(
        f"{base}/documents", files={"files": ("policy.txt", b"Clause AP-77 requires quarterly review.", "text/plain")},
    ).json()
    document = uploaded["added"][0]
    assert uploaded["indexing_job"]["document_ids"] == [document["id"]]

    inventory = client.get(f"{base}/documents").json()["items"][0]
    assert inventory["analysis_coverage_state"] == "none"
    assert inventory["search_index_state"] in {"indexing", "ready"}
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        status = client.get(f"{base}/documents/indexing-status").json()
        if status["state"] == "idle":
            break
        time.sleep(.01)
    assert status["state"] == "idle"
    result = client.post(f"{base}/documents/search", json={"query": "AP-77", "document_ids": [document["id"]]}).json()
    assert result["results"][0]["page"] == 1
    assert client.get(f"{base}/documents/search-status").json()["documents"][0]["state"] == "ready"
    assert client.get(f"{base}/documents/{document['id']}/analysis").json()["effective"] is None


def test_narrative_analysis_does_not_mark_search_index_stale():
    ws = workspaces.create_workspace("Search staleness")
    doc = documents.add_document(
        ws,
        "policy.txt",
        b"Clause AP-88 requires controller sign-off before release.",
        category="policy",
    )
    extracted = documents.extract_document(ws, doc["id"])
    document_search.build_index(ws, doc["id"])
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"

    # A text-only narrative analysis adds no derived text, so the search index
    # stays ready rather than flipping stale.
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "derived_text_markdown": "",
            "summary_markdown": "Controller sign-off is required.",
            "audit_notes_markdown": "Operating effectiveness not assessed.",
            "citations": [],
        },
        provider="local",
        model="test",
    )
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"
    status = document_analysis.load_analysis(ws, doc["id"])["status"]
    assert status["search_index_state"] == "ready"

    # Adding vision-derived text changes the searchable corpus, so the index
    # must become stale until rebuilt.
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "derived_text_markdown": "Transcribed stamp: APPROVED BY CFO.",
            "summary_markdown": "Controller sign-off is required.",
            "audit_notes_markdown": "Operating effectiveness not assessed.",
            "citations": [],
        },
        provider="local",
        model="test",
    )
    assert document_search.manifest_state(ws, doc["id"])["state"] == "stale"


def test_analysis_chunks_pack_pages_and_validate_citations_per_segment():
    extracted = {
        "pages": [
            {"page": 1, "text": "Shared header\nPage one rule alpha."},
            {"page": 2, "text": "Shared header\nPage two rule beta."},
            {"page": 3, "text": "Page three rule gamma."},
        ]
    }
    chunks = document_analysis.analysis_chunks(extracted, max_characters=160)
    assert len(chunks) == 1
    assert chunks[0]["pages"] == [1, 2, 3]
    assert "[[page 1]]\n" in chunks[0]["text"]
    assert "[[page 2]]\n" in chunks[0]["text"]
    assert "[[page 3]]\n" in chunks[0]["text"]
    assert [seg["page"] for seg in chunks[0]["segments"]] == [1, 2, 3]

    # Repeated phrase keeps the model-reported page when present there; wrong
    # page falls back to the segment that owns the excerpt; cross-boundary
    # excerpts spanning a page marker are dropped.
    validated = document_analysis.validate_citations(
        [
            {"id": "c1", "page": 2, "excerpt": "Shared header"},
            {"id": "c2", "page": 1, "excerpt": "Page three rule gamma."},
            {
                "id": "c3",
                "page": 1,
                "excerpt": "Page one rule alpha.\n\n[[page 2]]\nShared header",
            },
        ],
        chunks,
        "sha-test",
    )
    assert [(item["id"], item["page"], item["excerpt"]) for item in validated] == [
        ("c1", 2, "Shared header"),
        ("c2", 3, "Page three rule gamma."),
    ]

    # Boundary split: pages that exceed max_characters together break cleanly at
    # page boundaries, and an oversize single page still splits.
    split_chunks = document_analysis.analysis_chunks(
        {
            "pages": [
                {"page": 1, "text": "A" * 40},
                {"page": 2, "text": "B" * 40},
                {"page": 3, "text": ("C" * 30 + "\n\n") * 3},
            ]
        },
        max_characters=60,
    )
    assert [chunk["pages"] for chunk in split_chunks] == [[1], [2], [3], [3], [3]]


def test_per_page_transcript_indexes_before_analysis_and_stamps_provenance():
    from io import BytesIO
    from PIL import Image

    ws = workspaces.create_workspace("Transcript search provenance")
    pages = [Image.new("RGB", (600, 400), "white") for _ in range(2)]
    buf = BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:])
    pdf_bytes = buf.getvalue()

    doc = documents.add_document(ws, "scanned-board.pdf", pdf_bytes, category="minutes")
    extracted = documents.extract_document(ws, doc["id"])
    original_text_sha = extracted["extracted_text_sha1"]
    assert next(d for d in workspaces.load_workspace(ws.id).documents if d["id"] == doc["id"])["text_state"] == "image_only"

    # Persist per-page transcripts before any analysis exists.
    documents.save_page_transcript(
        ws,
        doc["id"],
        1,
        {
            "markdown": "Board Meeting Minutes: Opening roll call and quorum confirmed.",
            "model": "vision-test",
            "profile_hash": "sha256:aaa",
        },
    )
    after = documents.save_page_transcript(
        ws,
        doc["id"],
        2,
        {
            "markdown": "Resolution 42: Approved treasury limit increase to USD 5 million.",
            "model": "vision-test",
            "profile_hash": "sha256:aaa",
        },
    )
    assert after["extracted_text_sha1"] == original_text_sha
    assert after["transcript_sha1"] == documents.transcript_sha1(after)
    assert after["transcript_sha1"]

    document_search.build_index(ws, doc["id"])
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"

    search_payload = document_search.search(
        ws, "Resolution 42 treasury limit", document_ids=[doc["id"]]
    )
    hits = search_payload["results"]
    assert hits
    assert hits[0]["page"] == 2
    assert hits[0]["origin"] == "model_transcript"
    assert hits[0]["evidence_kind"] == "model_generated_transcription"
    assert hits[0]["auditor_confirmed"] is False

    # Updating a page's transcript flips the index stale via transcript_sha1.
    documents.save_page_transcript(
        ws,
        doc["id"],
        2,
        {
            "markdown": "Resolution 42: Approved treasury limit increase to USD 7 million.",
            "model": "vision-test",
            "profile_hash": "sha256:bbb",
        },
    )
    assert document_search.manifest_state(ws, doc["id"])["state"] == "stale"
    document_search.build_index(ws, doc["id"])
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"


def test_assistant_status_and_settings_expose_and_update_vision_profile(monkeypatch):
    for key in ("AGENT_VISION_PROVIDER", "AGENT_VISION_MODEL", "AGENT_VISION_CAPABILITIES"):
        monkeypatch.delenv(key, raising=False)
    client = TestClient(create_app())

    initial = client.get("/api/assistant/status")
    assert initial.status_code == 200
    body = initial.json()
    assert "vision_configured" in body
    assert "vision_profile" in body
    assert "vision_provider" in body
    assert "vision_model" in body
    assert body["visual_page_limit"] >= 1

    updated = client.patch(
        "/api/assistant/settings",
        json={
            "vision_profile": {
                "provider": "openrouter",
                "model": "qwen/qwen2.5-vl-72b-instruct",
                "capabilities": ["vision"],
            }
        },
    )
    assert updated.status_code == 200
    updated_body = updated.json()
    assert updated_body["vision_profile"]["provider"] == "openrouter"
    assert updated_body["vision_profile"]["model"] == "qwen/qwen2.5-vl-72b-instruct"
    assert updated_body["vision_profile"]["configuration_source"] == "settings.agent_vision"

    reset = client.patch("/api/assistant/settings", json={"vision_profile": None})
    assert reset.status_code == 200
    assert reset.json()["vision_profile"]["configuration_source"] != "settings.agent_vision"


def test_markdown_chunks_and_citations_resolve_reordered_tables_and_broken_pypdf_spacing():
    """Stage C (2.2): map chunks carry stored Markdown; citations resolve against it."""
    raw_page_1 = (
        "Summary of Proposed Changes Page 2 of 11\n"
        "S. No. Heading Existing Proposed\n"
        "1. Overview c onduct of ou tsourcing\n"
        "Approval must be obtained from the Board Risk Committee prior to execution."
    )
    md_page_1 = (
        "## **1. Overview**\n\n"
        "|**S. No.**|**Heading**|**Existing**|**Proposed**|\n"
        "|---|---|---|---|\n"
        "|1.|**Overview**|Legacy guidelines|Conduct of outsourcing arrangements "
        "in conformity<br>with SBP Framework|\n\n"
        "Approval must be obtained from the Board Risk Committee prior to execution."
    )
    extracted = {
        "pages": [
            {
                "page": 1,
                "text": raw_page_1,
                "markdown": md_page_1,
            }
        ]
    }
    chunks = document_analysis.analysis_chunks(extracted)
    assert len(chunks) == 1
    assert chunks[0]["text"] == md_page_1
    assert chunks[0]["segments"][0]["origin"] == "structured_markdown"

    validated = document_analysis.validate_citations(
        [
            # 1. Plain-text quote across a Markdown table cell with <br> and **
            #    where raw pypdf text had broken spacing ("c onduct", "ou tsourcing")
            #    and reordered columns.
            {
                "id": "c1",
                "page": 1,
                "excerpt": "Conduct of outsourcing arrangements in conformity with SBP Framework",
            },
            # 2. Verbatim Markdown table excerpt.
            {
                "id": "c2",
                "page": 1,
                "excerpt": "|1.|**Overview**|Legacy guidelines|",
            },
            # 3. Unambiguous prose present in both Markdown and raw text.
            {
                "id": "c3",
                "page": 1,
                "excerpt": "Approval must be obtained from the Board Risk Committee prior to execution.",
            },
            # 4. Non-existent / fabricated excerpt must still be dropped.
            {
                "id": "c4",
                "page": 1,
                "excerpt": "This fabricated clause does not appear anywhere on the page.",
            },
        ],
        chunks,
        "sha-md-test",
        raw_pages={1: raw_page_1},
    )
    by_id = {item["id"]: item for item in validated}
    assert set(by_id) == {"c1", "c2", "c3"}

    def stored(citation):
        return md_page_1[citation["start_character"] : citation["end_character"]]

    def sha(value):
        import hashlib

        return hashlib.sha1(value.encode()).hexdigest()

    # c1 resolves to the exact stored Markdown span (including <br>) and keeps
    # origin='structured_markdown' even though raw pypdf text diverged. The
    # excerpt itself is the span's readable text: it is shown to the auditor,
    # carried into evidence anchors, and searched for in the PDF to highlight.
    c1 = by_id["c1"]
    assert c1["origin"] == "structured_markdown"
    assert "<br>" in stored(c1)
    assert c1["stored_excerpt_hash"] == sha(stored(c1))
    assert c1["excerpt"] == (
        "Conduct of outsourcing arrangements in conformity with SBP Framework"
    )
    assert c1["excerpt_hash"] == sha(c1["excerpt"])
    assert "raw_start_character" not in c1

    # c2 verbatim Markdown table excerpt keeps its exact stored span, and its
    # excerpt loses the table syntax.
    c2 = by_id["c2"]
    assert c2["origin"] == "structured_markdown"
    assert stored(c2) == "|1.|**Overview**|Legacy guidelines|"
    assert c2["excerpt"] == "1. Overview Legacy guidelines"
    assert "raw_start_character" not in c2

    # c3 maps cleanly to both stored Markdown and unambiguous raw pypdf text.
    c3 = by_id["c3"]
    assert c3["origin"] == "structured_markdown"
    assert stored(c3) == c3["excerpt"]
    assert (
        raw_page_1[c3["raw_start_character"] : c3["raw_end_character"]]
        == "Approval must be obtained from the Board Risk Committee prior to execution."
    )

    # attach_raw_text_offsets attaches the exact same raw span without bloating chunks.
    detached = [{k: v for k, v in c3.items() if not k.startswith("raw_")}]
    attached = document_analysis.attach_raw_text_offsets(detached, extracted)
    assert attached[0]["raw_start_character"] == c3["raw_start_character"]
    assert attached[0]["raw_end_character"] == c3["raw_end_character"]



def test_markdown_plain_text_strips_syntax_but_keeps_words():
    plain = document_analysis.markdown_plain_text
    assert plain("## **1. Overview**") == "1. Overview"
    assert plain("|**Role**|Limit|\n|---|---|\n|CFO|50,000<br>PKR|") == (
        "Role Limit CFO 50,000 PKR"
    )
    assert plain("snake_case_name and 5*3 and *emphasis*") == (
        "snake_case_name and 5*3 and emphasis"
    )


def test_search_chunks_follow_outline_sections_and_prepend_heading_path_for_matching_only():
    """Stage H (4.1): chunks follow section boundaries; heading path is matching-only."""
    from app import document_outline

    p1 = (
        "## 4. Procedures\n\n"
        "### 4.1 Cloud Due Diligence\n\n"
        "Initial assessment of vendor resilience.\n\n"
        "## 5. Termination\n\n"
        "Exit plans must define data return within 30 days."
    )
    p2 = (
        "Escrow copies are destroyed after written confirmation.\n\n"
        "## 6. Monitoring\n\n"
        + ("Quarterly KPI review tracks service availability and latency. " * 6)
    )
    extracted = {
        "source_sha1": "src-41",
        "extracted_text_sha1": "txt-41",
        "layout_version": 2,
        "pages": [
            {"page": 1, "text": "raw page 1", "markdown": p1},
            {"page": 2, "text": "raw page 2", "markdown": p2},
        ],
    }
    outline = document_outline.build_outline(extracted, document_id="doc-41")
    chunks = document_search.search_chunks(
        extracted, max_characters=200, overlap=40, outline=outline
    )

    # Bare parent heading "4. Procedures" is coalesced into its child "4.1 Cloud Due Diligence"
    # rather than becoming a tiny standalone chunk, and section 5 stays strictly separate.
    p1_chunks = [c for c in chunks if c["page"] == 1]
    assert len(p1_chunks) == 2
    assert p1_chunks[0]["heading_path"] == ["4. Procedures", "4.1 Cloud Due Diligence"]
    assert p1_chunks[1]["heading_path"] == ["5. Termination"]

    # Stored offsets and text_sha1 resolve to the exact stored Markdown without any heading prefix.
    for chunk in chunks:
        resolved = document_search._resolve(extracted, chunk)
        assert resolved is not None
        page_md = p1 if chunk["page"] == 1 else p2
        assert resolved == page_md[chunk["start_character"] : chunk["end_character"]]
        assert " > " not in resolved

    # Page 2 starts as a continuation of "5. Termination" without repeating the heading in text;
    # the heading path is prepended for matching so "termination" appears in term_frequencies.
    p2_chunks = [c for c in chunks if c["page"] == 2]
    assert p2_chunks[0]["heading_path"] == ["5. Termination"]
    assert "termination" not in document_search._resolve(extracted, p2_chunks[0]).casefold()
    assert p2_chunks[0]["term_frequencies"].get("termination", 0) >= 1

    # Section 6 exceeds max_characters=200 so it splits with overlap strictly inside section 6.
    sec6_chunks = [c for c in p2_chunks if c["heading_path"] == ["6. Monitoring"]]
    assert len(sec6_chunks) >= 2
    sec6_start = p2.index("## 6. Monitoring")
    assert all(c["start_character"] >= sec6_start for c in sec6_chunks)
    assert sec6_chunks[1]["start_character"] < sec6_chunks[0]["end_character"]

    # Fallback outlines (no headings) do not inject synthetic "Page 1" titles into matching.
    plain_extracted = {
        "source_sha1": "src-plain",
        "extracted_text_sha1": "txt-plain",
        "layout_version": 0,
        "pages": [{"page": 1, "text": "Plain prose without any headings at all."}],
    }
    fallback_outline = document_outline.build_outline(plain_extracted, document_id="doc-plain")
    assert fallback_outline["fallback"] is True
    fallback_chunks = document_search.search_chunks(plain_extracted, outline=fallback_outline)
    assert len(fallback_chunks) == 1
    assert fallback_chunks[0]["heading_path"] == []
    assert "page" not in fallback_chunks[0]["term_frequencies"]

    # Uncovered text outside outline sections is still indexed with empty heading_path.
    partial_outline = {
        "fallback": False,
        "sections": [
            {
                "id": "S-0001",
                "title": "5. Termination",
                "level": 2,
                "heading_path": ["5. Termination"],
                "start_page": 1,
                "end_page": 1,
                "start_offset": p1.index("## 5. Termination"),
                "end_offset": len(p1),
            }
        ],
    }
    gap_chunks = document_search.search_chunks(extracted, outline=partial_outline)
    assert any(
        c["page"] == 1
        and c["heading_path"] == []
        and "Initial assessment" in (document_search._resolve(extracted, c) or "")
        for c in gap_chunks
    )
    assert any(c["page"] == 2 and c["heading_path"] == [] for c in gap_chunks)


def test_outline_search_matches_via_heading_path_and_exposes_path_in_assistant_and_context():
    """Stage H (4.1): heading path aids matching, stays out of excerpts, and appears in search_documents."""
    from app import assistant, document_outline

    ws = workspaces.create_workspace("Outline search integration")
    doc = documents.add_document(
        ws,
        "outsourcing-policy.txt",
        b"placeholder",
        category="policy",
    )
    p1_md = (
        "# Outsourcing Policy\n\n"
        "## 7. Approvals\n\n"
        "### 7.1 Material Outsourcing\n\n"
        "All material arrangements require prior governance review."
    )
    p2_md = (
        "Written concurrence from the Risk Committee must be obtained within 15 business days "
        "before signing any contract."
    )
    extracted = documents.extract_document(ws, doc["id"])
    extracted["layout_version"] = 2
    extracted["pages"] = [
        {"page": 1, "text": "raw p1", "markdown": p1_md, "characters": len("raw p1")},
        {"page": 2, "text": "raw p2", "markdown": p2_md, "characters": len("raw p2")},
    ]
    workspaces.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    document_outline.ensure_outline(ws, doc["id"], force=True)

    manifest = document_search.build_index(ws, doc["id"])
    assert manifest["state"] == "ready"
    assert manifest["search_chunker_version"] == document_search.SEARCH_CHUNKER_VERSION
    assert manifest["outline_identity"] == document_outline.outline_identity(extracted)
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"
    assert document_analysis.load_analysis(ws, doc["id"])["status"]["search_index_state"] == "ready"

    # Page 2 does not contain "material", "outsourcing", or "approvals", only its heading path does.
    found = document_search.search(
        ws, "material outsourcing risk committee 15 business days", document_ids=[doc["id"]]
    )
    assert found["results"]
    top = found["results"][0]
    assert top["page"] == 2
    assert top["origin"] == "structured_markdown"
    assert top["heading_path"] == [
        "Outsourcing Policy",
        "7. Approvals",
        "7.1 Material Outsourcing",
    ]
    # Excerpt and offsets remain strictly the stored page text without the heading prefix.
    assert top["excerpt"] == p2_md
    assert p2_md[top["start_character"] : top["end_character"]] == top["excerpt"]
    assert "7.1 Material Outsourcing" not in top["excerpt"]

    # Assistant's search_documents exposes heading_path on each result.
    tool_payload, _ = assistant._Session(ws).search_documents(
        {"query": "material outsourcing risk committee", "document_ids": [doc["id"]]}
    )
    assert tool_payload["results"][0]["heading_path"] == [
        "Outsourcing Policy",
        "7. Approvals",
        "7.1 Material Outsourcing",
    ]
    assert tool_payload["results"][0]["excerpt"] == p2_md

    # document_context search_excerpts preserves [Page N] and includes the heading path.
    ctx = document_context.get_document_context(
        ws,
        doc["id"],
        "search_excerpts",
        query="material outsourcing risk committee",
        record_activity=False,
    )
    assert "[Page 2] Outsourcing Policy > 7. Approvals > 7.1 Material Outsourcing" in ctx["content"]

    # Upgrading layout_version invalidates both manifest_state and authoritative status consistently.
    extracted["layout_version"] = 3
    workspaces.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    assert document_search.manifest_state(ws, doc["id"])["state"] == "stale"
    assert (
        document_analysis.rebuild_status_catalog(ws)["entries"][doc["id"]]["search_index_state"]
        == "stale"
    )
    document_search.build_index(ws, doc["id"])
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"
    assert (
        document_analysis.rebuild_status_catalog(ws)["entries"][doc["id"]]["search_index_state"]
        == "ready"
    )


def test_outline_chunks_use_the_transcript_layer_the_outline_was_built_from():
    """A page whose extracted text is a stray page number reads as its transcript.

    The outline takes such a page's text from its transcript
    (``documents.page_effective_text``), so its section offsets address the
    transcript; search must apply them to that layer, not to the stray text.
    """
    from app import document_outline

    transcript = (
        "## 11. Sign offs\n\n"
        "Approved by the Head of Operations and the Chief Risk Officer."
    )
    extracted = {
        "source_sha1": "src-scan",
        "extracted_text_sha1": "txt-scan",
        "layout_version": 0,
        "pages": [
            {"page": 1, "text": "51", "transcript": {"markdown": transcript}},
        ],
    }
    outline = document_outline.build_outline(extracted, document_id="doc-scan")
    assert outline["fallback"] is False
    payload = document_search._index_payload(extracted, None)
    chunks = document_search.search_chunks(payload, outline=outline)

    signoff = [c for c in chunks if c["heading_path"] == ["11. Sign offs"]]
    assert len(signoff) == 1
    assert signoff[0]["origin"] == "model_transcript"
    assert "Chief Risk Officer" in document_search._resolve(payload, signoff[0])
    # The stray page number stays indexed, outside any section.
    stray = [c for c in chunks if c["origin"] == "extracted_text"]
    assert [document_search._resolve(payload, c) for c in stray] == ["51"]
    assert stray[0]["heading_path"] == []


def test_search_excerpt_of_a_markdown_table_reads_as_text_and_offsets_address_the_markdown():
    """Stage C's rule holds for search: the excerpt reads as the document does."""
    from app import document_outline

    ws = workspaces.create_workspace("Outline search markdown excerpt")
    doc = documents.add_document(ws, "limits.txt", b"placeholder", category="policy")
    page_md = (
        "## 3. Approval limits\n\n"
        "|Role|Limit|\n|---|---|\n|**CFO**|50,000<br>per contract|\n"
    )
    extracted = documents.extract_document(ws, doc["id"])
    extracted["layout_version"] = 2
    extracted["pages"] = [
        {"page": 1, "text": "Role Limit CFO 50,000 per contract", "markdown": page_md},
    ]
    workspaces.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    document_outline.ensure_outline(ws, doc["id"], force=True)
    assert document_search.build_index(ws, doc["id"])["state"] == "ready"

    found = document_search.search(ws, "CFO 50,000 per contract", document_ids=[doc["id"]])
    top = found["results"][0]
    assert top["origin"] == "structured_markdown"
    for syntax in ("|", "**", "<br>", "---"):
        assert syntax not in top["excerpt"]
    assert "CFO 50,000 per contract" in top["excerpt"]
    assert top["citation"]["excerpt"] == top["excerpt"]
    stored = page_md[top["start_character"] : top["end_character"]]
    assert document_analysis.markdown_plain_text(stored) == top["excerpt"]

    # A character budget truncates the stored span, keeping offsets on it.
    small = document_search.search(
        ws, "CFO 50,000 per contract", document_ids=[doc["id"]], max_characters=30
    )["results"][0]
    assert len(small["excerpt"]) <= 30
    assert small["end_character"] - small["start_character"] <= 30
    assert document_analysis.markdown_plain_text(
        page_md[small["start_character"] : small["end_character"]]
    ) == small["excerpt"]


# --------------------------------------------------------------------------- #
# rank fusion (plan step 4.3)
# --------------------------------------------------------------------------- #
def _candidate(name: str, keyword: float, vector: float, *, exact: bool = False, page: int = 1) -> dict:
    return {
        "document_id": name, "page": page, "start_character": 0, "end_character": 10,
        "keyword_score": keyword, "vector_score": vector, "exact_match": exact,
    }


def _order(fused: list[dict]) -> list[str]:
    return [item["document_id"] for item in fused]


@pytest.mark.unit
def test_a_chunk_first_in_both_rankings_stays_first_after_fusion():
    """The evaluation spike reported one falling to fifth; it had fused another list.

    Its "today" rank came from the app, but the keyword list it fused was its
    own BM25 over Docling's chunks, so no chunk was first in both lists it
    fused. Over one candidate set, first in both is the highest fused score
    there is.
    """

    fused = document_search.fuse_rankings([
        _candidate("b", 9.0, 0.6),
        _candidate("top", 12.0, 0.9),
        _candidate("c", 11.0, 0.2),
        _candidate("d", 1.0, 0.8),
    ])

    assert _order(fused)[0] == "top"
    assert (fused[0]["keyword_rank"], fused[0]["vector_rank"]) == (1, 1)


@pytest.mark.unit
def test_fusion_combines_ranks_not_raw_scores():
    """BM25 in the tens no longer drowns a cosine below one."""

    fused = document_search.fuse_rankings([
        _candidate("keyword_only", 40.0, 0.0),
        _candidate("both_second", 30.0, 0.8),
        _candidate("vector_first", 0.0, 0.9),
    ])

    # Second in both (2/62) beats first in one list alone (1/61).
    assert _order(fused)[0] == "both_second"
    assert fused[0]["score"] == pytest.approx(2 / (document_search.RRF_K + 2))
    keyword_only = next(item for item in fused if item["document_id"] == "keyword_only")
    assert keyword_only["vector_rank"] is None


@pytest.mark.unit
def test_the_whole_query_as_written_still_comes_first():
    fused = document_search.fuse_rankings([
        _candidate("both_second", 9.0, 0.8),
        _candidate("verbatim", 10.0, 0.01, exact=True),
        _candidate("both_third", 8.0, 0.7),
    ] + [_candidate(f"filler{index}", 0.0, 0.75 - index / 100) for index in range(30)])

    assert _order(fused)[0] == "verbatim"


@pytest.mark.unit
def test_a_zero_weight_backend_leaves_the_keyword_order():
    """The hashing fallback votes nothing; its cosine admits and breaks ties."""

    fused = document_search.fuse_rankings(
        [
            _candidate("second", 5.0, 0.9),
            _candidate("first", 7.0, 0.1),
            _candidate("a_weak_cosine", 0.0, 0.2),
            _candidate("cosine_only", 0.0, 0.95),
        ],
        vector_weight=0.0,
    )

    assert _order(fused) == ["first", "second", "cosine_only", "a_weak_cosine"]


@pytest.mark.unit
def test_only_the_top_of_each_ranking_votes():
    candidates = [
        _candidate(f"kw{index:03d}", 100.0 - index, 0.0)
        for index in range(document_search.RRF_DEPTH + 5)
    ]
    fused = document_search.fuse_rankings(candidates)

    assert len(fused) == document_search.RRF_DEPTH
    assert all(item["keyword_rank"] <= document_search.RRF_DEPTH for item in fused)


@pytest.mark.unit
def test_fusion_ties_break_by_position_so_results_repeat():
    candidates = [
        _candidate("a", 3.0, 0.0, page=2),
        _candidate("a", 3.0, 0.0, page=1),
    ]
    assert [item["page"] for item in document_search.fuse_rankings(candidates)] == [1, 2]
    assert [item["page"] for item in document_search.fuse_rankings(candidates[::-1])] == [1, 2]


def test_the_backends_declare_their_fusion_weight():
    assert embedding.HashingEmbeddingBackend.rank_fusion_weight == 0.0
    assert embedding.OnnxSentenceEmbeddingBackend.rank_fusion_weight == 1.0
    assert embedding.FastEmbedBackend.rank_fusion_weight == 1.0


# --------------------------------------------------------------------------- #
# choosing the backend
# --------------------------------------------------------------------------- #
@pytest.mark.unit
def test_the_suite_searches_with_the_hashing_backend(monkeypatch):
    monkeypatch.setenv("WORKBENCH_EMBEDDING_BACKEND", "hashing")
    backend, error = embedding._load_bundled()
    assert isinstance(backend, embedding.HashingEmbeddingBackend)
    assert error is None


@pytest.mark.unit
def test_a_missing_model_falls_back_and_says_how_to_install_it(monkeypatch, tmp_path):
    monkeypatch.delenv("WORKBENCH_EMBEDDING_BACKEND", raising=False)
    monkeypatch.setenv("WORKBENCH_EMBEDDING_MODEL_DIR", str(tmp_path / "absent"))
    monkeypatch.setattr(embedding, "_ASSETS_DIR", tmp_path / "no-assets")
    backend, error = embedding._load_bundled()
    assert isinstance(backend, embedding.HashingEmbeddingBackend)
    assert "fetch-embedding-model" in error


@pytest.mark.unit
def test_an_incomplete_model_folder_falls_back_rather_than_failing(monkeypatch, tmp_path):
    folder = tmp_path / "bge"
    folder.mkdir()
    (folder / "model_optimized.onnx").write_bytes(b"not a model")
    monkeypatch.delenv("WORKBENCH_EMBEDDING_BACKEND", raising=False)
    monkeypatch.setenv("WORKBENCH_EMBEDDING_MODEL_DIR", str(folder))
    monkeypatch.setattr(embedding, "_ASSETS_DIR", tmp_path / "no-assets")
    backend, error = embedding._load_bundled()
    assert isinstance(backend, embedding.HashingEmbeddingBackend)
    assert "tokenizer.json" in error


@pytest.mark.unit
def test_a_query_uses_the_backends_query_encoding_where_it_has_one():
    class _Both:
        def encode(self, texts):
            return [[1.0, 0.0] for _ in texts]

        def encode_query(self, text):
            return [0.0, 1.0]

    assert embedding.encode_query(_Both(), "q") == [0.0, 1.0]
    assert embedding.encode_query(embedding.HashingEmbeddingBackend(), "q") == (
        embedding.HashingEmbeddingBackend().encode(["q"])[0]
    )


_INSTALLED_MODEL = embedding.FASTEMBED_MODEL_DIR


@pytest.mark.skipif(
    not all((_INSTALLED_MODEL / name).is_file() for name in embedding.FASTEMBED_MODEL_FILES),
    reason="bge-small-en-v1.5 not installed (manage.py fetch-embedding-model)",
)
def test_the_installed_bge_model_encodes_offline():
    backend = embedding.FastEmbedBackend(_INSTALLED_MODEL)
    passages = backend.encode([
        "Due diligence of each cloud service provider is completed before onboarding.",
        "The canteen menu changes every Friday.",
    ])
    query = embedding.encode_query(backend, "checks before hiring a cloud vendor")

    assert backend.dimension == len(query) == len(passages[0]) == 384
    cosine = [sum(a * b for a, b in zip(query, passage)) for passage in passages]
    assert cosine[0] > cosine[1]
    assert len(backend.model_sha256) == 64


class _ConceptBackend:
    """A stand-in sentence model: vendors and service providers are one concept."""

    model_id = "test-concept-model"
    model_sha256 = "0" * 64
    dimension = 2
    tokenizer_version = "test"
    rank_fusion_weight = 1.0

    def encode(self, texts):
        vectors = []
        for text in texts:
            folded = text.casefold()
            concept = 1.0 if ("vendor" in folded or "service provider" in folded) else 0.0
            vectors.append([concept, 0.2])
        return vectors


def test_a_sentence_model_lifts_a_reworded_match_into_the_results():
    """With a real second opinion the fusion does what 4.3 is for.

    The reworded question shares one word ("checks") with the hiring page and
    none with the due-diligence page; the model knows a vendor is a service
    provider, and rank fusion lets that count.
    """

    ws = workspaces.create_workspace("Rank fusion")
    hiring = documents.add_document(
        ws, "hiring.txt",
        b"Staff onboarding checks are completed by human resources before "
        b"hiring any permanent employee.",
        category="policy",
    )
    diligence = documents.add_document(
        ws, "outsourcing.txt",
        b"Due diligence of each service provider covers financial standing, "
        b"security controls and business continuity.",
        category="policy",
    )
    query = "what checks before hiring a cloud vendor"
    original = embedding.get_backend()
    try:
        embedding.set_backend(_ConceptBackend())
        for doc in (hiring, diligence):
            document_search.build_index(ws, doc["id"])
        found = document_search.search(ws, query, top_k=2)
        embedding.set_backend(None, "keyword only")
        for doc in (hiring, diligence):
            document_search.build_index(ws, doc["id"])
        lexical = document_search.search(ws, query, top_k=2)
    finally:
        embedding.set_backend(original)

    by_document = {item["document_id"]: item for item in found["results"]}
    assert diligence["id"] in by_document
    assert by_document[diligence["id"]]["vector_rank"] == 1
    assert by_document[diligence["id"]]["keyword_rank"] is None
    # Without the model the due-diligence policy is not reached at all.
    assert [item["document_id"] for item in lexical["results"]] == [hiring["id"]]


def test_a_new_embedding_model_reembeds_in_the_background_not_in_the_search(monkeypatch):
    """Changing model stales every index; a search must not wait minutes for it.

    The chunks still address today's text, so the search matches keywords at
    once and queues the re-embedding; only a content change rebuilds inline.
    """

    ws = workspaces.create_workspace("Model change")
    doc = documents.add_document(
        ws, "policy.txt", b"Due diligence of each service provider is documented.", category="policy",
    )
    queued: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        document_search, "enqueue_indexing",
        lambda workspace, ids, reason="": queued.append((list(ids), reason)) or {},
    )
    original = embedding.get_backend()
    try:
        embedding.set_backend(embedding.HashingEmbeddingBackend())
        document_search.build_index(ws, doc["id"])
        embedding.set_backend(_ConceptBackend())

        state = document_search.manifest_state(ws, doc["id"])
        found = document_search.search(ws, "service provider due diligence")

        assert (state["state"], state["stale_reason"]) == ("stale", "embedding_model")
        assert queued == [([doc["id"]], "embedding_model_changed")]
        assert found["vectors_pending"] == [doc["id"]]
        assert found["results"][0]["document_id"] == doc["id"]
        # The old model's vectors are not compared with the new model's query.
        assert found["results"][0]["vector_rank"] is None

        document_search.build_index(ws, doc["id"])
        assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"
        assert document_search.search(ws, "vendor checks")["vectors_pending"] == []
    finally:
        embedding.set_backend(original)


def test_a_content_change_is_not_mistaken_for_a_model_change(monkeypatch):
    ws = workspaces.create_workspace("Content change")
    doc = documents.add_document(ws, "policy.txt", b"Version one of the policy.", category="policy")
    document_search.build_index(ws, doc["id"])
    manifest_path = document_search._manifest_path(ws, doc["id"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["extracted_text_sha1"] = "0" * 40
    manifest["identity"] = "f" * 40
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    state = document_search.manifest_state(ws, doc["id"])
    assert (state["state"], state["stale_reason"]) == ("stale", "content")


def test_section_note_layer_resolves_reworded_query_to_source_span():
    """Stage H (4.2): section notes are indexed as a second layer resolving to cited source spans."""
    ws = workspaces.create_workspace("Section note search")
    doc = documents.add_document(
        ws, "outsourcing-sop.txt", b"placeholder", category="policy"
    )
    page1_md = (
        "# 4. Procedures\n\n"
        "## 4.7.1 Due Diligence\n\n"
        "Prior to onboarding an **external hosting provider**, Information Security "
        "must complete a technical risk evaluation and verify SOC 2 attestation."
    )
    page2_md = (
        "## 4.8 Emergency Carve-Out\n\n"
        "Temporary engagements under thirty days may proceed with Chief Risk Officer sign-off."
    )
    extracted = {
        "schema_version": 2,
        "layout_version": 2,
        "document_id": doc["id"],
        "source_sha1": doc["sha1"],
        "state": "extracted",
        "pages": [
            {
                "page": 1,
                "text": page1_md.replace("**", "").replace("# ", "").replace("## ", ""),
                "markdown": page1_md,
                "headings": [
                    {"text": "4. Procedures", "level": 1},
                    {"text": "4.7.1 Due Diligence", "level": 2},
                ],
                "characters": len(page1_md),
            },
            {
                "page": 2,
                "text": page2_md.replace("## ", ""),
                "markdown": page2_md,
                "headings": [
                    {"text": "4.8 Emergency Carve-Out", "level": 2},
                ],
                "characters": len(page2_md),
            },
        ],
    }
    documents.cache_path(ws, doc["id"]).parent.mkdir(parents=True, exist_ok=True)
    documents.cache_path(ws, doc["id"]).write_text(
        json.dumps(extracted), encoding="utf-8"
    )
    outline = document_outline.ensure_outline(ws, doc["id"], force=True)
    assert outline is not None

    # Before section notes exist, the index builds cleanly with zero note chunks
    # and the reworded query finds nothing in keyword-only / hashing mode.
    manifest_before = document_search.build_index(ws, doc["id"])
    assert manifest_before["section_note_chunk_count"] == 0
    assert "section_notes_sha1" not in manifest_before
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"
    before_hits = document_search.search(
        ws, "checks before hiring a cloud vendor", document_ids=[doc["id"]]
    )
    assert all(hit["origin"] != "section_note" for hit in before_hits["results"])

    # Persist a durable section note whose requirement uses auditor/paraphrase
    # wording anchored to the exact Markdown spans on pages 1 and 2.
    span1 = "Prior to onboarding an **external hosting provider**, Information Security must complete a technical risk evaluation and verify SOC 2 attestation."
    start1 = page1_md.index(span1)
    end1 = start1 + len(span1)
    span2 = "Temporary engagements under thirty days may proceed with Chief Risk Officer sign-off."
    start2 = page2_md.index(span2)
    end2 = start2 + len(span2)
    unit_sha = hashlib.sha1(b"unit-4-7-and-4-8").hexdigest()
    document_analysis.save_section_note(
        ws,
        doc["id"],
        {
            "document_id": doc["id"],
            "source_sha1": doc["sha1"],
            "chunk_id": "AC-0001",
            "unit_text_sha": unit_sha,
            "cache_key": "a" * 64,
            "worker_id": "documents.analysis_chunk",
            "pages": [1, 2],
            "heading_path": [],
            "purpose": "Defines pre-engagement controls for cloud vendors [ac01-c1].",
            "requirements": [
                {
                    "actor": "Information Security",
                    "action": "Complete mandatory due diligence checks before hiring a cloud vendor",
                    "timing_or_frequency": "Prior to onboarding",
                    "threshold": "All external hosting providers",
                    "evidence_expected": "Technical risk evaluation and SOC 2 report",
                    "citation_ids": ["ac01-c1"],
                    "citation_id": "ac01-c1",
                }
            ],
            "exceptions": [
                {
                    "condition": "Short-term urgent vendor engagement under 30 days",
                    "approval_or_handling": "Requires CRO waiver approval",
                    "citation_ids": ["ac01-c2"],
                    "citation_id": "ac01-c2",
                }
            ],
            "notes": "- Verify cloud vendor screening records before contract signature [ac01-c1].",
            "citations": [
                {
                    "id": "ac01-c1",
                    "page": 1,
                    "excerpt": document_analysis.markdown_plain_text(span1),
                    "excerpt_hash": hashlib.sha1(
                        document_analysis.markdown_plain_text(span1).encode()
                    ).hexdigest(),
                    "stored_excerpt_hash": hashlib.sha1(span1.encode()).hexdigest(),
                    "start_character": start1,
                    "end_character": end1,
                    "origin": "structured_markdown",
                    "source_sha1": doc["sha1"],
                },
                {
                    "id": "ac01-c2",
                    "page": 2,
                    "excerpt": span2,
                    "excerpt_hash": hashlib.sha1(span2.encode()).hexdigest(),
                    "stored_excerpt_hash": hashlib.sha1(span2.encode()).hexdigest(),
                    "start_character": start2,
                    "end_character": end2,
                    "origin": "structured_markdown",
                    "source_sha1": doc["sha1"],
                },
            ],
        },
    )

    # Adding section notes stales both manifest_state and authoritative status.
    stale_state = document_search.manifest_state(ws, doc["id"])
    assert (stale_state["state"], stale_state["stale_reason"]) == ("stale", "content")
    assert (
        document_analysis.rebuild_status_catalog(ws)["entries"][doc["id"]][
            "search_index_state"
        ]
        == "stale"
    )

    # Searching rebuilds inline and resolves the reworded query to SOP 4.7.1's
    # exact source span with its outline heading path.
    found = document_search.search(
        ws, "checks before hiring a cloud vendor", document_ids=[doc["id"]]
    )
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"
    assert (
        document_analysis.rebuild_status_catalog(ws)["entries"][doc["id"]][
            "search_index_state"
        ]
        == "ready"
    )
    assert found["results"]
    top = found["results"][0]
    assert top["origin"] == "section_note"
    assert top["source_origin"] == "structured_markdown"
    assert top["page"] == 1
    assert top["start_character"] == start1
    assert top["end_character"] == end1
    assert top["heading_path"] == ["4. Procedures", "4.7.1 Due Diligence"]
    assert top["note_citation_id"] == "ac01-c1"
    assert "[ac01-c1]" not in top["note_text"]
    assert "**" not in top["excerpt"]
    assert "external hosting provider" in top["excerpt"]
    assert "SOC 2 attestation" in top["excerpt"]
    assert top["citation"]["page"] == 1

    # Exception entry on page 2 is also searchable and resolves to page 2.
    waiver = document_search.search(
        ws, "CRO waiver urgent vendor engagement", document_ids=[doc["id"]]
    )
    assert waiver["results"][0]["origin"] == "section_note"
    assert waiver["results"][0]["page"] == 2
    assert waiver["results"][0]["note_kind"] == "exception"
    assert waiver["results"][0]["heading_path"] == [
        "4. Procedures",
        "4.8 Emergency Carve-Out",
    ]
    assert "Chief Risk Officer sign-off" in waiver["results"][0]["excerpt"]

    # Assistant search_documents and document_context expose the resolved span.
    tool_payload, _ = assistant._Session(ws).search_documents(
        {"query": "checks before hiring a cloud vendor", "document_ids": [doc["id"]]}
    )
    assert tool_payload["results"][0]["origin"] == "section_note"
    assert tool_payload["results"][0]["heading_path"] == [
        "4. Procedures",
        "4.7.1 Due Diligence",
    ]
    assert tool_payload["results"][0]["note_text"]
    ctx = document_context.get_document_context(
        ws,
        doc["id"],
        "search_excerpts",
        query="checks before hiring a cloud vendor",
        record_activity=False,
    )
    assert ctx["outcome"] == "supplied"
    assert "external hosting provider" in ctx["content"]


def test_section_note_layer_deduplicates_overlapping_spans_and_keeps_literal_order():
    """Overlapping source and section-note hits share one slot without duplicating the span."""
    ws = workspaces.create_workspace("Section note dedup")
    source_text = (
        "BPRD Circular No. 01 of 2023 requires quarterly vendor oversight reports "
        "submitted to the Board Risk Committee."
    )
    doc = documents.add_document(ws, "circular.txt", source_text.encode(), category="regulation")
    documents.extract_document(ws, doc["id"])
    document_analysis.save_section_note(
        ws,
        doc["id"],
        {
            "document_id": doc["id"],
            "source_sha1": doc["sha1"],
            "chunk_id": "AC-0001",
            "unit_text_sha": hashlib.sha1(b"circular-unit-1").hexdigest(),
            "cache_key": "b" * 64,
            "worker_id": "documents.analysis_chunk",
            "pages": [1],
            "requirements": [
                {
                    "actor": "Risk Management",
                    "action": "Submit BPRD Circular No. 01 of 2023 quarterly vendor oversight reports",
                    "citation_ids": ["ac01-c1"],
                    "citation_id": "ac01-c1",
                }
            ],
            "notes": "",
            "citations": [
                {
                    "id": "ac01-c1",
                    "page": 1,
                    "excerpt": source_text,
                    "excerpt_hash": hashlib.sha1(source_text.encode()).hexdigest(),
                    "start_character": 0,
                    "end_character": len(source_text),
                    "source_sha1": doc["sha1"],
                }
            ],
        },
    )
    document_search.build_index(ws, doc["id"])

    found = document_search.search(
        ws, "BPRD Circular No. 01 of 2023", document_ids=[doc["id"]], top_k=6
    )
    # Exactly one hit for this overlapping page-1 span, preferring the verbatim source chunk.
    assert len(found["results"]) == 1
    assert found["results"][0]["origin"] == "extracted_text"
    assert found["results"][0]["exact_match"] is True


def test_section_note_layer_preserves_transcript_provenance_and_drops_ungrounded():
    """Transcript-backed section notes stay unconfirmed; unresolvable citations are never indexed."""
    ws = workspaces.create_workspace("Section note transcript provenance")
    doc = documents.add_document(ws, "scan.txt", b"x", category="policy")
    transcript_text = "All wire transfers over USD 100,000 require dual executive authorization."
    extracted = {
        "schema_version": 2,
        "document_id": doc["id"],
        "source_sha1": doc["sha1"],
        "state": "extracted",
        "pages": [
            {
                "page": 1,
                "text": "",
                "characters": 0,
                "image_only": True,
                "transcript": {
                    "markdown": transcript_text,
                    "model": "vision-test",
                    "blank": False,
                },
            }
        ],
    }
    documents.cache_path(ws, doc["id"]).parent.mkdir(parents=True, exist_ok=True)
    documents.cache_path(ws, doc["id"]).write_text(
        json.dumps(extracted), encoding="utf-8"
    )
    document_analysis.save_section_note(
        ws,
        doc["id"],
        {
            "document_id": doc["id"],
            "source_sha1": doc["sha1"],
            "chunk_id": "AC-0001",
            "unit_text_sha": hashlib.sha1(b"scan-unit-1").hexdigest(),
            "cache_key": "c" * 64,
            "worker_id": "documents.analysis_chunk",
            "pages": [1],
            "requirements": [
                {
                    "actor": "Treasury",
                    "action": "Enforce two-person payment release signoff on high-value remittances",
                    "citation_ids": ["ac01-c1"],
                    "citation_id": "ac01-c1",
                },
                {
                    "actor": "Treasury",
                    "action": "Phantom rule pointing to missing text that must never be indexed",
                    "citation_ids": ["ac01-missing"],
                    "citation_id": "ac01-missing",
                },
            ],
            "citations": [
                {
                    "id": "ac01-c1",
                    "page": 1,
                    "excerpt": transcript_text,
                    "excerpt_hash": hashlib.sha1(transcript_text.encode()).hexdigest(),
                    "start_character": 0,
                    "end_character": len(transcript_text),
                    "evidence_kind": "model_generated_transcription",
                    "auditor_confirmed": False,
                    "source_sha1": doc["sha1"],
                },
                {
                    "id": "ac01-missing",
                    "page": 1,
                    "excerpt": "This clause does not exist on the page.",
                    "source_sha1": doc["sha1"],
                },
            ],
        },
    )
    manifest = document_search.build_index(ws, doc["id"])
    assert manifest["section_note_chunk_count"] == 1

    hit = document_search.search(
        ws, "two-person payment release signoff high-value remittances", document_ids=[doc["id"]]
    )["results"][0]
    assert hit["origin"] == "section_note"
    assert hit["source_origin"] == "model_transcript"
    assert hit["evidence_kind"] == "model_generated_transcription"
    assert hit["auditor_confirmed"] is False
    assert hit["citation"]["evidence_kind"] == "model_generated_transcription"
    assert hit["citation"]["auditor_confirmed"] is False

    phantom = document_search.search(
        ws, "Phantom rule pointing to missing text", document_ids=[doc["id"]]
    )["results"]
    assert all("Phantom rule" not in str(item.get("note_text") or "") for item in phantom)


def test_section_note_index_invalidates_on_update_and_prune():
    """Updating or pruning durable section notes invalidates the index and removes stale notes."""
    ws = workspaces.create_workspace("Section note lifecycle")
    source_text = "Quarterly vendor access reviews must be documented and retained for five years."
    doc = documents.add_document(ws, "policy.txt", source_text.encode(), category="policy")
    documents.extract_document(ws, doc["id"])
    unit_sha = hashlib.sha1(b"lifecycle-unit-1").hexdigest()
    base_note = {
        "document_id": doc["id"],
        "source_sha1": doc["sha1"],
        "chunk_id": "AC-0001",
        "unit_text_sha": unit_sha,
        "cache_key": "d" * 64,
        "worker_id": "documents.analysis_chunk",
        "pages": [1],
        "requirements": [
            {
                "actor": "IT Security",
                "action": "Audit third-party credentials every quarter",
                "citation_ids": ["ac01-c1"],
                "citation_id": "ac01-c1",
            }
        ],
        "citations": [
            {
                "id": "ac01-c1",
                "page": 1,
                "excerpt": source_text,
                "excerpt_hash": hashlib.sha1(source_text.encode()).hexdigest(),
                "start_character": 0,
                "end_character": len(source_text),
                "source_sha1": doc["sha1"],
            }
        ],
    }
    document_analysis.save_section_note(ws, doc["id"], base_note)
    m1 = document_search.build_index(ws, doc["id"])
    assert m1["section_note_chunk_count"] == 1
    assert m1.get("section_notes_sha1")

    # Updating a note requirement stales the index; rebuilding picks up the new wording.
    updated_note = {
        **base_note,
        "requirements": [
            {
                "actor": "IT Security",
                "action": "Revalidate external supplier logins each quarter",
                "citation_ids": ["ac01-c1"],
                "citation_id": "ac01-c1",
            }
        ],
    }
    document_analysis.save_section_note(ws, doc["id"], updated_note)
    assert document_search.manifest_state(ws, doc["id"])["state"] == "stale"
    assert document_search.search(
        ws, "external supplier logins", document_ids=[doc["id"]]
    )["results"][0]["origin"] == "section_note"
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"

    # Pruning all notes stales the index; rebuilding drops the note layer cleanly.
    removed = document_analysis.prune_section_notes(ws, doc["id"], keep_unit_shas=[])
    assert removed == 1
    assert document_search.manifest_state(ws, doc["id"])["state"] == "stale"
    m2 = document_search.build_index(ws, doc["id"])
    assert m2["section_note_chunk_count"] == 0
    assert "section_notes_sha1" not in m2
    assert document_search.manifest_state(ws, doc["id"])["state"] == "ready"


def test_a_note_from_an_earlier_version_is_not_indexed_until_confirmed():
    """A replacement keeps the previous version's notes for reuse, but search
    states what the document says now: a note joins the index only once an
    analysis has confirmed it against the current version."""
    ws = workspaces.create_workspace("Section note version")
    source_text = "Quarterly vendor access reviews must be documented and retained for five years."
    doc = documents.add_document(ws, "policy.txt", source_text.encode(), category="policy")
    documents.extract_document(ws, doc["id"])
    note = {
        "document_id": doc["id"],
        "source_sha1": "sha-of-the-previous-version",
        "chunk_id": "AC-0001",
        "unit_text_sha": hashlib.sha1(b"version-unit-1").hexdigest(),
        "cache_key": "e" * 64,
        "worker_id": "documents.analysis_chunk",
        "pages": [1],
        "requirements": [
            {
                "actor": "IT Security",
                "action": "Revalidate external supplier logins each quarter",
                "citation_ids": ["ac01-c1"],
                "citation_id": "ac01-c1",
            }
        ],
        "citations": [
            {
                "id": "ac01-c1",
                "page": 1,
                "excerpt": source_text,
                "excerpt_hash": hashlib.sha1(source_text.encode()).hexdigest(),
                "start_character": 0,
                "end_character": len(source_text),
            }
        ],
    }
    document_analysis.save_section_note(ws, doc["id"], note)
    assert document_analysis.current_section_notes(ws, doc["id"]) == []
    assert document_analysis.section_notes_index_sha(ws, doc["id"]) == ""
    assert document_search.build_index(ws, doc["id"])["section_note_chunk_count"] == 0

    document_analysis.save_section_note(ws, doc["id"], {**note, "source_sha1": doc["sha1"]})
    assert document_search.manifest_state(ws, doc["id"])["state"] == "stale"
    assert document_search.build_index(ws, doc["id"])["section_note_chunk_count"] == 1
