"""Phase 5 (Stage I): regulation -> policy -> procedure requirement mapping."""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app import (
    criteria,
    document_analysis,
    document_outline,
    document_requirements,
    documents,
    llm,
    requirement_registers,
    workspaces,
)
from app.agent.capabilities import AUDIT_REGISTRY, DOCUMENTS_REGISTRY
from app.agent.context import ContextResolver, PRESETS, rcm_scope
from app.agent.workers import WorkerRequest, WorkerResponseValidationError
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
        {"document_id": reg["id"], "title": reg["title"], "category": "regulation"},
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

    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"

    def assess(**extra):
        response = client.post(f"{base}/registers/assessments", json={
            "source_document_id": reg["id"],
            "target_document_ids": [pol["id"], sop["id"]],
            **extra,
        })
        assert response.status_code == 200, response.text
        return wait_run(ws, response.json()["id"])

    def map_calls():
        return [call for call in fake.calls if call["tag"] == "agent:document_requirement_mapping"]

    # Starting the assessment makes the register from the regulation's
    # extracted requirements and adds the coverage column; the run fills it,
    # one model call per requirement.
    run1 = assess()
    assert run1["status"] == "completed", run1.get("error")
    assert len(map_calls()) == 3

    loaded_ws = workspaces.load_workspace(ws.id)
    (record,) = requirement_registers.registers(loaded_ws)
    assert record["source"]["document_id"] == reg["id"]
    assert record["path"].startswith("Files/Requirement registers/")
    assert [item["requirement"] for item in requirement_registers.items(record)] == [
        "Approve the Outsourcing Policy annually",
        "Perform technical risk evaluation and verify SOC 2 attestation before onboarding a cloud service provider",
        "Test exit plans for critical cloud providers every two years",
    ]
    (column,) = requirement_registers.gap_columns(record)
    assert column["assessment"]["target_document_ids"] == sorted([pol["id"], sop["id"]])
    exit_plan = requirement_registers.items(record)[2]["cells"][column["id"]]
    assert exit_plan["value"] == "not_found" and exit_plan["by"] == "model"
    assert exit_plan["note"].startswith("No requirement for testing")
    assert exit_plan["detail"]["agent_run_id"] == run1["id"]
    approval = requirement_registers.items(record)[0]["cells"][column["id"]]
    assert approval["support"] and all(ref.startswith("document:") for ref in approval["support"])
    summary = requirement_registers.assessment_summary(loaded_ws, record, column)
    assert summary["complete"] and summary["current"]
    assert summary["counts"] == {"covered": 2, "partly_covered": 0, "not_found": 1, "n/a": 0}
    # Each requirement is a criterion, its answer the model's verdict.
    answered = criteria.resolve(loaded_ws, requirement_registers.ref(record["id"], "R-3"))
    assert answered.result.state == "not_met"

    # Against unchanged documents a second run makes no model call at all.
    run2 = assess()
    assert run2["status"] == "completed"
    assert len(map_calls()) == 3

    # The matrix's drafting reads the answers, gaps first.
    scope_for_rcm = rcm_scope(loaded_ws)
    (req_candidate,) = scope_for_rcm.candidates["requirement_mappings"]
    assert req_candidate.source_ref == f"requirement_register:{record['id']}"
    assert req_candidate.source["requirements"][0]["answers"] == {column["title"]: "not_found"}
    assert req_candidate.source["source_document_id"] == reg["id"]

    # The register page reads each cell's standing and the column's summary.
    page = client.get(f"{base}/registers/{record['id']}").json()
    assert page["assessments"][column["id"]]["counts"]["not_found"] == 1
    assert page["assessments"][column["id"]]["current"] is True
    assert [target["missing"] for target in page["assessments"][column["id"]]["target_documents"]] == [False, False]
    assert [entry["cell_states"][column["id"]] for entry in page["content"]["items"]] == ["current"] * 3
    assert page["content"]["items"][2]["result"] == {**page["content"]["items"][2]["result"], "state": "not_met", "source": "answers"}

    # An auditor's answer stands, even against a forced re-run.
    requirement_registers.set_cell(loaded_ws, record["id"], "R-3", column["id"], {"value": "covered"})
    run3 = assess(force=True)
    assert run3["status"] == "completed"
    assert len(map_calls()) == 5
    forced = requirement_registers.get(workspaces.load_workspace(ws.id), record["id"])
    kept = requirement_registers.get_item(forced, "R-3")["cells"][column["id"]]
    assert kept["value"] == "covered" and kept["by"] == "auditor"
    assert kept["detail"]["agent_run_id"] == run1["id"]

    # Replacing a target makes the model's answers stale: the matrix no longer
    # reads them, and the next run assesses them again. The auditor's stays.
    documents.replace_document(
        workspaces.load_workspace(ws.id),
        sop["id"],
        "outsourcing-sop.txt",
        b"Updated SOP text without old clauses.",
    )
    stale_ws = workspaces.load_workspace(ws.id)
    stale = requirement_registers.get(stale_ws, record["id"])
    assert requirement_registers.assessment_summary(stale_ws, stale, column)["stale"] == 2
    stale_page = client.get(f"{base}/registers/{record['id']}").json()
    assert stale_page["assessments"][column["id"]]["current"] is False
    assert [entry["cell_states"][column["id"]] for entry in stale_page["content"]["items"]] == [
        "stale", "stale", "auditor",
    ]
    (only_auditor,) = rcm_scope(stale_ws).candidates["requirement_mappings"]
    assert [row["requirement_id"] for row in only_auditor.source["requirements"]] == ["R-3"]
    assert [entry[1]["id"] for entry in requirement_registers.items_to_assess(stale_ws, stale, column)] == [
        "R-1", "R-2",
    ]

    # Deleting the assessment removes its column; the register stays.
    deleted = client.delete(f"{base}/registers/{record['id']}/columns/{column['id']}")
    assert deleted.status_code == 200
    left = requirement_registers.get(workspaces.load_workspace(ws.id), record["id"])
    assert requirement_registers.gap_columns(left) == [] and len(requirement_registers.items(left)) == 3


