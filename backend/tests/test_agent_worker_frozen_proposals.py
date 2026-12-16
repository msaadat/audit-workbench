"""Every semantic validator must accept the frozen proposal it is really given.

``ResponseSchema.validate`` returns ``_frozen_json(...)``, which turns every
array into a tuple, and the registry hands *that* to the semantic validator. A
validator written against ``json.loads`` output therefore sees a shape no test
that calls it directly ever produces — and ``isinstance(value, list)`` is False
for every array the model could possibly send.

That is not hypothetical. A live 27-row RCM was discarded whole because nine
rows carried the citations they were asked for: ``criteria_refs`` arrived as a
tuple, the row gate rejected each one, and the worker's own quarantine pass —
which runs on plain ``json.loads`` output — could not see the failure it was
built to absorb. Forty-nine passing tests, every one of them plain dicts.

So each case here runs one worker's happy path through the validator twice, in
both shapes, and requires the same answer. ``test_every_registered_semantic_
validator_is_covered`` is what keeps the set honest: a new worker cannot join
the registry without joining this guard.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from app.agent.workers import WORKERS
from app.agent.workers.model import _frozen_json
from test_analysis_reading_worker import reading_request  # noqa: F401


def _plain(value: object) -> object:
    """Frozen containers back to the plain JSON shapes assertions compare."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


# ``worker_id`` -> ``builder(getfixture) -> (proposal, request)``, where
# ``getfixture`` is ``pytest``'s own accessor for cases whose bundle already
# exists as a fixture in the module that owns it.
# The proposal must be a happy path: this guard is about shape, so a case that
# rejects in both shapes agrees for the wrong reason and proves nothing.
BUILDERS: dict[str, object] = {}


def builds(worker_id: str):
    def register(builder):
        BUILDERS[worker_id] = builder
        return builder

    return register


# --------------------------------------------------------------------------- #
# planning
# --------------------------------------------------------------------------- #


@builds("planning.rcm")
def _rcm(getfixture):
    from test_agent_planning_rcm_worker import (
        MATRIX_SUMMARY,
        SOP_SUMMARY,
        _document_bundle,
        _request,
        _row,
    )

    request = _request(
        _document_bundle(("d_sop", SOP_SUMMARY), ("d_matrix", MATRIX_SUMMARY))
    )
    # The field the live failure was about: a row that cites nothing takes an
    # early return and never reaches the check that rejected the real matrix.
    row = _row(criteria_refs=[{"document": 1, "citations": ["C4", "C7"]}])
    return {"rows": [row]}, request


@builds("planning.cycle")
def _cycle(getfixture):
    from test_agent_planning_cycle_worker import _request, _shape

    return _shape(), _request()


@builds("planning.context")
def _planning_context(getfixture):
    from test_agent_planning_context_worker import _bundle

    return {"context": {"objective": "Assess approvals"}}, _bundle()


# --------------------------------------------------------------------------- #
# fieldwork
# --------------------------------------------------------------------------- #


@builds("fieldwork.document_qa")
def _document_qa(getfixture):
    from app.agent.workers.model import WorkerRequest
    from test_agent_fieldwork_execution import CAPABILITY_ID, _qa_bundle, _qa_workspace

    ws, test, item_id, document_id = _qa_workspace()
    unit, bundle = _qa_bundle(ws, test, item_id, document_id)
    request = WorkerRequest(
        worker_id="fieldwork.document_qa",
        capability_id=CAPABILITY_ID,
        unit_id=unit["id"],
        context=bundle,
    )
    proposal = {
        "answer": "The controller approved it.",
        "conclusion": "The controller approved it.",
        "outcome": "accepted",
        "citations": [{"page": 1, "excerpt": "The purchase order was approved"}],
    }
    return proposal, request


