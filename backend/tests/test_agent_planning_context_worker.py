"""Focused tests for the registered planning-context synthesis worker (P7A.2)."""

from __future__ import annotations

import ast
import inspect
import pathlib

import pytest

from app import documents, workspaces
from app.agent.context import ContextResolver, planning_context_scope
from app.agent.workers import WORKERS, WorkerRequest
from app.agent.workers.model import WorkerRunError
from app.agent.workers.planning import (
    PLANNING_CONTEXT_SYSTEM,
    PLANNING_CONTEXT_WORKER,
    _planning_context_response_schema,
    validate_planning_context_proposal,
)

CAPABILITY_ID = "planning.context_ready"
WORKER_ID = "planning.context"


class _Gateway:
    def __init__(self, *responses: str):
        self.responses = list(responses)
        self.calls: list[tuple[str, str, int]] = []

    def complete(self, system, user, activity, *, attempt=1, **_kwargs):
        self.calls.append((system, user, attempt))
        return self.responses[min(attempt, len(self.responses)) - 1]


def _bundle(*, analysis_summary: str | None = None):
    ws = workspaces.create_workspace("Planning context worker")
    policy = documents.add_document(
        ws,
        "Procurement Policy.txt",
        b"Procurement Policy: purchases require documented approval before commitment.",
        category="policy",
    )
    if analysis_summary is not None:
        from app import document_analysis

        extracted = documents.extract_document(ws, policy["id"])
        document_analysis.persist_analysis(
            ws,
            policy,
            extracted,
            {
                "summary_markdown": analysis_summary,
                "audit_notes_markdown": "",
                "citations": [],
            },
            provider="fake",
            model="fake",
        )
    capability = type(
        "_Capability",
        (),
        {"id": CAPABILITY_ID, "context": "planning.context"},
    )()
    unit = {"id": "planning_context"}
    _manifest, bundle = ContextResolver().resolve(
        ws, capability, unit, planning_context_scope(ws)
    )
    return WorkerRequest(
        worker_id=WORKER_ID,
        capability_id=CAPABILITY_ID,
        unit_id=unit["id"],
        context=bundle,
        activity={"artifact_refs": ["planning:context"]},
    )


def test_planning_context_worker_uses_only_the_supplied_bundle():
    request = _bundle()
    gateway = _Gateway(
        '{"context": {"objective": "Assess procurement approvals", '
        '"scope": "Requisition to payment"}}'
    )

    result = WORKERS.execute(request, gateway)

    system, user, _attempt = gateway.calls[0]
    assert system == PLANNING_CONTEXT_SYSTEM
    assert "CURRENT PLANNING CONTEXT:" in user
    assert "INCLUDED DOCUMENT CONTENT:" in user
    # A document with no current analysis still grounds synthesis, through its
    # bounded leading pages rather than a generated summary.
    assert "purchases require documented approval" in user
    assert dict(result.proposal["context"]) == {
        "objective": "Assess procurement approvals",
        "scope": "Requisition to payment",
    }


def test_planning_context_response_schema_normalizes_a_flat_payload():
    normalized = _planning_context_response_schema(
        '{"objective": "Assess approvals", "scope": "Procurement", "notes": 3}'
    )

    # A provider that flattens the wrapper still yields usable fields, and the
    # undeclared key is simply not a planning field.
    assert normalized["context"] == {
        "objective": "Assess approvals",
        "scope": "Procurement",
    }


def test_planning_context_response_schema_rejects_a_non_string_field():
    with pytest.raises(ValueError, match="context.scope must be a string"):
        _planning_context_response_schema('{"context": {"scope": ["a", "b"]}}')


def test_planning_context_worker_recovers_labelled_facts_from_the_supplied_summary():
    request = _bundle(
        analysis_summary=(
            "- **Objective:** Review procurement approvals\n"
            "- **Scope:** Procurement authorization controls"
        )
    )
    gateway = _Gateway('{"context": {}}')

    result = WORKERS.execute(request, gateway)

    # A valid response with no usable field is not repaired by asking again: the
    # labelled facts already supplied are the better answer and cost nothing.
    assert len(gateway.calls) == 1
    assert dict(result.proposal["context"]) == {
        "objective": "Review procurement approvals",
        "scope": "Procurement authorization controls",
    }
    assert result.proposal["recovered_from_labelled_facts"] is True


def test_planning_context_worker_fails_when_nothing_can_be_grounded():
    request = _bundle()
    gateway = _Gateway('{"context": {}}', '{"context": {}}')

    # No model field and no labelled facts is a real contract violation, so the
    # bounded repair runs and then the unit fails rather than committing nothing.
    with pytest.raises(WorkerRunError):
        WORKERS.execute(request, gateway)

    assert len(gateway.calls) == 2
    assert "could not be used" in gateway.calls[1][1]


def test_planning_context_worker_drops_undeclared_and_blank_fields():
    request = _bundle()

    proposal = validate_planning_context_proposal(
        {
            "context": {
                "objective": "  Assess approvals  ",
                "scope": "   ",
                "audit_opinion": "unqualified",
            }
        },
        request,
    )

    assert proposal == {"context": {"objective": "Assess approvals"}}


def test_three_documents_with_abstracts_fit_planning_context_40k_budget_with_room_to_spare():
    from app import document_analysis

    ws = workspaces.create_workspace("Three planning documents")
    for idx, (filename, category) in enumerate(
        (
            ("sbp-c6-annex-ii.txt", "regulation"),
            ("outsourcing-policy.txt", "policy"),
            ("outsourcing-sop.txt", "policy"),
        ),
        start=1,
    ):
        doc = documents.add_document(
            ws,
            filename,
            f"Source text for document {idx} covering outsourcing controls.".encode(),
            category=category,
        )
        extracted = documents.extract_document(ws, doc["id"])
        document_analysis.persist_analysis(
            ws,
            doc,
            extracted,
            {
                "abstract_markdown": (
                    f"Document {idx} concise abstract: covers governance, risk assessment, "
                    "and cloud vendor approvals. "
                    + ("Core obligation overview. " * 40)
                ),
                "summary_markdown": f"FULL-SUMMARY-{idx} " + ("Long prose section. " * 800),
                "audit_notes_markdown": f"FULL-AUDIT-NOTES-{idx} " + ("Deficiency note. " * 600),
                "citations": [],
            },
            provider="fake",
            model="fake",
        )

    loaded = workspaces.load_workspace(ws.id)
    capability = type(
        "_Capability",
        (),
        {"id": CAPABILITY_ID, "context": "planning.context"},
    )()
    manifest, bundle = ContextResolver().resolve(
        loaded, capability, {"id": "planning_context"}, planning_context_scope(loaded)
    )
    doc_items = [
        item for item in bundle.items if item.source_id == "planning_documents"
    ]
    assert len(doc_items) == 3
    assert not [o for o in manifest.omissions if o.source_id == "planning_documents"]
    total_chars = sum(len(str(item.content)) for item in doc_items)
    assert total_chars < 15_000
    combined = "\n".join(str(item.content) for item in doc_items)
    for idx in (1, 2, 3):
        assert f"Document {idx} concise abstract" in combined
        assert f"FULL-SUMMARY-{idx}" not in combined
        assert f"FULL-AUDIT-NOTES-{idx}" not in combined
