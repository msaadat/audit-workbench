"""Per-workspace induced document schemas and the local type vocabulary.

A schema describes the fields *this engagement's* documents of one type actually
carry. It is induced from a small sample, frozen, and then handed to extraction
as guidance. Schemas are workspace-scoped on purpose: one describing another
engagement's invoices would drift exactly the way an authored pack does.

The stored hash covers the schema's *meaning* — its document type and its fields
— and nothing else. Bookkeeping such as which documents it was derived from, or
when it was written, moves without invalidating anything, because that hash is
stamped into every extraction and an extraction is only stale when the words it
extracted against have changed.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping

from . import artifact_provenance, document_types
from .workspaces import Workspace, WorkspaceError, write_json_atomic

_DIRNAME = "DocumentSchemas"
_INDEX_NAME = ".index.json"
_LOCAL_TYPES_NAME = ".local_types.json"

_FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

#: What a field is *for*. The only part of a schema with downstream meaning.
FIELD_ROLES = frozenset({"identifier", "party", "attribute", "control"})
#: How a value is normalized and which operators may read it. ``amount`` is a
#: sum of money and keeps the currency it is stated in; ``number`` is every
#: other quantity — a count, a rate, a percentage. They are separate because
#: a number normalized from "PKR 2,900,000.00" lost its currency, and because a
#: voucher's paid amount typed ``text`` (the printed value is not a bare number)
#: was never compared with the invoice it settled.
VALUE_TYPES = frozenset({"identifier", "date", "amount", "number", "text", "boolean"})
#: The value types that normalize to a numeric magnitude.
NUMERIC_VALUE_TYPES = frozenset({"amount", "number"})
CARDINALITIES = frozenset({"one", "many"})
CONFIDENCES = frozenset({"high", "medium", "low"})
#: Where a field is stated. ``record`` — one transaction's fact, the default and
#: the only scope a field had before a document could carry a header — or
#: ``document``: stated once and true of every record, like a statement's
#: account. Only ``document`` is ever written, so every field that predates the
#: distinction keeps the hash it was stamped with.
SCOPES = frozenset({"record", "document"})

#: Guardrails preventing a single document (such as an unsplit multi-voucher
#: pack or a voucher with an unusual attachment) from reshaping a type's frozen
#: schema without auditor review.
SCHEMA_GUARD_MAX_GROWTH_SHARE = 0.50
SCHEMA_GUARD_MAX_NEW_FIELDS = 10
SCHEMA_GUARD_MIN_GROWTH_FIELDS = 3
#: A first stamp judges a field by whether two documents stated it, which
#: needs enough documents for agreement to mean something.
SCHEMA_GUARD_MIN_FIRST_STAMP_DOCUMENTS = 3

_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def _lock(workspace: Workspace, document_type: str) -> threading.RLock:
    key = f"{workspace.root.resolve()}:{document_type}"
    with _locks_guard:
        return _locks.setdefault(key, threading.RLock())


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_sha256(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return f"sha256:{hashlib.sha256(encoded.encode('utf-8')).hexdigest()}"


def _root(workspace: Workspace) -> Path:
    return workspace.root / _DIRNAME


def _schema_path(workspace: Workspace, document_type: str) -> Path:
    root = _root(workspace).resolve()
    path = (root / f"{document_type}.json").resolve()
    if not path.is_relative_to(root) or path.name.startswith("."):
        raise WorkspaceError("Unsafe document-schema reference.")
    return path


def _read_json(path: Path, default: dict) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else dict(default)
    except (OSError, json.JSONDecodeError):
        return dict(default)


# --------------------------------------------------------------------------- #
# the workspace's coined vocabulary
# --------------------------------------------------------------------------- #
def local_types(workspace: Workspace) -> list[dict]:
    """Types an auditor coined for this engagement, in creation order."""

    stored = _read_json(_root(workspace) / _LOCAL_TYPES_NAME, {"types": []})
    return [item for item in (stored.get("types") or []) if isinstance(item, dict)]


def local_type_ids(workspace: Workspace) -> tuple[str, ...]:
    return tuple(str(item.get("id") or "") for item in local_types(workspace))


def effective_type_ids(workspace: Workspace) -> tuple[str, ...]:
    """Everything a classifier may return here: the global list plus coined types."""

    return (*document_types.SELECTABLE_IDS, *local_type_ids(workspace))


def coin_local_type(
    workspace: Workspace,
    name: str,
    *,
    discriminator: str = "",
    created_by: str = "auditor",
) -> dict:
    """Register an auditor-coined type, or return the existing one unchanged.

    Coining is idempotent by id. Re-coining a name that already exists returns
    what is stored rather than raising: an auditor retyping a second document to
    the same name is doing the ordinary thing, not making a mistake.
    """

    type_id = document_types.local_id(name)
    root = _root(workspace)
    path = root / _LOCAL_TYPES_NAME
    stored = _read_json(path, {"types": []})
    entries = [item for item in (stored.get("types") or []) if isinstance(item, dict)]
    for entry in entries:
        if str(entry.get("id") or "") == type_id:
            return entry
    entry = {
        "id": type_id,
        "label": str(name).strip(),
        "discriminator": str(discriminator or "").strip(),
        "created": utcnow(),
        "created_by": str(created_by or "auditor"),
    }
    root.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, {"schema_version": 1, "types": [*entries, entry]})
    return entry


# --------------------------------------------------------------------------- #
# schema validation
# --------------------------------------------------------------------------- #
def _validate_field(raw: object, label: str) -> dict:
    if not isinstance(raw, Mapping):
        raise WorkspaceError(f"{label} must be an object.")
    name = str(raw.get("name") or "")
    if not _FIELD_NAME_RE.fullmatch(name):
        raise WorkspaceError(f"{label} has an invalid field name '{name}'.")
    role = str(raw.get("role") or "")
    if role not in FIELD_ROLES:
        raise WorkspaceError(f"{label} has an unsupported role '{role}'.")
    value_type = str(raw.get("value_type") or "")
    if value_type not in VALUE_TYPES:
        raise WorkspaceError(f"{label} has an unsupported value type '{value_type}'.")
    # A join candidate must normalize as an identifier. Letting one be typed as a
    # number would compare "0042" against "42" through numeric rules and silently
    # split or merge a cycle.
    if role == "identifier" and value_type != "identifier":
        raise WorkspaceError(
            f"{label} is an identifier field and must have value_type 'identifier'."
        )
    cardinality = str(raw.get("cardinality") or "one")
    if cardinality not in CARDINALITIES:
        raise WorkspaceError(f"{label} has an unsupported cardinality '{cardinality}'.")
    confidence = str(raw.get("confidence") or "medium")
    if confidence not in CONFIDENCES:
        raise WorkspaceError(f"{label} has an unsupported confidence '{confidence}'.")
    verbatim = raw.get("verbatim", True)
    if not isinstance(verbatim, bool):
        raise WorkspaceError(f"{label} needs a boolean 'verbatim'.")
    scope = str(raw.get("scope") or "record")
    if scope not in SCOPES:
        raise WorkspaceError(f"{label} has an unsupported scope '{scope}'.")
    field = {
        "name": name,
        "role": role,
        "value_type": value_type,
        "cardinality": cardinality,
        "verbatim": verbatim,
        "confidence": confidence,
        "label": str(raw.get("label") or "").strip(),
    }
    if scope == "document":
        field["scope"] = scope
    return field


def validate_fields(value: object) -> list[dict]:
    if not isinstance(value, (list, tuple)) or not value:
        raise WorkspaceError("A document schema needs at least one field.")
    fields = [_validate_field(raw, f"fields[{index}]") for index, raw in enumerate(value)]
    names = [field["name"] for field in fields]
    if len(names) != len(set(names)):
        raise WorkspaceError("A document schema cannot repeat a field name.")
    return sorted(fields, key=lambda field: field["name"])


def meaning(document_type: str, fields: Iterable[Mapping[str, object]]) -> dict:
    """The hashed part of a schema: what it says, not when it was written."""

    return {"document_type": document_type, "fields": [dict(field) for field in fields]}


def held_signature(
    held_fields: Iterable[Mapping[str, object]] | None,
) -> list[tuple[str, str, str]]:
    """Stable comparison key for a schema's ``held_fields`` list."""
    entries: list[tuple[str, str, str]] = []
    for item in held_fields or ():
        if not isinstance(item, Mapping):
            continue
        entries.append(
            (
                str(item.get("name") or ""),
                str(item.get("source_document_id") or ""),
                str(item.get("reason") or ""),
            )
        )
    return sorted(entries)


