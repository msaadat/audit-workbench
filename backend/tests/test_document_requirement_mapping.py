"""Phase 5 (Stage I): regulation -> policy -> procedure requirement mapping."""

from __future__ import annotations

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from app import (
    document_analysis,
    document_outline,
    document_requirements,
    document_search,
    documents,
    llm,
    workspaces,
)
from app.agent import runner
from app.agent.capabilities import AUDIT_REGISTRY, DOCUMENTS_REGISTRY
from app.agent.context import ContextResolver, PRESETS, rcm_scope
from app.agent.workers import WORKERS, WorkerRequest, WorkerResponseValidationError
from app.agent.workers.documents import (
    REQUIREMENT_MAPPING_WORKER_ID,
    validate_requirement_mapping_proposal,
)
from app.agent.workflows import documents as documents_workflow
from app.main import create_app
from conftest import FakeAgentLLM, wait_run


def _save_note(
    ws: workspaces.Workspace,
    doc: dict,
    *,
    unit_label: bytes,
    requirements: list[dict],
    citations: list[dict],
    heading_path: list[str] | None = None,
) -> dict:
    return document_analysis.save_section_note(
        ws,
        doc["id"],
        {
            "document_id": doc["id"],
            "source_sha1": doc["sha1"],
            "chunk_id": "AC-0001",
            "unit_text_sha": hashlib.sha1(unit_label).hexdigest(),
            "cache_key": "a" * 64,
            "worker_id": "documents.analysis_chunk",
            "pages": sorted({int(c["page"]) for c in citations}) or [1],
            "heading_path": heading_path or [],
            "purpose": "Regulatory obligations.",
            "requirements": requirements,
            "notes": "",
            "citations": citations,
        },
    )


