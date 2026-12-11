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
*gap assessment* is a coverage column a model fills against the policies and
procedures the auditor names (``documents.requirements_mapped``). Neither is a
separate kind. A register can be made from a regulation's extracted
requirements (:func:`from_document`); the requirement mappings that came before
registers migrate into such registers.

A register is a native file (``workspace.requirement_registers``): a row in the
workspace database's ``files`` table and its content under
``Files/Requirement registers/``. The content is::

    {schema_version, columns: [{id, title, type, scale}],
     items: [{id, requirement, actor, timing, threshold, evidence_expected,
              section, citation, cells: {<column id>: cell}, execution_rollup?}]}

and a cell is ``{value, state?, note, support, detail?, by, user, at}``. A result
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

import copy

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
    # Whether a requirement is checked against one instance or holds for the
    # entity as a whole. Not a result: its values stand for no state, so it
    # never reads as an answer, a design verdict or an exception.
    "scope": {
        "per_instance": "",
        "entity_wide": "",
    },
}
VALUE_LABELS = {
    "yes": "Yes", "partly": "Partly", "no": "No", "n/a": "N/A",
    "covered": "Covered", "partly_covered": "Partly covered", "not_found": "Not found",
    "per_instance": "Per instance", "entity_wide": "Entity-wide",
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
    "scope": {
        "per_instance": ("per instance", "per_instance", "per-instance", "instance", "in scope"),
        "entity_wide": ("entity wide", "entity_wide", "entity-wide", "entity", "out of scope"),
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


#: How bad an item's answer is, for putting the gaps first.
_SEVERITY = {"not_met": 0, "partly_met": 1, "met": 2, "not_applicable": 3}
#: Characters of a requirement, or of a cell's note, a model is shown.
MODEL_TEXT_CHARS = 260


def cell_reason(cell: Mapping, *, limit: int = MODEL_TEXT_CHARS, gaps_only: bool = False) -> str:
    """Why a cell holds its value: the person's note, else the assessment's
    stated gap, else its rationale. A gap assessment writes its reason into
    ``detail``, not ``note``, so reading the note alone found none.
    ``gaps_only`` leaves out the rationale, which explains a ``covered`` too."""

    detail = cell.get("detail") if isinstance(cell.get("detail"), Mapping) else {}
    reasons = (cell.get("note"), detail.get("gap"))
    if not gaps_only:
        reasons = (*reasons, detail.get("rationale"))
    return next((_text(text, limit=limit) for text in reasons if str(text or "").strip()), "")


def _cell_view(column: Mapping, cell: Mapping, *, stale: bool = False) -> dict:
    """One cell as a model reads it: the value, who set it, and why."""

    view: dict = {"value": cell.get("value")}
    if column.get("type") == "text":
        view["value"] = _text(cell.get("value"), limit=MODEL_TEXT_CHARS)
    why = cell_reason(cell)
    if why:
        view["why"] = why
    view["by"] = "auditor" if cell.get("user") else str(cell.get("by") or "")
    if stale:
        # The documents it was judged against, or the requirement's wording,
        # changed since: planning_summary leaves such a verdict out.
        view["stale"] = True
    return view


def model_view(
    record: Mapping,
    *,
    workspace: Workspace | None = None,
    column: object = None,
    value: object = None,
    offset: object = 0,
    budget: int = 10_000,
) -> dict:
    """A register as a model can read it, within ``budget`` characters.

    The register whole is far past any read (a gap assessment of a hundred
    requirements with the model's citations runs to megabytes), and cut at a
    character count it showed the column definitions and one item's
    metadata, so a question about its gaps had no gaps to read. This states
    every column's counts, then the items worst answer first — what a
    question about a register is almost always about — each with its
    requirement and every cell's value and reason, as many as fit. A
    ``column`` and ``value`` keep only the items holding it; ``offset``
    pages. What was left out is counted, never silently dropped.

    The same order and reasons as :func:`planning_summary`, which feeds the
    matrix's drafting across every register; this reads one, whole, on
    request. Given the ``workspace``, a model's verdict that no longer stands
    against today's documents is kept and marked ``stale`` rather than left
    out: asked about the register, the reader is told what it holds.
    """

    import json

    cols = columns(record)
    by_id = {str(item.get("id")): item for item in cols}
    entries = items(record)
    wanted_column = str(column or "").strip()
    wanted_value = str(value or "").strip()
    if wanted_column and wanted_column not in by_id:
        raise WorkspaceError(
            f"Column '{wanted_column}' not found in register '{record.get('id')}'. "
            f"Its columns: {', '.join(by_id)}."
        )
    if wanted_value and not wanted_column:
        raise WorkspaceError("Name the column whose value to keep items by.")

    column_views = []
    for spec in cols:
        counts: dict[str, int] = {}
        for item in entries:
            cell = (item.get("cells") or {}).get(spec.get("id"))
            if isinstance(cell, Mapping) and str(cell.get("value") or "").strip():
                key = str(cell.get("value")) if spec.get("type") != "text" else "filled"
                counts[key] = counts.get(key, 0) + 1
        entry = {
            key: spec.get(key) for key in ("id", "title", "type", "scale") if spec.get(key)
        }
        assessment = spec.get("assessment")
        if isinstance(assessment, Mapping):
            entry["assessment"] = {
                key: assessment.get(key)
                for key in ("kind", "target_titles", "instruction")
                if assessment.get(key)
            }
        entry["counts"] = counts
        entry["unanswered"] = len(entries) - sum(counts.values())
        column_views.append(entry)

    def matches(item: Mapping) -> bool:
        if not wanted_column:
            return True
        cell = (item.get("cells") or {}).get(wanted_column)
        held = str(cell.get("value") or "") if isinstance(cell, Mapping) else ""
        if not wanted_value:
            return bool(held.strip())
        scale = str(by_id[wanted_column].get("scale") or "")
        wanted = normalize_value(scale, wanted_value) if scale in SCALES else None
        return held == (wanted or wanted_value)

    kept = [item for item in entries if matches(item)]
    # Only a column a model assesses against documents can go stale.
    digests = {
        str(spec["id"]): targets_digest(workspace, spec)
        for spec in cols
        if workspace is not None and spec.get("type") == "result"
        and isinstance(spec.get("assessment"), Mapping)
        and (spec.get("assessment") or {}).get("target_document_ids")
    }
    kept.sort(key=lambda item: _SEVERITY.get(answer_state(item) or "", 4))
    try:
        start = max(0, int(offset or 0))
    except (TypeError, ValueError):
        start = 0

    view: dict = {
        "id": record.get("id"),
        "title": record.get("title"),
        "description": _text(record.get("description"), limit=MODEL_TEXT_CHARS),
        "columns": column_views,
        "items_total": len(entries),
        "items_matching": len(kept),
        "order": "worst answer first (not met, partly met, met, not applicable, unanswered)",
        "items": [],
    }
    if wanted_column:
        view["filter"] = {"column": wanted_column, "value": wanted_value or "(any value)"}
    used = len(json.dumps(view, default=str, ensure_ascii=False))
    shown = 0
    for item in kept[start:]:
        section = str(item.get("section") or "").split("›")[-1].strip()
        entry = {
            "id": item.get("id"),
            "ref": ref(str(record.get("id")), str(item.get("id"))),
            "section": _text(section, limit=120),
            "requirement": _text(item.get("requirement"), limit=MODEL_TEXT_CHARS),
            "cells": {
                str(key): _cell_view(
                    by_id.get(str(key), {}), cell,
                    stale=str(key) in digests and cell_state(
                        item, str(key), assessment_basis(digests[str(key)], item)
                    ) == "stale",
                )
                for key, cell in (item.get("cells") or {}).items()
                if isinstance(cell, Mapping) and str(cell.get("value") or "").strip()
            },
        }
        size = len(json.dumps(entry, default=str, ensure_ascii=False)) + 2
        if shown and used + size > budget:
            break
        view["items"].append(entry)
        used += size
        shown += 1
    view["items_shown"] = shown
    left = len(kept) - start - shown
    if left > 0:
        view["items_withheld"] = left
        view["next_offset"] = start + shown
        view["note"] = (
            f"{left} more matching items were left out. Read on with offset "
            f"{start + shown}, or keep only the items you need with column and value."
        )
    return view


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
    column = {
        "id": _column_slug(title, taken),
        "title": title,
        "type": column_type,
        "scale": scale,
    }
    if isinstance(spec.get("assessment"), Mapping):
        if column_type != "result":
            raise WorkspaceError("Only a result column can be filled by an assessment.")
        column["assessment"] = dict(spec["assessment"])
    return column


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


def _cell(
    column: Mapping,
    values: Mapping,
    *,
    by: str,
    prior: Mapping | None = None,
    at: str | None = None,
) -> dict | None:
    """A cell as it is stored, or ``None`` when it is left empty.

    ``detail`` is what a model left beside its answer (its rationale, the
    passages it cited, what it judged against); it stays with the cell when a
    person corrects the value, so the correction can be read against it.
    """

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
            state = SCALES[str(column["scale"])][value]
            if state:
                cell["state"] = state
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
    detail = values["detail"] if "detail" in values else prior.get("detail")
    if isinstance(detail, Mapping) and detail:
        cell["detail"] = dict(detail)
    cell.update({"by": by, "user": _editor_id() if by == "auditor" else None, "at": at or utcnow()})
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
        if isinstance(spec.get("origin"), Mapping):
            # Where a requirement was read from: its document, its key there,
            # the pages and passages that state it.
            item["origin"] = dict(spec["origin"])
        cells: dict[str, dict] = {}
        for column_title, values in dict(spec.get("cells") or {}).items():
            column = by_title.get(str(column_title))
            if column is None:
                continue
            values = values if isinstance(values, Mapping) else {"value": values}
            cell = _cell(
                column, values,
                by=str(values.get("by") or "auditor"),
                at=str(values["at"]) if values.get("at") else None,
            )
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


def _new_item(entries: list[dict], values: Mapping) -> dict:
    """One requirement appended to ``entries``, its id kept or numbered."""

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
    return item


def add_item(workspace: Workspace, register_id: str, values: Mapping) -> dict:
    return add_items(workspace, register_id, [values])[0]


def add_items(workspace: Workspace, register_id: str, values: Iterable[Mapping]) -> list[dict]:
    """Add requirements in one save: every one is checked before any is kept,
    so a list refused at its third item leaves the register as it was."""

    record = get(workspace, register_id)
    entries = content(record).setdefault("items", [])
    staged = copy.deepcopy(entries)
    added = [_new_item(staged, spec) for spec in values]
    if not added:
        raise WorkspaceError("Name at least one requirement to add.")
    entries[:] = staged
    _touch(record)
    workspace.save()
    return added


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


# -- gap assessment ---------------------------------------------------------------
#
# A gap assessment is a task, not a kind: the model reads each requirement
# against the policies and procedures the auditor names and fills one coverage
# column, citing the passages it relied on. The column says what it was filled
# against (``assessment``), and each cell what it was judged on (its
# ``detail.basis``: those documents as they stood, and the requirement as it
# was worded), so a changed policy or a reworded requirement is assessed again
# and nothing else is. A cell an auditor filled is never overwritten.

GAP_KIND = "gap"
GAP_COLUMN_TITLE = "Design coverage"
#: The fields of a requirement its assessment depends on.
_ASSESSED_FIELDS = ("requirement", "actor", "timing", "threshold", "evidence_expected", "section")


def _document(workspace: Workspace, document_id: str) -> dict | None:
    return next(
        (doc for doc in workspace.documents if str(doc.get("id")) == str(document_id)), None
    )


def _document_title(workspace: Workspace, document: Mapping) -> str:
    from . import documents

    return documents.prose_name(workspace, document, str(document.get("id") or ""))


def document_register(workspace: Workspace, document_id: str) -> dict | None:
    """The register made from a document's requirements, if there is one."""

    return next(
        (
            record for record in workspace.requirement_registers
            if str((record.get("source") or {}).get("document_id") or "") == str(document_id)
        ),
        None,
    )


_UNSTATED = {"not stated", "not specified", "unspecified", "none stated", "n/a", "none"}
_PAGE_HEADING = re.compile(r"(?i)^page\s+\d+$")


def stated(value: object) -> str:
    """A field the analysis filled, or ``""`` where it wrote that the
    document does not say: a register cell left blank reads as unstated, and
    "Not stated" in the actor column was carried into findings as a name."""

    text = str(value or "").strip()
    return "" if text.rstrip(".").lower() in _UNSTATED else text


def section_name(value: object) -> str:
    """A section path without the "Page N" parts an outline falls back to."""

    parts = [part.strip() for part in str(value or "").split("›")]
    return " › ".join(part for part in parts if part and not _PAGE_HEADING.match(part))


def item_from_extracted(requirement: Mapping, document_id: str) -> dict:
    """One requirement the document analysis extracted, as a register item.

    A heading the outline fell back to ("Page 1") is a citation, not a
    section, and stays in ``citation``: as the section it led findings to
    open "Page 1 of the regulation requires…".
    """

    heading = [
        str(part).strip() for part in requirement.get("heading_path") or ()
        if str(part).strip() and not _PAGE_HEADING.match(str(part).strip())
    ]
    pages = [int(page) for page in requirement.get("pages") or () if int(page or 0) >= 1]
    return {
        "requirement": requirement.get("action"),
        "actor": stated(requirement.get("actor")),
        "timing": stated(requirement.get("timing_or_frequency")),
        "threshold": stated(requirement.get("threshold")),
        "evidence_expected": stated(requirement.get("evidence_expected")),
        "section": " › ".join(heading),
        "citation": f"p. {', '.join(str(page) for page in pages)}" if pages else "",
        "origin": {
            "document_id": str(document_id),
            "requirement_key": str(requirement.get("requirement_key") or ""),
            "heading_path": heading,
            "pages": pages,
            "citations": [dict(value) for value in requirement.get("source_citations") or ()],
        },
    }


def from_document(workspace: Workspace, document_id: str) -> dict:
    """The register of a document's extracted requirements, made once.

    Requirements are stored: a register made from a regulation keeps what it
    was made with, and a changed regulation is a new register. The one
    exception is a register migrated from a mapping that never finished
    (``source.complete`` false), which takes the requirements it was missing
    the first time it is asked for.
    """

    from . import document_requirements

    document = _document(workspace, document_id)
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    existing = document_register(workspace, document_id)
    if existing is not None and (existing.get("source") or {}).get("complete", True):
        return existing
    extracted = document_requirements.requirements_from_section_notes(workspace, str(document_id))
    title = _document_title(workspace, document)
    if existing is None:
        if not extracted:
            raise WorkspaceError(
                f"No requirements have been extracted from '{title}' yet; analyse the document first."
            )
        return create(
            workspace,
            title=f"{title} — requirements",
            columns=[],
            items=[item_from_extracted(value, str(document_id)) for value in extracted],
            source={"kind": "document", "document_id": str(document_id), "title": title, "complete": True},
        )
    entries = content(existing).setdefault("items", [])
    held = {str((item.get("origin") or {}).get("requirement_key") or "") for item in entries}
    taken = {str(item.get("id")) for item in entries}
    counter = len(entries)
    for value in extracted:
        if str(value.get("requirement_key") or "") in held:
            continue
        counter += 1
        while f"R-{counter}" in taken:
            counter += 1
        spec = item_from_extracted(value, str(document_id))
        entries.append({
            "id": f"R-{counter}", **_item_fields(spec), "origin": spec["origin"], "cells": {},
        })
        taken.add(f"R-{counter}")
    existing["source"] = {**dict(existing.get("source") or {}), "complete": True}
    _touch(existing)
    workspace.save()
    return existing


def answer_columns(record: Mapping) -> list[dict]:
    """The columns a person (or the agent) answers: every one a gap
    assessment does not fill."""

    return [column for column in columns(record) if not column.get("assessment")]


def make_checklist(workspace: Workspace, register_id: str) -> dict:
    """A register made a checklist: given a Response column to answer its
    requirements in, if it has no answer column yet."""

    record = get(workspace, register_id)
    if not answer_columns(record):
        add_column(workspace, register_id, DEFAULT_COLUMNS[0])
        record = get(workspace, register_id)
    return record


def checklist_from_document(workspace: Workspace, document_id: str) -> dict:
    """A checklist from a policy: the register of the document's extracted
    requirements, with a Response column to answer them in.

    A document's requirements are one register, whatever is done with them:
    asked for a checklist where a gap assessment already made the register,
    it is that register, given a Response column beside the coverage column
    if it has no answer column yet. Nothing here calls a model — the
    requirements are the ones the document analysis already extracted.
    """

    return make_checklist(workspace, from_document(workspace, document_id)["id"])


# -- answers as procedures ------------------------------------------------------
#
# A checklist answered "No" is an exception found by the person who answered
# it: on a branch visit the answer *is* the procedure — the vault was counted,
# the key register was looked at. The roll-up raises an observation from each
# such answer (``rcm_execution``), keyed by the answer's reference, and a
# finding drafted from it cites the answer as its execution and its evidence,
# where a tested criterion cites a test's result. A gap assessment's coverage
# verdict is a result too, of design rather than operation: a requirement the
# named policies do not cover, or cover in part, raises an observation the
# same way (a design gap), while the verdict stands — the auditor's, or the
# model's against the target documents as they are today. A stale verdict
# raises nothing.

ANSWER_KIND = "answer"
#: The answer states that are exceptions.
EXCEPTION_STATES = ("not_met", "partly_met")


def answer_ref(register_id: str, item_id: str, column_id: str) -> str:
    """The reference an answer is cited by: one cell of an answer column."""
    return f"{ANSWER_KIND}:{register_id}/{item_id}/{column_id}"


def split_answer_id(value: str) -> tuple[str, str, str]:
    """``<register>/<item>/<column>`` into its parts; empty strings if malformed."""
    parts = str(value or "").split("/")
    if len(parts) != 3 or not all(parts):
        return "", "", ""
    return parts[0], parts[1], parts[2]


def answer_exceptions(record: Mapping, item: Mapping) -> list[tuple[dict, dict]]:
    """The item's answers that record an exception: ``(column, cell)`` for each
    answer column of type result whose cell is not met or partly met."""

    cells = dict(item.get("cells") or {})
    found = []
    for column in answer_columns(record):
        if column.get("type") != "result":
            continue
        cell = cells.get(column["id"])
        if isinstance(cell, Mapping) and cell.get("state") in EXCEPTION_STATES:
            found.append((column, dict(cell)))
    return found


def is_gap(column: Mapping) -> bool:
    return (column.get("assessment") or {}).get("kind") == GAP_KIND


def result_columns(record: Mapping) -> list[dict]:
    """Columns whose cells are results an observation can be raised from: the
    answer columns of type result, and the gap assessments' coverage."""

    return [
        column for column in columns(record)
        if is_gap(column) or (not column.get("assessment") and column.get("type") == "result")
    ]


def cell_stands(
    workspace: Workspace, item: Mapping, column: Mapping, cell: Mapping | None,
    *, digest: str | None = None,
) -> bool:
    """Whether a cell records an exception that stands today. An answer does
    while it says so; a coverage verdict while it is the auditor's, or the
    model's against the target documents as they are now. ``digest`` is the
    column's targets digest, when the caller has it."""

    if not isinstance(cell, Mapping) or cell.get("state") not in EXCEPTION_STATES:
        return False
    if not is_gap(column):
        return True
    basis = assessment_basis(
        digest if digest is not None else targets_digest(workspace, column), item
    )
    return cell_state(item, column["id"], basis) in ("auditor", "current")


def standing_exceptions(workspace: Workspace, record: Mapping) -> list[tuple[dict, dict, dict]]:
    """``(item, column, cell)`` for every result in the register that records
    an exception standing today: answers not met or partly met, and current
    design gaps."""

    found = []
    for column in result_columns(record):
        digest = targets_digest(workspace, column) if is_gap(column) else None
        for item in items(record):
            cell = dict(item.get("cells") or {}).get(column["id"])
            if item.get("id") and cell_stands(workspace, item, column, cell, digest=digest):
                found.append((item, column, dict(cell)))
    return found


def assessed_for_design(workspace: Workspace, record: Mapping, item: Mapping) -> bool:
    """Whether a gap assessment's verdict on the requirement stands today:
    the auditor's, or the model's against the target documents as they are."""

    cells = dict(item.get("cells") or {})
    for column in gap_columns(record):
        if not cells.get(column["id"]):
            continue
        basis = assessment_basis(targets_digest(workspace, column), item)
        if cell_state(item, column["id"], basis) in ("auditor", "current"):
            return True
    return False


def answered_in_fieldwork(record: Mapping, item: Mapping) -> bool:
    """Whether a person, or the run on their behalf, answered the requirement
    in an answer column — not a gap assessment's design verdict."""

    cells = dict(item.get("cells") or {})
    return any(
        isinstance(cells.get(column["id"]), Mapping) and cells[column["id"]].get("state")
        for column in answer_columns(record)
        if column.get("type") == "result"
    )


def answer_material(record: Mapping, item: Mapping, column: Mapping, cell: Mapping) -> dict:
    """What an answer states, as its evidence is hashed: the requirement it
    answers, the answer, the note and support beside it, and who gave it —
    not when, so re-saving the same answer is not a change."""

    return {
        "register_id": str(record.get("id") or ""),
        "item_id": str(item.get("id") or ""),
        "column_id": str(column.get("id") or ""),
        "column": str(column.get("title") or ""),
        "requirement": str(item.get("requirement") or ""),
        "value": cell.get("value"),
        "state": cell.get("state"),
        "note": str(cell.get("note") or ""),
        "support": list(cell.get("support") or []),
        "by": cell.get("by"),
        # A design verdict's reasoning is what it states; what it was judged
        # against (``detail.basis``) moves with the targets and is the
        # standing, read by ``cell_stands``, not the content.
        **(
            {
                "assessment": GAP_KIND,
                "rationale": str((cell.get("detail") or {}).get("rationale") or ""),
                "gap": str((cell.get("detail") or {}).get("gap") or ""),
            }
            if is_gap(column) else {}
        ),
    }


def resolve_answer(
    workspace: Workspace, answer_id: str
) -> tuple[dict, dict, dict, dict | None] | None:
    """``(register, item, column, cell)`` for ``<register>/<item>/<column>``,
    the cell ``None`` when unanswered; ``None`` when any part is gone or the
    column holds no results (a text column)."""

    register_id, item_id, column_id = split_answer_id(answer_id)
    record = find(workspace, register_id) if register_id else None
    item = find_item(record, item_id) if record else None
    if record is None or item is None:
        return None
    column = next(
        (value for value in result_columns(record) if value.get("id") == column_id), None
    )
    if column is None:
        return None
    cell = dict(item.get("cells") or {}).get(column_id)
    return record, item, column, dict(cell) if isinstance(cell, Mapping) else None


def gap_columns(record: Mapping) -> list[dict]:
    return [
        column for column in columns(record)
        if (column.get("assessment") or {}).get("kind") == GAP_KIND
    ]


def find_gap_column(record: Mapping, target_document_ids: Iterable[str]) -> dict | None:
    targets = sorted({str(value) for value in target_document_ids if str(value).strip()})
    return next(
        (
            column for column in gap_columns(record)
            if sorted(column["assessment"].get("target_document_ids") or ()) == targets
        ),
        None,
    )


def gap_column(workspace: Workspace, register_id: str, target_document_ids: Iterable[str]) -> dict:
    """The register's coverage column for these targets, added if it has none."""

    record = get(workspace, register_id)
    targets = sorted({str(value) for value in target_document_ids if str(value).strip()})
    if not targets:
        raise WorkspaceError("Select at least one policy or procedure to assess against.")
    found = find_gap_column(record, targets)
    if found is not None:
        return found
    titles = []
    for target in targets:
        document = _document(workspace, target)
        if document is None:
            raise WorkspaceError(f"Document '{target}' not found.")
        titles.append(_document_title(workspace, document))
    held = {str(column.get("title")) for column in columns(record)}
    title = GAP_COLUMN_TITLE if GAP_COLUMN_TITLE not in held else f"{GAP_COLUMN_TITLE} — {', '.join(titles)}"
    return add_column(workspace, register_id, {
        "title": title[:MAX_TITLE],
        "type": "result",
        "scale": "coverage",
        "assessment": {"kind": GAP_KIND, "target_document_ids": targets, "target_titles": titles},
    })


def assessment_requirement(item: Mapping, index: int) -> dict:
    """A register item as the gap-assessment worker reads a requirement."""

    origin = dict(item.get("origin") or {})
    section = str(item.get("section") or "")
    return {
        "requirement_key": str(item.get("id") or ""),
        "requirement_index": int(index),
        "unit_text_sha": "",
        "heading_path": list(origin.get("heading_path") or ([section] if section else [])),
        "pages": list(origin.get("pages") or []),
        "actor": str(item.get("actor") or ""),
        "action": str(item.get("requirement") or ""),
        "timing_or_frequency": str(item.get("timing") or ""),
        "threshold": str(item.get("threshold") or ""),
        "evidence_expected": str(item.get("evidence_expected") or ""),
        "source_citations": list(origin.get("citations") or []),
    }


def assessment_basis(targets_digest: str | None, item: Mapping) -> str | None:
    """What one cell is judged on: the targets as they stand and the
    requirement as it is worded. ``None`` when a target is gone."""

    if not targets_digest:
        return None
    import hashlib
    import json

    payload = {
        "targets": targets_digest,
        "requirement": {key: " ".join(str(item.get(key) or "").split()) for key in _ASSESSED_FIELDS},
    }
    return hashlib.sha1(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def targets_digest(workspace: Workspace, column: Mapping) -> str | None:
    from . import document_requirements

    return document_requirements.targets_digest(
        workspace, (column.get("assessment") or {}).get("target_document_ids") or ()
    )


def cell_state(item: Mapping, column_id: str, basis: str | None) -> str:
    """``open`` (nothing in it), ``auditor`` (a person's answer, which stands),
    ``current`` or ``stale`` (a model's, against today's basis or not)."""

    cell = dict(item.get("cells") or {}).get(column_id)
    if not cell or not cell.get("value"):
        return "open"
    if cell.get("by") != "model":
        return "auditor"
    held = (cell.get("detail") or {}).get("basis")
    return "current" if basis and held == basis else "stale"


def items_to_assess(
    workspace: Workspace, record: Mapping, column: Mapping, *, force: bool = False
) -> list[tuple[int, dict, str | None]]:
    """``(position, item, basis)`` for every requirement the assessment owes:
    open or stale cells, or every model cell when ``force``. An auditor's
    answer is never in it."""

    digest = targets_digest(workspace, column)
    owed = []
    for index, item in enumerate(items(record), start=1):
        basis = assessment_basis(digest, item)
        state = cell_state(item, column["id"], basis)
        if state == "open" or state == "stale" or (force and state == "current"):
            owed.append((index, item, basis))
    return owed


def record_assessment(
    record: dict,
    item_id: str,
    column_id: str,
    *,
    verdict: str,
    note: str,
    support: Iterable[str],
    detail: Mapping,
) -> str:
    """Write a model's answer into one cell, in memory (the caller's save
    commits it). ``kept`` when an auditor answered the cell first."""

    item = get_item(record, item_id)
    column = get_column(record, column_id)
    cells = item.setdefault("cells", {})
    prior = cells.get(column_id)
    if prior and prior.get("value") and prior.get("by") != "model":
        return "kept"
    cell = _cell(
        column,
        {"value": verdict, "note": note, "support": list(support), "detail": dict(detail)},
        by="model",
    )
    if cell is None:
        cells.pop(column_id, None)
    else:
        cells[column_id] = cell
    record["updated"] = utcnow()
    return "recorded"


def assessment_summary(workspace: Workspace, record: Mapping, column: Mapping) -> dict:
    """Where one gap assessment stands: answered, owed, stale, by value."""

    digest = targets_digest(workspace, column)
    counts = {value: 0 for value in SCALES["coverage"]}
    states = {"open": 0, "auditor": 0, "current": 0, "stale": 0}
    entries = items(record)
    for item in entries:
        state = cell_state(item, column["id"], assessment_basis(digest, item))
        states[state] += 1
        value = str((dict(item.get("cells") or {}).get(column["id"]) or {}).get("value") or "")
        if state != "open" and value in counts:
            counts[value] += 1
    judged = len(entries) - states["open"]
    return {
        "total": len(entries),
        "judged": judged,
        "pending": states["open"],
        "stale": states["stale"],
        "by_auditor": states["auditor"],
        "complete": bool(entries) and states["open"] == 0,
        # Every answer stands against the documents as they are now.
        "current": digest is not None and states["stale"] == 0,
        "counts": counts,
    }


# -- checklist scope --------------------------------------------------------------
#
# A checklist is a register answered one instance at a time — one outsourcing
# arrangement, one contract, one case. Not every requirement of a regulation
# can be: "the board approves an outsourcing policy" holds for the entity,
# not for any one arrangement. The scope column says which, the way a gap
# assessment's coverage column says what the policies cover: the model fills
# it (``documents.checklist_scoped``), in batches, under the auditor's
# instruction; a per-instance cell's note is the question the reviewer asks of
# the instance and its detail what to inspect, an entity-wide cell's note the
# reason it is left out. Each cell records what it was judged on — the
# requirement as worded and the instruction — so a reworded requirement or a
# new instruction is judged again and nothing else is, and a cell a person
# set is never overwritten. The register keeps every requirement: the scope
# narrows what the reviewer is shown, never what a gap assessment judges.

SCOPE_KIND = "review_scope"
SCOPE_COLUMN_TITLE = "Review scope"
SCOPE_VALUES = ("per_instance", "entity_wide")
#: Requirements per model turn. Fixed over the register's whole item list,
#: never over what is still owed: a batch numbered by what was left would
#: renumber as earlier batches committed and re-expand as a second,
#: already-billed unit.
SCOPE_BATCH_SIZE = 20


def is_scope_column(column: Mapping) -> bool:
    return (column.get("assessment") or {}).get("kind") == SCOPE_KIND


def scope_column(record: Mapping) -> dict | None:
    return next((column for column in columns(record) if is_scope_column(column)), None)


def _instruction_text(value: object) -> str:
    return " ".join(str(value or "").split())[:4_000]


def scope_instruction(record: Mapping | None, requested: object = None) -> str:
    """The instruction a register is scoped under: the one asked for now,
    else the one its scope column was last filled under. What an instance is
    belongs to the checklist, so a later run that says nothing keeps it."""

    text = _instruction_text(requested)
    if text or record is None:
        return text
    column = scope_column(record)
    return _instruction_text(((column or {}).get("assessment") or {}).get("instruction"))


def scope_basis(item: Mapping, instruction: str) -> str:
    """What one scope cell is judged on: the requirement as worded and the
    instruction."""

    import hashlib
    import json

    payload = {
        "instruction": _instruction_text(instruction),
        "requirement": {key: " ".join(str(item.get(key) or "").split()) for key in _ASSESSED_FIELDS},
    }
    return hashlib.sha1(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def scope_batches(record: Mapping) -> list[list[tuple[int, dict]]]:
    """The register's items as fixed batches of ``(position, item)``."""

    entries = list(enumerate(items(record), start=1))
    return [entries[start:start + SCOPE_BATCH_SIZE] for start in range(0, len(entries), SCOPE_BATCH_SIZE)]


def items_to_scope(
    record: Mapping, instruction: str, *, force: bool = False
) -> list[tuple[int, dict, str]]:
    """``(position, item, basis)`` for every requirement the scope owes:
    open or stale cells, or every model cell when ``force``. A person's
    cell is never in it."""

    column = scope_column(record)
    owed = []
    for index, item in enumerate(items(record), start=1):
        basis = scope_basis(item, instruction)
        state = cell_state(item, column["id"], basis) if column else "open"
        if state in {"open", "stale"} or (force and state == "current"):
            owed.append((index, item, basis))
    return owed


def ensure_scope_column(record: dict, instruction: str) -> dict:
    """The register's scope column, added in memory (the caller's save
    commits it), with the instruction it is filled under recorded on it. The
    answer columns are the checklist's own, given when the register is made a
    checklist (``documents.requirements_registered``)."""

    entries = content(record).setdefault("columns", [])
    column = scope_column(record)
    if column is None:
        taken = {str(value.get("id")) for value in entries}
        column = _column(
            {
                "title": SCOPE_COLUMN_TITLE if SCOPE_COLUMN_TITLE not in {
                    str(value.get("title")) for value in entries
                } else f"{SCOPE_COLUMN_TITLE} (checklist)",
                "type": "result",
                "scale": "scope",
                "assessment": {"kind": SCOPE_KIND},
            },
            taken,
        )
        entries.append(column)
    column.setdefault("assessment", {})["instruction"] = _instruction_text(instruction)
    return column


def record_scope(
    record: dict,
    item_id: str,
    decision: Mapping,
    *,
    basis: str,
    run_id: str,
    unit_id: str,
) -> str:
    """Write one scope decision into the item's scope cell, in memory:
    ``recorded``, or ``kept`` when a person set the cell first."""

    column = scope_column(record)
    if column is None:
        raise WorkspaceError("The register has no review scope column.")
    included = str(decision.get("decision") or "") == "include"
    detail = {"basis": basis, "agent_run_id": run_id, "unit_id": unit_id}
    if included:
        detail["evidence"] = _text(decision.get("evidence"), limit=2_000)
    return record_assessment(
        record,
        item_id,
        column["id"],
        verdict="per_instance" if included else "entity_wide",
        note=str(decision.get("question") if included else decision.get("reason") or ""),
        support=[],
        detail=detail,
    )


def scope_summary(record: Mapping) -> dict:
    """What the scope holds: how many requirements are checked per instance,
    and the ones left out with why, in the register's order."""

    column = scope_column(record)
    if column is None:
        return {"column_id": None, "instruction": "", "per_instance": 0, "entity_wide": [], "open": 0}
    per_instance = 0
    left_out: list[dict] = []
    open_count = 0
    for item in items(record):
        cell = dict(item.get("cells") or {}).get(column["id"]) or {}
        value = cell.get("value")
        if value == "per_instance":
            per_instance += 1
        elif value == "entity_wide":
            left_out.append({"item_id": str(item.get("id")), "reason": str(cell.get("note") or "")})
        else:
            open_count += 1
    return {
        "column_id": column["id"],
        "instruction": scope_instruction(record),
        "per_instance": per_instance,
        "entity_wide": left_out,
        "open": open_count,
    }


def registers_from_mappings(mappings: Iterable[Mapping]) -> list[dict]:
    """The registers the requirement mappings migrate into (framework 4d).

    One register per source document, its id derived from the document so a
    migration that is interrupted and run again writes the same registers.
    Its requirements are every requirement any mapping judged, in the
    source's order. Each set of targets becomes a coverage column, filled from
    the best mapping of that set — finished before unfinished, then the
    newest — with the model's verdicts as model cells. Each cell's basis is
    computed from what the mapping recorded of its targets, so a migrated
    answer that is still current is not asked again.
    """

    import hashlib

    from .document_requirements import stored_targets_digest

    by_source: dict[str, list[Mapping]] = {}
    for mapping in mappings:
        source = str(mapping.get("source_document_id") or "")
        if source:
            by_source.setdefault(source, []).append(mapping)
    records: list[dict] = []
    for source_id, group in sorted(by_source.items()):
        best: dict[tuple[str, ...], Mapping] = {}
        for mapping in group:
            targets = tuple(sorted(str(value) for value in mapping.get("target_document_ids") or ()))
            verdicts = dict(mapping.get("verdicts") or {})
            rank = (
                len(verdicts) >= int(mapping.get("total_requirements") or 0),
                str(mapping.get("updated_at") or ""),
            )
            held = best.get(targets)
            if held is None or rank > (
                len(dict(held.get("verdicts") or {})) >= int(held.get("total_requirements") or 0),
                str(held.get("updated_at") or ""),
            ):
                best[targets] = mapping
        rows: dict[str, Mapping] = {}
        for mapping in best.values():
            for key, row in dict(mapping.get("verdicts") or {}).items():
                if isinstance(row, Mapping) and str(row.get("action") or "").strip():
                    rows.setdefault(str(key), row)
        ordered = sorted(rows.items(), key=lambda pair: (int(pair[1].get("requirement_index") or 0), pair[0]))
        item_ids = {key: f"R-{index}" for index, (key, _row) in enumerate(ordered, start=1)}
        column_specs: list[dict] = []
        cell_values: dict[str, dict[str, dict]] = {}
        for position, (targets, mapping) in enumerate(sorted(best.items())):
            titles = [
                str(entry.get("title") or entry.get("document_id") or "")
                for entry in mapping.get("target_documents") or ()
                if isinstance(entry, Mapping)
            ] or list(targets)
            title = GAP_COLUMN_TITLE if position == 0 else f"{GAP_COLUMN_TITLE} — {', '.join(titles)}"
            column_specs.append({
                "title": title[:MAX_TITLE], "type": "result", "scale": "coverage",
                "assessment": {
                    "kind": GAP_KIND, "target_document_ids": list(targets), "target_titles": titles,
                },
            })
            digest = stored_targets_digest(mapping.get("target_documents") or ())
            for key, row in dict(mapping.get("verdicts") or {}).items():
                if str(key) not in item_ids or row.get("verdict") not in SCALES["coverage"]:
                    continue
                spec = item_from_extracted({**row, "requirement_key": key}, source_id)
                cell_values.setdefault(str(key), {})[title[:MAX_TITLE]] = {
                    "value": row["verdict"],
                    "note": row.get("gap") or "",
                    "support": [
                        f"document:{citation.get('document_id')}"
                        for citation in row.get("target_citations") or ()
                        if isinstance(citation, Mapping) and citation.get("document_id")
                    ],
                    "by": "model",
                    "at": row.get("judged_at"),
                    "detail": {
                        "basis": assessment_basis(digest, _item_fields(spec)),
                        "rationale": str(row.get("rationale") or ""),
                        "gap": str(row.get("gap") or ""),
                        "target_citations": list(row.get("target_citations") or []),
                        "target_coverage": dict(row.get("target_coverage") or {}),
                        "candidates_considered": int(row.get("candidates_considered") or 0),
                        "agent_run_id": row.get("agent_run_id"),
                        "unit_id": row.get("unit_id"),
                        "model": str(mapping.get("model") or ""),
                        "migrated_from": str(mapping.get("basis") or mapping.get("id") or ""),
                    },
                }
        item_specs = [
            {
                **item_from_extracted({**row, "requirement_key": key}, source_id),
                "id": item_ids[key],
                "cells": cell_values.get(key, {}),
            }
            for key, row in ordered
        ]
        first = group[0]
        source_title = str(first.get("source_title") or source_id)
        record = build(
            title=f"{source_title} — requirements",
            columns=column_specs,
            items=item_specs,
            source={
                "kind": "document",
                "document_id": source_id,
                "title": source_title,
                "complete": all(
                    len(dict(mapping.get("verdicts") or {})) >= int(mapping.get("total_requirements") or 0)
                    for mapping in best.values()
                ),
                "migrated_from": sorted(str(mapping.get("basis") or mapping.get("id") or "") for mapping in group),
            },
            register_id="REG-" + hashlib.sha1(source_id.encode("utf-8")).hexdigest()[:10].upper(),
        )
        record["provenance"] = artifact_provenance.authored_by_person(user_id=None)
        records.append(record)
    return records


def planning_summary(workspace: Workspace, *, max_characters: int = 16_000) -> list[dict]:
    """Answered requirements, gaps first, for the matrix's drafting
    (``planning.rcm``'s ``requirement_mappings`` source).

    An auditor's answer always counts; a model's only while it stands against
    the documents as they are now. Within the budget each register reports
    how many answered requirements it left out, so a cut list never reads as
    the whole register.
    """

    import json

    summaries: list[dict] = []
    used = 0
    for record in registers(workspace):
        result_columns = [column for column in columns(record) if column.get("type") == "result"]
        digests = {
            column["id"]: targets_digest(workspace, column)
            for column in result_columns if column.get("assessment")
        }
        answered: list[tuple[int, int, dict, dict]] = []
        for index, item in enumerate(items(record), start=1):
            standing: dict[str, dict] = {}
            for column in result_columns:
                cell = dict(item.get("cells") or {}).get(column["id"])
                if not cell or not cell.get("state"):
                    continue
                if cell.get("by") == "model" and cell_state(
                    item, column["id"], assessment_basis(digests.get(column["id"]), item)
                ) != "current":
                    continue
                standing[column["title"]] = cell
            if standing:
                worst = min(_SEVERITY.get(str(cell["state"]), 4) for cell in standing.values())
                answered.append((worst, index, item, standing))
        if not answered:
            continue
        answered.sort(key=lambda entry: (entry[0], entry[1]))
        rows: list[dict] = []
        omitted = 0
        # Over budget already: the register is still named, with how much of
        # it was left out, rather than dropped from the list unseen.
        spent = used >= max_characters
        for _worst, index, item, standing in answered:
            if spent:
                omitted += 1
                continue
            citations = [
                f"{citation.get('title') or citation.get('document_id')} p.{int(citation.get('page') or 1)}"
                for cell in standing.values()
                for citation in ((cell.get("detail") or {}).get("target_citations") or [])[:3]
                if isinstance(citation, Mapping)
            ][:3]
            entry = {
                "requirement_id": str(item["id"]),
                "requirement_index": index,
                "section": str(item.get("section") or ""),
                "actor": str(item.get("actor") or ""),
                "requirement": str(item.get("requirement") or "")[:320],
                "answers": {title: str(cell.get("value")) for title, cell in standing.items()},
                "gap": next(
                    (reason for cell in standing.values()
                     if cell.get("state") != "met"
                     and (reason := cell_reason(cell, limit=240, gaps_only=True))),
                    "",
                ),
                "source_pages": [f"p.{page}" for page in (item.get("origin") or {}).get("pages") or []][:3],
                "target_references": citations,
            }
            size = len(json.dumps(entry, ensure_ascii=False))
            if used + size > max_characters and rows:
                omitted += 1
                continue
            rows.append(entry)
            used += size
        summaries.append({
            "register_id": record["id"],
            "title": str(record.get("title") or ""),
            "source_document_id": str((record.get("source") or {}).get("document_id") or ""),
            "total_requirements": len(items(record)),
            "rows_included": len(rows),
            "rows_omitted": omitted,
            "requirements": rows,
        })
    return summaries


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

    # The review scope is how the register is read — which requirements a
    # reviewer is shown for one instance — not what it asserts, so scoping it
    # stales nothing and leaves a sign-off standing (as moving a file to
    # another folder does). It is also what lets its batches commit side by
    # side, each guarded on the register they scope.
    scoped = {column["id"] for column in columns(record) if is_scope_column(column)}
    return {
        "title": record.get("title"),
        "columns": [column for column in columns(record) if column["id"] not in scoped],
        "items": [
            {
                **{key: value for key, value in item.items() if key not in {"execution_rollup", "cells"}},
                "cells": {
                    column_id: cell
                    for column_id, cell in dict(item.get("cells") or {}).items()
                    if column_id not in scoped
                },
            }
            for item in items(record)
        ],
    }
