#!/usr/bin/env python3
"""Rebuild the four V5 evidence test vouchers and check evidence acceptance.

Builds four realistic test vouchers directly from
``docs/sample-procurement/documents/samples/02_REQ2024105_PO2024105_INV2024105/``:

- **A** (`voucher_a_scanned_invoice.pdf`): 1-page scanned vendor invoice
  (rasterized at 150 dpi, no text layer).
- **B** (`voucher_b_pack_text.pdf`): 4-page born-digital pack combining
  payment voucher, vendor invoice, goods receipt note, and purchase order.
- **C** (`voucher_c_mixed_pack.pdf`): 3-page mixed pack — born-digital payment
  voucher on page 1 followed by scanned invoice (page 2) and scanned receipt
  (page 3).
- **D** (`voucher_d_pack_scanned.pdf`): 4-page fully scanned version of Pack B
  (all pages rasterized at 150 dpi, no text layer).

Usage:
    # Build fixtures and run offline structural checks only (zero model calls):
    uv run --no-project python backend/scripts/evidence_vouchers_acceptance.py \\
        --build-only --output-dir /tmp/evidence-fixtures

    # Copy procurementsol, import vouchers A-D, run document analysis, and check acceptance:
    uv run --no-project python backend/scripts/evidence_vouchers_acceptance.py \\
        --workspace Workspaces/Users/local/Workspaces/procurementsol \\
        --copy-to /tmp/procurementsol_v5_check --run
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
from pathlib import Path

from PIL import Image
from pypdf import PdfReader, PdfWriter

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

DEFAULT_SAMPLE_DIR = (
    REPO_ROOT
    / "docs"
    / "sample-procurement"
    / "documents"
    / "samples"
    / "02_REQ2024105_PO2024105_INV2024105"
)

PAYMENT_VOUCHER_PDF = "INV2024105_Signed_Payment_Voucher.pdf"
INVOICE_PDF = "VINV105-2024_Invoice.pdf"
RECEIPT_PDF = "GRN2024105_Signed_Receipt.pdf"
PURCHASE_ORDER_PDF = "PO2024105_Purchase_Order.pdf"


def _render_pdf_pages_as_images(pdf_path: Path, dpi: int = 150) -> list[Image.Image]:
    """Rasterize every page of ``pdf_path`` at ``dpi`` with no text layer."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        pdf = pdfium.PdfDocument(str(pdf_path))
        scale = float(dpi) / 72.0
        images: list[Image.Image] = []
        try:
            for index in range(len(pdf)):
                bitmap = pdf[index].render(scale=scale)
                images.append(bitmap.to_pil().convert("RGB"))
        finally:
            pdf.close()
        return images
    except Exception:
        import pymupdf  # type: ignore[import-not-found]

        doc = pymupdf.open(str(pdf_path))
        images = []
        try:
            for page in doc:
                pix = page.get_pixmap(dpi=dpi)
                images.append(
                    Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                )
        finally:
            doc.close()
        return images


def _images_to_pdf_bytes(images: list[Image.Image]) -> bytes:
    if not images:
        raise ValueError("At least one rendered image is required.")
    buf = io.BytesIO()
    images[0].save(
        buf,
        format="PDF",
        resolution=150.0,
        save_all=True,
        append_images=images[1:],
    )
    return buf.getvalue()


def _merge_pdf_sources(sources: list[Path | bytes]) -> bytes:
    writer = PdfWriter()
    for src in sources:
        reader = (
            PdfReader(io.BytesIO(src))
            if isinstance(src, bytes)
            else PdfReader(str(src))
        )
        for page in reader.pages:
            writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def build_test_vouchers(
    sample_dir: Path = DEFAULT_SAMPLE_DIR,
    output_dir: Path | None = None,
    *,
    dpi: int = 150,
) -> dict[str, Path]:
    """Build test vouchers A, B, C, and D from ``sample_dir`` into ``output_dir``."""
    pv = sample_dir / PAYMENT_VOUCHER_PDF
    inv = sample_dir / INVOICE_PDF
    grn = sample_dir / RECEIPT_PDF
    po = sample_dir / PURCHASE_ORDER_PDF
    for path in (pv, inv, grn, po):
        if not path.is_file():
            raise FileNotFoundError(f"Missing sample voucher PDF: {path}")

    target_dir = output_dir or (REPO_ROOT / "tmp_evidence_fixtures")
    target_dir.mkdir(parents=True, exist_ok=True)

    inv_scan = _images_to_pdf_bytes(_render_pdf_pages_as_images(inv, dpi=dpi))
    grn_scan = _images_to_pdf_bytes(_render_pdf_pages_as_images(grn, dpi=dpi))
    pv_scan = _images_to_pdf_bytes(_render_pdf_pages_as_images(pv, dpi=dpi))
    po_scan = _images_to_pdf_bytes(_render_pdf_pages_as_images(po, dpi=dpi))

    outputs = {
        "A": target_dir / "voucher_a_scanned_invoice.pdf",
        "B": target_dir / "voucher_b_pack_text.pdf",
        "C": target_dir / "voucher_c_mixed_pack.pdf",
        "D": target_dir / "voucher_d_pack_scanned.pdf",
    }
    outputs["A"].write_bytes(inv_scan)
    outputs["B"].write_bytes(_merge_pdf_sources([pv, inv, grn, po]))
    outputs["C"].write_bytes(_merge_pdf_sources([pv, inv_scan, grn_scan]))
    outputs["D"].write_bytes(_merge_pdf_sources([pv_scan, inv_scan, grn_scan, po_scan]))
    return outputs