def partition_candidate_fields(
    workspace: Workspace,
    document_type: str,
    master: Mapping[str, object],
    *,
    prior: Mapping[str, object] | None = None,
    max_growth_share: float = SCHEMA_GUARD_MAX_GROWTH_SHARE,
    max_growth_fields: int = SCHEMA_GUARD_MAX_NEW_FIELDS,
    min_growth_fields: int = SCHEMA_GUARD_MIN_GROWTH_FIELDS,
    min_first_stamp_documents: int = SCHEMA_GUARD_MIN_FIRST_STAMP_DOCUMENTS,
) -> tuple[list[dict], list[dict]]:
    """Split a master's fields into fields admitted to the schema and fields held for review.

    Once a schema exists, a field it does not carry is a *candidate*. On a
    type's first stamp the candidates are the fields only one document stated
    (``fill_count`` 1), measured against the fields its documents share —
    otherwise a pack read in the same run as the vouchers it bundles would
    freeze into version 1 unguarded. A first stamp from fewer than
    ``min_first_stamp_documents`` documents admits everything: with one or two
    documents, agreement says too little to hold anything against.

    A candidate is held — leaving ``schema_version`` and ``schema_hash``
    unchanged until an auditor accepts or rejects it — when either:

    - the field name already belongs to another type's frozen schema
      (``owned_by_other_type``); or
    - the one document that introduced it would grow the schema by more than
      ``max_growth_share`` (default 50%, at least ``min_growth_fields``) or
      more than ``max_growth_fields`` (default 10) fields
      (``single_document_growth``).

    A held field stays held until a person decides it. Re-measuring it on a
    later stamp, against a schema other documents have since grown, would
    admit it with nobody having looked.
    """
    from . import document_masters

    raw_master_fields = [
        dict(field)
        for field in master.get("fields") or []
        if isinstance(field, Mapping)
    ]
    cleaned_fields = document_masters.schema_fields(master)
    documents_read = [str(value) for value in master.get("documents_read") or []]

    def source_of(raw_field: Mapping[str, object]) -> str:
        intro_idx = raw_field.get("introduced_at")
        if isinstance(intro_idx, int) and 0 <= intro_idx < len(documents_read):
            return documents_read[intro_idx]
        return documents_read[-1] if documents_read else ""

    accepted: list[dict] = []
    proposed_by_doc: dict[str, list[dict]] = {}
    existing_held_by_name: dict[str, dict] = {}

    if prior is None:
        if len(documents_read) < int(min_first_stamp_documents):
            return validate_fields(cleaned_fields), []
        corroborated = [
            clean_field
            for raw_field, clean_field in zip(raw_master_fields, cleaned_fields)
            if int(raw_field.get("fill_count") or 0) >= 2
        ]
        if not corroborated:
            # Nothing two documents agree on: no baseline to measure against.
            return validate_fields(cleaned_fields), []
        accepted = list(corroborated)
        baseline_count = len(corroborated)
        rejected_names: set[str] = set()
        for raw_field, clean_field in zip(raw_master_fields, cleaned_fields):
            if int(raw_field.get("fill_count") or 0) < 2:
                proposed_by_doc.setdefault(source_of(raw_field), []).append(clean_field)
        prior_fields: list[dict] = []
    else:
        prior_fields = [
            dict(field)
            for field in prior.get("fields") or []
            if isinstance(field, Mapping)
        ]
        prior_by_name = {str(field.get("name") or ""): field for field in prior_fields}
        baseline_count = len(prior_by_name)
        rejected_names = {
            str(name).strip()
            for name in prior.get("rejected_fields") or []
            if str(name).strip()
        }
        accepted_held_names = {
            str(name).strip()
            for name in prior.get("accepted_held_fields") or []
            if str(name).strip()
        }
        existing_held_by_name = {
            str(item.get("name") or ""): dict(item)
            for item in prior.get("held_fields") or []
            if isinstance(item, Mapping) and str(item.get("name") or "")
        }
        for raw_field, clean_field in zip(raw_master_fields, cleaned_fields):
            name = str(clean_field.get("name") or "")
            if name in prior_by_name or name in accepted_held_names:
                accepted.append(clean_field)
                continue
            if name in rejected_names:
                continue
            proposed_by_doc.setdefault(source_of(raw_field), []).append(clean_field)

    other_type_fields: dict[str, list[str]] = {}
    for other in list_schemas(workspace):
        other_type = str(other.get("document_type") or "")
        if not other_type or other_type == str(document_type):
            continue
        for field in other.get("fields") or []:
            fname = str(field.get("name") or "")
            if fname:
                other_type_fields.setdefault(fname, []).append(other_type)

    held: list[dict] = []
    for source_doc_id, group in proposed_by_doc.items():
        exceeds_growth = len(group) > int(max_growth_fields) or (
            len(group) >= int(min_growth_fields)
            and baseline_count > 0
            and len(group) > baseline_count * float(max_growth_share)
        )
        for clean_field in group:
            name = str(clean_field.get("name") or "")
            validated_single = _validate_field(clean_field, f"held_fields[{name}]")
            prior_held = existing_held_by_name.get(name)
            if prior_held is not None:
                held.append({**prior_held, "field": validated_single})
                continue
            owners = sorted(set(other_type_fields.get(name) or []))
            if owners:
                held.append(
                    {
                        "name": name,
                        "field": validated_single,
                        "source_document_id": source_doc_id,
                        "reason": "owned_by_other_type",
                        "other_types": owners,
                        "detail": (
                            f"Field '{name}' already belongs to "
                            f"{', '.join(owners)}."
                        ),
                        "held_at": utcnow(),
                    }
                )
            elif exceeds_growth:
                held.append(
                    {
                        "name": name,
                        "field": validated_single,
                        "source_document_id": source_doc_id,
                        "reason": "single_document_growth",
                        "detail": (
                            f"One document would add {len(group)} fields to a "
                            f"{baseline_count}-field schema."
                            if prior is not None
                            else f"One document would add {len(group)} fields to "
                            f"the {baseline_count} its type's documents share."
                        ),
                        "held_at": utcnow(),
                    }
                )
            else:
                accepted.append(clean_field)

    if not accepted:
        if prior_fields:
            accepted = list(prior_fields)
        else:
            # A schema needs a field; with nothing admitted, nothing is held.
            return validate_fields(cleaned_fields), []
    held.sort(key=lambda item: str(item.get("name") or ""))
    return validate_fields(accepted), held


