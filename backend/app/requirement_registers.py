"""Requirement registers (framework chunk 4d): one generic form for every
list of requirements an engagement answers.

The left side is the requirements — what a regulation, a policy or a contract
says must be true, one item each. The right side is the columns that answer
them. A column is either a **result** column, whose cells take a value on a
scale (``response``: yes / partly / no / n/a; ``coverage``: covered / partly
covered / not found / n/a), or a **text** column (a comment, a reference, who
was interviewed). The auditor adds columns as the work needs them, so one
register can carry a design-level gap assessment and the on-field verification
that follows it side by side.

What the profession calls a *checklist* is a register filled in by hand, and a
*gap assessment* is a register a model fills against a policy or SOP (slice 2).
Neither is a separate kind.

A register is a native file (``workspace.requirement_registers``): a row in the
workspace database's ``files`` table and its content under
``Files/Requirement registers/``. The content is::

    {schema_version, columns: [{id, title, type, scale}],
     items: [{id, requirement, actor, timing, threshold, evidence_expected,
              section, citation, cells: {<column id>: cell}, execution_rollup?}]}

and a cell is ``{value, state?, note, support, by, user, at}``. A result
cell's ``state`` is its value read into the shared criteria vocabulary
(``criteria.RESULT_STATES``), written when the value is set, so reading an
item's result never needs its columns.

Requirements are stored, not re-derived: a regulation does not change
mid-audit, and when one does, the new text is a new register.

Each item is a criterion (``criteria.RegisterProvider``, ref
``requirement:<register id>/<item id>``). Its result is the auditor's answer
where one is given — the worst of its filled result cells — and its linked
tests' roll-up only where none is.
"""

from __future__ import annotations

import io
import re
import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone

import polars as pl

from . import artifact_provenance, doc_tests
from .workspaces import Workspace, WorkspaceError, _editor_id

SCHEMA_VERSION = 1
KIND = "requirement_register"
#: The criteria kind each item is cited by.
CRITERIA_KIND = "requirement"

#: An item's fields, the left side. ``requirement`` is the only one required.
REQUIREMENT_FIELDS = (
    "requirement", "actor", "timing", "threshold", "evidence_expected", "section", "citation",
)
FIELD_LABELS = {
    "requirement": "Requirement",
    "actor": "Actor",
    "timing": "Timing",
    "threshold": "Threshold",
    "evidence_expected": "Evidence expected",
    "section": "Section",
    "citation": "Citation",
}
COLUMN_TYPES = ("result", "text")

#: Each scale's values, in order, and the shared state each stands for.
SCALES: dict[str, dict[str, str]] = {
    "response": {
        "yes": "met",
        "partly": "partly_met",
        "no": "not_met",
        "n/a": "not_applicable",
    },
    "coverage": {
        "covered": "met",
        "partly_covered": "partly_met",
        "not_found": "not_met",
        "n/a": "not_applicable",
    },
}
VALUE_LABELS = {
    "yes": "Yes", "partly": "Partly", "no": "No", "n/a": "N/A",
    "covered": "Covered", "partly_covered": "Partly covered", "not_found": "Not found",
}
#: What a person or a workbook may write for each value.
_SYNONYMS: dict[str, dict[str, tuple[str, ...]]] = {
    "response": {
        "yes": ("yes", "y", "compliant", "complied", "met", "true", "✓", "✔", "ok", "in place"),
        "partly": (
            "partly", "partial", "partially", "partly met", "partially met",
            "partially compliant", "partly compliant",
        ),
        "no": (
            "no", "n", "non compliant", "noncompliant", "not compliant", "not met",
            "false", "✗", "✘", "x", "not in place",
        ),
        "n/a": ("n/a", "na", "not applicable", "n.a.", "n.a", "-", "—"),
    },
    "coverage": {
        "covered": ("covered", "fully covered", "addressed", "found"),
        "partly_covered": (
            "partly covered", "partly_covered", "partially covered", "partial", "partly",
            "partially addressed",
        ),
        "not_found": ("not found", "not_found", "not covered", "missing", "gap", "not addressed"),
        "n/a": ("n/a", "na", "not applicable", "n.a.", "n.a", "-", "—"),
    },
}
#: Who filled a cell.
CELL_AUTHORS = ("auditor", "model")

