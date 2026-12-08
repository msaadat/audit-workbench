"""Requirement registers (framework 4d): requirements and the columns that
answer them; see ``app/requirement_registers.py``."""

from __future__ import annotations

import asyncio
import io
import re

from fastapi import APIRouter, Body, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

from .. import criteria, requirement_registers, uploads, workspaces
from ..agent import runner
from ..text import counted

WORKSPACE_KIND = workspaces.DEFAULT_WORKSPACE_KIND
router = APIRouter(prefix="/api/workspaces/{workspace_id}/registers", tags=["registers"])

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _ws(workspace_id: str):
    return workspaces.load_workspace(workspace_id, expected_kind=WORKSPACE_KIND)


def _column_spec(spec: object) -> dict:
    """A column as a client may define it. ``assessment`` is left out: only a
    gap assessment makes a column it fills (``gap_column``), so a column a
    person adds is never mistaken for one the model owns."""

    return {key: value for key, value in dict(spec or {}).items() if key != "assessment"}


def _assessment(ws, record: dict, column: dict) -> dict:
    """Where one gap assessment stands, and the documents it is judged
    against (a target since removed keeps the title it had)."""

    assessment = dict(column.get("assessment") or {})
    known = {str(document.get("id")): document for document in ws.documents}
    titles = list(assessment.get("target_titles") or [])
    targets = []
    for position, document_id in enumerate(assessment.get("target_document_ids") or []):
        document = known.get(str(document_id))
        targets.append({
            "document_id": str(document_id),
            "title": str(
                (document.get("title") or document.get("source") or document_id)
                if document
                else (titles[position] if position < len(titles) else document_id)
            ),
            "missing": document is None,
        })
    return {
        **requirement_registers.assessment_summary(ws, record, column),
        "target_documents": targets,
    }


def _payload(ws, record: dict) -> dict:
    """A register as the page reads it: every item with its criteria ref, the
    tests linked to it, and its result. A gap-assessment column carries where
    it stands, and each of its cells whether it is the auditor's, or the
    model's against today's documents (``current``) or not (``stale``)."""

    file_id = f"{requirement_registers.KIND}.{record['id']}"
    by_id = {
        item.id.split("/", 1)[1]: item
        for item in criteria.items(ws, kinds=(requirement_registers.CRITERIA_KIND,))
        if item.file_id == file_id
    }
    gaps = requirement_registers.gap_columns(record)
    digests = {column["id"]: requirement_registers.targets_digest(ws, column) for column in gaps}
    entries = []
    for entry in requirement_registers.items(record):
        criterion = by_id.get(str(entry.get("id")))
        projected = criterion.as_dict() if criterion else {}
        entries.append({
            **{key: value for key, value in entry.items() if key != "execution_rollup"},
            "cell_states": {
                column["id"]: requirement_registers.cell_state(
                    entry, column["id"],
                    requirement_registers.assessment_basis(digests[column["id"]], entry),
                )
                for column in gaps
            },
            "ref": requirement_registers.ref(record["id"], str(entry.get("id"))),
            "procedures": projected.get("procedures", []),
            "result": {
                **projected.get("result", {}),
                "source": "answers"
                if requirement_registers.answer_state(entry) is not None
                else "tests",
            },
        })
    return {
        **requirement_registers.summary(record),
        "content": {**requirement_registers.content(record), "items": entries},
        "assessments": {column["id"]: _assessment(ws, record, column) for column in gaps},
        "scales": {
            scale: [
                {"value": value, "label": requirement_registers.VALUE_LABELS[value], "state": state}
                for value, state in values.items()
            ]
            for scale, values in requirement_registers.SCALES.items()
        },
    }


@router.get("")
def list_registers(workspace_id: str):
    return {
        "items": [
            requirement_registers.summary(record)
            for record in requirement_registers.registers(_ws(workspace_id))
        ]
    }


@router.post("")
def create_register(workspace_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    record = requirement_registers.create(
        ws,
        title=str(payload.get("title") or ""),
        description=str(payload.get("description") or ""),
        columns=(
            [_column_spec(column) for column in payload["columns"]]
            if isinstance(payload.get("columns"), list) else payload.get("columns")
        ),
        items=payload.get("items"),
    )
    return _payload(ws, record)


@router.post("/import")
async def import_register(
    workspace_id: str,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    description: str = Form(""),
):
    ws = _ws(workspace_id)
    data = await uploads.read_upload(file)
    record = requirement_registers.import_workbook(
        ws, data, file.filename or "", title=title or None, description=description
    )
    return _payload(ws, record)


def _assessment_command(
    ws,
    *,
    source_document_id: str,
    register_id: str,
    target_document_ids: list[str],
    force: bool,
    mode: str,
) -> dict:
    """Start a gap assessment of the register named, else of the register made
    from the source regulation (the run makes it, and the coverage column for
    these targets, in ``documents.requirements_registered``)."""

    known = {str(item.get("id")): item for item in ws.documents}
    if register_id:
        record = requirement_registers.get(ws, register_id)
        source_id = str((record.get("source") or {}).get("document_id") or "")
        title = str(record.get("title") or register_id)
    else:
        source_id = str(source_document_id or "").strip()
        if not source_id or source_id not in known:
            raise workspaces.WorkspaceError("Choose the regulation to assess.")
        title = str(known[source_id].get("title") or known[source_id].get("source") or source_id)
    targets = list(dict.fromkeys(
        value
        for value in (str(item or "").strip() for item in target_document_ids or ())
        if value and value != source_id
    ))
    if not targets:
        raise workspaces.WorkspaceError("Choose at least one policy or procedure to assess against.")
    missing = [value for value in targets if value not in known]
    if missing:
        raise workspaces.WorkspaceError(f"Document '{missing[0]}' was not found.")
    document_ids = [*([source_id] if source_id in known else []), *targets]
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
                *(f"document:{value}" for value in document_ids),
            ],
            "generation_mode": "force" if force else "reuse_existing",
        },
        context={
            "document_ids": document_ids,
            **({"register_id": register_id} if register_id else {}),
            **({"source_document_id": source_id} if source_id in known else {}),
            "target_document_ids": targets,
        },
    )