# --------------------------------------------------------------------------- #
# read and write
# --------------------------------------------------------------------------- #
def save_schema(
    workspace: Workspace,
    document_type: str,
    fields: object,
    *,
    derived_from: Iterable[str] = (),
    reconciled: bool = False,
    low_confidence: bool = False,
    held_fields: Iterable[Mapping[str, object]] | None = None,
    rejected_fields: Iterable[str] | None = None,
    accepted_held_fields: Iterable[str] | None = None,
    provenance: Mapping[str, object] | None = None,
) -> dict:
    """Freeze one type's schema, bumping its version only if the meaning moved.

    ``provenance`` is the stamp of the run unit that induced it (framework
    1c); without one, a change records whose edit it was and keeps who made
    the schema.

    Re-inducing a type that yields the same fields is a no-op by design: the
    version and hash are what extractions are stamped with, so bumping them on an
    identical result would invalidate a corpus for nothing. Bookkeeping fields
    such as ``held_fields`` sit outside the schema's meaning hash, so recording
    or rejecting held fields never bumps ``schema_version``.
    """

    type_id = document_types.validate(
        document_type, local_types=local_type_ids(workspace)
    )
    if type_id == document_types.OTHER:
        raise WorkspaceError("The 'other' bucket cannot carry a schema; retype first.")
    validated = validate_fields(fields)
    schema_hash = canonical_sha256(meaning(type_id, validated))
    with _lock(workspace, type_id):
        path = _schema_path(workspace, type_id)
        prior = _read_json(path, {}) if path.exists() else None
        next_held = (
            [dict(item) for item in held_fields]
            if held_fields is not None
            else [dict(item) for item in (prior or {}).get("held_fields") or []]
        )
        next_rejected = (
            sorted({str(v).strip() for v in rejected_fields if str(v).strip()})
            if rejected_fields is not None
            else sorted(
                {
                    str(v).strip()
                    for v in (prior or {}).get("rejected_fields") or []
                    if str(v).strip()
                }
            )
        )
        next_accepted_held = (
            sorted({str(v).strip() for v in accepted_held_fields if str(v).strip()})
            if accepted_held_fields is not None
            else sorted(
                {
                    str(v).strip()
                    for v in (prior or {}).get("accepted_held_fields") or []
                    if str(v).strip()
                }
            )
        )
        if prior and str(prior.get("schema_hash") or "") == schema_hash:
            prior_held = [dict(item) for item in prior.get("held_fields") or []]
            prior_rejected = sorted(
                {str(v).strip() for v in prior.get("rejected_fields") or [] if str(v).strip()}
            )
            prior_accepted = sorted(
                {
                    str(v).strip()
                    for v in prior.get("accepted_held_fields") or []
                    if str(v).strip()
                }
            )
            derived_list = [str(value) for value in derived_from]
            if (
                held_signature(prior_held) == held_signature(next_held)
                and prior_rejected == next_rejected
                and prior_accepted == next_accepted_held
                and (not derived_list or list(prior.get("derived_from") or []) == derived_list)
            ):
                return prior
            updated = dict(prior)
            if derived_list:
                updated["derived_from"] = derived_list
            updated["held_fields"] = next_held
            if next_rejected:
                updated["rejected_fields"] = next_rejected
            else:
                updated.pop("rejected_fields", None)
            if next_accepted_held:
                updated["accepted_held_fields"] = next_accepted_held
            else:
                updated.pop("accepted_held_fields", None)
            updated["updated"] = utcnow()
            updated["provenance"] = (
                dict(provenance) if provenance else artifact_provenance.edited(prior)
            )
            write_json_atomic(path, updated)
            _reindex(workspace)
            return updated
        version = int(prior.get("schema_version") or 0) + 1 if prior else 1
        record = {
            "document_type": type_id,
            "schema_version": version,
            "schema_hash": schema_hash,
            "fields": validated,
            "held_fields": next_held,
            "derived_from": [str(value) for value in derived_from],
            "reconciled": bool(reconciled),
            "low_confidence": bool(low_confidence),
            "created": prior.get("created") if prior else utcnow(),
            "updated": utcnow(),
            "versions": [
                *(list(prior.get("versions") or []) if prior else []),
                {"schema_version": version, "schema_hash": schema_hash, "created": utcnow()},
            ],
        }
        if next_rejected:
            record["rejected_fields"] = next_rejected
        if next_accepted_held:
            record["accepted_held_fields"] = next_accepted_held
        if provenance:
            record["provenance"] = dict(provenance)
        elif prior:
            record["provenance"] = artifact_provenance.edited(prior)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, record)
        _reindex(workspace)
        return record


