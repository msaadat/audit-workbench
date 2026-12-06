"""Where an artifact came from, read out of the fields it already carries.

Not to be confused with :mod:`app.provenance`, which reads back one workflow
unit's context manifest, proposal and receipt. That answers "what did this unit
see and commit"; this answers "what produced this artifact, from what".

File model step 1b (docs/agentic-audit-framework.md). Every artifact will carry
one provenance block — who or what produced it, from which inputs at which
versions, and its revision — but today that story is told by a dozen fields,
each kind telling a different part of it: ``created_by`` and ``agent_run_id``
on most records, ``workflow_parents`` on the memorandum, the cycle and the
matrix rows, ``apm_sha1`` on the cycle, ``workflow_parent_sha1`` on tests,
``proposed_by`` on a cycle ruleset, a bare ``run_id`` on the EDA memo, a content
``sha1`` on a document.

This module reads that story as it stands into one shape, and writes nothing.
It is deliberately honest about the gaps: an artifact whose producer the record
does not state says ``unknown``, and one with no comparable parent stamp has an
empty ``derived_from`` — so the projection doubles as the measurement of how
much of the engagement step 1c still has to stamp.

The shape::

    {
      "produced_by": {"by": "person" | "agent" | "intake" | "unknown",
                      "run_id": str | None, "from": [field names read]},
      "derived_from": {ref: sha1},     # comparable through parent_hashes
      "stamps": {name: value},         # other identities recorded, not refs
      "revision": "sha1:…",            # the content identity a precondition guards
      "updated": str | None,
      "coverage": "parents" | "producer" | "none",
    }

``derived_from`` holds only stamps that :func:`artifact_hashes.parent_hashes`
can recompute, so whatever reads it — the generic staleness of step 1d — can
compare them. Every other recorded identity (a memorandum hash taken by its own
rule, a schema basis, a result hash) is a ``stamp``: kept, named, and not
pretended to be a parent.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

#: The stored block's version. A block of another version is read as absent,
#: and the record's legacy fields are read instead.
STAMP_SCHEMA = 1

#: The field the stored block lives under, on every kind.
FIELD = "provenance"

#: The values ``created_by`` and its relatives take, and who they mean.
_PRODUCERS = {
    "user": "person",
    "auditor": "person",
    "person": "person",
    "agent": "agent",
    "ai": "agent",
    "intake": "intake",
}

#: Fields that name a producer, in the order they are trusted. ``created_by``
#: is the convention; ``proposed_by`` is the cycle ruleset's own name for it;
#: ``source`` is the findings and analyses' older one.
_PRODUCER_FIELDS = ("created_by", "proposed_by", "source")

#: Identities an artifact records that are not comparable parent stamps, read
#: as ``stamps`` under these names.
_STAMP_FIELDS = (
    "apm_sha1",
    "schema_basis",
    "workflow_basis_sha1",
    "workflow_parent_sha1",
    "basis_sha1",
    "cycle_sha1",
    "ruleset_hash",
    "schema_hash",
)


# --------------------------------------------------------------------------- #
# Writing (file model step 1c)
# --------------------------------------------------------------------------- #
def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def stamp(
    request: Any,
    *,
    run_id: str | None,
    derived_from: Mapping[str, str] | None = None,
) -> dict:
    """The block a registered executor writes on what it commits.

    ``request`` is the :class:`ExecutorRequest` the commit runs under: its
    capability, unit, executor and proposal hash identify the work, the worker
    identity the unit pipeline put on its activity identifies what wrote the
    proposal, and its ``expected_parents`` — the hashes the commit is guarded
    on — are what the artifact was derived from, unless the executor names a
    narrower set. Stamping the guard is what makes staleness and commit
    conflicts agree by construction, as ``workflow_parents`` already does.
    """

    activity = dict(getattr(request, "activity", None) or {})
    producer = dict(activity.get("producer") or {})
    parents = request.expected_parents if derived_from is None else derived_from
    return {
        "schema": STAMP_SCHEMA,
        "produced_by": {
            "by": "agent",
            "run_id": str(run_id) if run_id else None,
            "capability": str(request.capability_id),
            "unit_id": str(request.unit_id),
            "executor": str(request.executor_id),
            "worker": producer.get("worker_id"),
            "worker_hash": producer.get("worker_definition_hash"),
            "proposal_hash": str(request.proposal_hash),
        },
        "derived_from": {str(ref): str(value) for ref, value in dict(parents or {}).items()},
        "at": _now(),
    }


#: The run unit executing on this thread, if any: set by the scheduler around
#: every unit (``WorkflowRunner``), read by :func:`computed`. A deterministic
#: computation is reached both by a run's unit and by a person's request (the
#: roll-up button, regenerating the report), and only the caller knows which.
_ACTING: ContextVar[dict | None] = ContextVar("artifact_provenance_acting", default=None)


@contextmanager
def acting(*, run_id: str | None, capability: str, unit_id: str) -> Iterator[None]:
    """Mark what runs inside as one run unit's work."""

    token = _ACTING.set(
        {"run_id": str(run_id) if run_id else None, "capability": str(capability), "unit_id": str(unit_id)}
    )
    try:
        yield
    finally:
        _ACTING.reset(token)


