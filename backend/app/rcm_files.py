"""Risk and control matrices as files (framework chunk 4f, slice 1).

An engagement may keep several matrices — one per cycle, or one imported from
a client's own control framework beside the one the agent drafted. Each is a
file, ``rcm.<id>``:

- **The default matrix**, ``rcm.default``, is the one every engagement has had.
  It needs no record of its own: a row with no ``file_id`` is in it, so every
  existing workspace keeps working unchanged.
- **Another matrix** is a native file (``workspace.rcm_files``): a row in the
  workspace database's ``files`` table and its content under
  ``Files/Risk and control matrices/``. Its rows stay rows in ``Planning/RCM``
  and carry its id as ``file_id``. A record set is still records.

Rows keep their ids across matrices (``RCM-…`` is unique in the workspace), so
``rcm:<id>`` refs, tests linked by ``rcm_id`` and findings citing a row never
change when a row moves.

Drafting stays in the default matrix for now (``planning.rcm_ready`` reads,
matches and redrafts only :func:`drafted_rows`), so another matrix is imported
or written by hand, and a draft of the default matrix never revises its rows.
Tests, fieldwork, the roll-up and findings run over every matrix's rows.

Each matrix has its own cycle (slice 2a): the default's is ``planning["cycle"]``,
designed with its rules; another's is a shape in its record — the steps its
rows' processes are chosen from — written by hand, or taken from a workbook's
processes when one is imported into a matrix that has none (:func:`cycle`,
:func:`set_cycle`). Its ref is ``planning:cycle.<id>`` (:func:`cycle_ref`), so
the default's ``planning:cycle`` and every hash stamped against it are as they
were.

A matrix may be **drafted** (slice 2b): created with ``drafted`` set, its title
and description are the focus the agent drafts its cycle and its rows for
(:func:`focus`). ``planning.cycle_ready`` and ``planning.rcm_ready`` expand one
unit per drafted matrix (:func:`unit_id`; the default's ids are unchanged), its
cycle proposes rules of its own, recorded against it (``cycle_rulesets``), and
its rows land with its ``file_id``. A matrix that is not drafted is imported or
written by hand, and nothing in a workflow writes it.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone

from . import artifact_provenance
from .planning_cycle import MAX_CYCLE_NAME_CHARACTERS, MAX_CYCLE_STEPS
from .workspaces import (
    RCM_IMPORT_FIELDS,
    Workspace,
    WorkspaceError,
    _editor_id,
    validate_cycle,
)

KIND = "rcm"
DEFAULT = "default"
DEFAULT_TITLE = "Risk and control matrix"
MAX_TITLE = 200
MAX_TEXT = 4_000
_ID = re.compile(r"^MTX-[A-Za-z0-9]+$")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def file_id(instance: object) -> str:
    """``rcm.<instance>``, the matrix's engagement file id."""

    return f"{KIND}.{str(instance or '').strip() or DEFAULT}"


def instance_of(row: Mapping) -> str:
    """The matrix a row is in: its ``file_id``, or the default."""

    return str(row.get("file_id") or "").strip() or DEFAULT


def in_default(row: Mapping) -> bool:
    return instance_of(row) == DEFAULT


def drafted_rows(workspace: Workspace, instance: str = DEFAULT) -> list[dict]:
    """The rows a draft of one matrix reads and revises: that matrix's own.

    The default's by default, which is what a revision request and the
    memorandum's coverage warnings read.
    """

    instance = str(instance or "").strip() or DEFAULT
    return [row for row in workspace.rcm if instance_of(row) == instance]


def cycle_ref(instance: object) -> str:
    """The ref a matrix's cycle is stamped and guarded under."""

    instance = str(instance or "").strip() or DEFAULT
    return "planning:cycle" if instance == DEFAULT else f"planning:cycle.{instance}"


def is_drafted(workspace: Workspace, instance: str) -> bool:
    """Whether the agent drafts this matrix: the default, or one created to be."""

    instance = str(instance or "").strip() or DEFAULT
    if instance == DEFAULT:
        return True
    record = find(workspace, instance)
    return bool(((record or {}).get("content") or {}).get("drafted"))