def _seed_regulation_and_targets():
    ws = workspaces.create_workspace("Phase 5 Requirement Mapping")
    reg_text = (
        "1. Governance\n"
        "The Board of Directors must approve the Outsourcing Policy annually.\n\n"
        "2. Vendor Due Diligence\n"
        "Prior to onboarding a cloud service provider, Information Security must "
        "perform a technical risk evaluation and verify SOC 2 attestation.\n\n"
        "3. Exit Testing\n"
        "Exit plans for critical cloud providers must be tested at least once every two years."
    )
    pol_text = (
        "Outsourcing Policy\n"
        "Section 3.1 Governance: The Board of Directors reviews and approves "
        "this Outsourcing Policy every year.\n\n"
        "Section 8.1 Due Diligence: All cloud service providers undergo security "
        "due diligence prior to engagement."
    )
    sop_text = (
        "Outsourcing SOP\n"
        "4.7.1 Due Diligence of Cloud Service Provider: Information Security "
        "completes a technical risk evaluation and verifies SOC 2 attestation "
        "before onboarding any cloud hosting provider."
    )
    reg = documents.add_document(ws, "sbp-c6.txt", reg_text.encode(), category="regulation")
    pol = documents.add_document(ws, "outsourcing-policy.txt", pol_text.encode(), category="policy")
    sop = documents.add_document(ws, "outsourcing-sop.txt", sop_text.encode(), category="policy")
    for doc in (reg, pol, sop):
        documents.extract_document(ws, doc["id"])
        document_outline.ensure_outline(ws, doc["id"], force=True)

    c1_ex = "The Board of Directors must approve the Outsourcing Policy annually."
    c2_ex = (
        "Prior to onboarding a cloud service provider, Information Security must "
        "perform a technical risk evaluation and verify SOC 2 attestation."
    )
    c3_ex = "Exit plans for critical cloud providers must be tested at least once every two years."

    _save_note(
        ws,
        reg,
        unit_label=b"reg-unit-1",
        heading_path=["Framework for Outsourcing Risk Management"],
        requirements=[
            {
                "actor": "Board of Directors",
                "action": "Approve the Outsourcing Policy annually",
                "timing_or_frequency": "Annually",
                "threshold": "",
                "evidence_expected": "Board approval minutes",
                "citation_ids": ["ac01-c1"],
                "citation_id": "ac01-c1",
            },
            {
                "actor": "Information Security",
                "action": "Perform technical risk evaluation and verify SOC 2 attestation before onboarding a cloud service provider",
                "timing_or_frequency": "Prior to onboarding",
                "threshold": "All cloud service providers",
                "evidence_expected": "Technical risk evaluation and SOC 2 report",
                "citation_ids": ["ac01-c2"],
                "citation_id": "ac01-c2",
            },
            {
                "actor": "Business Continuity",
                "action": "Test exit plans for critical cloud providers every two years",
                "timing_or_frequency": "Biennially",
                "threshold": "Critical cloud providers",
                "evidence_expected": "Exit plan test report",
                "citation_ids": ["ac01-c3"],
                "citation_id": "ac01-c3",
            },
        ],
        citations=[
            {
                "id": "ac01-c1",
                "page": 1,
                "excerpt": c1_ex,
                "excerpt_hash": hashlib.sha1(c1_ex.encode()).hexdigest(),
                "start_character": reg_text.index(c1_ex),
                "end_character": reg_text.index(c1_ex) + len(c1_ex),
                "source_sha1": reg["sha1"],
            },
            {
                "id": "ac01-c2",
                "page": 1,
                "excerpt": c2_ex,
                "excerpt_hash": hashlib.sha1(c2_ex.encode()).hexdigest(),
                "start_character": reg_text.index(c2_ex),
                "end_character": reg_text.index(c2_ex) + len(c2_ex),
                "source_sha1": reg["sha1"],
            },
            {
                "id": "ac01-c3",
                "page": 1,
                "excerpt": c3_ex,
                "excerpt_hash": hashlib.sha1(c3_ex.encode()).hexdigest(),
                "start_character": reg_text.index(c3_ex),
                "end_character": reg_text.index(c3_ex) + len(c3_ex),
                "source_sha1": reg["sha1"],
            },
        ],
    )
    # Give the policy and SOP section notes too so section_note search layer is active.
    _save_note(
        ws,
        pol,
        unit_label=b"pol-unit-1",
        requirements=[
            {
                "actor": "Board of Directors",
                "action": "Review and approve Outsourcing Policy annually",
                "citation_ids": ["ac01-p1"],
                "citation_id": "ac01-p1",
            }
        ],
        citations=[
            {
                "id": "ac01-p1",
                "page": 1,
                "excerpt": "The Board of Directors reviews and approves this Outsourcing Policy every year.",
                "source_sha1": pol["sha1"],
            }
        ],
    )
    _save_note(
        ws,
        sop,
        unit_label=b"sop-unit-1",
        requirements=[
            {
                "actor": "Information Security",
                "action": "Complete technical risk evaluation and verify SOC 2 attestation before onboarding cloud providers",
                "citation_ids": ["ac01-s1"],
                "citation_id": "ac01-s1",
            }
        ],
        citations=[
            {
                "id": "ac01-s1",
                "page": 1,
                "excerpt": "Information Security completes a technical risk evaluation and verifies SOC 2 attestation before onboarding any cloud hosting provider.",
                "source_sha1": sop["sha1"],
            }
        ],
    )
    return ws, reg, pol, sop


def test_requirements_mapped_is_a_requested_capability_off_every_template():
    assert "documents.requirements_mapped" in documents_workflow.DEPENDENCIES
    assert "documents.requirements_mapped" not in documents_workflow.AUDIT_CAPABILITY_IDS
    assert "documents.requirements_mapped" not in documents_workflow.FULL_DOCUMENT_OUTCOMES
    for outcomes in documents_workflow.TEMPLATE_OUTCOMES.values():
        assert "documents.requirements_mapped" not in outcomes
    assert DOCUMENTS_REGISTRY.get("documents.requirements_mapped").barrier == "all_settled_parallel"
    assert "documents.requirements_mapped" not in {c.id for c in AUDIT_REGISTRY.all()}


def test_requirement_extraction_and_per_target_retrieval():
    ws, reg, pol, sop = _seed_regulation_and_targets()
    reqs = document_requirements.requirements_from_section_notes(ws, reg["id"])
    assert len(reqs) == 3
    assert [r["requirement_index"] for r in reqs] == [1, 2, 3]
    assert all(r["requirement_key"] and r["source_citations"] for r in reqs)

    # Retrieval searches each target document independently so both Policy and SOP
    # can contribute candidate clauses for the cloud due diligence requirement.
    candidates = document_requirements.retrieve_candidates_for_requirement(
        ws, reqs[1], [pol["id"], sop["id"]]
    )
    doc_ids = {c["document_id"] for c in candidates}
    assert pol["id"] in doc_ids
    assert sop["id"] in doc_ids
    assert [c["candidate_id"] for c in candidates] == [
        f"T{i}" for i in range(1, len(candidates) + 1)
    ]