MAX_TITLE = 200
MAX_TEXT = 20_000
MAX_ITEMS = 5_000
MAX_COLUMNS = 40
MAX_SUPPORT = 20
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_ITEM_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_REGISTER_ID = re.compile(r"^REG-[A-Za-z0-9]+$")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_register_id() -> str:
    return f"REG-{uuid.uuid4().hex[:10].upper()}"


def ref(register_id: str, item_id: str) -> str:
    """The criteria reference an item is cited by."""
    return f"{CRITERIA_KIND}:{register_id}/{item_id}"


def split_id(value: str) -> tuple[str, str]:
    """``<register id>/<item id>`` into its parts; ``("", "")`` if malformed."""
    register_id, separator, item_id = str(value or "").partition("/")
    if not separator or not register_id or not item_id:
        return "", ""
    return register_id, item_id


# -- values -------------------------------------------------------------------


def _norm(value: object) -> str:
    text = str(value if value is not None else "").strip().lower()
    return re.sub(r"[\s_]+", " ", text)


def normalize_value(scale: str, value: object) -> str | None:
    """A written value as one of ``scale``'s values, or ``None`` if it is not one.
    An empty value is ``""`` — an unanswered cell."""

    if scale not in SCALES:
        raise WorkspaceError(f"A scale is one of {', '.join(SCALES)}.")
    text = _norm(value)
    if not text:
        return ""
    for canonical, words in _SYNONYMS[scale].items():
        if text == _norm(canonical) or text in words:
            return canonical
    return None


def fitting_scale(values: Iterable[object]) -> str | None:
    """The first scale every non-empty value fits, or ``None``."""

    filled = [value for value in values if _norm(value)]
    if not filled:
        return None
    for scale in SCALES:
        if all(normalize_value(scale, value) is not None for value in filled):
            return scale
    return None


def answer_state(item: Mapping) -> str | None:
    """The auditor's answer for an item, as a shared state: the worst of its
    answered result cells. ``not_applicable`` only when every answered cell is;
    ``None`` when no result cell is answered."""

    states = [
        str(cell.get("state"))
        for cell in dict(item.get("cells") or {}).values()
        if isinstance(cell, Mapping) and cell.get("state")
    ]
    if not states:
        return None
    applicable = [state for state in states if state != "not_applicable"]
    if not applicable:
        return "not_applicable"
    if "not_met" in applicable:
        return "not_met"
    if "partly_met" in applicable:
        return "partly_met"
    return "met"


def answer_label(item: Mapping) -> str:
    """The value of the cell that decided :func:`answer_state`."""

    state = answer_state(item)
    if state is None:
        return ""
    for cell in dict(item.get("cells") or {}).values():
        if isinstance(cell, Mapping) and cell.get("state") == state:
            return str(cell.get("value") or "")
    return ""


# -- reading --------------------------------------------------------------------


def registers(workspace: Workspace) -> list[dict]:
    return list(workspace.requirement_registers)


def find(workspace: Workspace, register_id: str) -> dict | None:
    return next(
        (record for record in workspace.requirement_registers if record.get("id") == register_id),
        None,
    )


def get(workspace: Workspace, register_id: str) -> dict:
    record = find(workspace, register_id)
    if record is None:
        raise WorkspaceError(f"Requirement register '{register_id}' not found.")
    return record


def content(record: Mapping) -> dict:
    value = record.get("content")
    return value if isinstance(value, dict) else {"columns": [], "items": []}


def columns(record: Mapping) -> list[dict]:
    return list(content(record).get("columns") or [])


def items(record: Mapping) -> list[dict]:
    return list(content(record).get("items") or [])


def find_item(record: Mapping, item_id: str) -> dict | None:
    return next((item for item in items(record) if item.get("id") == item_id), None)