def acting_unit() -> dict | None:
    """The run unit executing on this thread, or ``None`` for a person's request."""

    unit = _ACTING.get()
    return dict(unit) if unit else None


def computed(
    workspace: Any,
    *,
    computation: str,
    derived_from: Iterable[str] = (),
    memo: dict[str, str | None] | None = None,
) -> dict:
    """The block a deterministic computation writes on what it commits.

    No worker and no proposal: the producer is the run unit executing it (see
    :func:`acting`), else the person whose request ran it, and ``computation``
    names what was computed (``rollup``, ``working_paper``, ``report``). The
    parents are hashed now, through the projection every commit guard uses; a
    ref that no longer projects is left out rather than stamped with nothing.
    ``memo`` shares the hashes across a batch (a roll-up's observations).
    """

    from .artifact_hashes import parent_hashes

    cache = memo if memo is not None else {}
    parents: dict[str, str] = {}
    for ref in dict.fromkeys(str(value) for value in derived_from if str(value or "").strip()):
        if ref not in cache:
            try:
                cache[ref] = parent_hashes(workspace, [ref])[ref]
            except Exception:
                cache[ref] = None
        if cache[ref]:
            parents[ref] = str(cache[ref])
    unit = _ACTING.get()
    if unit:
        produced_by = {"by": "agent", **unit, "computation": str(computation)}
    else:
        from .workspaces import _editor_id

        produced_by = {"by": "person", "user_id": _editor_id() or None, "computation": str(computation)}
    return {
        "schema": STAMP_SCHEMA,
        "produced_by": produced_by,
        "derived_from": parents,
        "at": _now(),
    }


def edited(record: Mapping | None) -> dict:
    """The block after a write whose caller does not say whose it is: the
    executing run unit's (:func:`acting`) when there is one, else the person's.
    For shared writers that both a run and a person reach."""

    unit = _ACTING.get()
    if unit:
        return _edited(record, {"by": "agent", **unit, "at": _now()}, author={"by": "unknown"})
    from .workspaces import _editor_id

    return edited_by_person(record, user_id=_editor_id())


def authored_by_person(*, user_id: str | None = None) -> dict:
    """The block for an artifact a person creates from nothing."""

    return {
        "schema": STAMP_SCHEMA,
        "produced_by": {"by": "person", "user_id": user_id or None},
        "derived_from": {},
        "at": _now(),
    }


def authored_by_run(*, run_id: str | None, action: str | None = None) -> dict:
    """The block for an artifact an agent run creates from nothing outside the
    unit pipeline: a registered action, so no worker or proposal names it."""

    return {
        "schema": STAMP_SCHEMA,
        "produced_by": {
            "by": "agent",
            "run_id": str(run_id) if run_id else None,
            **({"action": str(action)} if action else {}),
        },
        "derived_from": {},
        "at": _now(),
    }