def test_requirement_mapping_worker_validation_enforces_grounded_citations():
    ws, reg, pol, sop = _seed_regulation_and_targets()
    reqs = document_requirements.requirements_from_section_notes(ws, reg["id"])
    candidates = document_requirements.retrieve_candidates_for_requirement(
        ws, reqs[1], [pol["id"], sop["id"]]
    )
    from app.agent.context import document_requirement_mapping_scope

    scope = document_requirement_mapping_scope(
        ws,
        reg["id"],
        reqs[1],
        [
            {"document_id": pol["id"], "title": pol["title"], "category": "policy"},
            {"document_id": sop["id"], "title": sop["title"], "category": "policy"},
        ],
        candidates,
    )
    _manifest, bundle = ContextResolver().resolve(
        PRESETS.get("documents.requirement_mapping").spec,
        DOCUMENTS_REGISTRY.get("documents.requirements_mapped"),
        {"id": "u1", "kind": "document_requirement_mapping"},
        scope,
    )
    worker_req = WorkerRequest(
        worker_id=REQUIREMENT_MAPPING_WORKER_ID,
        capability_id="documents.requirements_mapped",
        unit_id="u1",
        context=bundle,
    )

    # Reject hallucinated candidate ID.
    with pytest.raises(WorkerResponseValidationError, match="unknown candidate"):
        validate_requirement_mapping_proposal(
            {
                "verdict": "covered",
                "rationale": "Covered by T99.",
                "gap": "",
                "cited_candidate_ids": ["T99"],
                "target_coverage": [],
            },
            worker_req,
        )

    # Reject 'covered' with zero cited candidates.
    with pytest.raises(WorkerResponseValidationError, match="requires at least one"):
        validate_requirement_mapping_proposal(
            {
                "verdict": "covered",
                "rationale": "Covered.",
                "gap": "",
                "cited_candidate_ids": [],
                "target_coverage": [],
            },
            worker_req,
        )

    # Valid partly_covered response populates target_coverage for every target doc.
    first_cid = candidates[0]["candidate_id"]
    validated = validate_requirement_mapping_proposal(
        {
            "verdict": "partly_covered",
            "rationale": f"Addressed in {first_cid}.",
            "gap": "Missing detailed attestation timing.",
            "cited_candidate_ids": [first_cid],
            "target_coverage": [],
        },
        worker_req,
    )
    assert validated["verdict"] == "partly_covered"
    assert validated["cited_candidate_ids"] == [first_cid]
    assert {item["document_id"] for item in validated["target_coverage"]} == {
        pol["id"],
        sop["id"],
    }