@builds("fieldwork.cycle_vouch")
def _cycle_vouch(getfixture):
    from app.agent.workers.fieldwork import CYCLE_VOUCH_ITEM_SOURCE_ID

    class _Item:
        source_id = CYCLE_VOUCH_ITEM_SOURCE_ID
        content = {
            "item_id": "itm_1",
            "documents": ["doc_1", "doc_2"],
            "checks": [{
                "check_id": "as_total",
                "requirement": "The invoice is settled for the amount ordered.",
                "operands": [
                    {
                        "operand": "invoice.total_amount",
                        "value": "PKR 2,000,000.00",
                        "excerpt": "Total PKR 2,000,000.00",
                    },
                    {
                        "operand": "order.total_amount",
                        "value": "2,000,000.00",
                        "excerpt": "Order total 2,000,000.00",
                    },
                ],
            }],
        }

    class _Request:
        context = type("Bundle", (), {"items": (_Item(),)})()

    proposal = {
        "cells": [{
            "check_id": "as_total",
            "verdict": "agrees",
            "compared": [
                {"operand": "invoice.total_amount", "value": "PKR 2,000,000.00"},
                {"operand": "order.total_amount", "value": "2,000,000.00"},
            ],
            "reason": "Both records state 2,000,000.00; only the currency is printed.",
        }],
    }
    return proposal, _Request()


# --------------------------------------------------------------------------- #
# intake
# --------------------------------------------------------------------------- #


@builds("intake.classification")
def _classification(getfixture):
    from app.agent.workers.intake import STAGED_FILE_SOURCE_ID

    class _Item:
        source_id = STAGED_FILE_SOURCE_ID
        content = {"id": "itm_1", "relative_path": "Audit/policy.txt"}

    class _Request:
        context = type("Bundle", (), {"items": (_Item(),)})()

    proposal = {
        "items": [
            {
                "id": "itm_1",
                "route": "document",
                "document_category": "policy",
                "confidence": "high",
            }
        ]
    }
    return proposal, _Request()


# --------------------------------------------------------------------------- #
# skills
# --------------------------------------------------------------------------- #


@builds("skills.single")
def _skill(getfixture):
    class _Request:
        context = type("Bundle", (), {"items": ()})()
        unit_input = {
            "skill": {
                "name": "policy-checklist",
                "instructions": "List what the policy requires.",
                "schema": {
                    "type": "object",
                    "required": ["items"],
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["item"],
                                "properties": {"item": {"type": "string"}},
                            },
                        }
                    },
                },
            }
        }

    return {"items": [{"item": "Two signatures above 50,000"}]}, _Request()


@builds("skills.over_notes")
def _skill_notes(getfixture):
    class _Item:
        source_id = "notes"
        source_ref = "document:D1:section:0001"
        content = {
            "section": "s1",
            "requirements": [{"action": "Approve payments", "citation_ids": ["s1.c1"]}],
            "citations": [{"id": "s1.c1", "page": 1, "excerpt": "Approve payments"}],
        }

    class _Request:
        context = type("Bundle", (), {"items": (_Item(),)})()
        unit_input = {
            "document": {"id": "D1", "title": "Policy", "sections": [{"section": "s1", "pages": [1]}]},
            "skill": {
                "name": "notes-checklist",
                "instructions": "List what the policy requires.",
                "schema": {
                    "type": "object",
                    "required": ["items"],
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["item"],
                                "properties": {"item": {"type": "string"}},
                            },
                        }
                    },
                },
            },
        }

    return {"items": [{"item": "Payments are approved [s1.c1]"}]}, _Request()


# --------------------------------------------------------------------------- #
# analysis
# --------------------------------------------------------------------------- #


@builds("analysis.join_utility")
def _join_utility(getfixture):
    from test_agent_join_utility_worker import _request, _retain

    return {"decisions": [_retain()]}, _request()


@builds("analysis.reading")
def _reading(getfixture):
    proposal = {
        "keep": [],
        "add": [
            {
                "frame": "invoices",
                "columns": ["invoice_no"],
                "assertion": "invoices carries no repeated invoice_no.",
                "why": "A reused key is the shape a double posting takes.",
            }
        ],
        "decline": [],
        "unanswerable": [],
    }
    return proposal, getfixture("reading_request")


@builds("analysis.promotion")
def _promotion(getfixture):
    from test_analysis_promotion import (
        PYTHON_CODE,
        _flagging_analysis,
        _workspace,
        _worker_request,
    )

    ws = _workspace()
    analysis = _flagging_analysis(ws)
    proposal = {
        "promote": True,
        "rcm_id": ws.rcm[0]["id"],
        "title": "Payments above the approved commitment",
        "objective": "Determine whether payments exceeded the approved amount.",
        "step": {
            "label": "Compare",
            "instruction": "Compare each payment to its approved amount.",
            "population": "transactions",
            "code": PYTHON_CODE,
        },
    }
    return proposal, _worker_request(ws, analysis["id"])