def get_item(record: Mapping, item_id: str) -> dict:
    item = find_item(record, item_id)
    if item is None:
        raise WorkspaceError(f"Requirement '{item_id}' not found in register '{record.get('id')}'.")
    return item


def get_column(record: Mapping, column_id: str) -> dict:
    column = next((value for value in columns(record) if value.get("id") == column_id), None)
    if column is None:
        raise WorkspaceError(f"Column '{column_id}' not found in register '{record.get('id')}'.")
    return column


def summary(record: Mapping) -> dict:
    """What a listing shows: the register without its items."""

    entries = items(record)
    return {
        "id": record.get("id"),
        "title": record.get("title"),
        "description": record.get("description") or "",
        "source": record.get("source") or {},
        "path": record.get("path"),
        "columns": columns(record),
        "items": len(entries),
        "answered": sum(answer_state(item) is not None for item in entries),
        "provenance": record.get("provenance"),
        "created": record.get("created"),
        "updated": record.get("updated"),
    }


# -- building -------------------------------------------------------------------


def _text(value: object, *, limit: int = MAX_TEXT) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _title(value: object) -> str:
    title = _text(value, limit=MAX_TITLE)
    if not title:
        raise WorkspaceError("A requirement register needs a title.")
    return title


def _clean_item_id(value: object) -> str:
    return _ID_UNSAFE.sub("-", _text(value, limit=64)).strip("-.")


def _column_slug(title: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:32] or "column"
    candidate, counter = base, 2
    while candidate in taken:
        candidate = f"{base}_{counter}"
        counter += 1
    return candidate


def _column(spec: Mapping, taken: set[str]) -> dict:
    title = _text(spec.get("title"), limit=MAX_TITLE)
    if not title:
        raise WorkspaceError("A column needs a title.")
    column_type = str(spec.get("type") or "result")
    if column_type not in COLUMN_TYPES:
        raise WorkspaceError(f"A column's type is one of {', '.join(COLUMN_TYPES)}.")
    scale = None
    if column_type == "result":
        scale = str(spec.get("scale") or "response")
        if scale not in SCALES:
            raise WorkspaceError(f"A result column's scale is one of {', '.join(SCALES)}.")
    return {
        "id": _column_slug(title, taken),
        "title": title,
        "type": column_type,
        "scale": scale,
    }


def _item_fields(values: Mapping, *, partial: bool = False) -> dict:
    fields = {
        key: _text(values.get(key))
        for key in REQUIREMENT_FIELDS
        if not partial or key in values
    }
    if not partial and not fields["requirement"]:
        raise WorkspaceError("A requirement needs its text.")
    if partial and "requirement" in fields and not fields["requirement"]:
        raise WorkspaceError("A requirement needs its text.")
    return fields


def _cell(column: Mapping, values: Mapping, *, by: str, prior: Mapping | None = None) -> dict | None:
    """A cell as it is stored, or ``None`` when it is left empty."""

    if by not in CELL_AUTHORS:
        raise WorkspaceError(f"A cell is filled by one of {', '.join(CELL_AUTHORS)}.")
    prior = dict(prior or {})
    raw_value = values["value"] if "value" in values else prior.get("value")
    note = _text(values["note"] if "note" in values else prior.get("note"))
    support_values = values["support"] if "support" in values else prior.get("support")
    support = list(dict.fromkeys(
        _text(value, limit=200) for value in support_values or () if _text(value)
    ))[:MAX_SUPPORT]
    cell: dict = {}
    if column["type"] == "result":
        value = normalize_value(str(column["scale"]), raw_value)
        if value is None:
            allowed = ", ".join(VALUE_LABELS[key] for key in SCALES[str(column["scale"])])
            raise WorkspaceError(f"'{raw_value}' is not a value of column '{column['title']}' ({allowed}).")
        if value:
            cell["value"] = value
            cell["state"] = SCALES[str(column["scale"])][value]
    else:
        value = _text(raw_value)
        if value:
            cell["value"] = value
    if note:
        cell["note"] = note
    if support:
        cell["support"] = support
    if not cell:
        return None
    cell.update({"by": by, "user": _editor_id(), "at": utcnow()})
    return cell