def test_end_to_end_requirement_mapping_reuse_rcm_feed_and_api(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    ws = workspaces.create_workspace("Phase 5 End-to-End")
    reg_text = (
        "1. Governance\n"
        "The Board of Directors must approve the Outsourcing Policy annually.\n\n"
        "2. Vendor Due Diligence\n"
        "Prior to onboarding a cloud service provider, Information Security must "
        "perform a technical risk evaluation and verify SOC 2 attestation.\n\n"
        "3. Exit Testing\n"
        "Exit plans for critical cloud providers must be tested at least once every two years."
    )
    pol_text = (
        "Outsourcing Policy\n"
        "Section 3.1 Governance: The Board of Directors reviews and approves "
        "this Outsourcing Policy every year.\n\n"
        "Section 8.1 Due Diligence: All cloud service providers undergo security "
        "due diligence prior to engagement."
    )
    sop_text = (
        "Outsourcing SOP\n"
        "4.7.1 Due Diligence of Cloud Service Provider: Information Security "
        "completes a technical risk evaluation and verifies SOC 2 attestation "
        "before onboarding any cloud hosting provider."
    )
    reg = documents.add_document(ws, "sbp-c6.txt", reg_text.encode(), category="regulation")
    pol = documents.add_document(ws, "outsourcing-policy.txt", pol_text.encode(), category="policy")
    sop = documents.add_document(ws, "outsourcing-sop.txt", sop_text.encode(), category="policy")

    def _chunk_reply(user_text: str) -> dict:
        if "Exit plans for critical cloud providers" in user_text:
            return {
                "purpose": "Sets governance, cloud due diligence, and exit testing rules [c1] [c2] [c3].",
                "requirements": [
                    {
                        "actor": "Board of Directors",
                        "action": "Approve the Outsourcing Policy annually",
                        "timing_or_frequency": "Annually",
                        "threshold": "",
                        "evidence_expected": "Board approval minutes",
                        "citation_ids": ["c1"],
                    },
                    {
                        "actor": "Information Security",
                        "action": "Perform technical risk evaluation and verify SOC 2 attestation before onboarding a cloud service provider",
                        "timing_or_frequency": "Prior to onboarding",
                        "threshold": "All cloud service providers",
                        "evidence_expected": "Technical risk evaluation and SOC 2 report",
                        "citation_ids": ["c2"],
                    },
                    {
                        "actor": "Business Continuity",
                        "action": "Test exit plans for critical cloud providers every two years",
                        "timing_or_frequency": "Biennially",
                        "threshold": "Critical cloud providers",
                        "evidence_expected": "Exit plan test report",
                        "citation_ids": ["c3"],
                    },
                ],
                "notes": "Regulatory baseline obligations [c1].",
                "citations": [
                    {
                        "id": "c1",
                        "page": 1,
                        "excerpt": "The Board of Directors must approve the Outsourcing Policy annually.",
                    },
                    {
                        "id": "c2",
                        "page": 1,
                        "excerpt": "Prior to onboarding a cloud service provider, Information Security must perform a technical risk evaluation and verify SOC 2 attestation.",
                    },
                    {
                        "id": "c3",
                        "page": 1,
                        "excerpt": "Exit plans for critical cloud providers must be tested at least once every two years.",
                    },
                ],
            }
        if "Section 3.1 Governance" in user_text:
            return {
                "purpose": "Defines outsourcing governance and due diligence [c1].",
                "requirements": [
                    {
                        "actor": "Board of Directors",
                        "action": "Review and approve Outsourcing Policy annually",
                        "citation_ids": ["c1"],
                    }
                ],
                "notes": "Policy baseline [c1].",
                "citations": [
                    {
                        "id": "c1",
                        "page": 1,
                        "excerpt": "The Board of Directors reviews and approves this Outsourcing Policy every year.",
                    }
                ],
            }
        return {
            "purpose": "Operationalizes cloud vendor due diligence [c1].",
            "requirements": [
                {
                    "actor": "Information Security",
                    "action": "Complete technical risk evaluation and verify SOC 2 attestation before onboarding cloud providers",
                    "citation_ids": ["c1"],
                }
            ],
            "notes": "SOP procedure [c1].",
            "citations": [
                {
                    "id": "c1",
                    "page": 1,
                    "excerpt": "Information Security completes a technical risk evaluation and verifies SOC 2 attestation before onboarding any cloud hosting provider.",
                }
            ],
        }

    def _mapping_reply(user_text: str) -> dict:
        if "Test exit plans" in user_text:
            return {
                "verdict": "not_found",
                "rationale": "Neither the policy nor SOP states biennial exit plan testing.",
                "gap": "No requirement for testing cloud provider exit plans every two years.",
                "cited_candidate_ids": [],
                "target_coverage": [],
            }
        if "Approve the Outsourcing Policy annually" in user_text:
            return {
                "verdict": "covered",
                "rationale": "Policy states annual Board approval [T1].",
                "gap": "",
                "cited_candidate_ids": ["T1"],
                "target_coverage": [
                    {
                        "document_id": pol["id"],
                        "status": "covered",
                        "summary": "Board approves policy annually.",
                        "cited_candidate_ids": ["T1"],
                    }
                ],
            }
        return {
            "verdict": "covered",
            "rationale": "Both policy and SOP require technical risk evaluation and SOC 2 verification [T1].",
            "gap": "",
            "cited_candidate_ids": ["T1"],
            "target_coverage": [],
        }

    fake = FakeAgentLLM(
        {
            "agent:document_requirement_mapping": _mapping_reply,
            "agent:document_category": lambda _u: {
                "category": "policy",
                "confidence": "high",
                "rationale": "Policy document.",
            },
            "agent:document_analysis_map": _chunk_reply,
        }
    )
    monkeypatch.setattr(llm, "chat", fake)

    # First run maps all 3 requirements in parallel and persists Documents/.requirements/<basis>.json.
    run1 = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Map SBP requirements against Policy and SOP.",
                "requested_outcomes": ["documents.requirements_mapped"],
                "target_refs": [f"document:{reg['id']}", f"document:{pol['id']}", f"document:{sop['id']}"],
            },
            context={
                "source_document_id": reg["id"],
                "target_document_ids": [pol["id"], sop["id"]],
            },
        )["id"],
    )
    assert run1["status"] == "completed", run1.get("error")
    map_calls_first = [
        call for call in fake.calls if call["tag"] == "agent:document_requirement_mapping"
    ]
    assert len(map_calls_first) == 3

    loaded_ws = workspaces.load_workspace(ws.id)
    mappings = document_requirements.list_mappings(loaded_ws, include_rows=True)
    assert len(mappings) == 1
    summary = mappings[0]
    assert summary["current"] is True
    assert summary["complete"] is True
    assert summary["total_requirements"] == 3
    assert summary["counts"] == {"covered": 2, "partly_covered": 0, "not_found": 1}
    # A native file: a row in the workspace database, its verdicts at a
    # readable path named for the source and its targets.
    assert summary["path"].startswith("Files/Requirement mappings/")
    stored = json.loads((loaded_ws.root / summary["path"]).read_text())
    assert len(stored) == 3 and {row["verdict"] for row in stored.values()} == {"covered", "not_found"}
    assert not (loaded_ws.root / "Documents" / ".requirements").exists()

    # Second run against unchanged documents makes ZERO requirement-mapping calls!
    run2 = wait_run(
        loaded_ws,
        runner.start_command_run(
            loaded_ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Map SBP requirements against Policy and SOP.",
                "requested_outcomes": ["documents.requirements_mapped"],
                "target_refs": [f"document:{reg['id']}", f"document:{pol['id']}", f"document:{sop['id']}"],
            },
            context={
                "source_document_id": reg["id"],
                "target_document_ids": [pol["id"], sop["id"]],
            },
        )["id"],
    )
    assert run2["status"] == "completed"
    map_calls_after = [
        call for call in fake.calls if call["tag"] == "agent:document_requirement_mapping"
    ]
    assert len(map_calls_after) == 3

    # RCM scope receives the current requirement mapping with gaps prioritized first!
    scope_for_rcm = rcm_scope(loaded_ws)
    req_candidates = scope_for_rcm.candidates["requirement_mappings"]
    assert len(req_candidates) == 1
    rcm_payload = req_candidates[0].source
    assert rcm_payload["requirements"][0]["verdict"] == "not_found"
    assert rcm_payload["source_document_id"] == reg["id"]

    # HTTP API lists, fetches, and deletes the durable mapping cleanly.
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"
    listed = client.get(f"{base}/documents/requirement-mappings")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["basis"] == summary["basis"]
    assert len(listed.json()["items"][0]["rows"]) == 3

    detail = client.get(f"{base}/documents/requirement-mappings/{summary['basis']}")
    assert detail.status_code == 200
    assert detail.json()["counts"]["not_found"] == 1

    # Replacing a target document marks the stored mapping stale and excludes it from RCM.
    documents.replace_document(
        workspaces.load_workspace(ws.id),
        sop["id"],
        "outsourcing-sop.txt",
        b"Updated SOP text without old clauses.",
    )
    stale_ws = workspaces.load_workspace(ws.id)
    stale_items = document_requirements.list_mappings(stale_ws, include_rows=False)
    assert stale_items[0]["current"] is False
    assert rcm_scope(stale_ws).candidates["requirement_mappings"] == ()

    # Deleting the mapping via API works.
    deleted = client.delete(f"{base}/documents/requirement-mappings/{summary['basis']}")
    assert deleted.status_code == 200
    assert document_requirements.list_mappings(workspaces.load_workspace(ws.id)) == []


