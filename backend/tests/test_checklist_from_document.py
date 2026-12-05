"""A checklist from a policy, made natively (framework step 5's path).

A document's requirements are already extracted into its section notes by the
document analysis. ``documents.requirements_registered``, asked for one
document with nothing to assess it against, makes them a register with a
Response column — a checklist — and calls no model to do it. A gap assessment
still makes its own register; a request on the way to one never makes a
checklist instead.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import documents, llm, requirement_registers, workspaces
from app.agent.capabilities import DOCUMENTS_REGISTRY
from app.agent.capabilities import documents as document_capabilities
from app.main import create_app

from conftest import FakeAgentLLM, wait_run
from test_document_requirement_mapping import _save_note, _seed_regulation_and_targets

REGISTERED = DOCUMENTS_REGISTRY.get("documents.requirements_registered")


def _scope(*refs: str, **extra) -> dict:
    return {"target_refs": list(refs), **extra}


def test_one_document_and_nothing_to_assess_it_against_is_a_checklist():
    ws, reg, pol, _sop = _seed_regulation_and_targets()
    scope = _scope(f"document:{reg['id']}")

    assert document_capabilities.checklist_source(ws, scope) == reg["id"]
    readiness = REGISTERED.readiness(ws, scope)
    assert readiness.state == "missing"
    (unit,) = REGISTERED.expand_units(ws, scope)
    assert unit.input_payload["checklist_document_id"] == reg["id"]

    record = requirement_registers.checklist_from_document(ws, reg["id"])

    (column,) = requirement_registers.columns(record)
    assert column["title"] == "Response" and not column.get("assessment")
    assert [item["requirement"] for item in requirement_registers.items(record)] == [
        "Approve the Outsourcing Policy annually",
        "Perform technical risk evaluation and verify SOC 2 attestation before onboarding a cloud service provider",
        "Test exit plans for critical cloud providers every two years",
    ]
    assert requirement_registers.items(record)[0]["evidence_expected"] == "Board approval minutes"
    assert REGISTERED.readiness(ws, scope).state == "satisfied"
    assert REGISTERED.expand_units(ws, scope) == []
    # Asked again, it is the same register, not a second Response column.
    again = requirement_registers.checklist_from_document(ws, reg["id"])
    assert again["id"] == record["id"] and len(requirement_registers.columns(again)) == 1


def test_a_gap_assessment_never_makes_a_checklist():
    ws, reg, pol, sop = _seed_regulation_and_targets()
    named = f"document:{reg['id']}"

    assert document_capabilities.checklist_source(
        ws, _scope(named, target_document_ids=[pol["id"]])
    ) is None
    # Routing marks a run that asked for the assessment: naming only the
    # regulation is then an assessment missing its targets.
    assert document_capabilities.checklist_source(ws, _scope(named, gap_assessment=True)) is None
    assert REGISTERED.readiness(ws, _scope(named, gap_assessment=True)).state == "blocked"
    # Two documents are a regulation and what to read it against.
    assert document_capabilities.checklist_source(
        ws, _scope(named, f"document:{pol['id']}")
    ) is None
    # A register named is a register to assess.
    assert document_capabilities.checklist_source(
        ws, _scope("requirement_register:REG-ABC")
    ) is None


def test_a_checklist_of_a_regulation_already_assessed_answers_beside_its_coverage():
    ws, reg, pol, sop = _seed_regulation_and_targets()
    register = requirement_registers.from_document(ws, reg["id"])
    requirement_registers.gap_column(ws, register["id"], [pol["id"], sop["id"]])
    scope = _scope(f"document:{reg['id']}")
    assert REGISTERED.readiness(ws, scope).state == "missing"

    record = requirement_registers.checklist_from_document(ws, reg["id"])

    assert record["id"] == register["id"]
    assert [bool(column.get("assessment")) for column in requirement_registers.columns(record)] == [
        True, False,
    ]
    assert REGISTERED.readiness(ws, scope).state == "satisfied"


def test_a_document_stating_no_requirement_is_said_so():
    ws, reg, _pol, _sop = _seed_regulation_and_targets()
    memo = documents.add_document(ws, "memo.txt", b"A note with no obligations.", category="policy")
    documents.extract_document(ws, memo["id"])
    _save_note(
        ws, memo, unit_label=b"memo-1", requirements=[],
        citations=[{"id": "m1", "page": 1, "excerpt": "A note with no obligations."}],
    )

    readiness = REGISTERED.readiness(ws, _scope(f"document:{memo['id']}"))

    assert readiness.state == "blocked"
    assert "extracted no requirement" in readiness.reasons[0]
    assert REGISTERED.expand_units(ws, _scope(f"document:{memo['id']}")) == []


def test_the_page_starts_a_checklist_and_the_run_reads_the_document_first(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    ws = workspaces.create_workspace("Checklist from a policy")
    text = (
        "Branch cash policy\n"
        "1. The branch manager must count the vault cash daily.\n"
        "2. Keys to the vault must be held under dual control."
    )
    policy = documents.add_document(ws, "cash-policy.txt", text.encode(), category="policy")
    first = "The branch manager must count the vault cash daily."
    second = "Keys to the vault must be held under dual control."

    def chunk_reply(_user_text: str) -> dict:
        return {
            "purpose": "Branch cash controls [c1] [c2].",
            "requirements": [
                {
                    "actor": "Branch manager", "action": "Count the vault cash daily",
                    "timing_or_frequency": "Daily", "threshold": "",
                    "evidence_expected": "Signed daily cash count", "citation_ids": ["c1"],
                },
                {
                    "actor": "Branch", "action": "Hold vault keys under dual control",
                    "timing_or_frequency": "", "threshold": "",
                    "evidence_expected": "Key register", "citation_ids": ["c2"],
                },
            ],
            "notes": "Cash custody [c1].",
            "citations": [
                {"id": "c1", "page": 1, "excerpt": first},
                {"id": "c2", "page": 1, "excerpt": second},
            ],
        }

    fake = FakeAgentLLM({
        "agent:document_analysis_map": chunk_reply,
        "agent:document_category": lambda _u: {
            "category": "policy", "confidence": "high", "rationale": "Policy.",
        },
    })
    monkeypatch.setattr(llm, "chat", fake)
    client = TestClient(create_app())

    started = client.post(
        f"/api/workspaces/{ws.id}/registers/checklists", json={"document_id": policy["id"]}
    )
    assert started.status_code == 200, started.text
    run = wait_run(ws, started.json()["id"])

    assert run["status"] == "completed", run.get("error")
    (record,) = requirement_registers.registers(workspaces.load_workspace(ws.id))
    assert record["source"]["document_id"] == policy["id"]
    assert [item["requirement"] for item in requirement_registers.items(record)] == [
        "Count the vault cash daily", "Hold vault keys under dual control",
    ]
    assert [column["title"] for column in requirement_registers.columns(record)] == ["Response"]
    # The document was read once; nothing judged the requirements.
    tags = {call["tag"] for call in fake.calls}
    assert "agent:document_analysis_map" in tags
    assert "agent:document_requirement_mapping" not in tags

    missing = client.post(f"/api/workspaces/{ws.id}/registers/checklists", json={"document_id": "nope"})
    assert missing.status_code >= 400