DEFAULT_COLUMNS = ({"title": "Response", "type": "result", "scale": "response"},)


def build(
    *,
    title: str,
    description: str = "",
    columns: Iterable[Mapping] | None = None,
    items: Iterable[Mapping] | None = None,
    source: Mapping | None = None,
    register_id: str | None = None,
) -> dict:
    """One validated register record, not yet stored.

    ``items`` may carry ``id`` and ``cells`` keyed by column *title*, as a
    workbook import supplies them; ids are kept when every item has a unique
    one, else numbered ``R-1``, ``R-2`` ...
    """

    taken: set[str] = set()
    built_columns: list[dict] = []
    by_title: dict[str, dict] = {}
    for spec in list(columns if columns is not None else DEFAULT_COLUMNS):
        column = _column(spec, taken)
        taken.add(column["id"])
        built_columns.append(column)
        by_title[column["title"]] = column
    if len(built_columns) > MAX_COLUMNS:
        raise WorkspaceError(f"A register holds at most {MAX_COLUMNS} columns.")
    specs = list(items or ())
    if len(specs) > MAX_ITEMS:
        raise WorkspaceError(f"A register holds at most {MAX_ITEMS:,} requirements.")
    given = [_clean_item_id(spec.get("id")) for spec in specs]
    keep_ids = all(given) and len(set(given)) == len(given)
    built_items: list[dict] = []
    for index, spec in enumerate(specs, start=1):
        item = {"id": given[index - 1] if keep_ids else f"R-{index}", **_item_fields(spec)}
        cells: dict[str, dict] = {}
        for column_title, values in dict(spec.get("cells") or {}).items():
            column = by_title.get(str(column_title))
            if column is None:
                continue
            cell = _cell(column, values if isinstance(values, Mapping) else {"value": values}, by="auditor")
            if cell is not None:
                cells[column["id"]] = cell
        item["cells"] = cells
        built_items.append(item)
    now = utcnow()
    record_id = str(register_id or new_register_id())
    if not _REGISTER_ID.fullmatch(record_id):
        raise WorkspaceError("Invalid requirement register ID.")
    return {
        "id": record_id,
        "title": _title(title),
        "description": _text(description),
        "source": dict(source or {"kind": "manual"}),
        "content": {
            "schema_version": SCHEMA_VERSION,
            "columns": built_columns,
            "items": built_items,
        },
        "provenance": artifact_provenance.authored_by_person(user_id=_editor_id()),
        "created": now,
        "updated": now,
    }


# -- writing ------------------------------------------------------------------


def _touch(record: dict) -> None:
    record["provenance"] = artifact_provenance.edited_by_person(record, user_id=_editor_id())
    record["updated"] = utcnow()


def create(workspace: Workspace, **kwargs) -> dict:
    record = build(**kwargs)
    if find(workspace, record["id"]) is not None:
        raise WorkspaceError(f"Requirement register '{record['id']}' already exists.")
    workspace.requirement_registers.append(record)
    workspace.save()
    return record


def update(
    workspace: Workspace, register_id: str, *, title: object = None, description: object = None
) -> dict:
    record = get(workspace, register_id)
    if title is not None:
        record["title"] = _title(title)
    if description is not None:
        record["description"] = _text(description)
    _touch(record)
    workspace.save()
    return record


def _linked_tests(workspace: Workspace, refs: set[str]) -> list[str]:
    """The tests that name any of ``refs`` as their criterion."""

    linked = [
        str(test.get("id"))
        for test in [*workspace.data_tests, *doc_tests.stored_tests(workspace)]
        if str(test.get("criterion_ref") or "") in refs
    ]
    return sorted(set(linked))


def _refuse_if_linked(workspace: Workspace, refs: set[str], what: str) -> None:
    linked = _linked_tests(workspace, refs)
    if linked:
        raise WorkspaceError(
            f"{what} is tested by {', '.join(linked)}; unlink those tests first."
        )