def edited_by_person(record: Mapping | None, *, user_id: str | None = None) -> dict:
    """The block after a person edits an artifact.

    ``record`` is the artifact as it stood before the edit. An edit keeps what
    the artifact was produced by and derived from: an auditor rewording an
    agent's row has not re-based it onto whatever its parents say now, which
    is the rule the cycle and the memorandum already follow. What changes is
    ``edited_by``. An artifact a person writes from nothing is produced by
    that person without an ``edited_by`` stamp.
    """

    if not record:
        return authored_by_person(user_id=user_id)
    edit = {"by": "person", "user_id": user_id or None, "at": _now()}
    return _edited(record, edit, author={"by": "person", "user_id": user_id or None})


def edited_by_run(
    record: Mapping | None,
    *,
    run_id: str | None,
    action: str | None = None,
) -> dict:
    """The block after an agent run edits an artifact outside the unit pipeline."""

    edit = {
        "by": "agent",
        "run_id": str(run_id) if run_id else None,
        **({"action": str(action)} if action else {}),
        "at": _now(),
    }
    return _edited(record, edit, author={"by": "unknown"})


def revised_by_run(record: Mapping | None, request: Any, *, run_id: str | None) -> dict:
    """The block after a run revises an artifact at the auditor's request.

    A revision is an edit, not a redraft: it keeps the producer and the parent
    stamp, so an artifact behind its parents stays honestly behind them, and
    records the run, capability and worker that edited it.
    """

    activity = dict(getattr(request, "activity", None) or {})
    producer = dict(activity.get("producer") or {})
    edit = {
        "by": "agent",
        "run_id": str(run_id) if run_id else None,
        "capability": str(request.capability_id),
        "unit_id": str(request.unit_id),
        "executor": str(request.executor_id),
        **({"worker": producer["worker_id"]} if producer.get("worker_id") else {}),
        **(
            {"worker_hash": producer["worker_definition_hash"]}
            if producer.get("worker_definition_hash")
            else {}
        ),
        "proposal_hash": str(request.proposal_hash),
        "at": _now(),
    }
    return _edited(record, edit, author={"by": "unknown"})


def _edited(record: Mapping | None, edit: dict, *, author: dict) -> dict:
    item = dict(record or {})
    block = item.get(FIELD)
    if _stored(block):
        return {**dict(block), "edited_by": edit}
    # No block yet: what the record's own fields say it was produced by and
    # derived from is carried into the first one, so an edit does not erase
    # the history the legacy fields held.
    legacy = _produced_by("", item)
    produced_by = (
        {key: value for key, value in legacy.items() if key != "from" and value}
        if legacy["by"] != "unknown"
        else dict(author)
    )
    return {
        "schema": STAMP_SCHEMA,
        "produced_by": produced_by,
        "derived_from": parents_of(item),
        "at": edit["at"],
        "edited_by": edit,
    }


def parents_of(record: Mapping | None) -> dict[str, str]:
    """The parent stamp of a stored record: the block's, else the legacy one.

    What currency compares. Every executor that stamps the block also keeps
    writing ``workflow_parents`` for the readers that use it, and both hold the
    same guard, so reading the block first changes no verdict — it lets a
    kind that never had ``workflow_parents`` be assessed at all.
    """

    item = dict(record or {})
    block = item.get(FIELD)
    if _stored(block):
        stamped = {
            str(ref): str(value)
            for ref, value in dict(block.get("derived_from") or {}).items()
            if str(ref).strip() and str(value).strip()
        }
        # A block that names no parents — an auditor's row a run later stamped
        # through the legacy field alone — does not hide the legacy stamp.
        if stamped:
            return stamped
    return {
        str(ref): str(value)
        for ref, value in dict(item.get("workflow_parents") or {}).items()
        if str(ref).strip() and str(value).strip()
    }


def with_parents(record: Mapping | None, parents: Mapping[str, str]) -> dict | None:
    """The record's block with its parents replaced, or ``None`` if it has none.

    For a writer that re-stamps ``workflow_parents`` without writing a block:
    the block it leaves behind must not keep naming the old parents.
    """

    block = dict(record or {}).get(FIELD)
    if not _stored(block):
        return None
    return {**dict(block), "derived_from": {str(k): str(v) for k, v in dict(parents or {}).items()}}