def test_a_requirement_whose_key_carries_a_suffix_is_found_from_its_unit():
    """Duplicate wording in one unit gets the key ``<hash>_2``, which the unit
    id slugifies to ``<hash>-2``; the binder's lookup must still find it rather
    than skip the requirement as no longer present."""
    from app.agent.capabilities import documents as document_capabilities

    ws, reg, pol, sop = _seed_regulation_and_targets()
    twin = {
        "actor": "Compliance",
        "action": "Report material outsourcing to the regulator",
        "citation_ids": ["ac01-c1"],
        "citation_id": "ac01-c1",
    }
    excerpt = "The Board of Directors must approve the Outsourcing Policy annually."
    _save_note(
        ws,
        reg,
        unit_label=b"reg-unit-twins",
        requirements=[dict(twin), dict(twin)],
        citations=[{"id": "ac01-c1", "page": 1, "excerpt": excerpt, "source_sha1": reg["sha1"]}],
    )
    ws = workspaces.load_workspace(ws.id)
    keys = [r["requirement_key"] for r in document_requirements.requirements_from_section_notes(ws, reg["id"])]
    assert any(key.endswith("_2") for key in keys)

    scope = {"source_document_id": reg["id"], "target_document_ids": [pol["id"], sop["id"]]}
    units = document_capabilities._requirements_mapped_units(ws, scope)
    assert len(units) == len(keys)
    found = []
    for spec in units:
        unit = {"id": spec.id, "parent_refs": list(spec.parent_refs)}
        source_id, requirement = document_capabilities.requirement_for_unit(ws, unit, "")
        assert source_id == reg["id"]
        assert requirement is not None, spec.id
        found.append(requirement["requirement_key"])
    assert sorted(found) == sorted(keys)


