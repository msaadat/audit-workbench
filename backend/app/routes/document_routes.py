"""Document, AI-activity, and methodology-pack endpoints."""

from __future__ import annotations

import asyncio
import hashlib

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response

from .. import (
    cycle_linking,
    document_analysis,
    document_classification,
    document_masters,
    document_media,
    document_schemas,
    document_search,
    document_types,
    documents,
    embedding,
    intake,
    methodology,
    requirement_registers,
    workspaces,
)
# Aliased: this module already binds the name ``uploads`` to a request's files.
from .. import uploads as upload_limits
from ..text import counted, plural_word
from ..agent import runner, store
from ..agent.capabilities import documents as document_capabilities
from ..agent.workflows import documents as documents_workflow

router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["documents"])


def _ws(workspace_id: str):
    return workspaces.load_workspace(workspace_id)


def _pages(value: str | None) -> list[int] | None:
    if not value:
        return None
    try:
        return [int(part) for part in value.split(",") if part.strip()]
    except ValueError as error:
        raise workspaces.WorkspaceError("Pages must be comma-separated integers.") from error


@router.get("/documents")
def list_documents(workspace_id: str):
    ws = _ws(workspace_id)
    document_search.recover_indexing(ws)
    return {"items": document_analysis.inventory(ws)}


@router.post("/documents")
async def upload_documents(
    workspace_id: str,
    files: list[UploadFile] = File(...),
    # Unset by default. An uploader that knows what a document is may still
    # say so, and that answer stands; anything else is read from page one.
    category: str = Form(""),
    replace: bool = Form(False),
):
    ws = _ws(workspace_id)
    incoming = [
        (file.filename or "document", await upload_limits.read_upload(file))
        for file in files
    ]
    upload_limits.check_quota(ws.owner_id, sum(len(body) for _, body in incoming))
    uploads = incoming
    normalized_names = [name.casefold() for name, _ in uploads]
    if len(normalized_names) != len(set(normalized_names)):
        raise workspaces.WorkspaceError("Upload each document filename only once per batch.")
    conflicts = [
        name for name, _ in uploads
        if documents.document_by_source(ws, name) is not None
    ]
    if conflicts and not replace:
        names = ", ".join(conflicts)
        raise workspaces.WorkspaceError(
            f"{plural_word(len(names.split(', ')), 'Document')} already exist: {names}. "
            "Confirm replacement to overwrite them."
        )
    added = []
    replaced = []
    for filename, content in uploads:
        existed = documents.document_by_source(ws, filename) is not None
        document = documents.add_document(
            ws, filename, content, category=category, replace=replace,
        )
        (replaced if existed else added).append(document)
    changed = [*added, *replaced]
    indexing_job = document_search.enqueue_indexing(
        ws, [document["id"] for document in changed], reason="upload",
    )
    runner.notify_evidence_available(
        ws,
        document_ids=[document["id"] for document in changed],
        reason="document_uploaded",
    )
    return {
        "added": added,
        "replaced": replaced,
        "items": document_analysis.inventory(ws),
        "indexing_job": indexing_job,
        "suggested_actions": intake.planning_actions_for_documents(changed),
    }


