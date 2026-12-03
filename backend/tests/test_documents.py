import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import documents, evidence, llm, methodology, workspaces
from app.main import create_app


def _docx(text: str) -> bytes:
    content = io.BytesIO()
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>'
    )
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return content.getvalue()


def test_text_docx_and_image_extraction_cache():
    ws = workspaces.create_workspace("Document extraction")
    text = documents.add_document(ws, "policy.txt", b"Control owners review exceptions every month.")
    extracted = documents.extract_document(ws, text["id"])
    assert extracted["pages"][0]["text"].startswith("Control owners")
    assert extracted["state"] == "extracted"
    assert documents.cache_path(ws, text["id"]).exists()

    docx = documents.add_document(ws, "minutes.docx", _docx("The committee approved the remediation plan."))
    assert "remediation" in documents.preview(ws, docx["id"])["pages"][0]["text"]

    image = documents.add_document(ws, "receipt.png", b"not-decoded-by-text-extraction")
    page = documents.preview(ws, image["id"])["pages"][0]
    assert page["image_only"] is True
    assert image["text_state"] == "image_only"


def test_document_replacement_is_explicit_and_keeps_stable_id():
    ws = workspaces.create_workspace("Document replacement")
    first = documents.add_document(ws, "policy.txt", b"Version one policy")
    anchor = evidence.document_anchor(first, 1, "Version one", generated_by="test")
    with pytest.raises(workspaces.WorkspaceError, match="Confirm replacement"):
        documents.add_document(ws, "policy.txt", b"Version two policy")

    replaced = documents.add_document(
        ws, "policy.txt", b"Version two policy", replace=True,
    )

    assert replaced["id"] == first["id"]
    assert len(ws.documents) == 1
    assert "version" not in replaced and "supersedes" not in replaced
    assert documents.preview(ws, replaced["id"])["pages"][0]["text"] == "Version two policy"
    assert anchor["source_id"] == replaced["id"]
    assert anchor["source_sha1"] != replaced["sha1"]


def test_legacy_document_version_chain_hydrates_only_current_record():
    ws = workspaces.create_workspace("Legacy document versions")
    first = documents.add_document(ws, "policy.txt", b"Old policy")
    latest = {
        **first,
        "id": "latestdoc1",
        "sha1": "new-content-hash",
        "version": 2,
        "supersedes": first["id"],
    }
    first.update(version=1, supersedes=None)
    ws.documents.append(latest)
    ws.save()

    reloaded = workspaces.load_workspace(ws.id)

    assert [item["id"] for item in reloaded.documents] == [latest["id"]]
    assert "version" not in reloaded.documents[0]
    assert "supersedes" not in reloaded.documents[0]


def test_document_classification_can_be_updated():
    ws = workspaces.create_workspace("Document classification")
    doc = documents.add_document(ws, "agreement.txt", b"Supplier terms", category="background")

    updated = documents.update_document(ws, doc["id"], {"category": "policy"})

    assert updated["category"] == "policy"
    assert workspaces.load_workspace(ws.id).documents[0]["category"] == "policy"
    with pytest.raises(workspaces.WorkspaceError, match="Unknown document category"):
        documents.update_document(ws, doc["id"], {"category": "invalid"})


def test_prompt_content_selects_pages_without_masking_or_optin():
    ws = workspaces.create_workspace("Document context")
    doc = documents.add_document(ws, "contact.txt", b"Contact jane@example.com or +1 202 555 0188.")
    result = documents.prompt_content(ws, doc["id"], pages=[1])
    assert result["pages"][0]["text"] == "Contact jane@example.com or +1 202 555 0188."
    assert result["source_sha1"] == doc["sha1"]
    with pytest.raises(workspaces.WorkspaceError):
        documents.prompt_content(ws, doc["id"], pages=[])