@router.post("/assessments")
async def start_assessment(workspace_id: str, payload: dict = Body(...)):
    """Gap assessment: fill a register's coverage column against the
    policies or procedures named. Either ``register_id`` or a regulation's
    ``source_document_id`` (whose register the run makes)."""

    ws = _ws(workspace_id)
    try:
        return await asyncio.to_thread(
            _assessment_command,
            ws,
            source_document_id=str(payload.get("source_document_id") or ""),
            register_id=str(payload.get("register_id") or ""),
            target_document_ids=list(payload.get("target_document_ids") or []),
            force=bool(payload.get("force")),
            mode=str(payload.get("mode") or "auto"),
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error


def _checklist_command(ws, *, document_id: str, mode: str) -> dict:
    """Start a run that makes a checklist from one document: the register of
    its extracted requirements, with a Response column. Where the document has
    no section notes yet, the run reads it first; otherwise it calls no model."""

    known = {str(item.get("id")): item for item in ws.documents}
    document_id = str(document_id or "").strip()
    if document_id not in known:
        raise workspaces.WorkspaceError("Choose the document to make a checklist from.")
    document = known[document_id]
    title = str(document.get("title") or document.get("source") or document_id)
    return runner.start_command_run(
        ws,
        mode if mode in {"auto", "permission"} else "auto",
        {
            "source": "tab_button",
            "text": f"Make a checklist from the requirements of '{title}'.",
            "requested_outcomes": ["documents.requirements_registered"],
            "target_refs": [f"document:{document_id}"],
            "generation_mode": "reuse_existing",
        },
        context={"document_ids": [document_id], "source_document_id": document_id},
    )


@router.post("/checklists")
async def start_checklist(workspace_id: str, payload: dict = Body(...)):
    """A checklist from a document (a policy, a regulation): its extracted
    requirements as a register to answer."""

    ws = _ws(workspace_id)
    try:
        return await asyncio.to_thread(
            _checklist_command,
            ws,
            document_id=str(payload.get("document_id") or ""),
            mode=str(payload.get("mode") or "auto"),
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, detail=str(error)) from error


@router.get("/{register_id}")
def get_register(workspace_id: str, register_id: str):
    ws = _ws(workspace_id)
    return _payload(ws, requirement_registers.get(ws, register_id))


@router.patch("/{register_id}")
def update_register(workspace_id: str, register_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    record = requirement_registers.update(
        ws, register_id, title=payload.get("title"), description=payload.get("description")
    )
    return _payload(ws, record)


@router.delete("/{register_id}")
def delete_register(workspace_id: str, register_id: str):
    requirement_registers.delete(_ws(workspace_id), register_id)
    return {"deleted": register_id}


@router.get("/{register_id}/export")
def export_register(workspace_id: str, register_id: str):
    record = requirement_registers.get(_ws(workspace_id), register_id)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", str(record.get("title") or "")).strip("_") or register_id
    return StreamingResponse(
        io.BytesIO(requirement_registers.export_workbook(record)),
        media_type=_XLSX,
        headers={"Content-Disposition": f'attachment; filename="{stem}.xlsx"'},
    )


@router.post("/{register_id}/items")
def add_item(workspace_id: str, register_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    requirement_registers.add_item(ws, register_id, payload)
    return _payload(ws, requirement_registers.get(ws, register_id))


@router.patch("/{register_id}/items/{item_id}")
def update_item(workspace_id: str, register_id: str, item_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    requirement_registers.update_item(ws, register_id, item_id, payload)
    return _payload(ws, requirement_registers.get(ws, register_id))


@router.delete("/{register_id}/items/{item_id}")
def remove_item(workspace_id: str, register_id: str, item_id: str):
    ws = _ws(workspace_id)
    requirement_registers.remove_item(ws, register_id, item_id)
    return _payload(ws, requirement_registers.get(ws, register_id))


@router.post("/{register_id}/columns")
def add_column(workspace_id: str, register_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    requirement_registers.add_column(ws, register_id, _column_spec(payload))
    return _payload(ws, requirement_registers.get(ws, register_id))


@router.patch("/{register_id}/columns/{column_id}")
def update_column(workspace_id: str, register_id: str, column_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    requirement_registers.update_column(ws, register_id, column_id, title=payload.get("title"))
    return _payload(ws, requirement_registers.get(ws, register_id))


@router.delete("/{register_id}/columns/{column_id}")
def remove_column(workspace_id: str, register_id: str, column_id: str):
    ws = _ws(workspace_id)
    requirement_registers.remove_column(ws, register_id, column_id)
    return _payload(ws, requirement_registers.get(ws, register_id))


@router.put("/{register_id}/items/{item_id}/cells/{column_id}")
def set_cell(
    workspace_id: str, register_id: str, item_id: str, column_id: str, payload: dict = Body(...)
):
    """Fill, change or clear one cell (``value``, ``note``, ``support``); a
    key left out keeps what the cell held."""

    ws = _ws(workspace_id)
    requirement_registers.set_cell(
        ws, register_id, item_id, column_id,
        {key: payload[key] for key in ("value", "note", "support") if key in payload},
    )
    return _payload(ws, requirement_registers.get(ws, register_id))