def drafted_instances(workspace: Workspace) -> list[str]:
    """The matrices the agent drafts, the default first."""

    return [
        DEFAULT,
        *(
            str(record["id"])
            for record in workspace.rcm_files
            if ((record.get("content") or {}).get("drafted"))
        ),
    ]


def focus(workspace: Workspace, instance: str) -> dict | None:
    """What a drafted matrix other than the default is about, or ``None`` for
    the default, which covers the engagement."""

    instance = str(instance or "").strip() or DEFAULT
    if instance == DEFAULT:
        return None
    record = find(workspace, instance) or {}
    return {
        "title": str(record.get("title") or ""),
        "description": str((record.get("content") or {}).get("description") or ""),
    }


def unit_id(kind: str, instance: object) -> str:
    """A drafting unit's id: the bare kind for the default, as it always was."""

    instance = str(instance or "").strip() or DEFAULT
    return kind if instance == DEFAULT else f"{kind}.{instance}"


def unit_matrix(value: object) -> str:
    """The matrix a drafting unit id names."""

    _, separator, instance = str(value or "").partition(".")
    return instance if separator and instance else DEFAULT


def records(workspace: Workspace) -> list[dict]:
    return list(workspace.rcm_files)


def find(workspace: Workspace, instance: str) -> dict | None:
    return next((record for record in workspace.rcm_files if record.get("id") == instance), None)


def exists(workspace: Workspace, instance: str) -> bool:
    return instance == DEFAULT or find(workspace, instance) is not None


def _require(workspace: Workspace, instance: str) -> str:
    instance = str(instance or "").strip() or DEFAULT
    if not exists(workspace, instance):
        raise WorkspaceError(f"Risk and control matrix '{instance}' was not found.")
    return instance


def rows(workspace: Workspace, instance: str) -> list[dict]:
    instance = _require(workspace, instance)
    return [row for row in workspace.rcm if instance_of(row) == instance]


def _summary(workspace: Workspace, instance: str, record: Mapping | None) -> dict:
    held = [row for row in workspace.rcm if instance_of(row) == instance]
    return {
        "id": instance,
        "file_id": file_id(instance),
        "title": str((record or {}).get("title") or DEFAULT_TITLE),
        "description": str(((record or {}).get("content") or {}).get("description") or ""),
        "default": instance == DEFAULT,
        "rows": len(held),
        "updated": (record or {}).get("updated"),
        "cycle": cycle(workspace, instance) or None,
        "drafted": instance == DEFAULT
        or bool(((record or {}).get("content") or {}).get("drafted")),
    }


def instances(workspace: Workspace) -> list[dict]:
    """Every matrix, the default first, each with its row count."""

    return [
        _summary(workspace, DEFAULT, None),
        *(_summary(workspace, str(record["id"]), record) for record in workspace.rcm_files),
    ]


def cycle(workspace: Workspace, instance: str) -> dict:
    """A matrix's cycle shape, or ``{}`` where it has none.

    The default's is the engagement's designed cycle, rules and all; another's
    is the shape its record holds.
    """

    instance = str(instance or "").strip() or DEFAULT
    if instance == DEFAULT:
        return dict(workspace.planning.get("cycle") or {})
    record = find(workspace, instance)
    return dict(((record or {}).get("content") or {}).get("cycle") or {})


def cycle_from_rows(raw_rows: Iterable[Mapping], name: str) -> dict | None:
    """A shape whose steps are the rows' processes, in the order they appear.

    ``None`` where the rows name no process, or name more, or longer, than a
    cycle holds: a step cut short would no longer be the process its rows
    name, so the rows are left to stand outside a cycle instead.
    """

    names = list(
        dict.fromkeys(
            " ".join(str(raw.get("process") or "").split()) for raw in raw_rows
        )
    )
    names = [value for value in names if value]
    if (
        not names
        or len(names) > MAX_CYCLE_STEPS
        or any(len(value) > MAX_CYCLE_NAME_CHARACTERS for value in names)
    ):
        return None
    return {"name": name[:MAX_CYCLE_NAME_CHARACTERS], "steps": [{"name": value} for value in names]}