@builds("analysis.definitions")
def _definitions(getfixture):
    from app.agent.capabilities import ANALYSIS_REGISTRY
    from app.agent.context import ContextResolver, analysis_authoring_scope
    from app.agent.workers.model import WorkerRequest

    ws = getfixture("workspace_with_data")
    capability = ANALYSIS_REGISTRY.get("analysis.definitions_ready")
    items = [
        {"ref": "R01", "kind": "assert", "frame": "transactions", "columns": ["invoice_no"],
         "statement": "No invoice number repeats.", "why": "A reused key is a double posting."},
        {"ref": "E01", "kind": "explore", "frame": "transactions", "columns": ["cust_id", "amount"],
         "statement": "How is value spread across customers?", "why": "Where the value is."},
    ]
    _manifest, bundle = ContextResolver().resolve(
        ws,
        capability,
        {"id": "analysis_authoring"},
        analysis_authoring_scope(ws, items),
    )
    request = WorkerRequest(
        worker_id="analysis.definitions",
        capability_id=capability.id,
        unit_id="analysis_authoring",
        context=bundle,
    )
    proposal = {
        "analyses": [
            {
                "ref": "R01",
                "frame": "transactions",
                "title": "Repeated invoice numbers",
                "note": "Reused keys signal double postings.",
                "code": "result = tables['transactions'].filter(pl.col('invoice_no').is_duplicated())",
                "outcome_policy": "exception_rows",
            },
            {
                "ref": "E01",
                "frame": "transactions",
                "title": "Value by customer",
                "note": "Where the value sits.",
                # A list-valued field: the shape a freeze would empty.
                "code": "result = tables['transactions'].group_by('cust_id').agg(pl.col('amount').sum())",
                "outcome_policy": "informational",
                "chart": {"type": "bar", "x": "cust_id", "y": ["amount"]},
            },
        ],
        "declined": [],
    }
    return proposal, request


@builds("analysis.summary")
def _summary(getfixture):
    from app import workspaces
    from test_workflow_analysis import (
        DUPLICATES,
        _payload,
        _ref_of,
        _saved,
        _summary_request,
    )

    ws = getfixture("workspace_with_data")
    analysis = _saved(ws, "Duplicates", DUPLICATES)
    request = _summary_request(workspaces.load_workspace(ws.id))
    ref = _ref_of(request, analysis["id"])
    proposal = _payload(
        findings=[{"prose": f"Invoices are duplicated ([#{ref}]).", "procedures": [ref]}]
    )
    return proposal, request


# --------------------------------------------------------------------------- #
# reporting, tests, and the rest of planning
# --------------------------------------------------------------------------- #


@builds("planning.apm")
def _apm(getfixture):
    from test_agent_planning_worker import _request

    proposal = {
        "apm_markdown": (
            "# Engagement\n\nAssess procurement approvals.\n\n"
            "# Scope\n\nPurchase commitments.\n"
        )
    }
    return proposal, _request()


@builds("planning.delta_review")
def _delta_review(getfixture):
    from test_agent_planning_worker import _assessment, delta_request

    return _assessment(), delta_request()


@builds("planning.rcm_revision")
def _rcm_revision(getfixture):
    from test_planning_revision import _revision, rcm_request

    return _revision(), rcm_request()


@builds("planning.apm_revision")
def _apm_revision(getfixture):
    from test_planning_revision import apm_request

    return {
        "summary": "Shortened the engagement section.",
        "sections": [{"heading": "Engagement", "markdown": "Shorter.", "reason": "Asked."}],
    }, apm_request()


@builds("reporting.finding")
def _finding(getfixture):
    from test_agent_reporting_finding import _draft, _request

    return {"finding": _draft()}, _request()


@builds("reporting.finding_consolidation")
def _finding_consolidation(getfixture):
    from test_agent_reporting_consolidation import _proposal, _request

    return _proposal(), _request()


@builds("tests.generate")
def _generate(getfixture):
    from test_agent_tests_generate_worker import _data_test, _request

    return {"tests": [_data_test()]}, _request()


# --------------------------------------------------------------------------- #
# documents
# --------------------------------------------------------------------------- #