def test_assistant_document_context_shares_budget_and_reports_trimming():
    ws = workspaces.create_workspace("Assistant document budget")
    first = documents.add_document(ws, "first.txt", b"A" * 120)
    second = documents.add_document(ws, "second.txt", b"B" * 20)
    context = documents.assistant_document_context(
        ws, [first["id"], second["id"], first["id"]], max_characters=60,
    )

    assert [item["document_id"] for item in context["manifest"]] == [first["id"], second["id"]]
    assert sum(item["characters_included"] for item in context["manifest"]) == 60
    assert context["trimmed"] is True
    assert context["manifest"][1]["characters_included"] == 20


def test_doc_chat_creates_citations_and_content_free_activity(monkeypatch):
    ws = workspaces.create_workspace("Document Q&A")
    doc = documents.add_document(ws, "policy.txt", b"Invoices require approval by the finance director before payment.")
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(messages)
        return {"content": json.dumps({"answer": "Finance director approval is required.", "citations": [{"page": 1, "excerpt": "Invoices require approval by the finance director before payment."}]})}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "agent_status", lambda: {"provider": "fake", "model": "fake", "configured": True})
    result = documents.document_chat(ws, doc["id"], "Who approves invoices?", [1])
    assert result["citations"][0]["source_sha1"] == doc["sha1"]
    assert "finance director" in calls[0][1]["content"]
    activity = documents.activities(ws)["items"][0]
    serialized = json.dumps(activity)
    assert activity["document_ids"] == [doc["id"]]
    assert "finance director" not in serialized


def test_doc_chat_repairs_malformed_citation_array(monkeypatch):
    ws = workspaces.create_workspace("Document Q&A repair")
    doc = documents.add_document(
        ws, "policy.txt", b"Invoices require approval by the finance director before payment."
    )
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            return {"content": json.dumps({"answer": "Finance director.", "citations": "page one"})}
        return {"content": json.dumps({
            "answer": "Finance director approval is required.",
            "citations": [{
                "page": 1,
                "excerpt": "Invoices require approval by the finance director before payment.",
            }],
        })}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm, "agent_status",
        lambda: {"provider": "fake", "model": "fake", "configured": True},
    )
    result = documents.document_chat(
        ws, doc["id"], "Who approves invoices?", [1]
    )

    assert len(calls) == 2
    assert result["citations"][0]["source_sha1"] == doc["sha1"]
    assert "previous response could not be used" in calls[1][1]["content"]


def test_legacy_evidence_hydrates_and_new_writes_are_typed():
    ws = workspaces.create_workspace("Legacy anchors")
    procedure = ws.add_procedure({"objective": "Inspect evidence"})
    ws.work_program[0]["evidence_refs"] = ["analysis:old-result"]
    ws.save()
    reloaded = workspaces.load_workspace(ws.id)
    assert reloaded.work_program[0]["evidence_refs"][0]["legacy_ref"] == "analysis:old-result"
    with pytest.raises(workspaces.WorkspaceError):
        reloaded.update_procedure(procedure["id"], {"evidence_refs": ["analysis:new-result"]})


def test_methodology_pack_versions_and_lexical_citations():
    ws = workspaces.create_workspace("Methodology")
    first = methodology.save_pack(ws, "Internal Audit Guide", "# Sampling\nUse a documented random seed.")
    second = methodology.save_pack(ws, "Internal Audit Guide", "# Sampling\nUse a reproducible documented random seed.")
    assert first["version"] == 1 and second["version"] == 2
    result = methodology.search(ws, "reproducible seed")[0]
    assert result["pack_name"] == "Internal Audit Guide"
    assert result["version"] == 2
    assert result["section"] == "Sampling"