def delete(workspace: Workspace, register_id: str) -> None:
    record = get(workspace, register_id)
    _refuse_if_linked(
        workspace,
        {ref(register_id, str(item.get("id"))) for item in items(record)},
        f"Requirement register '{register_id}'",
    )
    workspace.requirement_registers.remove(record)
    workspace.save()


def add_item(workspace: Workspace, register_id: str, values: Mapping) -> dict:
    record = get(workspace, register_id)
    entries = content(record).setdefault("items", [])
    if len(entries) >= MAX_ITEMS:
        raise WorkspaceError(f"A register holds at most {MAX_ITEMS:,} requirements.")
    taken = {str(item.get("id")) for item in entries}
    item_id = _clean_item_id(values.get("id"))
    if item_id:
        if item_id in taken:
            raise WorkspaceError(f"Requirement '{item_id}' already exists in this register.")
    else:
        counter = len(entries) + 1
        while f"R-{counter}" in taken:
            counter += 1
        item_id = f"R-{counter}"
    if not _ITEM_ID.fullmatch(item_id):
        raise WorkspaceError("Invalid requirement ID.")
    item = {"id": item_id, **_item_fields(values), "cells": {}}
    entries.append(item)
    _touch(record)
    workspace.save()
    return item


def update_item(workspace: Workspace, register_id: str, item_id: str, values: Mapping) -> dict:
    record = get(workspace, register_id)
    item = get_item(record, item_id)
    item.update(_item_fields(values, partial=True))
    _touch(record)
    workspace.save()
    return item


def remove_item(workspace: Workspace, register_id: str, item_id: str) -> None:
    record = get(workspace, register_id)
    item = get_item(record, item_id)
    _refuse_if_linked(workspace, {ref(register_id, item_id)}, f"Requirement '{item_id}'")
    content(record)["items"].remove(item)
    _touch(record)
    workspace.save()


def add_column(workspace: Workspace, register_id: str, spec: Mapping) -> dict:
    record = get(workspace, register_id)
    existing = content(record).setdefault("columns", [])
    if len(existing) >= MAX_COLUMNS:
        raise WorkspaceError(f"A register holds at most {MAX_COLUMNS} columns.")
    column = _column(spec, {str(value.get("id")) for value in existing})
    existing.append(column)
    _touch(record)
    workspace.save()
    return column


def update_column(workspace: Workspace, register_id: str, column_id: str, *, title: object) -> dict:
    """Rename a column. Its type and scale are what its cells were written
    against, so changing them is removing the column and adding another."""

    record = get(workspace, register_id)
    column = get_column(record, column_id)
    column["title"] = _text(title, limit=MAX_TITLE) or column["title"]
    _touch(record)
    workspace.save()
    return column


def remove_column(workspace: Workspace, register_id: str, column_id: str) -> None:
    record = get(workspace, register_id)
    column = get_column(record, column_id)
    content(record)["columns"].remove(column)
    for item in items(record):
        if isinstance(item.get("cells"), dict):
            item["cells"].pop(column_id, None)
    _touch(record)
    workspace.save()


def set_cell(
    workspace: Workspace,
    register_id: str,
    item_id: str,
    column_id: str,
    values: Mapping,
    *,
    by: str = "auditor",
) -> dict | None:
    """Fill, change or clear one cell. Keys absent from ``values`` keep what
    the cell held; a cell left with nothing in it is removed."""

    record = get(workspace, register_id)
    item = get_item(record, item_id)
    column = get_column(record, column_id)
    cells = item.setdefault("cells", {})
    cell = _cell(column, values, by=by, prior=cells.get(column_id))
    if cell is None:
        cells.pop(column_id, None)
    else:
        cells[column_id] = cell
    _touch(record)
    workspace.save()
    return cell


# -- workbooks ------------------------------------------------------------------