CHUNK_TEXT = (
    "The purchase order was approved by the controller on 3 March, and the "
    "invoice was matched to the goods received note before payment."
)
EXCERPT = "approved by the controller on 3 March"
SOURCE_SHA1 = "0" * 40


def _documents_request(worker_id, capability_id, *supplied):
    """A bundle carrying exactly the document sources one worker declares."""
    from app.agent.context import (
        ContextBundle,
        ContextBundleItem,
        ContextRepresentation,
        supplied_size,
        total_supplied_size,
    )
    from app.agent.workers.model import WorkerRequest

    items = tuple(
        ContextBundleItem(
            source_id=source_id,
            source_ref=source_ref,
            representation=ContextRepresentation(representation),
            content=content,
            supplied_size=supplied_size(content),
        )
        for source_id, source_ref, representation, content in supplied
    )
    return WorkerRequest(
        worker_id=worker_id,
        capability_id=capability_id,
        unit_id="document_analysis:d1",
        context=ContextBundle(
            capability_id=capability_id,
            unit_id="document_analysis:d1",
            items=items,
            supplied_size=total_supplied_size(item.supplied_size for item in items),
        ),
    )


@builds("documents.segment_pack")
def _segment_pack(getfixture):
    from app.agent.workers.documents import DOCUMENT_SEGMENTATION_SOURCE_ID
    from app.agent.context import (
        ContextBundle,
        ContextBundleItem,
        ContextRepresentation,
        supplied_size,
        total_supplied_size,
    )
    from app.agent.workers.model import WorkerRequest

    content = {
        "document_id": "d1",
        "page_count": 2,
        "pages": [
            {"page": 1, "blank": False, "opening_lines": ["Document A", "Amount 100"]},
            {"page": 2, "blank": False, "opening_lines": ["Document B", "Amount 200"]},
        ],
    }
    items = (
        ContextBundleItem(
            source_id=DOCUMENT_SEGMENTATION_SOURCE_ID,
            source_ref="document:d1:openings",
            representation=ContextRepresentation("raw_pages"),
            content=content,
            supplied_size=supplied_size(content),
        ),
    )
    request = WorkerRequest(
        worker_id="documents.segment_pack",
        capability_id="documents.segmented",
        unit_id="document_segment:d1",
        context=ContextBundle(
            capability_id="documents.segmented",
            unit_id="document_segment:d1",
            items=items,
            supplied_size=total_supplied_size(item.supplied_size for item in items),
        ),
        unit_input={"document_id": "d1", "page_count": 2},
    )
    proposal = {
        "parts": [
            {"start_page": 1, "end_page": 1, "title": "Voucher 1"},
            {"start_page": 2, "end_page": 2, "title": "Voucher 2"},
        ]
    }
    return proposal, request


@builds("documents.classification")
def _classification(getfixture):
    from app.agent.workers.documents import DOCUMENT_CLASSIFICATION_SOURCE_ID
    from app.agent.context import (
        ContextBundle,
        ContextBundleItem,
        ContextRepresentation,
        supplied_size,
        total_supplied_size,
    )
    from app.agent.workers.model import WorkerRequest

    content = {"document_id": "d1", "text": CHUNK_TEXT}
    items = (
        ContextBundleItem(
            source_id=DOCUMENT_CLASSIFICATION_SOURCE_ID,
            source_ref="document:d1",
            representation=ContextRepresentation("document_metadata"),
            content=content,
            supplied_size=supplied_size(content),
        ),
    )
    request = WorkerRequest(
        worker_id="documents.classification",
        capability_id="documents.types_classified",
        unit_id="document_classification:d1",
        context=ContextBundle(
            capability_id="documents.types_classified",
            unit_id="document_classification:d1",
            items=items,
            supplied_size=total_supplied_size(item.supplied_size for item in items),
        ),
        unit_input={
            "document_id": "d1",
            "text": CHUNK_TEXT,
            "selectable_types": ["purchase_order", "vendor_invoice", "other"],
        },
    )
    proposal = {
        "document_type": "vendor_invoice",
        "document_type_other": "",
        "confidence": "high",
        "rationale": "The header reads Invoice and states an invoice number.",
    }
    return proposal, request