def test_document_and_knowledge_apis(monkeypatch):
    client = TestClient(create_app())
    workspace_id = client.post("/api/workspaces", json={"name": "Document API"}).json()["id"]
    base = f"/api/workspaces/{workspace_id}"
    upload = client.post(f"{base}/documents", files={"files": ("policy.txt", b"Policy evidence", "text/plain")})
    assert upload.status_code == 200
    assert upload.json()["suggested_actions"][0]["agent_kind"] == "planning"
    doc = upload.json()["added"][0]
    conflict = client.post(f"{base}/documents", files={"files": ("policy.txt", b"Changed policy", "text/plain")})
    assert conflict.status_code == 400
    replacement = client.post(
        f"{base}/documents",
        data={"replace": "true"},
        files={"files": ("policy.txt", b"Changed policy", "text/plain")},
    )
    assert replacement.status_code == 200
    assert replacement.json()["replaced"][0]["id"] == doc["id"]
    assert len(replacement.json()["items"]) == 1
    assert client.get(f"{base}/documents/{doc['id']}/preview").json()["pages"][0]["text"] == "Changed policy"
    assert client.post(f"{base}/doc-chat", json={"document_id": doc["id"], "question": "What?", "pages": [1]}).status_code == 503
    assert client.patch(f"{base}/settings", json={}).status_code == 405
    pack = client.post(
        f"{base}/knowledge-packs",
        data={"name": "Firm Guide", "scope": "workspace"},
        files={"file": ("guide.md", b"# Controls\nReview access quarterly.", "text/markdown")},
    )
    assert pack.status_code == 200
    assert client.get(f"{base}/knowledge-packs/search", params={"q": "quarterly access"}).json()["items"][0]["citation"].startswith("Firm Guide")


def test_prompt_modules_do_not_read_extraction_cache_directly():
    root = Path(__file__).resolve().parents[1] / "app"
    paths = [root / "agent" / "prompts.py", root / "assistant.py"]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert ".extracted" not in text
        assert "cache_path(" not in text


# -------------------------------------------------------------- document media
def _image_bytes(size: tuple[int, int], *, file_format: str = "PNG") -> bytes:
    from io import BytesIO
    from PIL import Image

    image = Image.new("RGB", size, "white")
    output = BytesIO()
    image.save(output, format=file_format)
    return output.getvalue()


def test_wide_image_preparation_is_bounded_ordered_and_content_free():
    import json
    from app import document_media

    workspace = workspaces.create_workspace("Wide visual source")
    document = documents.add_document(
        workspace, "org-chart.png", _image_bytes((6_000, 1_000))
    )
    handles = document_media.prepare_document_page(workspace, document["id"], 1)

    assert [item["tile_order"] for item in handles] == list(range(len(handles)))
    assert handles[0]["variant"] == "overview"
    assert any(item["variant"] == "detail" for item in handles)
    assert len(handles) <= document_media.PREPARATION_POLICY["max_parts"]
    assert sum(item["pixel_count"] for item in handles) <= document_media.PREPARATION_POLICY["max_pixels"]
    assert sum(item["prepared_byte_count"] for item in handles) <= document_media.PREPARATION_POLICY["max_bytes"]
    assert len({item["prepared_set_hash"] for item in handles}) == 1
    serialized = json.dumps(handles)
    assert "base64" not in serialized
    assert "data:image" not in serialized
    assert str(workspace.root) not in serialized


def test_pdf_page_is_rendered_to_normalized_png():
    from app import document_media

    workspace = workspaces.create_workspace("Scanned PDF")
    document = documents.add_document(
        workspace, "scan.pdf", _image_bytes((800, 1_100), file_format="PDF")
    )
    handles = document_media.prepare_document_page(workspace, document["id"], 1)

    assert handles
    assert handles[0]["mime"] == "image/png"
    assert handles[0]["page"] == 1
    assert handles[0]["prepared_sha256"].startswith("sha256:")


def test_missing_prepared_file_is_typed_failure_not_reprepared():
    from app import document_media

    workspace = workspaces.create_workspace("Missing prepared media")
    document = documents.add_document(
        workspace, "scan.png", _image_bytes((640, 480))
    )
    handles = document_media.prepare_document_page(workspace, document["id"], 1)
    missing = workspace.root / "Documents" / ".prepared" / f"{handles[0]['cache_key']}.png"
    missing.unlink()

    with pytest.raises(
        document_media.MediaPreparationError,
        match="recorded for this source is missing",
    ):
        document_media.prepare_document_page(workspace, document["id"], 1)
    assert not missing.exists()


# ---------------------------------------------- Stage B: structured extraction
def _require_pymupdf4llm():
    pytest.importorskip("pymupdf")
    pytest.importorskip("pymupdf4llm")