def test_requirements_come_only_from_notes_confirmed_against_the_current_version():
    ws, reg, _pol, _sop = _seed_regulation_and_targets()
    before = len(document_requirements.requirements_from_section_notes(ws, reg["id"]))
    excerpt = "Exit plans for critical cloud providers must be tested at least once every two years."
    document_analysis.save_section_note(
        ws,
        reg["id"],
        {
            "document_id": reg["id"],
            "source_sha1": "sha-of-the-previous-version",
            "chunk_id": "AC-0002",
            "unit_text_sha": hashlib.sha1(b"reg-unit-old").hexdigest(),
            "cache_key": "b" * 64,
            "worker_id": "documents.analysis_chunk",
            "pages": [1],
            "requirements": [
                {"actor": "Treasury", "action": "An obligation the current version dropped",
                 "citation_ids": ["ac02-c1"], "citation_id": "ac02-c1"}
            ],
            "citations": [{"id": "ac02-c1", "page": 1, "excerpt": excerpt}],
        },
    )
    reqs = document_requirements.requirements_from_section_notes(ws, reg["id"])
    assert len(reqs) == before
    assert all("dropped" not in r["action"] for r in reqs)


def test_rcm_feed_keeps_one_mapping_per_pairing_and_counts_what_the_budget_left_out():
    ws, reg, pol, sop = _seed_regulation_and_targets()
    reqs = document_requirements.requirements_from_section_notes(ws, reg["id"])

    def file_mapping(profile_hash: str, verdict: str) -> str:
        meta = document_requirements.mapping_basis(
            ws, reg["id"], [pol["id"], sop["id"]], model_profile_hash=profile_hash
        )
        for req in reqs:
            document_requirements.save_verdict(
                ws, meta, {**req, "verdict": verdict, "gap": "", "target_citations": []},
                total_requirements=len(reqs),
            )
        return meta["basis"]

    older = file_mapping("sha256:model-a", "not_found")
    # Timestamps have one-second resolution; date the first mapping back so
    # "newest" is unambiguous.
    next(item for item in ws.requirement_mappings if item["id"] == older)["updated_at"] = (
        "2000-01-01T00:00:00+00:00"
    )
    newer = file_mapping("sha256:model-b", "covered")
    feed = document_requirements.rcm_mapping_criteria_summary(ws)
    assert [item["basis"] for item in feed] == [newer]

    tight = document_requirements.rcm_mapping_criteria_summary(ws, max_characters=10)
    assert tight[0]["rows_included"] + tight[0]["rows_omitted"] == len(reqs)