@builds("documents.evidence_read")
def _evidence_read(getfixture):
    from app.agent.workers.documents import DOCUMENT_READ_TEXT_SOURCE_ID
    from app.agent.context import (
        ContextBundle,
        ContextBundleItem,
        ContextRepresentation,
        supplied_size,
        total_supplied_size,
    )
    from app.agent.workers.model import WorkerRequest

    content = {"document_id": "d1", "text": CHUNK_TEXT, "pages": [1]}
    items = (
        ContextBundleItem(
            source_id=DOCUMENT_READ_TEXT_SOURCE_ID,
            source_ref="document:d1:reading",
            representation=ContextRepresentation("raw_pages"),
            content=content,
            supplied_size=supplied_size(content),
        ),
    )
    request = WorkerRequest(
        worker_id="documents.evidence_read",
        capability_id="documents.evidence_read",
        unit_id="evidence_read:vendor_invoice:d1",
        context=ContextBundle(
            capability_id="documents.evidence_read",
            unit_id="evidence_read:vendor_invoice:d1",
            items=items,
            supplied_size=total_supplied_size(item.supplied_size for item in items),
        ),
        unit_input={
            "document_id": "d1",
            "document_type": "vendor_invoice",
            "master_fields": [
                {"name": "invoice_number", "role": "identifier",
                 "value_type": "identifier", "cardinality": "one",
                 "verbatim": True, "confidence": "high"},
            ],
        },
    )
    # A reading that states a master field, declares one the type does not carry
    # yet, and renames one — all three channels, because the frozen shape turns
    # each array into a tuple and a validator written against ``json.loads``
    # output would see none of them.
    proposal = {
        "analysis_profile": "structured",
        "records": [
            {
                "fields": [
                    {"name": "invoice_number", "entry": 1, "value": "INV-1042",
                     "citation": "c1"},
                ]
            }
        ],
        "new_fields": [
            {
                "name": "total_amount", "role": "attribute", "value_type": "number",
                "cardinality": "one", "verbatim": True, "confidence": "high",
                "label": "Total", "reason": "The invoice states an amount due.",
                "values": [
                    {"record": 1, "entry": 1, "value": "12,480.00",
                     "citation": "c1"},
                ],
            }
        ],
        "renames": [],
        "audit_notes": [],
        "citations": [{"id": "c1", "page": 1, "excerpt": CHUNK_TEXT[:40]}],
    }
    return proposal, request


@builds("documents.analysis_structured")
def _structured(getfixture):
    from app.agent.workers.documents import DOCUMENT_STRUCTURED_SOURCE_ID
    from app.agent.context import (
        ContextBundle,
        ContextBundleItem,
        ContextRepresentation,
        supplied_size,
        total_supplied_size,
    )
    from app.agent.workers.model import WorkerRequest

    content = {"id": "ch1", "page": 1, "text": CHUNK_TEXT}
    items = (
        ContextBundleItem(
            source_id=DOCUMENT_STRUCTURED_SOURCE_ID,
            source_ref="document:d1:chunk:ch1",
            representation=ContextRepresentation("raw_pages"),
            content=content,
            supplied_size=supplied_size(content),
        ),
    )
    request = WorkerRequest(
        worker_id="documents.analysis_structured",
        capability_id="documents.analysis_chunks_ready",
        unit_id="document_chunk:d1:ch1",
        context=ContextBundle(
            capability_id="documents.analysis_chunks_ready",
            unit_id="document_chunk:d1:ch1",
            items=items,
            supplied_size=total_supplied_size(item.supplied_size for item in items),
        ),
        unit_input={
            "document_id": "d1",
            "document_type": "vendor_invoice",
            "schema_fields": [
                {"name": "invoice_number", "role": "identifier",
                 "value_type": "identifier", "cardinality": "one",
                 "verbatim": True, "confidence": "high"},
            ],
        },
    )
    proposal = {
        "analysis_profile": "structured",
        "records": [
            {
                "fields": [
                    {"name": "invoice_number", "entry": 1,
                     "value": "INV-1042", "citation": "c1"},
                ],
                "additional_fields": [],
            }
        ],
        "audit_notes": [],
        "citations": [{"id": "c1", "page": 1, "excerpt": EXCERPT}],
    }
    return proposal, request