def resolve_held_field(
    workspace: Workspace,
    document_type: str,
    field_name: str,
    decision: str,
) -> dict:
    """Auditor review of one held schema field: ``accept`` adds it; ``reject`` dismisses it."""
    from . import document_analysis

    action = str(decision or "").strip().lower()
    if action not in {"accept", "reject"}:
        raise WorkspaceError("Held field decision must be 'accept' or 'reject'.")
    name = str(field_name or "").strip()
    schema = get_schema(workspace, document_type)
    held = [dict(item) for item in schema.get("held_fields") or [] if isinstance(item, Mapping)]
    target = next((item for item in held if str(item.get("name") or "") == name), None)
    if target is None:
        raise WorkspaceError(
            f"Field '{name}' is not held on schema '{document_type}'."
        )
    remaining_held = [item for item in held if str(item.get("name") or "") != name]
    rejected = [str(v) for v in schema.get("rejected_fields") or []]
    accepted_held = [str(v) for v in schema.get("accepted_held_fields") or []]
    fields = [dict(item) for item in schema.get("fields") or []]
    if action == "accept":
        field_spec = dict(target.get("field") or {})
        if not any(str(f.get("name")) == name for f in fields):
            fields.append(field_spec)
        if name not in accepted_held:
            accepted_held.append(name)
        rejected = [v for v in rejected if v != name]
    else:
        if name not in rejected:
            rejected.append(name)
        accepted_held = [v for v in accepted_held if v != name]

    updated = save_schema(
        workspace,
        document_type,
        fields,
        derived_from=schema.get("derived_from") or (),
        reconciled=bool(schema.get("reconciled")),
        low_confidence=bool(schema.get("low_confidence")),
        held_fields=remaining_held,
        rejected_fields=rejected,
        accepted_held_fields=accepted_held,
    )
    if action == "accept":
        stamp = {
            "document_type": updated["document_type"],
            "schema_version": updated["schema_version"],
            "schema_hash": updated["schema_hash"],
        }
        for doc_id in updated.get("derived_from") or []:
            document_analysis.stamp_schema_ref(workspace, str(doc_id), stamp)
    return updated