#: Header words that name each requirement field, tried in order.
_FIELD_HEADERS: dict[str, tuple[str, ...]] = {
    "id": ("id", "ref", "ref.", "reference", "no", "no.", "#", "sr", "sr.", "s.no", "item no", "requirement id", "req id"),
    "requirement": (
        "requirement", "requirements", "requirement text", "obligation", "description",
        "criterion", "criteria", "checklist item", "question", "control objective", "text",
    ),
    "actor": ("actor", "owner", "responsible", "responsibility", "who"),
    "timing": ("timing", "frequency", "deadline", "when", "timeline", "timing or frequency"),
    "threshold": ("threshold", "limit", "limits"),
    "evidence_expected": ("evidence expected", "expected evidence", "evidence", "documentation"),
    "section": ("section", "chapter", "area", "category", "part", "heading", "topic"),
    "citation": ("citation", "source", "regulation", "article", "clause", "provision"),
}
_NOTE_HEADER = re.compile(r"^(?P<column>.+?)\s*[—–-]\s*note$", re.IGNORECASE)
_RESULT_HEADER_WORDS = ("response", "result", "compliance", "compliant", "status", "answer", "coverage", "conclusion")


def read_workbook(data: bytes, filename: str) -> pl.DataFrame:
    """The first sheet of a workbook, or a CSV/TSV, every cell as text."""

    name = str(filename or "").lower()
    buffer = io.BytesIO(data)
    try:
        if name.endswith((".csv", ".tsv", ".txt")):
            frame = pl.read_csv(
                buffer, separator="\t" if name.endswith(".tsv") else ",",
                infer_schema=False, truncate_ragged_lines=True,
            )
        elif name.endswith((".xlsx", ".xlsm", ".xls")):
            frame = pl.read_excel(buffer, infer_schema_length=0)
        else:
            raise WorkspaceError("A register is imported from an .xlsx, .csv or .tsv file.")
    except WorkspaceError:
        raise
    except Exception as error:  # noqa: BLE001 - any parser failure is the file's
        raise WorkspaceError(f"The file could not be read as a table: {error}") from error
    return frame.select(pl.all().cast(pl.Utf8, strict=False))


def _header_field(header: str) -> str | None:
    text = _norm(header)
    for field_name, words in _FIELD_HEADERS.items():
        if text in words:
            return field_name
    return None


def specs_from_frame(frame: pl.DataFrame) -> tuple[list[dict], list[dict]]:
    """``(columns, items)`` for :func:`build` from a table: headers that name a
    requirement field fill the left side; every other header is a column — a
    result column when its values fit a scale, else text — and ``<title> —
    note`` headers carry that column's notes."""

    fields: dict[str, str] = {}
    notes: dict[str, str] = {}
    answers: list[str] = []
    for header in frame.columns:
        if not _text(header) or str(header).startswith("__UNNAMED__"):
            continue
        note = _NOTE_HEADER.match(str(header))
        field_name = _header_field(header)
        if field_name and field_name not in fields:
            fields[field_name] = header
        elif note:
            notes[note.group("column").strip()] = header
        else:
            answers.append(header)
    if "requirement" not in fields:
        # No header names it: the column with the longest text is the requirement.
        candidates = [header for header in answers if frame[header].dtype == pl.Utf8]
        if not candidates:
            raise WorkspaceError("No column of the file holds the requirements.")
        longest = max(
            candidates,
            key=lambda header: frame[header].fill_null("").str.len_chars().mean() or 0,
        )
        fields["requirement"] = longest
        answers.remove(longest)
    column_specs: list[dict] = []
    for header in answers:
        values = frame[header].to_list()
        scale = fitting_scale(values)
        if scale is None and not any(_norm(value) for value in values) and any(
            word in _norm(header) for word in _RESULT_HEADER_WORDS
        ):
            scale = "coverage" if "coverage" in _norm(header) else "response"
        column_specs.append(
            {"title": _text(header, limit=MAX_TITLE), "type": "result", "scale": scale}
            if scale
            else {"title": _text(header, limit=MAX_TITLE), "type": "text"}
        )
    titles = {spec["title"] for spec in column_specs}
    item_specs: list[dict] = []
    for row in frame.iter_rows(named=True):
        requirement = _text(row.get(fields["requirement"]))
        if not requirement:
            continue
        spec = {
            field_name: row.get(header)
            for field_name, header in fields.items()
        }
        cells: dict[str, dict] = {}
        for header in answers:
            title = _text(header, limit=MAX_TITLE)
            if _norm(row.get(header)):
                cells.setdefault(title, {})["value"] = row.get(header)
        for title, header in notes.items():
            if title in titles and _norm(row.get(header)):
                cells.setdefault(title, {})["note"] = row.get(header)
        spec["cells"] = cells
        item_specs.append(spec)
    if not item_specs:
        raise WorkspaceError("The file holds no requirements.")
    return column_specs, item_specs


