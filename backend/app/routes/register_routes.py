"""Requirement registers (framework 4d): requirements and the columns that
answer them; see ``app/requirement_registers.py``."""

from __future__ import annotations

import io
import re

from fastapi import APIRouter, Body, File, Form, UploadFile
from fastapi.responses import StreamingResponse

from .. import criteria, requirement_registers, uploads, workspaces

router = APIRouter(prefix="/api/workspaces/{workspace_id}/registers", tags=["registers"])

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _ws(workspace_id: str):
    return workspaces.load_workspace(workspace_id)


def _payload(ws, record: dict) -> dict:
    """A register as the page reads it: every item with its criteria ref, the
    tests linked to it, and its result."""

    file_id = f"{requirement_registers.KIND}.{record['id']}"
    by_id = {
        item.id.split("/", 1)[1]: item
        for item in criteria.items(ws, kinds=(requirement_registers.CRITERIA_KIND,))
        if item.file_id == file_id
    }
    entries = []
    for entry in requirement_registers.items(record):
        criterion = by_id.get(str(entry.get("id")))
        projected = criterion.as_dict() if criterion else {}
        entries.append({
            **{key: value for key, value in entry.items() if key != "execution_rollup"},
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
        columns=payload.get("columns"),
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
    requirement_registers.add_column(ws, register_id, payload)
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