def verify_acceptance(
    workspace_root: Path,
    voucher_doc_ids: dict[str, str],
    baseline_readings: dict[str, dict] | None = None,
) -> dict:
    """Verify V1-V5 evidence acceptance criteria on a workspace."""
    from app import (
        document_analysis,
        document_classification as dc,
        document_schemas,
        documents,
        workspaces,
    )

    ws = workspaces.Workspace(workspace_root)
    checks: dict[str, dict] = {}

    # 1. Voucher A (scanned invoice): typed and read.
    a_id = voucher_doc_ids["A"]
    a_type = dc.document_type(ws, a_id)
    a_read = document_analysis.generated_record(ws, a_id)
    checks["voucher_a_scan"] = {
        "passed": a_type == "vendor_invoice" and a_read is not None and bool(a_read.get("records")),
        "document_type": a_type,
        "has_reading": a_read is not None,
    }

    # 2. Voucher B (born-digital 4-page pack): split into 4 typed, read sub-documents.
    b_subs = documents.sub_document_ids(ws, voucher_doc_ids["B"])
    b_types = [dc.document_type(ws, sid) for sid in b_subs]
    checks["voucher_b_pack"] = {
        "passed": len(b_subs) == 4
        and set(b_types)
        == {"payment_voucher", "vendor_invoice", "goods_receipt", "purchase_order"}
        and all(document_analysis.generated_record(ws, sid) is not None for sid in b_subs),
        "sub_documents": len(b_subs),
        "types": b_types,
    }

    # 3. Voucher C (mixed pages): either pages 2-3 produced fields (or split), or reported partial/supplied_not_read.
    c_id = voucher_doc_ids["C"]
    c_subs = documents.sub_document_ids(ws, c_id)
    if len(c_subs) >= 2:
        c_passed = all(
            document_analysis.generated_record(ws, sid) is not None for sid in c_subs
        )
        c_detail = {"split_sub_documents": len(c_subs)}
    else:
        c_rec = document_analysis.generated_record(ws, c_id) or {}
        c_cov = c_rec.get("coverage") or {}
        analyzed = set(c_cov.get("analyzed_pages") or [])
        omitted_reasons = {
            (int(o.get("page") or 0), str(o.get("reason") or ""))
            for o in c_cov.get("omissions") or []
        }
        c_passed = {2, 3}.issubset(analyzed) or (
            c_cov.get("state") == "partial"
            and any(r == "supplied_not_read" for _, r in omitted_reasons)
        )
        c_detail = {"coverage": c_cov}
    checks["voucher_c_mixed"] = {"passed": c_passed, **c_detail}

    # 4. Voucher D (fully scanned 4-page pack): transcribed and split into 4 typed, read sub-documents.
    d_subs = documents.sub_document_ids(ws, voucher_doc_ids["D"])
    d_types = [dc.document_type(ws, sid) for sid in d_subs]
    checks["voucher_d_scanned_pack"] = {
        "passed": len(d_subs) == 4
        and set(d_types)
        == {"payment_voucher", "vendor_invoice", "goods_receipt", "purchase_order"}
        and all(document_analysis.generated_record(ws, sid) is not None for sid in d_subs),
        "sub_documents": len(d_subs),
        "types": d_types,
    }

    # 5. Schema stability: payment_voucher keeps version 1 and does not balloon past 14 fields.
    pv_schema = document_schemas.load_schema(ws, "payment_voucher") or {}
    checks["payment_voucher_schema"] = {
        "passed": int(pv_schema.get("schema_version") or 0) == 1
        and len(pv_schema.get("fields") or []) <= 14,
        "schema_version": pv_schema.get("schema_version"),
        "field_count": len(pv_schema.get("fields") or []),
        "held_fields": len(pv_schema.get("held_fields") or []),
    }

    # 6. No regression on baseline born-digital readings when supplied.
    if baseline_readings is not None:
        mismatches = []
        for doc_id, before_records in baseline_readings.items():
            after = (document_analysis.generated_record(ws, doc_id) or {}).get("records")
            if after != before_records:
                mismatches.append(doc_id)
        checks["baseline_no_regression"] = {
            "passed": not mismatches,
            "checked": len(baseline_readings),
            "mismatches": mismatches,
        }

    return {
        "passed": all(item["passed"] for item in checks.values()),
        "checks": checks,
    }