def _structured_pdf_fixture(*, with_blank_second_page: bool = False) -> bytes:
    import pymupdf

    pdf = pymupdf.open()
    try:
        page = pdf.new_page(width=595, height=842)
        page.insert_text((72, 90), "1. Procurement Policy", fontsize=20)
        page.insert_text(
            (72, 130),
            "All vendor engagements above USD 50,000 require documented Finance Director approval.",
            fontsize=11,
        )
        page.insert_text((72, 175), "1.1 Approval Thresholds", fontsize=15)
        page.insert_text(
            (72, 205),
            "Department heads may approve purchases up to USD 10,000 before commitment.",
            fontsize=11,
        )
        if with_blank_second_page:
            page2 = pdf.new_page(width=595, height=842)
            page2.insert_image(page2.rect, stream=_image_bytes((400, 300)))
        return pdf.tobytes()
    finally:
        pdf.close()


def _structured_docx_fixture() -> bytes:
    from io import BytesIO
    import zipfile

    docx_xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>"
        "<w:body>"
        "<w:p><w:pPr><w:pStyle w:val='Heading1'/></w:pPr><w:r><w:t>1. Purpose</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>All purchases require approval before commitment.</w:t></w:r></w:p>"
        "<w:p><w:pPr><w:pStyle w:val='Heading2'/></w:pPr><w:r><w:t>1.1 Thresholds</w:t></w:r></w:p>"
        "<w:tbl>"
        "<w:tr><w:tc><w:p><w:r><w:t>Role</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>Limit</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:tr><w:tc><w:p><w:r><w:t>CFO</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>50,000</w:t></w:r></w:p></w:tc></w:tr>"
        "</w:tbl>"
        "</w:body></w:document>"
    )
    content_types = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
        "<Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>"
        "<Default Extension='xml' ContentType='application/xml'/>"
        "<Override PartName='/word/document.xml' ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'/>"
        "</Types>"
    )
    rels = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
        "<Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument' Target='word/document.xml'/>"
        "</Relationships>"
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", docx_xml)
    return buf.getvalue()


def test_upload_stays_fast_and_text_ready_adds_structure_without_moving_sha1(monkeypatch):
    _require_pymupdf4llm()
    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "auto")
    ws = workspaces.create_workspace("Structured PDF extraction")
    doc = documents.add_document(ws, "policy.pdf", _structured_pdf_fixture())

    # Upload runs pypdf only: the layout model never runs inside the request.
    legacy = documents.cached_extraction(ws, doc["id"])
    assert legacy["layout_version"] == 1
    assert "markdown" not in legacy["pages"][0]
    assert "regions" not in legacy["pages"][0]
    legacy_text = legacy["pages"][0]["text"]
    legacy_sha = legacy["extracted_text_sha1"]
    assert documents.document_needs_structure(ws, doc["id"])

    structured = documents.ensure_structure(ws, doc["id"])
    assert structured["layout_version"] == documents.LAYOUT_VERSION == 2
    assert not documents.document_needs_structure(ws, doc["id"])
    assert structured["extracted_text_sha1"] == legacy_sha
    page = structured["pages"][0]
    assert page["text"] == legacy_text
    assert "Procurement Policy" in page["markdown"]
    assert isinstance(page["regions"], list) and page["regions"]
    assert all(
        {"class", "bbox", "area_share"} <= set(region)
        for region in page["regions"]
    )
    assert 0.0 <= page["picture_share"] <= 1.0
    assert isinstance(page["headings"], list)
    assert any("Procurement Policy" in h["text"] for h in page["headings"])