def load_schema(workspace: Workspace, document_type: str) -> dict | None:
    """The current schema for a type, or None. Never raises on a missing one."""

    try:
        path = _schema_path(workspace, str(document_type))
    except WorkspaceError:
        return None
    if not path.exists():
        return None
    stored = _read_json(path, {})
    return stored or None


def get_schema(workspace: Workspace, document_type: str) -> dict:
    schema = load_schema(workspace, document_type)
    if schema is None:
        raise WorkspaceError(f"No schema has been induced for '{document_type}'.")
    return schema


def list_schemas(workspace: Workspace) -> list[dict]:
    root = _root(workspace)
    if not root.exists():
        return []
    records = []
    for path in sorted(root.glob("*.json")):
        if path.name.startswith("."):
            continue
        stored = _read_json(path, {})
        if stored:
            records.append(stored)
    return sorted(records, key=lambda item: str(item.get("document_type") or ""))


def remove_schema(workspace: Workspace, document_type: str) -> None:
    path = _schema_path(workspace, str(document_type))
    if not path.exists():
        raise WorkspaceError(f"No schema has been induced for '{document_type}'.")
    path.unlink()
    _reindex(workspace)


def current_hash(workspace: Workspace, document_type: str) -> str | None:
    schema = load_schema(workspace, document_type)
    return str(schema.get("schema_hash")) if schema else None