def _stored(block: object) -> bool:
    if not isinstance(block, Mapping):
        return False
    try:
        return int(block.get("schema") or 0) == STAMP_SCHEMA
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------- #
# Reading (file model step 1b)
# --------------------------------------------------------------------------- #
def provenance(kind: str, record: Mapping | None, *, revision: str | None = None) -> dict:
    """One artifact's provenance, from the record as it is stored.

    A stored block (step 1c) is read first. Without one the record's legacy
    fields are read, and ``source`` says which: ``stamped`` or ``legacy``.

    ``revision`` is the content identity the caller already computed for the
    record (the index's ``sha1``); without it the block carries none rather
    than hashing a second, possibly different, projection.
    """

    item = dict(record or {})
    block = item.get(FIELD)
    if _stored(block):
        derived_from = parents_of(item)
        produced_by = {
            key: value
            for key, value in dict(block.get("produced_by") or {}).items()
            if value not in (None, "")
        }
        produced_by.setdefault("by", "unknown")
        if derived_from:
            coverage = "parents"
        elif produced_by["by"] != "unknown":
            coverage = "producer"
        else:
            coverage = "none"
        return {
            "produced_by": produced_by,
            "derived_from": derived_from,
            "stamps": _stamps(kind, item),
            "revision": f"sha1:{revision}" if revision else None,
            "updated": item.get("updated") or block.get("at"),
            "coverage": coverage,
            "source": "stamped",
            **({"edited_by": dict(block["edited_by"])} if block.get("edited_by") else {}),
        }
    produced_by = _produced_by(kind, item)
    derived_from = parents_of(item)
    stamps = _stamps(kind, item)
    if derived_from:
        coverage = "parents"
    elif produced_by["by"] != "unknown":
        coverage = "producer"
    else:
        coverage = "none"
    return {
        "produced_by": produced_by,
        "derived_from": derived_from,
        "stamps": stamps,
        "revision": f"sha1:{revision}" if revision else None,
        "updated": item.get("updated") or item.get("generated_at") or item.get("created"),
        "coverage": coverage,
        "source": "legacy",
    }


def _stamps(kind: str, item: Mapping) -> dict:
    stamps = {
        name: str(item[name])
        for name in _STAMP_FIELDS
        if item.get(name) not in (None, "")
    }
    if kind == "document" and item.get("sha1"):
        # A document's ``sha1`` is the content hash of the file brought in —
        # the one input it was derived from, outside the engagement.
        stamps["content_sha1"] = str(item["sha1"])
    last_result = item.get("last_result")
    if isinstance(last_result, Mapping) and last_result.get("result_sha1"):
        stamps["result_sha1"] = str(last_result["result_sha1"])
    return stamps


def _produced_by(kind: str, item: Mapping) -> dict:
    read: list[str] = []
    by = "unknown"
    for field in _PRODUCER_FIELDS:
        value = str(item.get(field) or "").strip().casefold()
        if value in _PRODUCERS:
            by = _PRODUCERS[value]
            read.append(field)
            break
    run_id = None
    for field in ("agent_run_id", "run_id"):
        value = str(item.get(field) or "").strip()
        if value:
            run_id = value
            read.append(field)
            break
    if by == "unknown" and run_id and not run_id.startswith("manual"):
        # A run id with no producer field: a run wrote it. A manual execution's
        # id is prefixed ``manual_`` and says nothing about who authored it.
        by = "agent"
    return {"by": by, "run_id": run_id, "from": read}


def coverage_by_kind(entries: Iterable[Mapping]) -> dict[str, dict[str, int]]:
    """How many artifacts of each kind state their parents, only their
    producer, or nothing — read from index entries carrying ``provenance``."""

    counts: dict[str, Counter] = {}
    for entry in entries:
        block = entry.get("provenance") or {}
        counts.setdefault(str(entry.get("kind") or ""), Counter())[
            str(block.get("coverage") or "none")
        ] += 1
    return {
        kind: {state: int(counter.get(state, 0)) for state in ("parents", "producer", "none")}
        for kind, counter in sorted(counts.items())
    }


__all__ = [
    "FIELD",
    "STAMP_SCHEMA",
    "acting",
    "acting_unit",
    "computed",
    "edited",
    "authored_by_person",
    "authored_by_run",
    "coverage_by_kind",
    "edited_by_person",
    "edited_by_run",
    "parents_of",
    "provenance",
    "revised_by_run",
    "stamp",
    "with_parents",
]