def _text_proposal(**overrides):
    value = {
        "summary_markdown": "The order was approved and matched before payment.",
        "audit_notes_markdown": "Approval precedes payment on this voucher.",
        "citations": [{"id": "1", "page": 1, "excerpt": EXCERPT}],
    }
    value.update(overrides)
    return value


@builds("documents.analysis_chunk")
def _chunk(getfixture):
    from app.agent.workers.documents import (
        DOCUMENT_CHUNK_SOURCE_ID,
        DOCUMENT_METADATA_SOURCE_ID,
    )

    request = _documents_request(
        "documents.analysis_chunk",
        "documents.analysis_chunks_ready",
        (
            DOCUMENT_CHUNK_SOURCE_ID,
            "document:d1#ch1",
            "document_chunk",
            {"id": "ch1", "pages": [1], "text": CHUNK_TEXT},
        ),
        (
            DOCUMENT_METADATA_SOURCE_ID,
            "document:d1",
            "document_metadata",
            {"document_id": "d1", "source_sha1": SOURCE_SHA1},
        ),
    )
    return _text_proposal(), request


@builds("documents.analysis_group_merge")
def _group_merge(getfixture):
    from app.agent.workers.documents import CHUNK_ANALYSES_SOURCE_ID

    analysis = {
        "chunk_id": "AC-0001",
        "pages": [1, 2],
        "modality": "text",
        "derived_text_markdown": "",
        "summary_markdown": "The order was approved [ac01-c1].",
        "audit_notes_markdown": "Approval precedes payment [ac01-c1].",
        "citations": [{"id": "ac01-c1", "page": 1}],
    }
    request = _documents_request(
        "documents.analysis_group_merge",
        "documents.analysis_groups_merged",
        (
            CHUNK_ANALYSES_SOURCE_ID,
            "document:d1:chunk:AC-0001",
            "document_chunk",
            analysis,
        ),
    )
    proposal = {
        "summary_markdown": "Orders require approval [ac01-c1].",
        "audit_notes_markdown": "Verify approval evidence [ac01-c1].",
    }
    return proposal, request


@builds("documents.analysis_reduction")
def _reduction(getfixture):
    from app.agent.workers.documents import CHUNK_ANALYSES_SOURCE_ID

    analysis = {
        "chunk_id": "ch1",
        "derived_text_markdown": CHUNK_TEXT,
        "summary_markdown": "The order was approved.",
        "audit_notes_markdown": "Approval precedes payment.",
        "citations": [
            {
                "id": "1",
                "page": 1,
                "excerpt": EXCERPT,
                "source_sha1": SOURCE_SHA1,
            }
        ],
    }
    request = _documents_request(
        "documents.analysis_reduction",
        "documents.analysis_generated",
        (
            CHUNK_ANALYSES_SOURCE_ID,
            "document:d1#ch1",
            "document_chunk",
            analysis,
        ),
    )
    proposal = {
        "summary_markdown": "The order was approved and matched before payment.",
        "audit_notes_markdown": "Approval precedes payment on this voucher.",
    }
    return proposal, request


@builds("documents.page_transcription")
def _page_transcription(getfixture):
    from app.agent.workers.documents import (
        DOCUMENT_METADATA_SOURCE_ID,
        DOCUMENT_VISUAL_SOURCE_ID,
    )

    request = _documents_request(
        "documents.page_transcription",
        "documents.pages_transcribed",
        (
            DOCUMENT_VISUAL_SOURCE_ID,
            "document:d1#p1",
            "document_page_image",
            {"page": 1, "tile_order": 1, "media_id": "m1"},
        ),
        (
            DOCUMENT_METADATA_SOURCE_ID,
            "document:d1",
            "document_metadata",
            {"document_id": "d1", "source_sha1": SOURCE_SHA1},
        ),
    )
    proposal = {
        "transcription_markdown": CHUNK_TEXT,
        "notes": "",
    }
    return proposal, request