def import_workbook(
    workspace: Workspace,
    data: bytes,
    filename: str,
    *,
    title: str | None = None,
    description: str = "",
) -> dict:
    """A new register from a workbook's first sheet (or a CSV/TSV)."""

    frame = read_workbook(data, filename)
    column_specs, item_specs = specs_from_frame(frame)
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", str(filename or "").rsplit("/", 1)[-1]) or "Requirement register"
    return create(
        workspace,
        title=title or stem,
        description=description,
        columns=column_specs or list(DEFAULT_COLUMNS),
        items=item_specs,
        source={"kind": "workbook", "filename": str(filename or "")[:MAX_TITLE]},
    )


def export_workbook(record: Mapping) -> bytes:
    """The register as an .xlsx, in the shape :func:`import_workbook` reads
    back: the requirement fields, then each column and, where any cell has
    one, its notes."""

    import xlsxwriter

    register_columns = columns(record)
    entries = items(record)
    noted = {
        column["id"]
        for column in register_columns
        for item in entries
        if dict(dict(item.get("cells") or {}).get(column["id"]) or {}).get("note")
    }
    headers = ["ID", *(FIELD_LABELS[key] for key in REQUIREMENT_FIELDS)]
    for column in register_columns:
        headers.append(column["title"])
        if column["id"] in noted:
            headers.append(f"{column['title']} — note")
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True})
    bold = book.add_format({"bold": True, "text_wrap": True, "valign": "top"})
    wrap = book.add_format({"text_wrap": True, "valign": "top"})
    sheet = book.add_worksheet("Register")
    sheet.write_row(0, 0, headers, bold)
    sheet.freeze_panes(1, 2)
    for row_index, item in enumerate(entries, start=1):
        values: list[str] = [str(item.get("id") or "")]
        values.extend(str(item.get(key) or "") for key in REQUIREMENT_FIELDS)
        cells = dict(item.get("cells") or {})
        for column in register_columns:
            cell = dict(cells.get(column["id"]) or {})
            value = str(cell.get("value") or "")
            values.append(VALUE_LABELS.get(value, value) if column["type"] == "result" else value)
            if column["id"] in noted:
                values.append(str(cell.get("note") or ""))
        sheet.write_row(row_index, 0, values, wrap)
    sheet.set_column(0, 0, 10)
    sheet.set_column(1, 1, 60)
    sheet.set_column(2, len(headers) - 1, 20)
    about = book.add_worksheet("About")
    about.write_column(0, 0, ["Title", "Description", "Register", "Exported"], bold)
    about.write_column(
        0, 1,
        [str(record.get("title") or ""), str(record.get("description") or ""),
         str(record.get("id") or ""), utcnow()],
        wrap,
    )
    about.set_column(1, 1, 80)
    book.close()
    return buffer.getvalue()


def material(record: Mapping) -> dict:
    """What a register asserts, for hashing: its requirements and the answers
    given, never the roll-up of its tests (derived) or who touched it last."""

    return {
        "title": record.get("title"),
        "columns": columns(record),
        "items": [
            {key: value for key, value in item.items() if key != "execution_rollup"}
            for item in items(record)
        ],
    }
