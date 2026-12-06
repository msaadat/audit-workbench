"""Tests for Stage L (V3): multi-voucher pack segmentation (``documents.segmented``)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from app import (
    document_analysis,
    document_classification as dc,
    document_schemas,
    document_segmentation,
    documents,
    evidence,
    llm,
    workspaces,
)
from app.agent import runner, store
from app.agent.capabilities import documents as document_capabilities
from app.agent.documents_execution import build_documents_workflow_runner
from app.agent.routing import resolve_route
from app.agent.workflows import documents as documents_workflow

SAMPLE_SET_02 = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "sample-procurement"
    / "documents"
    / "samples"
    / "02_REQ2024105_PO2024105_INV2024105"
)

PACK_B_FILES = (
    "INV2024105_Signed_Payment_Voucher.pdf",
    "VINV105-2024_Invoice.pdf",
    "GRN2024105_Signed_Receipt.pdf",
    "PO2024105_Purchase_Order.pdf",
)


def _merge_pdfs(paths: list[Path]) -> bytes:
    writer = PdfWriter()
    for path in paths:
        reader = PdfReader(str(path))
        for page in reader.pages:
            writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _run_document_workflow(ws: workspaces.Workspace, document_ids: list[str]) -> dict:
    run = store.new_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": f"Analyze {len(document_ids)} document(s).",
            "goal_template": "document_analysis",
            "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
            "target_refs": [f"document:{value}" for value in document_ids],
            "generation_mode": "reuse_existing",
        },
        context={"document_ids": list(document_ids), "action": "analyze"},
    )
    assert resolve_route(ws, run) == "workflow"
    loaded = store.load_run(ws, run["id"])
    build_documents_workflow_runner(
        ws, loaded, runner.RunHandle(ws.id, loaded["id"])
    ).execute()
    return store.load_run(ws, loaded["id"])


def test_pack_b_splits_deterministically_into_four_typed_and_read_subdocuments(
    monkeypatch,
):
    """V3: real merged 4-page procurement pack splits with 0 model calls and types/reads each voucher."""
    pdf_bytes = _merge_pdfs([SAMPLE_SET_02 / name for name in PACK_B_FILES])
    ws = workspaces.create_workspace("Pack B segmentation")
    pack = documents.add_document(ws, "pack_b.pdf", pdf_bytes, category="evidence")

    # Prevent PyMuPDF layout pass from slowing down this unit test.
    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "legacy")
    extracted = documents.extract_document(ws, pack["id"])
    assert len(extracted["pages"]) == 4

    detection = document_segmentation.detect_boundaries(extracted)
    assert detection["needs_model"] is False
    assert detection["method"] == "deterministic"
    assert [part["pages"] for part in detection["parts"]] == [[1], [2], [3], [4]]

    calls: list[str] = []

    def fake_chat(messages, **kwargs):
        system = messages[0]["content"]
        tag = system.split("]", 1)[0].lstrip("[")
        calls.append(tag)
        user_text = messages[-1]["content"]
        if tag == "agent:document_pack_segmentation":
            raise AssertionError("Pack B must segment deterministically with zero model calls")
        if tag == "agent:document_classification":
            if "PAYMENT VOUCHER" in user_text:
                dtype = "payment_voucher"
            elif "TAX INVOICE" in user_text:
                dtype = "vendor_invoice"
            elif "PURCHASE ORDER" in user_text:
                dtype = "purchase_order"
            elif "GRN2024105" in user_text:
                dtype = "goods_receipt"
            else:
                dtype = "other"
            return {
                "content": json.dumps(
                    {
                        "document_type": dtype,
                        "document_type_other": None,
                        "confidence": "high",
                        "rationale": f"Identified {dtype}.",
                    }
                )
            }
        if tag == "agent:document_evidence_read":
            if "PAYMENT VOUCHER" in user_text:
                fname, val, page, excerpt = (
                    "voucher_reference",
                    "INV2024105",
                    1,
                    "PAYMENT VOUCHER",
                )
            elif "TAX INVOICE" in user_text:
                fname, val, page, excerpt = (
                    "vendor_invoice_number",
                    "VINV105-2024",
                    2,
                    "TAX INVOICE",
                )
            elif "PURCHASE ORDER" in user_text:
                fname, val, page, excerpt = (
                    "po_number",
                    "PO2024105",
                    4,
                    "PURCHASE ORDER",
                )
            else:
                fname, val, page, excerpt = (
                    "grn_number",
                    "GRN2024105",
                    3,
                    "GRN2024105",
                )
            payload = {
                "records": [{"fields": []}],
                "document_fields": [],
                "new_fields": [
                    {
                        "name": fname,
                        "role": "identifier",
                        "value_type": "identifier",
                        "cardinality": "one",
                        "scope": "record",
                        "verbatim": True,
                        "confidence": "high",
                        "label": fname.replace("_", " ").title(),
                        "reason": "Primary voucher identifier.",
                        "values": [
                            {
                                "record": 1,
                                "entry": 1,
                                "value": val,
                                "citation": "1",
                            }
                        ],
                    }
                ],
                "renames": [],
                "audit_notes": [],
                "citations": [{"id": "1", "page": page, "excerpt": excerpt}],
            }
            if kwargs.get("tools"):
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_read",
                            "type": "function",
                            "function": {
                                "name": "submit_document_reading",
                                "arguments": json.dumps(payload),
                            },
                        }
                    ],
                }
            return {"content": json.dumps(payload)}
        raise AssertionError(f"Unexpected call tag: {tag}")

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "local", "model": "test"},
    )

    finished = _run_document_workflow(ws, [pack["id"]])
    assert finished["status"] == "completed"
    assert "agent:document_pack_segmentation" not in calls

    reloaded = workspaces.load_workspace(ws.id)
    sub_ids = documents.sub_document_ids(reloaded, pack["id"])
    assert len(sub_ids) == 4
    assert [dc.document_type(reloaded, sid) for sid in sub_ids] == [
        "payment_voucher",
        "vendor_invoice",
        "goods_receipt",
        "purchase_order",
    ]
    # Parent pack was not typed or read as one giant payment voucher.
    assert not dc.is_classified(reloaded, pack["id"])

    # Each sub-document carries its parent_id, physical page range, citation pointing
    # to the parent's page, and its own separate type schema.
    for expected_page, sid in enumerate(sub_ids, start=1):
        sub_doc = next(d for d in reloaded.documents if d["id"] == sid)
        assert sub_doc["parent_id"] == pack["id"]
        assert sub_doc["page_range"] == [expected_page]
        assert document_capabilities.evidence_read_pages(reloaded, sid) == [expected_page]
        reading = document_analysis.generated_record(reloaded, sid)
        assert reading is not None
        assert reading["coverage"]["state"] == "complete"
        assert reading["coverage"]["analyzed_pages"] == [expected_page]
        assert reading["citations"][0]["page"] == expected_page
        anchor = evidence.document_anchor(sub_doc, expected_page, reading["citations"][0]["excerpt"])
        assert anchor["parent_document_id"] == pack["id"]
        assert anchor["page"] == expected_page

    # All four separate schemas stamped cleanly with 1 field each (no cross-bleed).
    for dtype, expected_field in (
        ("payment_voucher", "voucher_reference"),
        ("vendor_invoice", "vendor_invoice_number"),
        ("goods_receipt", "grn_number"),
        ("purchase_order", "po_number"),
    ):
        schema = document_schemas.get_schema(reloaded, dtype)
        assert [f["name"] for f in schema["fields"]] == [expected_field]


def test_single_voucher_file_produces_one_part_and_no_subdocuments():
    """V3: a single-voucher file (1-page or multi-page continuation) creates no sub-documents."""
    ws = workspaces.create_workspace("Single voucher no split")
    single_pdf = (SAMPLE_SET_02 / "VINV105-2024_Invoice.pdf").read_bytes()
    doc = documents.add_document(ws, "single_inv.pdf", single_pdf, category="evidence")
    extracted = documents.extract_document(ws, doc["id"])
    det = document_segmentation.detect_boundaries(extracted)
    assert det["needs_model"] is False
    assert len(det["parts"]) == 1

    # Multi-page single invoice with same ID and Page 1 of 2 / Page 2 of 2 stays 1 part.
    two_page_extracted = {
        "document_id": "d-2p",
        "source_sha1": "s",
        "extracted_text_sha1": "t",
        "pages": [
            {
                "page": 1,
                "text": "TAX INVOICE\nInvoice No: INV-8801\nLine 1\nPage 1 of 2",
            },
            {
                "page": 2,
                "text": "TAX INVOICE\nInvoice No: INV-8801\nLine 2\nPage 2 of 2",
            },
        ],
    }
    det_2p = document_segmentation.detect_boundaries(two_page_extracted)
    assert det_2p["needs_model"] is False
    assert [p["pages"] for p in det_2p["parts"]] == [[1, 2]]


def test_pack_without_titles_falls_back_to_single_bounded_model_call(monkeypatch):
    """V3: a multi-page evidence file with missing titles/IDs falls back to one model call."""
    ws = workspaces.create_workspace("Fallback model segmentation")
    doc = documents.add_document(ws, "unlabeled_pack.pdf", b"%PDF-1.4\n%%EOF", category="evidence")
    p1 = "Acme Supplies Ltd.\nPrepared by Accounts Payable\nTotal due: 1,250.00"
    p2 = "Warehouse Receiving Log\nDelivered 10 cartons in good order\nSigned by Storekeeper"
    extracted = {
        "document_id": doc["id"],
        "source_sha1": doc["sha1"],
        "source_suffix": ".pdf",
        "state": "extracted",
        "extracted_text_sha1": "unlabeled-sha1",
        "pages": [
            {"page": 1, "text": p1, "characters": len(p1), "image_only": False, "no_usable_text_no_image": False},
            {"page": 2, "text": p2, "characters": len(p2), "image_only": False, "no_usable_text_no_image": False},
        ],
    }
    documents.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "legacy")
    monkeypatch.setattr(
        documents,
        "ensure_structure",
        lambda _ws, _id: documents.cached_extraction(_ws, _id),
    )

    det = document_segmentation.detect_boundaries(extracted)
    assert det["needs_model"] is True
    assert det["reason"] == "no_deterministic_signals"

    seg_calls = 0

    def fake_chat(messages, **kwargs):
        nonlocal seg_calls
        system = messages[0]["content"]
        tag = system.split("]", 1)[0].lstrip("[")
        user_text = messages[-1]["content"]
        if tag == "agent:document_pack_segmentation":
            seg_calls += 1
            return {
                "content": json.dumps(
                    {
                        "parts": [
                            {"start_page": 1, "end_page": 1, "title": "Invoice"},
                            {"start_page": 2, "end_page": 2, "title": "Receiving Log"},
                        ]
                    }
                )
            }
        if tag == "agent:document_classification":
            dtype = "vendor_invoice" if "Acme Supplies" in user_text else "goods_receipt"
            return {
                "content": json.dumps(
                    {
                        "document_type": dtype,
                        "document_type_other": None,
                        "confidence": "high",
                        "rationale": f"Matched {dtype}.",
                    }
                )
            }
        if tag == "agent:document_evidence_read":
            if "Acme Supplies" in user_text:
                fname, vtype, val, page, ex = "supplier_name", "text", "Acme Supplies Ltd.", 1, "Acme Supplies Ltd."
            else:
                fname, vtype, val, page, ex = "received_qty", "number", "10 cartons", 2, "Delivered 10 cartons"
            payload = {
                "records": [{"fields": []}],
                "document_fields": [],
                "new_fields": [
                    {
                        "name": fname,
                        "role": "attribute",
                        "value_type": vtype,
                        "cardinality": "one",
                        "scope": "record",
                        "verbatim": True,
                        "confidence": "high",
                        "label": fname,
                        "reason": "Stated fact.",
                        "values": [{"record": 1, "entry": 1, "value": val, "citation": "1"}],
                    }
                ],
                "renames": [],
                "audit_notes": [],
                "citations": [{"id": "1", "page": page, "excerpt": ex}],
            }
            if kwargs.get("tools"):
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_read",
                            "type": "function",
                            "function": {
                                "name": "submit_document_reading",
                                "arguments": json.dumps(payload),
                            },
                        }
                    ],
                }
            return {"content": json.dumps(payload)}
        raise AssertionError(f"Unexpected tag: {tag}")

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "local", "model": "test"},
    )

    finished = _run_document_workflow(ws, [doc["id"]])
    assert finished["status"] == "completed"
    assert seg_calls == 1

    reloaded = workspaces.load_workspace(ws.id)
    sub_ids = documents.sub_document_ids(reloaded, doc["id"])
    assert len(sub_ids) == 2
    assert [dc.document_type(reloaded, sid) for sid in sub_ids] == [
        "vendor_invoice",
        "goods_receipt",
    ]

    # Removing the parent cleans up all child sub-documents and segmentation sidecar.
    documents.remove_document(reloaded, doc["id"])
    after_remove = workspaces.load_workspace(ws.id)
    assert after_remove.documents == []
    assert document_segmentation.load_segmentation(after_remove, doc["id"]) is None


def test_scanned_pack_d_segments_deterministically_from_page_transcripts():
    """V3: Pack D (4-page fully scanned pack) segments cleanly once per-page transcripts exist."""
    extracted = {
        "document_id": "pack-d",
        "source_sha1": "pack-d-sha",
        "extracted_text_sha1": "empty",
        "pages": [
            {
                "page": 1,
                "text": "",
                "image_only": True,
                "transcript": {
                    "markdown": "# PAYMENT VOUCHER\n\nVoucher reference: INV2024105\nAmount PKR 2,900,000.00",
                    "blank_page": False,
                },
            },
            {
                "page": 2,
                "text": "",
                "image_only": True,
                "transcript": {
                    "markdown": "# TAX INVOICE\n\nVendor invoice: VINV105-2024\nVendor: Vertex IT Hardware",
                    "blank_page": False,
                },
            },
            {
                "page": 3,
                "text": "",
                "image_only": True,
                "transcript": {
                    "markdown": "GRN / receipt number GRN2024105\nPurchase order PO2024105\nQuantity received 17",
                    "blank_page": False,
                },
            },
            {
                "page": 4,
                "text": "",
                "image_only": True,
                "transcript": {
                    "markdown": "# PURCHASE ORDER\n\nOrder reference: PO2024105\nStatus Closed",
                    "blank_page": False,
                },
            },
        ],
    }
    det = document_segmentation.detect_boundaries(extracted)
    assert det["needs_model"] is False
    assert det["method"] == "deterministic"
    assert [part["pages"] for part in det["parts"]] == [[1], [2], [3], [4]]


def test_splitting_a_pack_already_read_whole_warns_that_its_reading_shapes_the_vocabulary(
    monkeypatch,
):
    """A pack read as one voucher before it was split leaves that reading in
    its type's master, which only grows. Segmentation records the type and the
    run says to revise that type's vocabulary."""
    from app import document_classification, document_masters

    pdf_bytes = _merge_pdfs([SAMPLE_SET_02 / name for name in PACK_B_FILES])
    ws = workspaces.create_workspace("Pack B read before split")
    pack = documents.add_document(ws, "pack_b.pdf", pdf_bytes, category="evidence")
    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "legacy")
    documents.extract_document(ws, pack["id"])
    document_classification.assign(
        ws, pack["id"], "payment_voucher", assigned_by="auditor", confidence="high"
    )
    document_masters.apply_reading(
        ws,
        "payment_voucher",
        document_id=pack["id"],
        new_fields=[
            {
                "name": "voucher_reference",
                "role": "identifier",
                "value_type": "identifier",
                "cardinality": "one",
                "verbatim": True,
                "confidence": "high",
                "label": "Voucher reference",
                "values": [{"record": 1, "entry": 1, "value": "INV2024105", "citation": "1"}],
            }
        ],
        filled={"voucher_reference": 1},
    )

    def no_model(messages, **kwargs):
        raise AssertionError("Pack B segments with no model call")

    monkeypatch.setattr(llm, "chat", no_model)
    run = store.new_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": "Segment the pack.",
            "goal_template": "document_analysis",
            "requested_outcomes": ["documents.segmented"],
            "target_refs": [f"document:{pack['id']}"],
            "generation_mode": "reuse_existing",
        },
        context={"document_ids": [pack["id"]], "action": "analyze"},
    )
    assert resolve_route(ws, run) == "workflow"
    loaded = store.load_run(ws, run["id"])
    build_documents_workflow_runner(
        ws, loaded, runner.RunHandle(ws.id, loaded["id"])
    ).execute()
    finished = store.load_run(ws, loaded["id"])

    record = document_segmentation.load_segmentation(workspaces.Workspace(ws.root), pack["id"])
    assert record["superseded_reading_type"] == "payment_voucher"
    assert any(
        "read as one payment_voucher before it was split" in str(warning)
        and "Revise that type's vocabulary" in str(warning)
        for warning in finished.get("warnings") or []
    ), finished.get("warnings")