def give_copy_its_own_identity(copy_root: Path) -> dict:
    """Stamp a fresh ``uid`` on a copied workspace so it is not its source.

    A copy keeps the source's manifest, and the uid is what the registry,
    URLs and ``open_workspace`` resolve by: a copy placed under the data root
    would otherwise register as the workspace it was copied from. The legacy
    slug goes too, since two workspaces answering one old link is the same
    ambiguity. Returns the updated manifest.
    """

    from app import registry, workspace_manifest

    source = workspace_manifest.read(copy_root)
    uid = registry.new_workspace_uid()
    name = str(source.get("name") or copy_root.name)
    return workspace_manifest.update(
        copy_root,
        id=uid,
        uid=uid,
        legacy_slug=None,
        name=f"{name} (acceptance copy)",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build V5 evidence test vouchers and run evidence acceptance checks."
    )
    parser.add_argument(
        "--sample-dir",
        type=Path,
        default=DEFAULT_SAMPLE_DIR,
        help="Directory holding the sample procurement voucher PDFs.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Where to write the rebuilt voucher A-D fixture PDFs.",
    )
    parser.add_argument(
        "--build-only",
        action="store_true",
        help="Only rebuild fixtures and run offline structural checks (zero model calls).",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Path to source procurementsol workspace directory to copy.",
    )
    parser.add_argument(
        "--copy-to",
        type=Path,
        default=None,
        help="Destination directory for the scratch copy of --workspace.",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Execute the live document workflow on vouchers A-D inside the copied workspace.",
    )
    args = parser.parse_args(argv)

    fixtures = build_test_vouchers(args.sample_dir, args.output_dir)
    summary = {
        key: {
            "path": str(path),
            "pages": len(PdfReader(str(path)).pages),
            "bytes": path.stat().st_size,
        }
        for key, path in fixtures.items()
    }
    if args.build_only or args.workspace is None:
        print(json.dumps({"fixtures": summary}, indent=2))
        return 0

    if args.copy_to is None:
        raise SystemExit("--copy-to is required when --workspace is given.")
    source_root = args.workspace.resolve()
    copy_root = args.copy_to.resolve()
    # The copy is deleted and rewritten; never let that path be, or sit
    # inside, the workspace it copies (or the other way round).
    if (
        copy_root == source_root
        or copy_root.is_relative_to(source_root)
        or source_root.is_relative_to(copy_root)
    ):
        raise SystemExit("--copy-to must be a separate directory from --workspace.")
    if args.copy_to.exists():
        shutil.rmtree(args.copy_to)
    shutil.copytree(args.workspace, args.copy_to)
    give_copy_its_own_identity(args.copy_to)

    from app import document_analysis, documents, llm, workspaces
    from app.agent import runner, store
    from app.agent.documents_execution import build_documents_workflow_runner
    from app.agent.routing import resolve_route
    from app.agent.workflows import documents as documents_workflow

    ws = workspaces.Workspace(args.copy_to)
    baseline = {
        str(doc["id"]): (document_analysis.generated_record(ws, str(doc["id"])) or {}).get(
            "records"
        )
        for doc in ws.documents
        if document_analysis.generated_record(ws, str(doc["id"])) is not None
    }
    voucher_ids: dict[str, str] = {}
    for key, path in fixtures.items():
        added = documents.add_document(
            ws, path.name, path.read_bytes(), category="evidence"
        )
        voucher_ids[key] = str(added["id"])

    if args.run:
        run = store.new_command_run(
            ws,
            "auto",
            {
                "source": "script",
                "text": "Analyze V5 evidence test vouchers A-D.",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{doc_id}" for doc_id in voucher_ids.values()],
                "generation_mode": "reuse_existing",
            },
            context={"document_ids": list(voucher_ids.values()), "action": "analyze"},
        )
        # As ``runner.start_command_run`` does, before routing: the route's
        # scope reads the vision profile (``vision_configured``) from here.
        run["model_profiles"] = llm.model_profile_snapshot()
        run["model_profiles_snapshotted"] = True
        store.save_run(ws, run)
        resolve_route(ws, run)
        loaded = store.load_run(ws, run["id"])
        build_documents_workflow_runner(
            ws, loaded, runner.RunHandle(ws.id, loaded["id"])
        ).execute()

    report = verify_acceptance(args.copy_to, voucher_ids, baseline_readings=baseline)
    print(json.dumps({"fixtures": summary, "voucher_ids": voucher_ids, "acceptance": report}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