@builds("documents.analysis_visual_page")
def _visual(getfixture):
    from app.agent.workers.documents import (
        DOCUMENT_METADATA_SOURCE_ID,
        DOCUMENT_VISUAL_SOURCE_ID,
    )

    request = _documents_request(
        "documents.analysis_visual_page",
        "documents.analysis_chunks_ready",
        (
            DOCUMENT_VISUAL_SOURCE_ID,
            "document:d1#p1",
            "document_page_image",
            {"page": 1, "tile_order": 1, "media_id": "m1"},
        ),
        (
            DOCUMENT_METADATA_SOURCE_ID,
            "document:d1",
            "document_metadata",
            {"document_id": "d1", "source_sha1": SOURCE_SHA1},
        ),
    )
    proposal = {
        "summary_markdown": "The scanned page shows an approved order.",
        "audit_notes_markdown": "The approval signature is present.",
        "transcription_markdown": CHUNK_TEXT,
        "citations": [
            {
                "kind": "visual",
                "page": 1,
                "tile_order": 1,
                "description": "The approval signature block.",
            }
        ],
    }
    return proposal, request


def _plan_reading(cid):
    return {
        "executive_summary": {"text": "The order was approved.", "citation_ids": [cid]},
        "developments": [],
        "outlook": [],
        "uncertainties": [],
        "risk_drivers": [],
    }


@builds("plan_documents.map")
def _plan_map(getfixture):
    _, request = _chunk(getfixture)
    anchor = {"id": "c1", "page": 1, "excerpt": EXCERPT}
    return {**_plan_reading("c1"), "citations": [anchor]}, request


@builds("plan_documents.visual")
def _plan_visual(getfixture):
    proposal, request = _visual(getfixture)
    anchor = {**proposal["citations"][0], "id": "c1"}
    return {
        **_plan_reading("c1"),
        "citations": [anchor],
        "transcription_markdown": CHUNK_TEXT,
    }, request


@builds("plan_documents.group_merge")
def _plan_group(getfixture):
    _, request = _group_merge(getfixture)
    return _plan_reading("ac01-c1"), request


@builds("plan_documents.reduce")
def _plan_reduce(getfixture):
    _, request = _reduction(getfixture)
    return _plan_reading("1"), request


@builds("documents.requirement_mapping")
def _documents_requirement_mapping(_fixture):
    from app.agent.workers.documents import (
        DOCUMENT_REQUIREMENT_SOURCE_ID,
        DOCUMENT_RETRIEVAL_CANDIDATES_SOURCE_ID,
    )

    request = _documents_request(
        "documents.requirement_mapping",
        "documents.requirements_mapped",
        (
            DOCUMENT_REQUIREMENT_SOURCE_ID,
            "document:d_reg#req:abc123456789",
            "current_artifact",
            {
                "source_document": {
                    "document_id": "d_reg",
                    "title": "SBP Circular",
                    "category": "regulation",
                },
                "target_documents": [
                    {
                        "document_id": "d_pol",
                        "title": "Outsourcing Policy",
                        "category": "policy",
                    }
                ],
                "requirement": {
                    "requirement_key": "abc123456789",
                    "requirement_index": 1,
                    "actor": "Board of Directors",
                    "action": "Approve outsourcing policy annually",
                },
            },
        ),
        (
            DOCUMENT_RETRIEVAL_CANDIDATES_SOURCE_ID,
            "candidate:T1:d_pol:p3",
            "excerpt",
            {
                "candidate_id": "T1",
                "document_id": "d_pol",
                "title": "Outsourcing Policy",
                "page": 3,
                "excerpt": "The Board reviews and approves this policy annually.",
            },
        ),
    )
    proposal = {
        "verdict": "covered",
        "rationale": "Outsourcing Policy confirms annual Board approval [T1].",
        "gap": "",
        "cited_candidate_ids": ["T1"],
        "target_coverage": [
            {
                "document_id": "d_pol",
                "status": "covered",
                "summary": "Annual Board review stated.",
                "cited_candidate_ids": ["T1"],
            }
        ],
    }
    return proposal, request


@builds("documents.checklist_scope")
def _documents_checklist_scope(_fixture):
    request = _documents_request(
        "documents.checklist_scope",
        "documents.checklist_scoped",
        (
            "register",
            "requirement_register:REG-1",
            "current_artifact",
            {"register_id": "REG-1", "title": "Outsourcing Circular", "requirements": 2},
        ),
        (
            "requirements",
            "requirement:REG-1/00001:R-1",
            "current_artifact",
            {"item_id": "R-1", "position": 1, "requirement": "Approve the policy annually."},
        ),
        (
            "requirements",
            "requirement:REG-1/00002:R-2",
            "current_artifact",
            {"item_id": "R-2", "position": 2, "requirement": "Include a right-to-audit clause."},
        ),
    )
    proposal = {
        "items": [
            {"item_id": "R-1", "decision": "exclude", "reason": "About the entity's policy."},
            {
                "item_id": "R-2",
                "decision": "include",
                "question": "Does the agreement give the bank a right to audit?",
                "evidence": "The signed agreement.",
            },
        ]
    }
    return proposal, request