def test_each_unit_finds_its_requirement_and_an_auditors_answer_is_never_owed():
    """A unit id slugifies its parts (``4.1`` becomes ``4-1``) and a unit's
    payload never reaches its binder, so the binder finds the register, the
    column and the requirement by slug. A requirement the auditor answered is
    not owed, and twin wording in one note is two requirements."""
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
    record = requirement_registers.from_document(ws, reg["id"])
    assert len(requirement_registers.items(record)) == 5
    column = requirement_registers.gap_column(ws, record["id"], [pol["id"], sop["id"]])
    requirement_registers.set_cell(ws, record["id"], "R-2", column["id"], {"value": "covered"})

    scope = {"source_document_id": reg["id"], "target_document_ids": [pol["id"], sop["id"]]}
    units = document_capabilities._requirements_mapped_units(ws, scope)
    assert [spec.input_payload["item_id"] for spec in units] == ["R-1", "R-3", "R-4", "R-5"]
    for spec in units:
        found = document_capabilities.requirement_for_unit(ws, {"id": spec.id})
        assert found is not None, spec.id
        assert found[2]["id"] == spec.input_payload["item_id"] and found[1]["id"] == column["id"]

    imported = requirement_registers.create(
        ws, title="Contract terms", items=[{"id": "4.1", "requirement": "Invoices within 30 days."}],
    )
    dotted = requirement_registers.gap_column(ws, imported["id"], [pol["id"]])
    (spec,) = document_capabilities._requirements_mapped_units(
        ws, {"register_id": imported["id"], "target_document_ids": [pol["id"]]}
    )
    assert spec.id.endswith(":4-1")
    found = document_capabilities.requirement_for_unit(ws, {"id": spec.id})
    assert found[2]["id"] == "4.1" and found[1]["id"] == dotted["id"]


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


def test_the_matrix_reads_gaps_first_and_counts_what_the_budget_left_out():
    ws, reg, pol, sop = _seed_regulation_and_targets()
    record = requirement_registers.from_document(ws, reg["id"])
    column = requirement_registers.gap_column(ws, record["id"], [pol["id"], sop["id"]])
    verify = requirement_registers.add_column(ws, record["id"], {"title": "Field check", "type": "result"})
    basis = requirement_registers.assessment_basis(
        requirement_registers.targets_digest(ws, column), requirement_registers.get_item(record, "R-1")
    )
    requirement_registers.record_assessment(
        record, "R-1", column["id"], verdict="covered", note="", support=[], detail={"basis": basis},
    )
    # A model verdict judged against other documents is not read.
    requirement_registers.record_assessment(
        record, "R-2", column["id"], verdict="not_found", note="Stale.", support=[], detail={"basis": "old"},
    )
    requirement_registers.set_cell(ws, record["id"], "R-3", verify["id"], {"value": "no", "note": "No test report."})

    (feed,) = requirement_registers.planning_summary(ws)
    assert [row["requirement_id"] for row in feed["requirements"]] == ["R-3", "R-1"]
    assert feed["requirements"][0]["gap"] == "No test report."
    assert feed["requirements"][0]["answers"] == {"Field check": "no"}
    assert feed["rows_omitted"] == 0 and feed["total_requirements"] == 3

    (tight,) = requirement_registers.planning_summary(ws, max_characters=10)
    assert tight["rows_included"] + tight["rows_omitted"] == 2