def schema_ref(workspace: Workspace, document_type: str) -> dict:
    """The stamp an extraction carries, identifying what it extracted against."""

    schema = get_schema(workspace, document_type)
    return {
        "document_type": schema["document_type"],
        "schema_version": schema["schema_version"],
        "schema_hash": schema["schema_hash"],
    }


def is_current(workspace: Workspace, ref: object) -> bool:
    """Whether a stored extraction's schema stamp still matches the live schema.

    Fails closed: an unreadable or partial reference is not current. A caller
    excluding the extraction is right to; reinterpreting it under today's fields
    is what the stamp exists to prevent.
    """

    if not isinstance(ref, Mapping):
        return False
    schema = load_schema(workspace, str(ref.get("document_type") or ""))
    if schema is None:
        return False
    return (
        str(ref.get("schema_hash") or "") == str(schema.get("schema_hash") or "")
        and ref.get("schema_version") == schema.get("schema_version")
    )


def is_current_for(workspace: Workspace, ref: object, document_type: str) -> bool:
    """Whether a stamp is current *and* belongs to this document's own type.

    :func:`is_current` answers only whether the schema the stamp names has moved
    since. That is the right question when the catalog changes underneath a
    corpus, and the wrong one when a single document changes what it *is*: an
    extraction stamped ``investment_confirmation`` stays perfectly current under
    that type's schema after an auditor retypes the document to something else,
    and reading it as evidence of the new type — or reusing it instead of
    re-extracting — attributes values to fields they were never read against.

    The type is passed in rather than read here, because ``document_types`` and
    ``document_classification`` both already read this module.
    """

    if not isinstance(ref, Mapping):
        return False
    if str(ref.get("document_type") or "") != str(document_type or ""):
        return False
    return is_current(workspace, ref)


def joinable(schema: Mapping[str, object]) -> bool:
    """Whether anything in this schema could serve as a join key."""

    return any(
        str(field.get("role") or "") == "identifier"
        for field in (schema.get("fields") or [])
    )


#: The share of a type's documents that may state a field the schema has no room
#: for before the schema is treated as unrepresentative. Not zero: an occasional
#: one-off is a document being unusual, not a schema being wrong.
def _reindex(workspace: Workspace) -> None:
    root = _root(workspace)
    entries = [
        {
            "document_type": record["document_type"],
            "schema_version": record["schema_version"],
            "schema_hash": record["schema_hash"],
            "low_confidence": bool(record.get("low_confidence")),
            "updated": record.get("updated"),
        }
        for record in list_schemas(workspace)
    ]
    root.mkdir(parents=True, exist_ok=True)
    write_json_atomic(root / _INDEX_NAME, {"schema_version": 1, "schemas": entries})


def index(workspace: Workspace) -> dict:
    return _read_json(_root(workspace) / _INDEX_NAME, {"schema_version": 1, "schemas": []})