@builds("risk.revision")
def _risk_revision(getfixture):
    from app.agent.context.risk_scope import (
        RISK_DOCUMENTS_SOURCE_ID,
        RISK_METHODOLOGY_SOURCE_ID,
        RISK_UNIVERSE_SOURCE_ID,
    )
    from app.agent.context.model import ContextBundle, ContextBundleItem, ContextRepresentation, ContextSize
    from app.agent.workers.model import WorkerRequest

    items = (
        ContextBundleItem(
            source_id=RISK_METHODOLOGY_SOURCE_ID,
            source_ref="audit_plan:methodology:v1",
            representation=ContextRepresentation("universe_record"),
            content={
                "version": 1,
                "factors": [{"id": "operational", "name": "Operational", "scale_min": 1, "scale_max": 10, "step": 1}],
                "ratings": [{"id": "H", "label": "High", "cycle_years": 1}, {"id": "M", "label": "Medium", "cycle_years": 2}],
                "override": {"allowed": True, "direction": "any", "justification_required": True},
            },
            supplied_size=ContextSize(items=1, characters=200, estimated_tokens=50),
        ),
        ContextBundleItem(
            source_id=RISK_UNIVERSE_SOURCE_ID,
            source_ref="unit:u_epd",
            representation=ContextRepresentation("universe_record"),
            content={
                "id": "u_epd",
                "name": "Engineering & Projects",
                "factors": {"operational": 6},
                "computed_rating": "M",
            },
            supplied_size=ContextSize(items=1, characters=100, estimated_tokens=25),
        ),
        ContextBundleItem(
            source_id=RISK_DOCUMENTS_SOURCE_ID,
            source_ref="document:doc_1:page:00001",
            representation=ContextRepresentation("raw_pages"),
            content={"document_id": "doc_1", "title": "Strategy Deck", "page": 1, "text": "Branch growth."},
            supplied_size=ContextSize(items=1, characters=80, estimated_tokens=20),
        ),
    )
    bundle = ContextBundle(
        capability_id="risk.revised",
        unit_id="risk:2026:test",
        items=items,
        supplied_size=ContextSize(items=3, characters=380, estimated_tokens=95),
    )
    request = WorkerRequest(
        worker_id="risk.revision",
        capability_id="risk.revised",
        unit_id="risk:2026:test",
        context=bundle,
        unit_input={"year": 2026},
    )
    proposal = {
        "summary": "Branch growth elevates EPD.",
        "drivers": [
            {
                "ref": "driver_0",
                "action": "add",
                "area": "Strategy",
                "risk_factors": "20% branch growth",
                "assessment": "Prioritize EPD",
                "impacted_units": [{"unit_id": "u_epd", "impact": "Construction volume"}],
                "sources": ["doc_1"],
            }
        ],
        "unit_changes": [
            {
                "unit_id": "u_epd",
                "driver_ref": "driver_0",
                "factor_changes": [
                    {"factor": "operational", "from": 6, "to": 9, "reason": "Branch construction strain"}
                ],
                "rationale": "Elevated workload.",
            }
        ],
    }
    return proposal, request


# --------------------------------------------------------------------------- #
# The guard
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("worker_id", sorted(BUILDERS))
def test_semantic_validator_agrees_across_proposal_shapes(worker_id, request):
    proposal, worker_request = BUILDERS[worker_id](request.getfixturevalue)
    validator = WORKERS.get(worker_id).semantic_validator

    plain = validator(_plain(proposal), worker_request)
    frozen = validator(_frozen_json(_plain(proposal)), worker_request)

    assert _plain(frozen) == _plain(plain)


def test_every_registered_semantic_validator_is_covered():
    registered = {
        definition.worker_id
        for definition in WORKERS.all()
        if definition.semantic_validator is not None
    }

    assert set(BUILDERS) == registered