@router.post("/documents/search")
async def search_documents(workspace_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    query = str(payload.get("query") or "")
    result = await asyncio.to_thread(
        document_search.search, ws, query,
        document_ids=payload.get("document_ids"), top_k=payload.get("top_k") or 6,
        max_characters=payload.get("max_characters") or 8_000,
    )
    documents.append_activity(
        ws, run_id=payload.get("run_id"), stage=payload.get("stage") or "document_search",
        task=None, purpose=payload.get("purpose") or "document_search", provider=None, model=None,
        vision_used=False, prompt_version=None, template_versions=[], knowledge_packs=[],
        document_ids=sorted({item["document_id"] for item in result["results"]}),
        page_ranges=sorted({item["page"] for item in result["results"]}),
        source_hashes=sorted({item["citation"]["source_sha1"] for item in result["results"]}),
        response_at=documents.utcnow(), response_hash=None, artifact_ref=None, disposition="retrieved",
        representation="excerpt", search_query_hash=hashlib.sha1(query.encode()).hexdigest(),
        characters_supplied=result["characters"], cache_hit=True,
        retrieval_duration_ms=result["duration_ms"], model_duration_ms=None,
        context_outcome="trimmed" if result["trimmed"] else ("supplied" if result["results"] else "unavailable"),
    )
    return result


@router.get("/documents/search-status")
def document_search_status(workspace_id: str):
    ws = _ws(workspace_id)
    return {"embedding": embedding.status(), "queue": document_search.queue_status(ws), "documents": [
        document_search.manifest_state(ws, document["id"]) for document in ws.documents
    ]}


@router.get("/documents/indexing-status")
def document_indexing_status(workspace_id: str):
    return document_search.queue_status(_ws(workspace_id))


@router.post("/documents/reindex")
async def reindex_documents(workspace_id: str, payload: dict = Body(...)):
    return await asyncio.to_thread(
        document_search.reindex_job, _ws(workspace_id), payload.get("document_ids") or []
    )


#: What the Documents tab may ask for. ``analyze`` fills gaps, ``refresh``
#: re-reads named documents under a frozen vocabulary, and ``revise_vocabulary``
#: rebuilds one from a whole type. See :func:`_analysis_command`.
DOCUMENT_ANALYSIS_ACTIONS = ("analyze", "refresh", "revise_vocabulary")


def _analysis_command(
    ws,
    document_ids: list[str],
    action: str,
    mode: str,
    full_visual_coverage: bool = False,
) -> dict:
    """Start the declared document-analysis workflow for the selected documents.

    Standalone analysis and the audit-planning dependency request the same
    outcome through the same scheduler: this endpoint names the documents as
    workflow targets rather than driving a separate runner.

    ``force`` has to split, because under an accumulating master one button is
    being asked two different questions and can only answer one of them. The old
    compromise — scope forced re-derivation to the targeted documents' own types
    — rested on a schema coming from a *sample*, which made re-deriving one type
    a couple of documents' work. A master comes from every document of the type,
    in order, so "re-read this document" and "possibly move the vocabulary" are
    no longer separable.

    So each question gets its own action, and the expensive one is only ever
    reached deliberately:

    ``refresh``            re-read the targeted documents under the vocabulary
                           their siblings were read under. The master is frozen;
                           a field the read wants to add is *reported*, not
                           applied, and the report names the action that would
                           take it. Cheap by construction.
    ``revise_vocabulary``  re-read every document of the targeted documents'
                           types, rebuilding the master from the pass. This is
                           what re-reading eighteen payment instructions to fix
                           one document's vocabulary actually costs, and naming
                           it is the honesty the split is for.
    """
    document_ids = [str(value) for value in document_ids or []]
    if not document_ids:
        raise workspaces.WorkspaceError("Select at least one document to analyze.")
    known = {str(item.get("id")) for item in ws.documents}
    missing = [value for value in document_ids if value not in known]
    if missing:
        raise workspaces.WorkspaceError(f"Document '{missing[0]}' not found.")
    if action not in DOCUMENT_ANALYSIS_ACTIONS:
        raise workspaces.WorkspaceError(
            "Document analysis action must be analyze, refresh, or "
            "revise_vocabulary."
        )
    return runner.start_command_run(
        ws,
        mode if mode in {"auto", "permission"} else "auto",
        {
            "source": "tab_button",
            "text": f"Analyse {counted(len(document_ids), 'selected document')}.",
            "goal_template": "document_analysis",
            "requested_outcomes": list(
                documents_workflow.FULL_DOCUMENT_OUTCOMES
            ),
            "target_refs": [f"document:{value}" for value in document_ids],
            "generation_mode": (
                "reuse_existing" if action == "analyze" else "force"
            ),
        },
        context={
            "document_ids": document_ids,
            "action": action,
            "full_visual_document_ids": (
                document_ids if full_visual_coverage else []
            ),
        },
    )


@router.post("/documents/analysis-runs")
async def create_document_analysis_run(workspace_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    try:
        return await asyncio.to_thread(
            _analysis_command,
            ws,
            payload.get("document_ids") or [],
            str(payload.get("action") or "analyze"),
            str(payload.get("mode") or "auto"),
            bool(payload.get("full_visual_coverage")),
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error


def _requirement_mapping_command(
    ws,
    source_document_id: str,
    target_document_ids: list[str],
    *,
    register_id: str = "",
    force: bool = False,
    mode: str = "auto",
) -> dict:
    """Start a gap assessment of the register named, else of the register made
    from the source regulation (the run makes it, and the coverage column for
    these targets, in ``documents.requirements_registered``)."""

    source_id = str(source_document_id or "").strip()
    known = {str(item.get("id")): item for item in ws.documents}
    if register_id:
        record = requirement_registers.get(ws, register_id)
        source_id = str((record.get("source") or {}).get("document_id") or "")
        title = str(record.get("title") or register_id)
    else:
        if not source_id or source_id not in known:
            raise workspaces.WorkspaceError("Select a valid source regulation document.")
        title = str(known[source_id].get("title") or known[source_id].get("source") or source_id)
    targets = list(
        dict.fromkeys(
            str(item or "").strip()
            for item in (target_document_ids or [])
            if str(item or "").strip() and str(item or "").strip() != source_id
        )
    )
    if not targets:
        raise workspaces.WorkspaceError(
            "Select at least one target policy or procedure document."
        )
    missing = [tid for tid in targets if tid not in known]
    if missing:
        raise workspaces.WorkspaceError(f"Target document '{missing[0]}' not found.")
    all_doc_ids = [*([source_id] if source_id in known else []), *targets]
    return runner.start_command_run(
        ws,
        mode if mode in {"auto", "permission"} else "auto",
        {
            "source": "tab_button",
            "text": (
                f"Assess the requirements of '{title}' against "
                f"{counted(len(targets), 'policy/procedure document')}."
            ),
            "requested_outcomes": ["documents.requirements_mapped"],
            "target_refs": [
                *([f"requirement_register:{register_id}"] if register_id else []),
                *(f"document:{value}" for value in all_doc_ids),
            ],
            "generation_mode": "force" if force else "reuse_existing",
        },
        context={
            "document_ids": all_doc_ids,
            **({"register_id": register_id} if register_id else {}),
            **({"source_document_id": source_id} if source_id in known else {}),
            "target_document_ids": targets,
        },
    )


# The gap assessments, in the shape the Documents tab's mapping panel reads:
# one per register coverage column, addressed ``<register id>.<column id>``.
# Transitional until the register page (framework 4d slice 3) replaces the panel.
def _gap(ws, basis: str) -> tuple[dict, dict]:
    register_id, _, column_id = str(basis).partition(".")
    record = requirement_registers.find(ws, register_id)
    column = next(
        (value for value in requirement_registers.gap_columns(record) if value["id"] == column_id),
        None,
    ) if record else None
    if record is None or column is None:
        raise HTTPException(404, detail="Gap assessment not found.")
    return record, column


@router.get("/documents/requirement-mappings")
def list_requirement_mappings(
    workspace_id: str,
    source_document_id: str | None = None,
    current_only: bool = False,
    include_rows: bool = True,
):
    ws = _ws(workspace_id)
    items = requirement_registers.gap_views(ws, source_document_id=source_document_id)
    if current_only:
        items = [item for item in items if item["current"]]
    if not include_rows:
        items = [{key: value for key, value in item.items() if key != "rows"} for item in items]
    return {"items": items}


@router.get("/documents/requirement-mappings/{basis}")
def get_requirement_mapping(workspace_id: str, basis: str):
    ws = _ws(workspace_id)
    record, column = _gap(ws, basis)
    return requirement_registers.gap_view(ws, record, column)


@router.post("/documents/requirement-mappings/runs")
async def create_requirement_mapping_run(workspace_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    try:
        return await asyncio.to_thread(
            _requirement_mapping_command,
            ws,
            str(payload.get("source_document_id") or ""),
            list(payload.get("target_document_ids") or []),
            register_id=str(payload.get("register_id") or ""),
            force=bool(payload.get("force")),
            mode=str(payload.get("mode") or "auto"),
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error


@router.delete("/documents/requirement-mappings/{basis}")
def delete_requirement_mapping(workspace_id: str, basis: str):
    """Remove the assessment's column from its register; the register and
    its requirements stay."""
    ws = _ws(workspace_id)
    record, column = _gap(ws, basis)
    requirement_registers.remove_column(ws, record["id"], column["id"])
    return {"ok": True, "basis": basis}


def _reclassify_command(ws, mode: str) -> dict:
    """Re-examine the ``other`` bucket against the workspace's current catalog.

    Only documents whose stored catalog differs from today's are in scope, which
    is the same rule unit expansion uses — coining a type is what makes an
    ``other`` worth re-asking, and nothing else does. With no such document the
    caller is told so rather than a run being started that would do nothing.
    """

    document_ids = document_classification.reclassifiable_ids(ws)
    if not document_ids:
        raise workspaces.WorkspaceError(
            "No document needs re-examining: every 'other' was already chosen "
            "from the current list of types."
        )
    return runner.start_command_run(
        ws,
        mode if mode in {"auto", "permission"} else "auto",
        {
            "source": "tab_button",
            "text": f"Re-examine {counted(len(document_ids), 'unidentified document')}.",
            "goal_template": "document_analysis",
            # Only the classification outcome. Re-examining what a document is
            # must not re-run its analysis, which is unaffected by the catalog.
            "requested_outcomes": ["documents.types_classified"],
            "target_refs": [f"document:{value}" for value in document_ids],
            "generation_mode": "reuse_existing",
        },
        context={"document_ids": document_ids, "action": "analyze"},
    )


@router.get("/documents/types")
def list_document_types(workspace_id: str):
    """The catalog a classification may choose from, plus what has been assigned."""

    ws = _ws(workspace_id)
    return {
        **document_types.metadata(),
        "local_types": document_schemas.local_types(ws),
        "summary": document_classification.summary(ws),
    }


@router.get("/documents/schemas")
def list_document_schemas(workspace_id: str):
    """The induced schemas, and the fields a requirement may be written against.

    The catalog form rather than the stored form: an RCM attribute addresses a
    type and a field, and nothing about how the schema was induced changes what
    it can be asked.
    """

    ws = _ws(workspace_id)
    return {"items": cycle_linking.schema_catalog(ws)}


@router.get("/documents/vocabulary")
def list_document_vocabulary(workspace_id: str):
    """What each type is read under, and how well corroborated it is.

    The per-type surface the documents tab never had. ``escape_rate`` was meant
    to be it and was never served or rendered; under an accumulating master the
    question it answered — is this vocabulary representative — is answered
    better by the fill counts the master already carries.

    ``types_with_unread_documents`` is the other half: a type is stamped only
    when every document of it has been read, so a type missing one is not a
    vocabulary in progress, it is a vocabulary withheld, and the reason belongs
    on the same screen as the result.
    """

    ws = _ws(workspace_id)
    scope = {"document_scope_mode": "all"}
    return {
        "items": [
            {
                **entry,
                "unread_documents": document_capabilities.unread_documents_of_type(
                    ws, entry["document_type"], scope
                ),
                "schema": document_schemas.load_schema(ws, entry["document_type"]),
            }
            for entry in document_masters.catalog(ws)
        ]
    }


@router.get("/documents/unidentified")
def list_unidentified_documents(workspace_id: str):
    """The ``other`` bucket an auditor retypes from."""

    ws = _ws(workspace_id)
    return {
        "items": document_classification.other_bucket(ws),
        "reclassifiable": document_classification.reclassifiable_ids(ws),
    }


@router.get("/documents/classifications")
def list_document_classifications(workspace_id: str):
    """Every assignment, so a wrong one can be corrected and not only a missing one.

    Wider than :func:`list_unidentified_documents` on purpose: ``other`` is the
    bucket a document falls into when the model *knew* nothing fitted, and the
    label a model was confident and wrong about never lands there.
    """

    ws = _ws(workspace_id)
    return {
        "items": document_classification.assignments(ws),
        "reclassifiable": document_classification.reclassifiable_ids(ws),
    }


@router.post("/documents/reclassify")
async def reclassify_documents(workspace_id: str, payload: dict = Body(default={})):
    ws = _ws(workspace_id)
    try:
        return await asyncio.to_thread(
            _reclassify_command, ws, str(payload.get("mode") or "auto")
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error


@router.patch("/documents/{doc_id}/type")
def retype_document(workspace_id: str, doc_id: str, payload: dict = Body(...)):
    """Assign a document type by hand.

    ``type_id`` names an existing entry; ``coin`` names a new one for this
    engagement. Coining registers the type first, so the sweep that follows can
    put the rest of the bucket onto it — retyping one document and leaving forty
    like it unidentified would starve schema induction, which needs several
    documents of a type.
    """

    ws = _ws(workspace_id)
    type_id = str(payload.get("type_id") or "").strip() or None
    coin = str(payload.get("coin") or "").strip() or None
    record = document_classification.retype(
        ws,
        doc_id,
        type_id=type_id,
        coin=coin,
        rationale=str(payload.get("rationale") or ""),
        discriminator=str(payload.get("discriminator") or ""),
    )
    runner.notify_evidence_available(
        ws, document_ids=[doc_id], reason="document_classified"
    )
    return {
        "document_id": doc_id,
        "classification": record,
        # What retyping opened up: the coined type is now on offer, so any
        # ``other`` chosen from the older list is worth re-asking.
        "reclassifiable": document_classification.reclassifiable_ids(ws),
        "summary": document_classification.summary(ws),
    }


@router.get("/documents/{doc_id}")
def get_document(workspace_id: str, doc_id: str):
    ws = _ws(workspace_id)
    return documents.preview(ws, doc_id, None)


@router.get("/documents/{doc_id}/analysis")
def get_document_analysis(workspace_id: str, doc_id: str):
    return document_analysis.load_analysis(_ws(workspace_id), doc_id)


@router.get("/documents/{doc_id}/analysis/highlights")
def get_document_analysis_highlights(workspace_id: str, doc_id: str):
    return document_media.locate_analysis_highlights(_ws(workspace_id), doc_id)


@router.get("/documents/{doc_id}/pages/{page}/image")
def get_document_page_image(
    workspace_id: str,
    doc_id: str,
    page: int,
    dpi: int = Query(default=180, ge=72, le=260),
):
    try:
        content = document_media.render_page_png(_ws(workspace_id), doc_id, page, dpi=dpi)
    except document_media.MediaPreparationError as error:
        raise HTTPException(400, detail=str(error)) from error
    return Response(
        content=content,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.post("/documents/{doc_id}/analysis-runs")
async def create_single_document_analysis_run(workspace_id: str, doc_id: str, payload: dict = Body(default={})):
    ws = _ws(workspace_id)
    try:
        return await asyncio.to_thread(
            _analysis_command,
            ws,
            [doc_id],
            str(payload.get("action") or "analyze"),
            str(payload.get("mode") or "auto"),
            bool(payload.get("full_visual_coverage")),
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error


@router.get("/documents/{doc_id}/analysis-runs/{run_id}")
def get_document_analysis_run(workspace_id: str, doc_id: str, run_id: str):
    run = store.load_run(_ws(workspace_id), run_id)
    scoped = {
        *((run.get("document_analysis") or {}).get("document_ids") or []),
        *(
            str(ref).split(":", 1)[1]
            for ref in ((run.get("workflow") or {}).get("target_refs") or [])
            if str(ref).startswith("document:")
        ),
    }
    if doc_id not in scoped:
        raise workspaces.WorkspaceError("This run does not analyze the selected document.")
    return run


@router.patch("/documents/{doc_id}/analysis/review")
def patch_document_analysis_review(workspace_id: str, doc_id: str, payload: dict = Body(...)):
    return document_analysis.patch_review(_ws(workspace_id), doc_id, payload)


@router.post("/documents/{doc_id}/analysis/accept-candidate")
def accept_document_analysis_candidate(workspace_id: str, doc_id: str, payload: dict = Body(...)):
    return document_analysis.accept_candidate(_ws(workspace_id), doc_id, payload)


@router.post("/documents/{doc_id}/reindex")
async def reindex_document(workspace_id: str, doc_id: str):
    return await asyncio.to_thread(document_search.reindex_job, _ws(workspace_id), [doc_id])


@router.patch("/documents/{doc_id}")
def patch_document(workspace_id: str, doc_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    result = documents.update_document(ws, doc_id, payload)
    runner.notify_evidence_available(ws, document_ids=[doc_id], reason="document_classified")
    return result


@router.delete("/documents/{doc_id}")
def delete_document(workspace_id: str, doc_id: str):
    ws = _ws(workspace_id); documents.remove_document(ws, doc_id)
    return {"ok": True}


@router.post("/documents/{doc_id}/re-extract")
async def reextract_document(workspace_id: str, doc_id: str):
    ws = _ws(workspace_id)
    extracted = await asyncio.to_thread(documents.extract_document, ws, doc_id, force=True)
    job = document_search.enqueue_indexing(ws, [doc_id], reason="reextract")
    return {**extracted, "indexing_job": job}


@router.get("/documents/{doc_id}/preview")
def preview_document(workspace_id: str, doc_id: str, pages: str | None = None):
    return documents.preview(_ws(workspace_id), doc_id, _pages(pages))


@router.get("/documents/{doc_id}/file")
def serve_document(workspace_id: str, doc_id: str):
    ws = _ws(workspace_id)
    doc = next((item for item in ws.documents if item.get("id") == doc_id), None)
    if doc is None:
        raise workspaces.WorkspaceError(f"Document '{doc_id}' not found.")
    return FileResponse(
        documents.document_path(ws, doc),
        filename=doc.get("source") or doc["file"],
        content_disposition_type="inline",
    )


@router.post("/doc-chat")
def doc_chat(workspace_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    return documents.document_chat(
        ws, str(payload.get("document_id") or ""), str(payload.get("question") or ""),
        payload.get("pages"), run_id=payload.get("run_id"),
    )


@router.get("/ai-activity")
def ai_activity(workspace_id: str, cursor: int = 0, limit: int = 100, document_id: str | None = None):
    return documents.activities(_ws(workspace_id), cursor, limit, document_id)


@router.get("/knowledge-packs")
def list_knowledge_packs(workspace_id: str):
    return {"items": methodology.list_packs(_ws(workspace_id))}


@router.post("/knowledge-packs")
async def upload_knowledge_pack(workspace_id: str, file: UploadFile = File(...), name: str = Form(""), scope: str = Form("workspace")):
    body = await upload_limits.read_upload(file)
    upload_limits.check_quota(_ws(workspace_id).owner_id, len(body))
    content = body.decode("utf-8", errors="replace")
    return methodology.save_pack(_ws(workspace_id), name or file.filename or "Methodology", content, scope=scope, source=file.filename or "")


@router.get("/knowledge-packs/search")
def search_knowledge_packs(workspace_id: str, q: str = Query(...), limit: int = 10):
    return {"items": methodology.search(_ws(workspace_id), q, limit=limit)}


@router.get("/knowledge-packs/{scope}/{pack_id}")
def get_knowledge_pack(workspace_id: str, scope: str, pack_id: str):
    return methodology.get_pack(_ws(workspace_id), scope, pack_id)


@router.patch("/knowledge-packs/{scope}/{pack_id}")
def patch_knowledge_pack(workspace_id: str, scope: str, pack_id: str, payload: dict = Body(...)):
    existing = methodology.get_pack(_ws(workspace_id), scope, pack_id)
    return methodology.save_pack(
        _ws(workspace_id), payload.get("name", existing["name"]), payload.get("markdown", existing["markdown"]),
        scope=scope, source=existing.get("source") or "", pack_id=pack_id,
    )


@router.delete("/knowledge-packs/{scope}/{pack_id}")
def delete_knowledge_pack(workspace_id: str, scope: str, pack_id: str):
    methodology.remove_pack(_ws(workspace_id), scope, pack_id)
    return {"ok": True}