def test_ensure_structure_upgrades_v1_pdf_and_preserves_sha1_and_transcript(monkeypatch):
    _require_pymupdf4llm()
    ws = workspaces.create_workspace("Lazy PDF upgrade")
    doc = documents.add_document(
        ws, "policy-mixed.pdf", _structured_pdf_fixture(with_blank_second_page=True)
    )

    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "legacy")
    legacy = documents.extract_document(ws, doc["id"], force=True)
    assert legacy["layout_version"] == 1
    legacy_sha = legacy["extracted_text_sha1"]

    with_transcript = documents.save_page_transcript(
        ws,
        doc["id"],
        2,
        {
            "markdown": "Signed by Chief Financial Officer on 14-04-2026.",
            "model": "vision-test",
            "profile_hash": "sha256:aaa",
        },
    )
    transcript_sha = with_transcript["transcript_sha1"]

    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "auto")
    upgraded = documents.ensure_structure(ws, doc["id"])
    assert upgraded is not None
    assert upgraded["layout_version"] == 2
    assert upgraded["extracted_text_sha1"] == legacy_sha
    assert upgraded["transcript_sha1"] == transcript_sha
    assert upgraded["pages"][0]["text"] == legacy["pages"][0]["text"]
    assert "Procurement Policy" in upgraded["pages"][0]["markdown"]
    assert upgraded["pages"][1]["transcript"]["markdown"] == (
        "Signed by Chief Financial Officer on 14-04-2026."
    )


def test_structured_docx_extraction_and_v1_to_v2_upgrade(monkeypatch):
    pytest.importorskip("markitdown")
    ws = workspaces.create_workspace("Structured DOCX extraction")
    doc = documents.add_document(ws, "policy.docx", _structured_docx_fixture())

    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "legacy")
    legacy = documents.extract_document(ws, doc["id"], force=True)
    assert "layout_version" not in legacy
    assert "markdown" not in legacy["pages"][0]
    legacy_text = legacy["pages"][0]["text"]
    legacy_sha = legacy["extracted_text_sha1"]

    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "auto")
    upgraded = documents.ensure_structure(ws, doc["id"])
    assert upgraded is not None
    assert upgraded["layout_version"] == 2
    assert upgraded["extracted_text_sha1"] == legacy_sha
    assert upgraded["pages"][0]["text"] == legacy_text
    assert "| CFO | 50,000 |" in upgraded["pages"][0]["markdown"]
    assert upgraded["pages"][0]["headings"] == [
        {"text": "1. Purpose", "level": 1},
        {"text": "1.1 Thresholds", "level": 2},
    ]

    # A forced re-extraction of the unchanged source keeps the structured view
    # rather than paying for the layout pass again.
    fresh = documents.extract_document(ws, doc["id"], force=True)
    assert fresh["layout_version"] == 2
    assert fresh["extracted_text_sha1"] == legacy_sha
    assert fresh["pages"][0]["text"] == legacy_text
    assert fresh["pages"][0]["headings"] == upgraded["pages"][0]["headings"]


def test_extract_markdown_headings_keeps_library_levels_and_promotes_numbered_bold():
    md = "\n".join(
        [
            "## **1. Overview**",
            "### 1.1 Scope",
            "**4. Procedures for Outsourcing**",
            "- **6.5. Risk & Credit Policy**",
            "**XI. Governance**",
            "**Note:** Not a numbered clause heading.",
            "**2024 Annual Report**",
            "**30 June 2025**",
            "**1.5 million customers served**",
            "**30.06.2025 Board meeting**",
            "**1 Introduction**",
            "| **1. Table Cell** | Value |",
            "<!-- Start of picture text -->",
            "## 99. Inside Flowchart",
            "<!-- End of picture text -->",
            "```",
            "# Not a heading inside code",
            "```",
        ]
    )
    assert documents.extract_markdown_headings(md) == [
        {"text": "1. Overview", "level": 2},
        {"text": "1.1 Scope", "level": 3},
        {"text": "4. Procedures for Outsourcing", "level": 2},
        {"text": "6.5. Risk & Credit Policy", "level": 3},
        {"text": "XI. Governance", "level": 2},
        {"text": "1 Introduction", "level": 2},
    ]