def _stamped(workspace: Workspace, record: Mapping, payload: object) -> dict:
    shape = validate_cycle(workspace, payload)
    prior = ((record.get("content") or {}).get("cycle")) or None
    return {
        **shape,
        "created_by": "user",
        "provenance": (
            artifact_provenance.edited_by_person(prior, user_id=_editor_id())
            if prior
            else artifact_provenance.authored_by_person(user_id=_editor_id())
        ),
        "updated": utcnow(),
    }


def set_cycle(workspace: Workspace, instance: str, payload: object, *, save: bool = True) -> dict:
    """Write the cycle of a matrix other than the default, as the auditor's.

    Validated as the default's is. The default's cycle is designed with its
    rules, on the cycle page, and is not written here. An auditor's shape is
    theirs: a drafting run leaves it standing unless the run is in permission
    mode and the auditor accepts the redraft.
    """

    if (str(instance or "").strip() or DEFAULT) == DEFAULT:
        raise WorkspaceError("The default matrix's cycle is designed on the cycle page.")
    record = find(workspace, instance)
    if record is None:
        raise WorkspaceError(f"Risk and control matrix '{instance}' was not found.")
    shape = _stamped(workspace, record, payload)
    record.setdefault("content", {})["cycle"] = shape
    record["updated"] = shape["updated"]
    if save:
        workspace.save()
    return _summary(workspace, instance, record)


def store_drafted_cycle(workspace: Workspace, instance: str, shape: Mapping) -> dict:
    """Write a drafted matrix's cycle as the agent committed it.

    The shape arrives validated and stamped by the executor; the record is
    saved by the transaction the commit runs in.
    """

    record = find(workspace, instance)
    if record is None:
        raise WorkspaceError(f"Risk and control matrix '{instance}' was not found.")
    stored = {**validate_cycle(workspace, dict(shape)), **{
        key: shape[key]
        for key in (
            "created_by", "agent_run_id", "workflow_parents", "provenance",
            "schema_basis", "apm_sha1",
        )
        if key in shape
    }, "updated": utcnow()}
    record.setdefault("content", {})["cycle"] = stored
    record["updated"] = stored["updated"]
    return stored


def title_of(workspace: Workspace, instance: str) -> str:
    record = find(workspace, instance) if instance != DEFAULT else None
    return str((record or {}).get("title") or DEFAULT_TITLE)


def _title(value: object) -> str:
    text = " ".join(str(value or "").split())[:MAX_TITLE]
    if not text:
        raise WorkspaceError("Give the matrix a title.")
    return text


def create(
    workspace: Workspace, *, title: object, description: object = "", drafted: bool = False
) -> dict:
    """A new, empty matrix. A drafted one is written by the agent, for the
    focus its title and description name; another is imported or written by
    hand."""

    now = utcnow()
    record = {
        "id": f"MTX-{uuid.uuid4().hex[:8].upper()}",
        "title": _title(title),
        "content_type": "application/json",
        "content": {
            "description": str(description or "").strip()[:MAX_TEXT],
            **({"drafted": True} if drafted else {}),
        },
        "provenance": artifact_provenance.authored_by_person(user_id=_editor_id()),
        "created": now,
        "updated": now,
    }
    if any(item["title"].casefold() == record["title"].casefold() for item in instances(workspace)):
        raise WorkspaceError(f"A matrix called '{record['title']}' already exists.")
    workspace.rcm_files.append(record)
    workspace.save()
    return _summary(workspace, record["id"], record)


def update(
    workspace: Workspace,
    instance: str,
    *,
    title: object = None,
    description: object = None,
    drafted: bool | None = None,
) -> dict:
    if instance == DEFAULT:
        raise WorkspaceError("The default matrix keeps its name.")
    record = find(workspace, instance)
    if record is None:
        raise WorkspaceError(f"Risk and control matrix '{instance}' was not found.")
    if title is not None:
        record["title"] = _title(title)
    if description is not None:
        record.setdefault("content", {})["description"] = str(description or "").strip()[:MAX_TEXT]
    if drafted is not None:
        content = record.setdefault("content", {})
        if drafted:
            content["drafted"] = True
        else:
            content.pop("drafted", None)
    record["provenance"] = artifact_provenance.edited_by_person(record, user_id=_editor_id())
    record["updated"] = utcnow()
    workspace.save()
    return _summary(workspace, instance, record)


def delete(workspace: Workspace, instance: str) -> None:
    """Remove an empty matrix. Its rows are moved or removed first, so a row's
    tests and findings are never orphaned by a matrix going."""

    if instance == DEFAULT:
        raise WorkspaceError("The default matrix cannot be deleted.")
    record = find(workspace, instance)
    if record is None:
        raise WorkspaceError(f"Risk and control matrix '{instance}' was not found.")
    held = rows(workspace, instance)
    if held:
        raise WorkspaceError(
            f"'{record['title']}' still holds {len(held)} row{'s' if len(held) != 1 else ''}; "
            "move or remove them first."
        )
    workspace.rcm_files.remove(record)
    workspace.save()


def move(workspace: Workspace, row_ids: Iterable[object], instance: str) -> list[dict]:
    """Move rows into a matrix. A row keeps its id, tests and findings."""

    instance = _require(workspace, instance)
    wanted = list(dict.fromkeys(str(value) for value in row_ids if str(value or "").strip()))
    by_id = {str(row.get("id")): row for row in workspace.rcm}
    missing = [value for value in wanted if value not in by_id]
    if missing:
        raise WorkspaceError(f"RCM row '{missing[0]}' was not found.")
    moved = []
    for value in wanted:
        row = by_id[value]
        if instance_of(row) == instance:
            continue
        if instance == DEFAULT:
            row.pop("file_id", None)
        else:
            row["file_id"] = instance
        row["provenance"] = artifact_provenance.edited_by_person(row, user_id=_editor_id())
        row["updated"] = utcnow()
        moved.append(row)
    if moved:
        workspace.save()
    return moved


def import_rows(workspace: Workspace, instance: str, raw_rows: Iterable[Mapping]) -> dict:
    """Bring a workbook's rows into a matrix.

    A row whose ``id`` is already in the workspace is updated where it stands,
    as a re-imported export always was (``Workspace.import_rcm``). Any other
    row with a risk is added to this matrix as the auditor's own — imported,
    so unstamped: nothing in the graph made it, and nothing will redraft it.
    """

    instance = _require(workspace, instance)
    known = {str(row.get("id")) for row in workspace.rcm}
    existing: list[dict] = []
    added: list[dict] = []
    skipped = 0
    for raw in raw_rows:
        row_id = str(raw.get("id") or "").strip()
        if row_id and row_id in known:
            existing.append(dict(raw))
            continue
        if not str(raw.get("risk") or "").strip():
            skipped += 1
            continue
        payload = {field: raw.get(field) for field in RCM_IMPORT_FIELDS if raw.get(field) not in (None, "")}
        attributes = payload.get("control_attributes")
        if isinstance(attributes, str):
            try:
                payload["control_attributes"] = json.loads(attributes)
            except json.JSONDecodeError as error:
                raise WorkspaceError(
                    f"Row '{raw.get('risk')}': control_attributes must be valid JSON."
                ) from error
        payload = {key: (str(value) if key != "control_attributes" else value) for key, value in payload.items()}
        if row_id and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", row_id):
            payload["id"] = row_id
        if instance != DEFAULT:
            payload["file_id"] = instance
        added.append(workspace.add_rcm(payload, save=False))
        known.add(str(added[-1]["id"]))
    updated = workspace.import_rcm(existing) if existing else {"updated": 0, "matched": 0, "unmatched": []}
    shaped = False
    record = find(workspace, instance) if instance != DEFAULT else None
    if record is not None and added and not cycle(workspace, instance):
        derived = cycle_from_rows(added, str(record.get("title") or ""))
        if derived is not None:
            try:
                set_cycle(workspace, instance, derived, save=False)
                shaped = True
            except WorkspaceError:
                shaped = False
    if added or shaped:
        workspace.save()
    return {
        "added": len(added),
        "updated": updated["updated"],
        "matched": updated["matched"],
        "skipped": skipped,
        "file_id": file_id(instance),
        "cycle_steps": len(cycle(workspace, instance).get("steps") or []) if shaped else 0,
    }