def test_strip_running_headers_footers_keeps_unique_headings_and_drops_repeats():
    chunks = [
        {
            "text": "SOP - Outsourcing Page 1\n\n**4. PROCEDURES**\n\nBody one.",
            "page_boxes": [
                {"class": "page-footer", "pos": (0, 24)},
                {"class": "page-header", "pos": (26, 43)},
            ],
        },
        {
            "text": "SOP - Outsourcing Page 2\n\nBody two.",
            "page_boxes": [
                {"class": "page-footer", "pos": (0, 24)},
            ],
        },
    ]
    cleaned = documents._strip_running_headers_footers(chunks)
    assert "SOP - Outsourcing" not in cleaned[0]
    assert "SOP - Outsourcing" not in cleaned[1]
    assert "**4. PROCEDURES**" in cleaned[0]
    assert documents.extract_markdown_headings(cleaned[0]) == [
        {"text": "4. PROCEDURES", "level": 2}
    ]


def test_strip_running_headers_keeps_chapter_headings_whose_numbers_do_not_track_the_page():
    chunks = [
        {
            "metadata": {"page_number": 12},
            "text": "CHAPTER 4\n\nBody twelve.\n\nPolicy manual | Page 10",
            "page_boxes": [
                {"class": "page-header", "pos": (0, 9)},
                {"class": "page-footer", "pos": (25, 48)},
            ],
        },
        {
            "metadata": {"page_number": 13},
            "text": "Body thirteen.\n\nPolicy manual | Page 11",
            "page_boxes": [{"class": "page-footer", "pos": (16, 39)}],
        },
        {
            "metadata": {"page_number": 20},
            "text": "CHAPTER 5\n\nBody twenty.\n\nPolicy manual | Page 18",
            "page_boxes": [
                {"class": "page-header", "pos": (0, 9)},
                {"class": "page-footer", "pos": (25, 48)},
            ],
        },
    ]
    cleaned = documents._strip_running_headers_footers(chunks)
    assert cleaned[0].startswith("CHAPTER 4")
    assert cleaned[2].startswith("CHAPTER 5")
    # The footer's printed number is the physical page minus two on every
    # page, so it is a running footer even with front-matter numbering.
    assert all("Policy manual" not in text for text in cleaned)


def test_failed_structured_pass_is_recorded_and_not_retried(monkeypatch):
    _require_pymupdf4llm()
    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "auto")
    ws = workspaces.create_workspace("Structure failure")
    doc = documents.add_document(ws, "policy.pdf", _structured_pdf_fixture())
    sha = documents.cached_extraction(ws, doc["id"])["extracted_text_sha1"]

    calls = []

    def broken(path):
        calls.append(path)
        raise RuntimeError("layout model could not open the file")

    monkeypatch.setattr(documents, "_structured_pdf_pages", broken)
    first = documents.ensure_structure(ws, doc["id"])
    assert first["layout_version"] == 1
    assert first["extracted_text_sha1"] == sha
    assert first["structure_error"]["layout_version"] == documents.LAYOUT_VERSION
    assert "could not open" in first["structure_error"]["error"]
    assert not documents.document_needs_structure(ws, doc["id"])

    documents.ensure_structure(ws, doc["id"])
    assert len(calls) == 1
    # A forced re-extraction of the same source keeps the verdict too.
    documents.extract_document(ws, doc["id"], force=True)
    assert not documents.document_needs_structure(ws, doc["id"])


def test_text_ready_schedules_the_structure_upgrade_for_extracted_documents(monkeypatch):
    _require_pymupdf4llm()
    from app.agent.capabilities import documents as document_capabilities

    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "auto")
    ws = workspaces.create_workspace("Structure readiness")
    doc = documents.add_document(ws, "policy.pdf", _structured_pdf_fixture())

    readiness = document_capabilities._text_ready(ws, {})
    assert readiness.state == "missing"
    assert readiness.details["unstructured"] == 1
    units = document_capabilities._text_units(ws, {})
    assert [unit.parent_refs for unit in units] == [(f"document:{doc['id']}",)]

    documents.ensure_structure(ws, doc["id"])
    assert document_capabilities._text_ready(ws, {}).state == "satisfied"
    assert document_capabilities._text_units(ws, {}) == []

    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "legacy")
    other = workspaces.create_workspace("Structure readiness legacy")
    documents.add_document(other, "policy.pdf", _structured_pdf_fixture())
    assert document_capabilities._text_ready(other, {}).state == "satisfied"
