"""Workspace model and storage.

A workspace is the unit of an engagement: a folder holding the auditor's data
files plus a manifest of the tables and joins built on them::

    Workspaces/<id>/
        workspace.sqlite ← engagement manifest + table/join definitions
                           (``workspace_manifest``; was workspace.json)
        Data/            ← the uploaded data files
        Planning/        ← APM, planning context, and RCM row sidecars
        DataTests/       ← independently persisted Data Test definitions

Base tables map 1:1 to files; joins are named, derived tables that can
reference base tables or other joins. Frames are resolved lazily through
:mod:`.loader`, so nothing is parsed until a tab actually needs data.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import io
import json
import keyword
import os
import re
import shutil
import sqlite3
import time
import tokenize
import uuid
import threading
from collections import OrderedDict
from collections.abc import Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl

from . import config  # noqa: F401  # loads .env before any path is resolved
from . import artifact_provenance, loader, profiler, stage_status, workspace_manifest
from .field_names import resolve_columns
from .text import counted, plural_word

SCHEMA_VERSION = 4
DEFAULT_WORKSPACE_KIND = "audit"
AUDIT_PLAN_WORKSPACE_KIND = "audit_plan"
WORKSPACE_KINDS = (DEFAULT_WORKSPACE_KIND, AUDIT_PLAN_WORKSPACE_KIND)
JOIN_TYPES = ("inner", "left", "full", "semi", "anti", "cross")

# Polars renames a right-hand column that collides with a left-hand one by
# appending this. It is only safe while the left side has no column already
# carrying it — which stops being true the moment a join is built on a join.
DEFAULT_JOIN_SUFFIX = "_right"


def _utc_now_seconds() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return slug or "item"


def write_json_atomic(path: Path, payload: dict) -> None:
    """Write JSON via a temp file + rename so a crash mid-write can never
    leave a truncated definition behind."""
    before_meta = None
    # The prior contents are read only to describe them for state telemetry, and
    # the recorder below ignores exactly the paths written most often (run.json,
    # the manifest, and the Debug tree itself). Deciding that up front keeps a
    # hot save from parsing a record whose "before" is then discarded.
    if _traces_artifact_transitions(path) and path.exists():
        try:
            raw_before = path.read_bytes()
            parsed_before = json.loads(raw_before)
            before_meta = _debug_artifact_meta(path, parsed_before, raw_before)
        except (OSError, json.JSONDecodeError):
            before_meta = None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        replace_with_retry(tmp, path)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        raise
    _record_atomic_artifact_transition(path, before_meta, payload)


#: How long a replace waits out a sharing lock, in growing steps (~4 s in all).
#: The former 0.3 s lost a unit's commit to a lock held longer than that.
REPLACE_RETRY_DELAYS = (0.02, 0.05, 0.1, 0.2, 0.4, 0.8, 1.0, 1.5)


def replace_with_retry(source: Path, target: Path) -> None:
    """``os.replace``, waiting out a brief Windows sharing lock.

    Windows denies a replace while antivirus, indexing or sync software, or a
    concurrent read, has the destination open. Retrying keeps the atomic-write
    guarantee without surfacing a spurious engagement error.
    """
    for delay in (*REPLACE_RETRY_DELAYS, None):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def read_text_with_retry(path: Path, *, encoding: str = "utf-8") -> str:
    """``Path.read_text``, waiting out a brief Windows atomic-replace lock.

    On Windows, a concurrent ``os.replace`` on ``workspace.json`` can transiently
    deny an unlocked reader with ``PermissionError`` (WinError 5 / 32). Retrying
    symmetrically with ``replace_with_retry`` keeps parallel workflow commits
    free of spurious read errors.
    """
    for delay in (*REPLACE_RETRY_DELAYS, None):
        try:
            return path.read_text(encoding=encoding)
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def _debug_artifact_meta(path: Path, payload: object, raw: bytes | None = None) -> dict:
    """Metadata-only projection: never duplicate document text or binaries."""
    encoded = raw if raw is not None else json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    selected = {}
    if isinstance(payload, dict):
        for key in (
            "schema_version", "id", "document_id", "test_id", "run_id", "revision",
            "status", "state", "run_state", "analysis_state", "review_state",
            "updated", "updated_at", "created_at", "finished_at",
        ):
            if key in payload: selected[key] = payload[key]
    return {
        "artifact_path": str(path), "size_bytes": len(encoded),
        "sha1": hashlib.sha1(encoded).hexdigest(), "structural_fields": selected,
    }


def _traces_artifact_transitions(path: Path) -> bool:
    """False for writes that artifact-state telemetry deliberately ignores.

    Primary workspace/run writes have richer hooks of their own, and Debug
    writes are the telemetry itself and must never recursively trace themselves.
    """
    if "Debug" in path.parts or ".Transactions" in path.parts:
        return False
    if path.name in (workspace_manifest.LEGACY_JSON_FILENAME, workspace_manifest.MANIFEST_DB_FILENAME):
        return False
    if path.name == "run.json" and "AgentRuns" in path.parts:
        return False
    from . import debug_store

    return debug_store.state_enabled()


def _record_atomic_artifact_transition(path: Path, before: dict | None, payload: dict) -> None:
    if not _traces_artifact_transitions(path):
        return
    root = path.parent
    while root != root.parent and not workspace_manifest.exists(root):
        root = root.parent
    if not workspace_manifest.exists(root):
        return
    try:
        workspace_id = str(workspace_manifest.read(root).get("id") or root.name)
        from . import debug_store
        after = _debug_artifact_meta(path, payload)
        relative = str(path.relative_to(root))
        with debug_store.trace_context(workspace_id=workspace_id, workspace_root=str(root)):
            debug_store.record_transition(
                workspace_id, before, after,
                trigger=str(debug_store.current_context().get("trigger") or f"artifact.write:{relative}"),
                kind="artifact_state",
            )
    except Exception:
        pass


# Provenance keys accepted on saved items (analyses/rulesets/joins).
# An item carrying agent_run_id was created by an agent run; semantic_id is a
# stable slug the agent uses to reconcile reruns instead of duplicating work.
def _apply_provenance(item: dict, payload: dict) -> dict:
    if payload.get("agent_run_id"):
        item["agent_run_id"] = str(payload["agent_run_id"])
        item["created_by"] = "agent"
    if payload.get("semantic_id"):
        item["semantic_id"] = str(payload["semantic_id"])
    if isinstance(payload.get("provenance"), dict):
        item["provenance"] = dict(payload["provenance"])
    return item


def _user_touch(item: dict) -> None:
    """A manual edit of an agent-created item makes it user-owned: reruns of
    the agent must no longer update or replace it."""
    if item.get("created_by") == "agent":
        item["created_by"] = "user"


class WorkspaceError(ValueError):
    """A user-facing workspace problem (bad name, missing table, bad join)."""


class WorkspaceConflict(WorkspaceError):
    """A compare-and-swap write failed because the workspace changed."""

    def __init__(self, expected_revision: int, current_revision: int):
        self.expected_revision = int(expected_revision)
        self.current_revision = int(current_revision)
        super().__init__(
            "The workspace changed while this operation was in progress "
            f"(expected revision {self.expected_revision}, current revision "
            f"{self.current_revision}). Reload and retry."
        )


_workspace_write_locks: dict[str, threading.RLock] = {}
_workspace_write_locks_guard = threading.Lock()
_request_revision: ContextVar[dict[str, Any] | None] = ContextVar(
    "workspace_request_revision", default=None
)


def join_suffix(
    left_columns: list[str],
    right_columns: list[str],
    right_on: list[str] | tuple[str, ...] = (),
    right_name: str = "",
) -> str:
    """A suffix that renames colliding right-hand columns without colliding again.

    ``invoice_data`` and ``po_data`` both carry ``VENDOR_ID``, so their join
    holds ``VENDOR_ID`` and ``VENDOR_ID_right``. Joining *that* frame to
    ``requisitions`` — which carries ``VENDOR_ID`` too — asks Polars to produce
    a second ``VENDOR_ID_right`` and the join fails outright. The default
    suffix is kept whenever it is free, so frames already materialized keep the
    column names they have; only a genuine second collision escalates, first to
    the right frame's own name and then to a counter.

    Join keys are excluded: a coalesced key contributes no separate right-hand
    column, so it can never be the collision.
    """
    left = set(left_columns)
    reserved = left | set(right_columns)
    keys = {str(value) for value in right_on or ()}
    colliding = [
        column for column in right_columns if column in left and column not in keys
    ]
    if not colliding:
        return DEFAULT_JOIN_SUFFIX
    slug = slugify(str(right_name)).replace("-", "_")
    options = [DEFAULT_JOIN_SUFFIX]
    if slug:
        options.append(f"_{slug}")
    options.extend(f"{DEFAULT_JOIN_SUFFIX}_{index}" for index in range(2, 20))
    for suffix in options:
        renamed = [column + suffix for column in colliding]
        if len(set(renamed)) == len(renamed) and not set(renamed) & reserved:
            return suffix
    raise WorkspaceError(
        f"Cannot join '{right_name or 'the right frame'}' without renaming "
        f"{counted(len(colliding), 'colliding column')}; rename them first."
    )

# The one status vocabulary shared by Document Tests and Data Tests. ``draft`` is
# a test whose plan exists but whose executable spec has not been written yet;
# ``completed`` is what a runner writes when every item is settled, which roll-up
# then refines into the exception-bearing pair from the durable results.
TEST_STATUSES = {
    "draft",
    "ready",
    "in_progress",
    "review_required",
    "blocked",
    "completed",
    "completed_no_exception",
    "completed_with_exception",
    "not_applicable",
}
# The subset of the above a test comes to rest at: execution is over and the
# record it left is durable. Everything else is work still in flight, still
# waiting on a person, or — for ``blocked`` — refused before it started. Beside
# the vocabulary it is drawn from, so the two cannot disagree unnoticed.
TERMINAL_TEST_STATUSES = frozenset({
    "completed",
    "completed_no_exception",
    "completed_with_exception",
    "not_applicable",
})
CONTROL_CONCLUSIONS = {
    "effective",
    "partially_effective",
    "ineffective",
    "no_conclusion",
    "not_applicable",
}
# Sign-off on an RCM row, and nothing finer. The intermediate ``prepared`` and
# ``review_required`` states were neither written by anything nor read by
# anything: the engagement record counts ``draft`` and the planning status bar
# counts ``reviewed``, so a row parked in between fell out of the "still draft"
# tally without ever counting as signed off.
REVIEW_STATUSES = {"draft", "reviewed"}
# The plain-content RCM columns a spreadsheet export/reimport round-trips.
# Identity (id/semantic_id), provenance, and reference fields (test_refs,
# execution_rollup, finding_refs, evidence_refs) are deliberately excluded —
# those are maintained by linking, not by editing free text in a cell.
RCM_IMPORT_FIELDS = (
    "process", "risk", "risk_rating", "business_cycle", "control", "control_type",
    "control_attributes",
    "control_owner", "criteria", "prepared_by", "review_status",
)
# Workspace *layout* now lives in :mod:`.registry`, which owns the
# ``Users/<owner>/Workspaces/<dir_name>`` shape and the only path joins under
# the data root.  Nothing here should reconstruct a root from an ID.


_REVIEW_FIELDS = ("reviewed_by", "reviewed_by_kind", "reviewed_at", "reviewed_sha1")


def _record_review(item: dict, *, was_reviewed: bool, agent: bool, now: str) -> None:
    """Who reviewed a row, when, and what it said then (framework 1e).

    Marking a row reviewed records the reviewer and the row's content hash, so
    an edit afterwards reads as changed since review; marking it draft again
    clears them. Saving a reviewed row as reviewed again — the grid sends the
    status with every edit — is not a new review, and must not hide the edit.
    """

    if item.get("review_status") != "reviewed":
        for key in _REVIEW_FIELDS:
            item.pop(key, None)
        return
    if was_reviewed:
        return
    from .sign_off import rcm_row_sha1

    sha1 = rcm_row_sha1(item)
    item["reviewed_by"] = _editor_id()
    item["reviewed_by_kind"] = "agent" if agent else "person"
    item["reviewed_at"] = now
    item["reviewed_sha1"] = sha1


def _editor_id() -> str | None:
    """The person making the current request, for an edit's provenance.

    ``None`` off a request — a background thread, a script — rather than a
    guess: a person edit with no named person still says a person made it.
    """

    try:
        from .auth import _principal

        principal = _principal.get()
    except Exception:
        return None
    return str(getattr(principal, "user_id", "") or "") or None


def workspace_write_lock(root: Path) -> threading.RLock:
    """Return the process-wide lock shared by every writer for one workspace."""
    key = str(Path(root).resolve())
    with _workspace_write_locks_guard:
        return _workspace_write_locks.setdefault(key, threading.RLock())


# Audit artifacts are deliberately stored as independently replaceable files.
# The manifest (``workspace.sqlite``, read and written only through
# ``workspace_manifest``) owns identity, the
# optimistic-concurrency revision, and data-workbench configuration.  The
# collections below are hydrated into the same in-memory shape the rest of the
# application already consumes, which keeps read-side call sites simple while
# avoiding a monolithic audit-record write for every edit.
_ARTIFACT_COLLECTIONS: dict[str, tuple[str, str]] = {
    "analyses": ("Analyses", "id"),
    "rulesets": ("Validation/Rulesets", "id"),
    "documents": ("Documents/.inventory", "id"),
    "rcm": ("Planning/RCM", "id"),
    "data_tests": ("DataTests", "id"),
    "work_program": ("Planning/Procedures", "id"),
    "observations": ("Observations", "id"),
    "evidence_requests": ("EvidenceRequests", "id"),
    "findings": ("Findings", "id"),
}
# Native files (framework 4a′): one row each in the workspace database's
# ``files`` table, the content a real file under ``Files/<folder>/<title>``.
# The row holds the path, so a path is presentation only: renaming a file moves
# its content and changes no reference. The row and the revision commit
# together; the content is written first, through the same journal as every
# sidecar, so a crash between them rolls it back. Each store below is one
# kind's files, hydrated as a list of records under its attribute.
_FILES_DIRNAME = "Files"


@dataclass(frozen=True)
class _NativeStore:
    attribute: str
    #: The ``kind`` its rows carry.
    kind: str
    #: Its folder under ``Files/``, named as an auditor would.
    folder: str
    extension: str
    #: The record field holding the content.
    content_key: str
    #: Markdown or other text, written as it is; otherwise any JSON value.
    text: bool
    #: Content types a JSON store writes as text all the same, with ``.md``:
    #: a free file the agent or a person writes is Markdown, and a file a
    #: person can open without the app is the reason content is a real file.
    text_types: tuple[str, ...] = ()
    #: Whether a person may file a record in a folder of their own under
    #: ``Files/``: its ``folder`` field, a ``/``-joined path, then decides.
    movable: bool = False

    def is_text(self, record: Mapping) -> bool:
        return self.text or str(record.get("content_type") or "") in self.text_types

    def extension_for(self, record: Mapping) -> str:
        return ".md" if not self.text and self.is_text(record) else self.extension

    def folder_for(self, record: Mapping) -> str:
        if self.movable and record.get("folder"):
            return str(record["folder"])
        return self.folder


_NATIVE_STORES: dict[str, _NativeStore] = {
    # Free files: work products of no built-in kind, written first by skills.
    # ``Files/*.json``, the collection they used to be, migrates on first read.
    # A Markdown file — one the agent or a person writes — is a working file
    # beside them, readable as it is.
    "files": _NativeStore(
        "files", "free", "Working files", ".json", "content", False,
        text_types=("markdown",), movable=True,
    ),
    # The EDA memos, one per scope of tables; ``current`` is the engagement-wide
    # one. ``Analyses/.summary.json``, the single memo, migrates on first read.
    "analysis_memos": _NativeStore(
        "analysis_memos", "analysis_summary", "Analysis", ".md", "markdown", True
    ),
    # Requirement registers (framework 4d): requirements on the left, the
    # columns that answer them on the right. The file holds both. The
    # requirement mappings they replaced migrate into them on first read.
    "requirement_registers": _NativeStore(
        "requirement_registers", "requirement_register", "Requirement registers", ".json",
        "content", False,
    ),
    # Risk and control matrices other than the default (framework 4f): the
    # matrix's own record. Its rows stay in ``Planning/RCM`` and carry its id
    # as ``file_id``; a row without one is in the default matrix, which has no
    # record (``rcm_files``).
    "rcm_files": _NativeStore(
        "rcm_files", "rcm", "Risk and control matrices", ".json", "content", False,
    ),
}


def working_folder_path(path: str) -> str:
    """Resolve the former default in saved folder names and older clients.
    Content paths stay as recorded until a file is moved or retitled.
    """
    root, separator, rest = path.partition("/")
    if root.lower() == "skill outputs":
        return _NATIVE_STORES["files"].folder + separator + rest
    return path


#: Where the requirement mappings were stored between framework 4a′ and 4d:
#: one native file per basis, the verdicts by requirement. Read only to be
#: migrated into requirement registers.
_LEGACY_MAPPINGS = _NativeStore(
    "requirement_mappings", "requirement_mapping", "Requirement mappings", ".json",
    "verdicts", False,
)
#: Record fields stored as the row's own columns; the rest go to ``meta``.
_FILE_ROW_FIELDS = ("id", "title", "content_type", "created", "updated")
#: Characters a file name may not hold on any of the platforms we run on.
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_MAX_NAME = 80
_ARTIFACT_OBJECTS: dict[str, str] = {
    "report": "Reports/current.json",
    # The RCM rows removed from the matrix, and why. Read by the matrix's own
    # redraft so a risk someone retired is not proposed again; outside
    # ``Planning/RCM`` so the collection's ``*.json`` glob never reads it as a row.
    "rcm_retired": "Planning/.retired_rcm.json",
    # Risks the matrix's last draft weighed and did not carry, each with the
    # reason (out of scope, not applicable, covered by a row, answered by a
    # substantive procedure). The record that a risk was considered without
    # spending a row on it; replaced whole by each draft.
    "rcm_considered": "Planning/.considered_rcm.json",
}
# Row-level exception evidence for a saved analysis lives beside the
# definitions, never inside them.  ``Analyses/*.json`` is an artifact
# collection whose every file is parsed on each workspace load, so flagged
# rows stored inline would make an ordinary load carry the engagement's whole
# evidence base.  The dot prefix also keeps the directory outside the
# collection's own ``*.json`` glob.
_ANALYSIS_EVIDENCE_DIRNAME = "Analyses/.results"
_MANIFEST_FIELDS = (
    "schema_version", "revision", "id", "uid", "owner_id", "kind",
    "name", "description", "created", "tables", "joins",
)
_PLANNING_DEFAULT = {
    "context": {
        "objective": "", "entity": "", "period": "", "scope": "",
        "materiality": "", "key_contacts": "", "background_notes": "",
        "interview_answers": {},
    },
    # The cycle shape: steps, the document roles each holds, the population
    # each reads. Absent until the cycle stage drafts one, and the key is
    # declared here so every reader sees the same shape of planning object.
    "cycle": None,
    "created_by": "user", "agent_run_id": None, "updated": None,
}
_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _artifact_path(root: Path, collection: str, item_id: str) -> Path:
    directory, _ = _ARTIFACT_COLLECTIONS[collection]
    item_id = str(item_id or "")
    if not _ARTIFACT_ID_RE.fullmatch(item_id):
        raise WorkspaceError(f"Invalid {collection} artifact ID.")
    return root / directory / f"{item_id}.json"


def _artifact_index_path(root: Path, collection: str) -> Path:
    directory, _ = _ARTIFACT_COLLECTIONS[collection]
    return root / directory / ".index.json"


def _artifact_object_path(root: Path, name: str) -> Path:
    return root / _ARTIFACT_OBJECTS[name]


def analysis_evidence_path(root: Path, analysis_id: str) -> Path:
    """Where one saved analysis' bounded exception rows are stored."""
    analysis_id = str(analysis_id or "")
    if not _ARTIFACT_ID_RE.fullmatch(analysis_id):
        raise WorkspaceError("Invalid analyses artifact ID.")
    return root / _ANALYSIS_EVIDENCE_DIRNAME / f"{analysis_id}.json"


def _load_artifact_collection(root: Path, collection: str) -> list[dict]:
    directory, identity_key = _ARTIFACT_COLLECTIONS[collection]
    return _load_artifact_directory(root, directory, identity_key)


def _load_artifact_directory(root: Path, directory: str, identity_key: str) -> list[dict]:
    path = root / directory
    if not path.exists():
        return []
    if not path.is_dir():
        raise WorkspaceError(f"Artifact directory '{directory}' is not readable.")
    by_id: dict[str, dict] = {}
    for item_path in sorted(path.glob("*.json")):
        if item_path.name.startswith("."):
            continue
        try:
            item = json.loads(item_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise WorkspaceError(f"Artifact '{item_path.relative_to(root)}' is unreadable.") from error
        if not isinstance(item, dict) or str(item.get(identity_key) or "") != item_path.stem:
            raise WorkspaceError(f"Artifact '{item_path.relative_to(root)}' has an invalid identity.")
        by_id[item_path.stem] = item
    index_path = path / ".index.json"
    if not index_path.exists():
        return list(by_id.values())
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        ordered_ids = list(index.get("ids") or [])
    except (OSError, json.JSONDecodeError, AttributeError) as error:
        raise WorkspaceError(f"Artifact index '{index_path.relative_to(root)}' is unreadable.") from error
    if len(ordered_ids) != len(set(ordered_ids)) or any(
        not isinstance(item_id, str) or item_id not in by_id for item_id in ordered_ids
    ):
        raise WorkspaceError(f"Artifact index '{index_path.relative_to(root)}' is invalid.")
    return [by_id.pop(item_id) for item_id in ordered_ids] + list(by_id.values())


def _file_name(title: str, fallback: str) -> str:
    name = _UNSAFE_NAME.sub(" ", str(title or "")).strip()
    name = re.sub(r"\s+", " ", name)[:_MAX_NAME].rstrip(" .")
    return name or fallback


def _place_files(store: _NativeStore, records: list[dict], prior: dict[str, dict]) -> None:
    """Give each record that needs one a path: a new file, or one retitled or
    moved to another folder.

    A path is ``Files/<folder>/<title><extension>``, made unique within the
    store by a counted suffix. A record whose title and folder have not
    changed keeps the path it has, whatever it is — an older id-named one
    included.
    """

    def placed(record: dict) -> bool:
        before = prior.get(str(record["id"]))
        return bool(record.get("path")) and (
            before is None
            or (
                before.get("title") == record.get("title")
                and before.get("folder") == record.get("folder")
            )
        )

    taken = {str(record.get("path") or "").lower() for record in records if placed(record)}
    for record in records:
        if placed(record):
            continue
        stem = _file_name(record.get("title"), str(record["id"]))
        folder, extension = store.folder_for(record), store.extension_for(record)
        candidate = f"{_FILES_DIRNAME}/{folder}/{stem}{extension}"
        counter = 2
        while candidate.lower() in taken:
            candidate = f"{_FILES_DIRNAME}/{folder}/{stem} ({counter}){extension}"
            counter += 1
        record["path"] = candidate
        taken.add(candidate.lower())


def _native_path(root: Path, relative: object) -> Path:
    """A row's content path, refused if it leaves ``Files/``."""

    folder = (root / _FILES_DIRNAME).resolve()
    path = (root / str(relative or "")).resolve()
    if folder not in path.parents:
        raise WorkspaceError(f"A file's content path '{relative}' is outside {_FILES_DIRNAME}/.")
    return path


def _encoded_content(store: _NativeStore, record: dict) -> bytes:
    value = record.get(store.content_key)
    if store.is_text(record):
        return str(value or "").encode("utf-8")
    return json.dumps(value, sort_keys=True, default=str).encode("utf-8")


def _file_row(store: _NativeStore, record: dict) -> dict:
    """A record as its ``files`` row. The content is not in it."""

    if not _ARTIFACT_ID_RE.fullmatch(str(record.get("id") or "")):
        raise WorkspaceError(f"Invalid {store.attribute} artifact ID.")
    encoded = _encoded_content(store, record)
    return {
        **{key: record.get(key) for key in _FILE_ROW_FIELDS},
        "id": str(record["id"]),
        "kind": store.kind,
        "title": str(record.get("title") or ""),
        "content_type": str(record.get("content_type") or ("markdown" if store.text else "json")),
        "content_path": str(record["path"]),
        "content_sha1": hashlib.sha1(encoded).hexdigest(),
        "size": len(encoded),
        "meta": {
            key: value
            for key, value in record.items()
            if key not in _FILE_ROW_FIELDS and key not in (store.content_key, "path")
        },
    }


def _file_record(root: Path, store: _NativeStore, row: dict) -> dict:
    """A ``files`` row and its content file, as the record callers know."""

    path = _native_path(root, row.get("content_path"))
    try:
        raw = path.read_text(encoding="utf-8")
        content = raw if store.is_text(row) else json.loads(raw)
    except (OSError, json.JSONDecodeError) as error:
        raise WorkspaceError(
            f"The content of file '{row.get('id')}' ({row.get('content_path')}) is unreadable."
        ) from error
    record = dict(row.get("meta") or {})
    if store.movable and record.get("folder"):
        record["folder"] = working_folder_path(record["folder"])
    for key in _FILE_ROW_FIELDS:
        if key in ("id", "title") or row.get(key) is not None:
            record[key] = row.get(key)
    if store.text:
        record.pop("content_type", None)
    record[store.content_key] = content
    record["path"] = str(row.get("content_path"))
    return record


def _content_write(root: Path, store: _NativeStore, record: dict) -> tuple[Path, str, object]:
    path = _native_path(root, record["path"])
    if store.is_text(record):
        return path, "text", str(record.get(store.content_key) or "")
    return path, "json", record.get(store.content_key)


def _replace_store_rows(root: Path, store: _NativeStore, rows: list[dict]) -> None:
    """Swap one kind's rows, leaving every other kind's; the revision untouched."""

    existing = workspace_manifest.read_files(root)
    workspace_manifest.write_files(
        root, _merged_rows(existing, {store.kind: rows})
    )


def _merged_rows(existing: list[dict], replaced: dict[str, list[dict]]) -> list[dict]:
    """Every file row: the replaced kinds' new rows, the rest as they were, in
    the stores' order and then any kind no store declares."""

    order = [store.kind for store in _NATIVE_STORES.values()]
    kinds = order + sorted(({row["kind"] for row in existing} | set(replaced)) - set(order))
    merged: list[dict] = []
    for kind in kinds:
        if kind in replaced:
            merged.extend(replaced[kind])
        else:
            merged.extend(row for row in existing if row["kind"] == kind)
    return merged


def _legacy_file_records(root: Path) -> list[Path]:
    folder = root / _FILES_DIRNAME
    if not folder.is_dir():
        return []
    return [path for path in folder.glob("*.json") if not path.name.startswith(".")]


def _store_rows(root: Path, store: _NativeStore) -> list[dict]:
    return [row for row in workspace_manifest.read_files(root) if row["kind"] == store.kind]


def _migrate_records(root: Path, store: _NativeStore, records: list[dict]) -> None:
    """Add records from an older storage to a store: content files first, then
    the rows in one transaction. A record already there is replaced."""

    moved = {str(record["id"]) for record in records}
    current = [
        _file_record(root, store, row) for row in _store_rows(root, store) if row["id"] not in moved
    ]
    records = [{**record, "path": None} for record in records]
    _place_files(store, current + records, {})
    for record in records:
        path, kind, value = _content_write(root, store, record)
        if kind == "text":
            from .workspace_transactions import _write_text_atomic

            _write_text_atomic(path, str(value))
        else:
            write_json_atomic(path, value)
    _replace_store_rows(
        root, store, [_file_row(store, record) for record in current + records]
    )


def _migrate_files(root: Path) -> None:
    """Move the ``Files/*.json`` collection into the files store, once.

    Content files first, then the rows, then the old records removed — so an
    interruption at any point leaves the old records to migrate again, never
    neither. No revision moves: the files hold what they held.
    """

    if not _legacy_file_records(root):
        return
    with workspace_write_lock(root):
        legacy = _legacy_file_records(root)
        if not legacy:
            return
        records = _load_artifact_directory(root, _FILES_DIRNAME, "id")
        _migrate_records(root, _NATIVE_STORES["files"], records)
        for path in legacy:
            path.unlink(missing_ok=True)
        (root / _FILES_DIRNAME / ".index.json").unlink(missing_ok=True)
    clear_artifact_cache(root)


#: Where the single memo lived before memos were files.
_LEGACY_MEMO_PATH = "Analyses/.summary.json"
#: The engagement-wide memo's id, and its title when it came from the old object.
DEFAULT_MEMO_ID = "current"


def _migrate_memo(root: Path) -> None:
    """Move ``Analyses/.summary.json`` into the memo store as the default memo."""

    legacy = root / _LEGACY_MEMO_PATH
    if not legacy.is_file():
        return
    with workspace_write_lock(root):
        if not legacy.is_file():
            return
        try:
            memo = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise WorkspaceError(f"Artifact '{_LEGACY_MEMO_PATH}' is unreadable.") from error
        if isinstance(memo, dict) and str(memo.get("markdown") or "").strip():
            _migrate_records(
                root,
                _NATIVE_STORES["analysis_memos"],
                [{**memo, "id": DEFAULT_MEMO_ID, "title": memo.get("title") or "EDA memo", "tables": None}],
            )
        legacy.unlink(missing_ok=True)
    clear_artifact_cache(root)


#: Where the requirement mappings lived before they were files, one per basis.
_LEGACY_REQUIREMENTS_DIR = "Documents/.requirements"


def _migrate_requirement_mappings(root: Path) -> None:
    """Turn the requirement mappings into requirement registers, once.

    Both places a mapping has lived are read: ``Documents/.requirements``
    (before 4a′) and the mapping files (4a′ to 4d). Each source document's
    mappings become one register, each set of targets a coverage column
    (``requirement_registers.registers_from_mappings``). The registers are
    written first, then the old records removed, so an interruption leaves
    the mappings to migrate again — into the same registers, whose ids derive
    from the source document. A legacy record that cannot be read is left
    where it is, as the old reader skipped it. No revision moves.
    """

    folder = root / _LEGACY_REQUIREMENTS_DIR
    has_folder = folder.is_dir() and any(folder.glob("*.json"))
    if not has_folder and not _store_rows(root, _LEGACY_MAPPINGS):
        return
    with workspace_write_lock(root):
        mappings: list[dict] = []
        moved: list[Path] = []
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            basis = str((record or {}).get("basis") or path.stem) if isinstance(record, dict) else ""
            if not basis or not _ARTIFACT_ID_RE.fullmatch(basis):
                continue
            mappings.append({**record, "id": basis, "verdicts": dict(record.get("verdicts") or {})})
            moved.append(path)
        rows = _store_rows(root, _LEGACY_MAPPINGS)
        for row in rows:
            try:
                mappings.append(_file_record(root, _LEGACY_MAPPINGS, row))
            except WorkspaceError:
                continue
        if mappings:
            from .requirement_registers import registers_from_mappings

            _migrate_records(
                root, _NATIVE_STORES["requirement_registers"], registers_from_mappings(mappings)
            )
        for path in moved:
            path.unlink(missing_ok=True)
        if rows:
            contents = [_native_path(root, row.get("content_path")) for row in rows]
            _replace_store_rows(root, _LEGACY_MAPPINGS, [])
            for path in contents:
                path.unlink(missing_ok=True)
            _prune_emptied(root, contents)
        try:
            folder.rmdir()
        except OSError:
            pass
    clear_artifact_cache(root)


def _prune_emptied(root: Path, paths: list[Path]) -> None:
    """Remove the folders deleted or moved files leave empty; best effort."""

    stop = (root / _FILES_DIRNAME).resolve()
    for path in paths:
        folder = path.parent
        while folder != stop and stop in folder.parents:
            try:
                folder.rmdir()
            except OSError:
                break
            folder = folder.parent


def _load_artifact_object(root: Path, name: str) -> dict:
    path = _artifact_object_path(root, name)
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise WorkspaceError(f"Artifact '{path.relative_to(root)}' is unreadable.") from error
    if not isinstance(value, dict):
        raise WorkspaceError(f"Artifact '{path.relative_to(root)}' must be an object.")
    return value


def _load_planning_artifact(root: Path) -> dict:
    context_path = root / "Planning" / "context.json"
    apm_path = root / "Planning" / "APM.md"
    value: dict = {}
    if context_path.exists():
        try:
            value = json.loads(context_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise WorkspaceError("Planning context is unreadable.") from error
        if not isinstance(value, dict):
            raise WorkspaceError("Planning context must be an object.")
    return {**value, "apm_markdown": apm_path.read_text(encoding="utf-8") if apm_path.exists() else ""}


def _write_planning_artifact(root: Path, planning: dict) -> None:
    stored = {key: value for key, value in planning.items() if key != "apm_markdown"}
    write_json_atomic(root / "Planning" / "context.json", stored)
    apm_path = root / "Planning" / "APM.md"
    apm_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = apm_path.with_name(f".{apm_path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(str(planning.get("apm_markdown") or ""), encoding="utf-8")
    replace_with_retry(tmp, apm_path)


# Every artifact hydrated on first access rather than at construction.  See
# ``Workspace.__getattr__``.
_LAZY_ARTIFACTS = frozenset({"planning", *_NATIVE_STORES, *_ARTIFACT_COLLECTIONS, *_ARTIFACT_OBJECTS})

# Parsed artifacts keyed by ``(root, revision, name)``.  Artifacts cannot change
# without the manifest revision changing with them: ``_save_locked`` writes the
# sidecars and then the manifest, and nothing else under the root writes a
# collection.  That makes the revision a sound key for the parsed form.
#
# Entries are shared and never mutated — hydration hands out a copy and keeps
# the cached object as the pristine state the save-time diff compares against.
#
# The cache assumes a single writing process, which the in-process
# ``workspace_write_lock`` already assumes.  ``recover_linked_writes`` is the one
# path that can restore artifact files without advancing the revision, so it
# drops the affected root's entries explicitly.
_ARTIFACT_CACHE_LIMIT = 128
_artifact_cache: "OrderedDict[tuple[str, int, str], tuple]" = OrderedDict()
_artifact_cache_guard = threading.Lock()


def _canonical_artifact(value: object) -> object:
    """The JSON-canonical form the save-time diff compares.

    Hydration and the save-time projection must agree exactly, or an untouched
    workspace would rewrite every sidecar: a tuple that survives normalization
    is a tuple on one side and a list on the other.
    """
    return json.loads(json.dumps(value, sort_keys=True, default=str))


def _read_artifact(root: Path, name: str) -> tuple[object, object]:
    """Parse one artifact into its ``(value, pristine)`` pair.

    ``pristine`` is what a later save diffs against.  It is normally the very
    same object as ``value``; where hydration retires a legacy field, it is a
    variant that still carries the field, so the next ordinary save rewrites the
    sidecar without it.
    """
    if name == "planning":
        planning = {
            **_PLANNING_DEFAULT, "apm_markdown": "",
            **_load_planning_artifact(root),
        }
        planning["context"] = {
            **_PLANNING_DEFAULT["context"], **dict(planning.get("context") or {}),
        }
        value = _canonical_artifact(planning)
        status = value.pop("status", None)
        return value, (value if status is None else {**copy.deepcopy(value), "status": status})

    if name in _NATIVE_STORES:
        store = _NATIVE_STORES[name]
        if name == "files":
            _migrate_files(root)
        elif name == "analysis_memos":
            _migrate_memo(root)
        elif name == "requirement_registers":
            _migrate_requirement_mappings(root)
        value = _canonical_artifact([
            _file_record(root, store, row) for row in _store_rows(root, store)
        ])
        return value, value

    if name in _ARTIFACT_OBJECTS:
        value = _canonical_artifact(_load_artifact_object(root, name))
        if name != "report":
            return value, value
        status = value.pop("status", None)
        return value, (value if status is None else {**copy.deepcopy(value), "status": status})

    items = _load_artifact_collection(root, name)
    if name == "documents":
        # Document versions were removed in favor of explicit in-place
        # replacement. Keep only the current member of each legacy chain and
        # hydrate it into the simpler document shape. A later save persists the
        # migration while old evidence IDs remain visibly unavailable.
        superseded_ids = {
            str(item.get("supersedes")) for item in items if item.get("supersedes")
        }
        kept = []
        for stored in items:
            if str(stored.get("id")) in superseded_ids:
                continue
            document = dict(stored)
            document.pop("version", None)
            document.pop("supersedes", None)
            document.setdefault("updated", None)
            kept.append(document)
        items = kept
    elif name == "rcm":
        hydrated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        items = [
            _normalize_rcm_row(dict(row), now=hydrated_at, strict=False) for row in items
        ]
    elif name == "work_program":
        # Legacy evidence strings remain represented through a typed wrapper;
        # all subsequent writes validate the durable anchor shape.
        from .evidence import normalize_many
        for item in items:
            item["evidence_refs"] = normalize_many(item.get("evidence_refs") or [])
            item.setdefault("methodology_refs", [])
    elif name == "findings":
        from .evidence import normalize_many
        legacy_statuses = {
            str(item.get("id")): item.get("status")
            for item in items
            if item.get("status") is not None
        }
        for item in items:
            item["evidence_refs"] = normalize_many(item.get("evidence_refs") or [])
            item.setdefault("rcm_refs", [])
            item.setdefault("procedure_refs", [])
            item.setdefault("test_refs", [])
            item.setdefault("covered_test_refs", [])
            item.setdefault("execution_refs", [])
            item.setdefault("rcm_semantic_refs", [])
            item.setdefault("cause_pending", False)
            _migrate_finding_narrative(item)
            # Legacy/manual origin is not equivalent to a formal auditor
            # confirmation. Unsupported records stay visible as drafts.
            item.setdefault("auditor_confirmed", False)
            item.pop("planned_test_refs", None)
            item.pop("status", None)
            item.setdefault("source", "manual")
        value = _canonical_artifact(items)
        if not legacy_statuses:
            return value, value
        pristine = copy.deepcopy(value)
        for item in pristine:
            status = legacy_statuses.get(str(item.get("id")))
            if status is not None:
                item["status"] = status
        return value, pristine

    value = _canonical_artifact(items)
    return value, value


def _cached_artifact(root: Path, revision: int, name: str) -> tuple[object, object]:
    key = (str(root), int(revision), name)
    with _artifact_cache_guard:
        entry = _artifact_cache.get(key)
        if entry is not None:
            _artifact_cache.move_to_end(key)
            return entry
    entry = _read_artifact(root, name)
    with _artifact_cache_guard:
        _artifact_cache[key] = entry
        _artifact_cache.move_to_end(key)
        while len(_artifact_cache) > _ARTIFACT_CACHE_LIMIT:
            _artifact_cache.popitem(last=False)
    return entry


def clear_artifact_cache(root: Path | None = None) -> None:
    """Drop cached artifacts for one root, or all of them.

    Needed only where artifact files change without the revision changing:
    interrupted-write recovery, and tests that repoint or rewrite a data root
    behind the application.
    """
    with _artifact_cache_guard:
        if root is None:
            _artifact_cache.clear()
            return
        prefix = str(Path(root).resolve())
        for key in [key for key in _artifact_cache if key[0] == prefix]:
            del _artifact_cache[key]


def _migrate_artifacts(root: Path, definition: dict) -> dict:
    """Move v1-v3 embedded audit records to v4 sidecars before loading.

    The manifest is replaced last. A crash before that point leaves the legacy
    source intact, so the next open safely repeats the idempotent migration.
    """
    if int(definition.get("schema_version") or 1) >= SCHEMA_VERSION:
        return definition
    with workspace_write_lock(root):
        # Another opener may have completed the migration while we waited.
        definition = workspace_manifest.read(root)
        if int(definition.get("schema_version") or 1) >= SCHEMA_VERSION:
            return definition
        planning = {**_PLANNING_DEFAULT, **dict(definition.get("planning") or {})}
        planning["context"] = {
            **_PLANNING_DEFAULT["context"], **dict(planning.get("context") or {}),
        }
        _write_planning_artifact(root, planning)
        for collection, (_, identity_key) in _ARTIFACT_COLLECTIONS.items():
            seen: set[str] = set()
            ordered_ids: list[str] = []
            superseded = (
                {str(item.get("supersedes")) for item in definition.get("documents") or []
                 if isinstance(item, dict) and item.get("supersedes")}
                if collection == "documents" else set()
            )
            for item in definition.get(collection) or []:
                if not isinstance(item, dict):
                    raise WorkspaceError(f"Legacy {collection} artifact must be an object.")
                item_id = str(item.get(identity_key) or "")
                if not item_id or item_id in seen:
                    raise WorkspaceError(f"Legacy {collection} artifacts have invalid identities.")
                seen.add(item_id)
                if item_id in superseded:
                    continue
                write_json_atomic(_artifact_path(root, collection, item_id), item)
                ordered_ids.append(item_id)
            write_json_atomic(_artifact_index_path(root, collection), {"ids": ordered_ids})
        for name in _ARTIFACT_OBJECTS:
            write_json_atomic(_artifact_object_path(root, name), dict(definition.get(name) or {}))
        manifest = {key: definition.get(key) for key in _MANIFEST_FIELDS if key in definition}
        manifest["schema_version"] = SCHEMA_VERSION
        workspace_manifest.write(root, manifest)
        return manifest


def sync_workspace(target: "Workspace", source: "Workspace") -> "Workspace":
    """Refresh an instance while preserving object references held by callers."""

    def merge_list(current: list[dict], incoming: list[dict], key: str) -> list[dict]:
        existing = {str(item.get(key)): item for item in current if item.get(key) is not None}
        merged = []
        for value in incoming:
            old = existing.get(str(value.get(key)))
            if old is None:
                merged.append(value)
                continue
            old.clear()
            old.update(value)
            merged.append(old)
        current[:] = merged
        return current

    list_keys = {
        "tables": "name", "joins": "name",
        **{name: key for name, (_, key) in _ARTIFACT_COLLECTIONS.items()},
        **{name: "id" for name in _NATIVE_STORES},
    }
    object_keys = ("planning", *_ARTIFACT_OBJECTS)
    # Only artifacts the target actually hydrated are merged.  Anything it never
    # read holds no references for a caller to keep alive, so leaving it absent
    # is both correct and cheaper: a later access re-reads it at the source's
    # revision instead of being refreshed here.
    for attribute, key in list_keys.items():
        if attribute in target.__dict__:
            merge_list(getattr(target, attribute), getattr(source, attribute), key)
    for attribute in object_keys:
        if attribute not in target.__dict__:
            continue
        current = getattr(target, attribute)
        current.clear()
        current.update(getattr(source, attribute))
    carried = {*list_keys, *object_keys, "_loaded", "_artifact_snapshot", "_hydrate_guard"}
    for attribute, value in source.__dict__.items():
        if attribute not in carried:
            setattr(target, attribute, value)
    # Baselines follow the artifacts that were merged.  Reading the source above
    # hydrated it for exactly those names, so its snapshot has them.
    target._artifact_snapshot = {
        name: snapshot
        for name, snapshot in source._artifact_snapshot.items()
        if name in target._loaded
    }
    return target


def set_request_revision(revision: int, *, workspace_id: str | None = None) -> Token:
    return _request_revision.set(
        {
            "revision": int(revision),
            "workspace_id": str(workspace_id).strip() if workspace_id else None,
        }
    )


def reset_request_revision(token: Token) -> None:
    _request_revision.reset(token)


def _rcm_matrix(item: dict) -> str:
    """The matrix an RCM row, or a retirement of one, is in: its ``file_id``,
    or the default (``rcm_files.instance_of``, without the import)."""

    return str(item.get("file_id") or "").strip() or "default"


def _normalize_rcm_row(row: dict, *, now: str, strict: bool = True) -> dict:
    """Normalize one RCM row's control attributes and derived business cycle.

    ``strict`` is the write contract: an invalid attribute set is refused.
    Loading uses ``strict=False`` so one row whose registry pack has since
    changed is flagged for review instead of making the whole engagement —
    its documents, findings and the editor needed to repair the row —
    impossible to open.
    """
    item = dict(row)
    from . import cycle_vouching

    attributes = item.get("control_attributes")
    if not attributes:
        # A manually-created row starts with one explicit, editable attribute.
        # This is a new-schema authoring default, not an interpretation of the
        # removed top-level assertion field.
        attributes = [
            {
                "key": "manual_inspection",
                "assertion": "Operational",
                "requirement": str(item.get("control") or item.get("risk") or "Manual control assessment."),
                "evidence_kind": "manual_inspection",
            }
        ]
    try:
        item["control_attributes"] = cycle_vouching.validate_control_attributes(
            attributes
        )
    except cycle_vouching.CycleSchemaError as error:
        if strict:
            raise WorkspaceError(str(error)) from error
        item["control_attributes"] = [dict(value) for value in attributes]
        item["attributes_status"] = "invalid"
        item["attributes_error"] = str(error)
        item["business_cycle"] = str(item.get("business_cycle") or "")
        item.pop("assertion", None)
        return _rcm_row_defaults(item, now=now)
    # The business cycle is the auditor's own label. It used to be a projection
    # of the pack a transaction-cycle attribute named; with the rules held in
    # the workspace there is no pack, and nothing for it to be derived from.
    item["business_cycle"] = str(item.get("business_cycle") or "")
    item["attributes_status"] = "valid"
    item["attributes_error"] = ""
    item.pop("assertion", None)
    return _rcm_row_defaults(item, now=now)


def _rcm_row_defaults(item: dict, *, now: str) -> dict:
    # The matrix the row is in (``rcm_files``); none is the default matrix.
    matrix = str(item.get("file_id") or "").strip()
    if matrix and matrix != "default":
        item["file_id"] = matrix
    else:
        item.pop("file_id", None)
    item.setdefault("criteria", "")
    item.setdefault("criteria_refs", [])
    item.setdefault("control_owner", "")
    item.setdefault("test_refs", [])
    item.setdefault("execution_rollup", {})
    item.setdefault("finding_refs", [])
    item.setdefault("evidence_refs", [])
    item.setdefault("prepared_by", None)
    item.setdefault("review_status", "draft")
    item.setdefault("updated", now)
    review = str(item.get("review_status") or "draft").lower()
    item["review_status"] = review if review in REVIEW_STATUSES else "draft"
    from .evidence import normalize_many

    item["evidence_refs"] = normalize_many(item.get("evidence_refs") or [])
    item["test_refs"] = list(
        dict.fromkeys(
            str(ref).strip() for ref in item.get("test_refs") or [] if str(ref).strip()
        )
    )
    return item


def planning_apm_sha1(workspace: "Workspace") -> str:
    """Identity of the memorandum a planning artifact was drafted against.

    The memorandum's text and nothing else. ``workflow_basis_sha1`` is
    deliberately out: it moves when a document or a table is imported, and a
    cycle shape drafted from the process description does not stop describing
    that process because a new voucher arrived. What must invalidate the shape
    is the prose it was read out of changing.
    """
    markdown = str(workspace.planning.get("apm_markdown") or "")
    return hashlib.sha1(markdown.encode("utf-8")).hexdigest()


def validate_cycle(workspace: "Workspace", payload: object) -> dict:
    """Validate a cycle shape against what this engagement actually holds.

    The material half of ``planning["cycle"]``. Provenance is the workbench's
    to write and is layered on by :meth:`Workspace.update_planning`, so this
    returns exactly what the shape asserts.

    Both vocabularies are cheap: type ids and table names come from manifests
    already in memory. Column names deliberately are not checked — that is a
    frame open per table, and this runs on every write.
    """
    from . import document_schemas, planning_cycle

    try:
        return planning_cycle.validate_cycle_shape(
            payload,
            allowed_types=set(document_schemas.effective_type_ids(workspace)),
            base_tables={str(table.get("name") or "") for table in workspace.tables},
            join_names={str(join.get("name") or "") for join in workspace.joins},
        )
    except planning_cycle.CycleShapeError as error:
        raise WorkspaceError(str(error)) from error


def _validate_test_refs(workspace: "Workspace", refs: object) -> list[str]:
    """Validate an RCM row's ``test_refs`` — its links to durable tests.

    Both test kinds live here, so a row lists every test that covers it whatever
    its source. The refs are maintained automatically when a test is linked to a
    row; anything that is not a ``doctest:``/``datatest:`` reference (a model's
    free-text citation, say) is dropped rather than persisted.
    """
    if not refs:
        return []
    # A bare string would iterate into single characters, so wrap it as one ref.
    if isinstance(refs, str):
        refs = [refs]
    elif not isinstance(refs, (list, tuple)):
        raise WorkspaceError("test_refs must be a list of test references.")
    from . import doc_tests

    values: list[str] = []
    for ref in refs:
        value = str(ref).strip()
        if not value:
            continue
        kind, separator, item_id = value.partition(":")
        if kind not in {"doctest", "datatest"}:
            continue
        if not separator or not item_id:
            raise WorkspaceError(f"Test reference '{value}' is malformed.")
        known = (
            doc_tests.exists(workspace, item_id)
            if kind == "doctest"
            else any(item.get("id") == item_id for item in workspace.data_tests)
        )
        if not known:
            raise WorkspaceError(f"Test reference '{value}' does not exist.")
        values.append(value)
    return list(dict.fromkeys(values))


def _normalized_table_name(text: str) -> str:
    if not str(text or "").strip():
        return ""
    return slugify(text).replace("-", "_")


def _is_bare_table_identifier(name: str) -> bool:
    return name.isidentifier() and not keyword.iskeyword(name)


def _python_reference_token_positions(
    code: str, old: str, new: str
) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """Find exact table-name references in saved Python without reparsing text.

    The string positions cover explicit ``tables["old"]`` and
    ``tables.get("old")`` lookups. Bare-variable positions are only returned
    when the old name is used as an injected table variable, not assigned inside
    the snippet; that avoids changing a user's local alias.
    """
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError:
        return set(), set()

    string_positions: set[tuple[int, int]] = set()
    bare_positions: set[tuple[int, int]] = set()
    assigned_old = False

    def is_tables_name(node: ast.AST) -> bool:
        return isinstance(node, ast.Name) and node.id == "tables"

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id == old and isinstance(node.ctx, (ast.Store, ast.Del)):
                assigned_old = True
            continue
        if isinstance(node, ast.arg) and node.arg == old:
            assigned_old = True
            continue
        if isinstance(node, ast.ExceptHandler) and node.name == old:
            assigned_old = True
            continue
        if isinstance(node, ast.Subscript) and is_tables_name(node.value):
            if isinstance(node.slice, ast.Constant) and node.slice.value == old:
                string_positions.add((node.slice.lineno, node.slice.col_offset))
            continue
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and is_tables_name(node.func.value)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == old
        ):
            string_positions.add((node.args[0].lineno, node.args[0].col_offset))

    if (
        _is_bare_table_identifier(old)
        and _is_bare_table_identifier(new)
        and not assigned_old
    ):
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name)
                and node.id == old
                and isinstance(node.ctx, ast.Load)
            ):
                bare_positions.add((node.lineno, node.col_offset))

    return string_positions, bare_positions


def _rewrite_python_table_references(code: str, old: str, new: str) -> tuple[str, bool]:
    if not code or old == new:
        return code, False

    string_positions, bare_positions = _python_reference_token_positions(code, old, new)
    if not string_positions and not bare_positions:
        return code, False

    changed = False
    rewritten = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(code).readline)
        for token in tokens:
            value = token.string
            if token.type == tokenize.STRING and token.start in string_positions:
                value = repr(new)
                changed = True
            elif token.type == tokenize.NAME and token.start in bare_positions:
                value = new
                changed = True
            rewritten.append(
                tokenize.TokenInfo(token.type, value, token.start, token.end, token.line)
            )
    except tokenize.TokenError:
        return code, False

    return tokenize.untokenize(rewritten), changed


# The fixed narrative fields a finding carried before the ``finding`` template
# owned its shape, paired with the heading each becomes. The first five are the
# shipped template's sections; "Severity rationale" is not, so migrated prose
# lands in a section the completeness gate does not require — the text an
# auditor wrote survives without becoming a new obligation.
_LEGACY_FINDING_SECTIONS = (
    ("condition", "Condition"),
    ("criteria", "Criteria"),
    ("cause", "Root Cause"),
    ("effect", "Risk"),
    ("recommendation", "Recommendation"),
    ("severity_rationale", "Severity rationale"),
)


def _migrate_finding_narrative(item: dict) -> None:
    """Fold a pre-narrative finding's fields into one Markdown narrative.

    One-way and idempotent: a record that already carries a narrative is left
    alone, and the legacy keys are dropped so a later write cannot resurrect a
    stale copy of prose the auditor has since edited.
    """
    if "narrative" not in item:
        item["narrative"] = "\n\n".join(
            f"## {heading}\n\n{str(item.get(field) or '').strip()}"
            for field, heading in _LEGACY_FINDING_SECTIONS
            if str(item.get(field) or "").strip()
        )
    for field, _heading in _LEGACY_FINDING_SECTIONS:
        item.pop(field, None)


class Workspace:
    def __init__(self, root: Path):
        self.root = Path(root)
        try:
            manifest = workspace_manifest.read(self.root)
        except (workspace_manifest.ManifestError, sqlite3.Error) as error:
            raise WorkspaceError(f"Workspace manifest is unreadable: {error}") from error
        definition = _migrate_artifacts(self.root, manifest)
        # Set before anything else can miss an attribute: ``__getattr__``
        # consults these, so they must exist before the first lazy name.
        self._loaded: set[str] = set()
        self._artifact_snapshot: dict = {}
        self._hydrate_guard = threading.RLock()
        self._table_signature_cache: dict[str, tuple] = {}
        self.schema_version = int(definition.get("schema_version") or 1)
        self.revision = int(definition.get("revision") or 0)
        # Identity and location are separate.  ``uid`` is globally unique,
        # opaque, and what URLs and future sharing key on; ``dir_name`` is the
        # readable per-owner slug that names the directory.  ``id`` remains the
        # handle the whole application already passes around — it just carries
        # the uid now — so no downstream call site had to change.
        self.uid: str = str(
            definition.get("uid") or definition.get("id") or self.root.name
        )
        self.id: str = self.uid
        self.dir_name: str = self.root.name
        # Falls back to the home the root sits in, so a manifest that has not
        # been through the reconcile pass yet still knows who owns it.
        self.owner_id: str = str(
            definition.get("owner_id") or self.root.parent.parent.name
        )
        # Set for workspaces that predate the uid, so links carrying the old
        # slug still resolve.
        self.legacy_slug: str = str(definition.get("legacy_slug") or "")
        # Whether the record's stage states are stored rather than swept on
        # every read; set at creation, and on first open for older workspaces
        # (`_adopt_status_store`).
        self.status_store: bool = bool(definition.get(stage_status.FLAG))
        self.kind: str = str(definition.get("kind") or DEFAULT_WORKSPACE_KIND)
        self.name: str = definition.get("name") or self.dir_name
        self.description: str = definition.get("description") or ""
        self.created: str = definition.get("created") or ""
        # When the manifest was last saved (UTC, ISO seconds). Absent on a
        # workspace not saved since it was recorded; readers fall back to
        # ``created``.
        self.modified: str = str(definition.get("modified") or "")
        self.tables: list[dict] = list(definition.get("tables") or [])
        self.joins: list[dict] = list(definition.get("joins") or [])
        # The criteria files the findings register and the report draw on
        # (framework 4e); empty means every criteria file that holds items.
        # See ``criteria.sources``.
        self.criteria_sources: list[str] = [
            str(value) for value in definition.get("criteria_sources") or [] if str(value).strip()
        ]
        # The folders a person made under Files (the full folder UI): kept
        # here so an empty one outlives its last file. A folder that holds a
        # file needs no entry; see ``free_files.folders``.
        self.file_folders: list[str] = [
            working_folder_path(str(value))
            for value in definition.get("file_folders") or [] if str(value).strip()
        ]
        self._manifest_snapshot = self._manifest_state()
        # Artifact collections, objects, and planning are deliberately not read
        # here.  Most routes name one or two of the thirteen, and an agent run
        # reloads its workspace on every commit, so parsing every sidecar under
        # the root at construction was a fixed cost paid by requests that never
        # looked at the result.  ``__getattr__`` reads an artifact the first time
        # it is named and records the pristine state its save diffs against.

    def _manifest_state(self) -> tuple:
        """The manifest fields as this instance holds them, copied."""
        return copy.deepcopy((
            self.name, self.description, self.created, self.owner_id,
            self.legacy_slug, self.status_store, self.kind, self.tables, self.joins,
            self.criteria_sources, self.file_folders,
        ))

    def has_unsaved_changes(self) -> bool:
        """Whether this instance holds anything its load or last save did not.

        True for a changed manifest field or a hydrated artifact that differs
        from the state its save would diff against — and, conservatively, for
        an artifact hydration retired a legacy field from, until it is saved.
        A projection cached for the workspace on disk may stand in for this
        instance only when this is False and the revisions agree.
        """
        if self._manifest_state() != self._manifest_snapshot:
            return True
        return any(
            self.__dict__.get(name) != self._artifact_snapshot.get(name) for name in self._loaded
        )

    # ------------------------------------------------------------- hydration
    def __getattr__(self, name: str):
        """Hydrate an artifact the first time it is named.

        Python calls this only when normal lookup fails, and the hydrated value
        is stored in ``__dict__``, so it runs at most once per artifact per
        instance and every later read is an ordinary attribute access.
        """
        if name.startswith("_") or name not in _LAZY_ARTIFACTS:
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}"
            )
        return self._hydrate(name)

    def __setattr__(self, name: str, value) -> None:
        """Record an artifact's stored state before it is replaced wholesale.

        A caller that assigns over an artifact instead of mutating it would
        otherwise leave the save-time diff with no ``before`` for that name, and
        a collection whose members were dropped that way would keep its orphaned
        sidecars on disk.
        """
        if (
            name in _LAZY_ARTIFACTS
            and "_loaded" in self.__dict__
            and name not in self.__dict__
        ):
            self._hydrate(name)
        object.__setattr__(self, name, value)

    def _hydrate(self, name: str):
        with self._hydrate_guard:
            if name in self._loaded:
                return self.__dict__[name]
            value, pristine = _cached_artifact(self.root.resolve(), self.revision, name)
            # The cached pair is shared and never mutated: the caller works on a
            # copy, and the pristine side becomes this instance's save baseline.
            object.__setattr__(self, name, copy.deepcopy(value))
            self._artifact_snapshot[name] = pristine
            self._loaded.add(name)
            return self.__dict__[name]

    def reload(self) -> "Workspace":
        """Re-read this workspace from disk.

        The internal callers that used to say ``load_workspace(ws.id)`` were
        never performing a lookup — they already held the workspace and wanted
        a fresh copy of it.  Rebuilding from ``self.root`` says exactly that,
        and it is what keeps agent runs working: they execute on daemon threads
        that no request context reaches, so a reload that needed a principal
        would have nowhere to get one.  Holding a ``Workspace`` is itself the
        proof that the resolver already authorized this root.

        The interrupted-write recovery pass runs here for the same reason
        ``open_workspace`` runs it: these callers are re-reading the workspace
        from disk, and that is exactly where a half-finished artifact write has
        to be resolved before anything reads it.
        """
        from .workspace_transactions import recover_linked_writes

        recover_linked_writes(self.root)
        return Workspace(self.root)

    # ------------------------------------------------------------- persistence
    @property
    def last_modified(self) -> str:
        """``modified``, else when the database was last written, else the
        creation date: older workspaces were never stamped."""
        return self.modified or workspace_manifest.last_written(self.root) or self.created

    @property
    def data_dir(self) -> Path:
        return self.root / "Data"

    def save(self, *, expected_revision: int | None = None) -> None:
        """Persist with compare-and-swap revision protection.

        Existing callers do not need to pass ``expected_revision``: the
        revision loaded with this instance is used.  This turns stale whole-file
        writes into explicit conflicts instead of silently losing another API
        or workflow mutation.
        """
        with workspace_write_lock(self.root):
            self._save_locked(expected_revision=expected_revision)

    def _matches_request_revision(self, request_state: dict[str, Any] | None) -> bool:
        if request_state is None:
            return False
        target = request_state.get("workspace_id")
        if not target:
            return True
        return str(target) in {
            str(self.id),
            str(self.uid),
            str(self.dir_name),
            *(({str(self.legacy_slug)}) if self.legacy_slug else set()),
        }

    def _expected_revision(self, expected_revision: int | None) -> int:
        request_state = _request_revision.get()
        if self._matches_request_revision(request_state):
            return int(request_state["revision"])
        if expected_revision is not None:
            return int(expected_revision)
        return self.revision

    def assert_current(self, *, expected_revision: int | None = None) -> None:
        """Refuse now what :meth:`save` would refuse later.

        For a writer that puts its own files down before saving the manifest:
        called under the workspace write lock before the first write, a stale
        writer is answered with a conflict and has written nothing.
        """
        expected = self._expected_revision(expected_revision)
        current = 0
        if workspace_manifest.exists(self.root):
            try:
                current = int(workspace_manifest.read(self.root).get("revision") or 0)
            except (sqlite3.Error, TypeError, ValueError, AttributeError):
                current = 0
        if current != expected:
            raise WorkspaceConflict(expected, current)

    def _save_locked(self, *, expected_revision: int | None = None) -> None:
        request_state = _request_revision.get()
        expected = self._expected_revision(expected_revision)
        current = 0
        on_disk = None
        if workspace_manifest.exists(self.root):
            try:
                on_disk = workspace_manifest.read(self.root)
                current = int(on_disk.get("revision") or 0)
                # Sticky: an instance loaded before the flag was adopted must
                # not write it back out of the manifest.
                if on_disk.get(stage_status.FLAG):
                    self.status_store = True
            except (sqlite3.Error, TypeError, ValueError, AttributeError):
                on_disk = None
                current = 0
        if current != expected:
            raise WorkspaceConflict(expected, current)
        definition = {
            "schema_version": SCHEMA_VERSION,
            "revision": current + 1,
            "id": self.uid,
            "uid": self.uid,
            "owner_id": self.owner_id,
            "kind": self.kind,
            **({"legacy_slug": self.legacy_slug} if self.legacy_slug else {}),
            **({stage_status.FLAG: True} if self.status_store else {}),
            "name": self.name,
            "description": self.description,
            "created": self.created,
            "modified": _utc_now_seconds(),
            "tables": self.tables,
            "joins": self.joins,
            **({"criteria_sources": list(self.criteria_sources)} if self.criteria_sources else {}),
            **({"file_folders": list(self.file_folders)} if self.file_folders else {}),
        }
        before = on_disk if isinstance(on_disk, dict) else None
        before_artifacts = self._artifact_snapshot
        self._place_native_files(before_artifacts)
        after_artifacts = self._artifact_state()
        writes = self._changed_artifact_writes(before_artifacts, after_artifacts)
        changed_stores = {
            store.kind: [_file_row(store, item) for item in after_artifacts.get(name) or []]
            for name, store in _NATIVE_STORES.items()
            if name in self._loaded and before_artifacts.get(name) != after_artifacts.get(name)
        }
        file_rows = (
            _merged_rows(workspace_manifest.read_files(self.root), changed_stores)
            if changed_stores
            else None
        )
        transaction = None
        try:
            if writes:
                from .workspace_transactions import apply_artifact_writes, prepare_artifact_writes

                transaction = prepare_artifact_writes(self, writes)
                apply_artifact_writes(writes)
            workspace_manifest.write(self.root, definition, files=file_rows)
        except Exception:
            if transaction is not None:
                from .workspace_transactions import rollback_artifact_writes

                rollback_artifact_writes(self.root.resolve(), transaction)
            raise
        if transaction is not None:
            from .workspace_transactions import complete_artifact_writes

            complete_artifact_writes(transaction)
        _prune_emptied(self.root, [target for target, kind, _ in writes if kind == "delete"])
        self.revision = current + 1
        self.modified = definition["modified"]
        self.schema_version = SCHEMA_VERSION
        self._artifact_snapshot = after_artifacts
        self._manifest_snapshot = self._manifest_state()
        stage_status.mark_dirty(self)
        if self._matches_request_revision(request_state):
            request_state["revision"] = self.revision
        # Debug telemetry is best-effort and must never make the auditor's
        # primary workspace write fail. Import lazily to avoid a storage cycle.
        try:
            from . import debug_store
            with debug_store.trace_context(workspace_root=str(self.root)):
                debug_store.record_workspace_save(self.id, before, definition)
        except Exception:
            pass

    def _artifact_state(self) -> dict:
        """Canonical projection of the artifacts this instance actually read.

        An artifact that was never hydrated cannot have been mutated, so it is
        absent from both sides of the save-time diff and costs nothing.
        """
        return _canonical_artifact(
            {name: self.__dict__[name] for name in sorted(self._loaded)}
        )

    def _place_native_files(self, before: dict) -> None:
        """Give every new or retitled native file its path before the diff."""

        for name, store in _NATIVE_STORES.items():
            if name in self._loaded:
                prior = {str(item["id"]): item for item in before.get(name) or []}
                _place_files(store, self.__dict__[name], prior)

    def _changed_artifact_writes(self, before: dict, after: dict) -> list[tuple[Path, str, object]]:
        writes: list[tuple[Path, str, object]] = []
        if "planning" in self._loaded and before.get("planning") != after.get("planning"):
            writes.extend([
                (self.root / "Planning" / "context.json", "json", {
                    key: value for key, value in self.planning.items() if key != "apm_markdown"
                }),
                (self.root / "Planning" / "APM.md", "text", self.planning.get("apm_markdown") or ""),
            ])
        for collection, (_, identity_key) in _ARTIFACT_COLLECTIONS.items():
            if collection not in self._loaded:
                continue
            prior = {str(item[identity_key]): item for item in before.get(collection, [])}
            current = {str(item[identity_key]): item for item in after.get(collection, [])}
            removed = prior.keys() - current.keys()
            for item_id in removed:
                writes.append((_artifact_path(self.root, collection, item_id), "delete", None))
            for item_id, item in current.items():
                if prior.get(item_id) != item:
                    writes.append((_artifact_path(self.root, collection, item_id), "json", item))
            if before.get(collection) != after.get(collection):
                writes.append((_artifact_index_path(self.root, collection), "json", {
                    "ids": [str(item[identity_key]) for item in after.get(collection, [])],
                }))
        for name, store in _NATIVE_STORES.items():
            if name not in self._loaded or before.get(name) == after.get(name):
                continue
            prior = {str(item["id"]): item for item in before.get(name) or []}
            current = {str(item["id"]): item for item in after.get(name) or []}
            for item_id in prior.keys() - current.keys():
                writes.append((_native_path(self.root, prior[item_id].get("path")), "delete", None))
            for item_id, item in current.items():
                old = prior.get(item_id)
                moved = old is not None and old.get("path") != item.get("path")
                if moved:
                    writes.append((_native_path(self.root, old.get("path")), "delete", None))
                if old is None or moved or old.get(store.content_key) != item.get(store.content_key):
                    writes.append(_content_write(self.root, store, item))
        for name in _ARTIFACT_OBJECTS:
            if name in self._loaded and before.get(name) != after.get(name):
                writes.append((_artifact_object_path(self.root, name), "json", getattr(self, name)))
        return writes

    # ------------------------------------------------------------------ tables
    def table_names(self) -> list[str]:
        return [t["name"] for t in self.tables] + [j["name"] for j in self.joins]

    def frame_source(self):
        """Cross-frame access for the analytics tests that reconcile between frames.

        Most analytics are a property of one frame and never ask for this. A
        referential test is: its question is whether this frame's values exist in
        another, so it needs to read a named frame and to know which frames it
        may read. Frames resolve lazily; only the catalog is listed up front.

        Mirrors the ``resolve`` callback the validation engine already receives,
        deliberately — the two engines answering "does this value exist over
        there" differently would be worse than either answer.
        """
        from . import analytics

        return analytics.FrameSource(
            resolve=self.get_frame, tables=tuple(self.table_names())
        )

    def _table_entry(self, name: str) -> dict | None:
        return next((t for t in self.tables if t["name"] == name), None)

    def _join_entry(self, name: str) -> dict | None:
        return next((j for j in self.joins if j["name"] == name), None)

    def add_table(self, filename: str, content: bytes) -> dict:
        suffix = Path(filename).suffix.lower()
        if suffix not in loader.SUPPORTED_SUFFIXES:
            raise WorkspaceError(
                f"Unsupported file type '{suffix}'. "
                f"Supported: {', '.join(loader.SUPPORTED_SUFFIXES)}"
            )

        base = slugify(Path(filename).stem).replace("-", "_")
        name = base
        counter = 1
        while name in self.table_names():
            counter += 1
            name = f"{base}_{counter}"

        self.data_dir.mkdir(parents=True, exist_ok=True)
        target = self.data_dir / f"{name}{suffix}"
        target.write_bytes(content)

        # Fail fast on unreadable files: parse once now, before registering.
        try:
            frame = loader.read_table(target)
        except Exception as error:
            target.unlink(missing_ok=True)
            raise WorkspaceError(f"Could not read '{filename}': {error}") from error
        if frame.width == 0:
            target.unlink(missing_ok=True)
            raise WorkspaceError(f"'{filename}' appears to be empty.")

        entry = {"name": name, "file": target.name, "source": filename}
        self.tables.append(entry)
        self.save()
        return entry

    def replace_table(self, name: str, filename: str, content: bytes) -> dict:
        """Swap the data behind an existing base table, keeping its ``name``.

        Saved queries/analyses/joins link to a table by name and recompute
        live, so replacing the file content updates every one of them at once.
        The new file is validated in a temp file first; only a successful parse
        commits the swap, so a bad upload never destroys the existing data.
        """
        entry = self._table_entry(name)
        if entry is None:
            join = self._join_entry(name)
            if join is not None:
                raise WorkspaceError(f"'{name}' is a join, not a data table.")
            raise WorkspaceError(f"No table named '{name}'.")

        suffix = Path(filename).suffix.lower()
        if suffix not in loader.SUPPORTED_SUFFIXES:
            raise WorkspaceError(
                f"Unsupported file type '{suffix}'. "
                f"Supported: {', '.join(loader.SUPPORTED_SUFFIXES)}"
            )

        # Snapshot the current columns for the schema diff (best-effort: the old
        # file may itself be unreadable, in which case there's nothing to diff).
        try:
            old_columns = self.get_frame(name).columns
        except Exception:
            old_columns = []

        # Validate the new content in a temp file before touching the live one.
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.data_dir / f".{name}.upload{suffix}"
        tmp.write_bytes(content)
        try:
            frame = loader.read_table(tmp)
        except Exception as error:
            loader.clear_cache(tmp)
            tmp.unlink(missing_ok=True)
            raise WorkspaceError(f"Could not read '{filename}': {error}") from error
        if frame.width == 0:
            loader.clear_cache(tmp)
            tmp.unlink(missing_ok=True)
            raise WorkspaceError(f"'{filename}' appears to be empty.")
        loader.clear_cache(tmp)  # drop the temp path's entry before committing

        old_path = self.data_dir / entry["file"]
        new_path = self.data_dir / f"{name}{suffix}"
        loader.clear_cache(old_path)
        os.replace(tmp, new_path)
        if new_path != old_path:
            # Format changed (e.g. csv → xlsx): retire the old file.
            old_path.unlink(missing_ok=True)
            entry["file"] = new_path.name
        loader.clear_cache(new_path)
        self._clear_profile_cache(name)

        entry["source"] = filename
        self.save()

        new_columns = self.get_frame(name).columns
        return {
            "name": name,
            "file": entry["file"],
            "source": filename,
            "added_columns": [c for c in new_columns if c not in old_columns],
            "removed_columns": [c for c in old_columns if c not in new_columns],
        }

    def rename_table(self, name: str, new_name: str) -> dict:
        """Rename a base table or join and migrate saved references.

        Stored work links by table name, so this updates the workspace metadata
        in one commit: joins that depend on the table, saved analyses, and
        validation rulesets. Python snippets are edited
        conservatively for exact table lookups and unshadowed bare table names.
        """
        entry = self._table_entry(name)
        join = self._join_entry(name)
        if entry is None and join is None:
            raise WorkspaceError(f"No table named '{name}'.")

        target = _normalized_table_name(new_name)
        if not target:
            raise WorkspaceError("Table name is required.")
        if target == name:
            return {
                "old_name": name,
                "name": target,
                "updated": {
                    "joins": 0,
                    "analyses": 0,
                    "rulesets": 0,
                    "python_snippets": 0,
                },
            }
        if target in self.table_names():
            raise WorkspaceError(f"A table named '{target}' already exists.")

        updated = {
            "joins": 0,
            "analyses": 0,
            "rulesets": 0,
            "data_tests": 0,
            "python_snippets": 0,
        }

        if entry is not None:
            entry["name"] = target
        else:
            join["name"] = target

        for existing_join in self.joins:
            touched = False
            if existing_join.get("left") == name:
                existing_join["left"] = target
                touched = True
            if existing_join.get("right") == name:
                existing_join["right"] = target
                touched = True
            if touched:
                updated["joins"] += 1

        for collection_name, collection in (
            ("analyses", self.analyses),
        ):
            for item in collection:
                touched = False
                if item.get("table") == name:
                    item["table"] = target
                    touched = True
                if item.get("kind") == "python" and isinstance(item.get("spec"), dict):
                    code = str(item["spec"].get("code") or "")
                    rewritten, changed = _rewrite_python_table_references(code, name, target)
                    if changed:
                        item["spec"]["code"] = rewritten
                        updated["python_snippets"] += 1
                        touched = True
                if touched:
                    updated[collection_name] += 1

        for ruleset in self.rulesets:
            if ruleset.get("table") == name:
                ruleset["table"] = target
                updated["rulesets"] += 1

        for data_test in self.data_tests:
            original_refs = list(data_test.get("table_refs") or [])
            touched = name in original_refs
            data_test["table_refs"] = [
                target if value == name else value
                for value in original_refs
            ]
            if data_test.get("engine") == "polars":
                code = str((data_test.get("spec") or {}).get("code") or "")
                rewritten, changed = _rewrite_python_table_references(code, name, target)
                if changed:
                    data_test["spec"]["code"] = rewritten
                    updated["python_snippets"] += 1
                    touched = True
            if touched:
                data_test["status"] = "ready"
                data_test["updated"] = self._updated_now()
                updated["data_tests"] += 1

        self._clear_profile_cache(name)
        self._clear_profile_cache(target)
        self.save()
        if not updated["data_tests"]:
            # Preserve the pre-schema-v2 response shape for callers that compare
            # the legacy counters exactly; expose the new counter when relevant.
            updated.pop("data_tests")
        return {"old_name": name, "name": target, "updated": updated}

    def remove_table(self, name: str) -> None:
        entry = self._table_entry(name)
        join = self._join_entry(name)
        if entry is None and join is None:
            raise WorkspaceError(f"No table named '{name}'.")

        dependents = [
            j["name"]
            for j in self.joins
            if j["name"] != name and name in (j.get("left"), j.get("right"))
        ]
        if dependents:
            raise WorkspaceError(
                f"'{name}' is used by {plural_word(len(dependents), 'join')}: "
                f"{', '.join(dependents)}. Remove those first."
            )
        data_test_refs = [
            item.get("id")
            for item in self.data_tests
            if name in (item.get("table_refs") or [])
        ]
        if data_test_refs:
            raise WorkspaceError(
                f"'{name}' is used by {plural_word(len(data_test_refs), 'data test')}: "
                f"{', '.join(data_test_refs)}. Reassign those first."
            )

        if entry is not None:
            path = self.data_dir / entry["file"]
            if path.exists():
                loader.clear_cache(path)
            path.unlink(missing_ok=True)
            self.tables.remove(entry)
        if join is not None:
            self.joins.remove(join)
        self._clear_profile_cache(name)
        self.save()
        if entry is not None:
            from . import intake

            intake.forget_target(self, "table", name)

    # ------------------------------------------------------------------- joins
    def add_join(self, spec: dict) -> dict:
        name = slugify(spec.get("name") or "").replace("-", "_")
        if not name:
            raise WorkspaceError("Join name is required.")
        if name in self.table_names():
            raise WorkspaceError(f"A table named '{name}' already exists.")

        how = spec.get("how") or "left"
        if how not in JOIN_TYPES:
            raise WorkspaceError(f"Unknown join type '{how}'.")

        left, right = spec.get("left"), spec.get("right")
        for side in (left, right):
            if side not in self.table_names():
                raise WorkspaceError(f"Unknown table '{side}'.")
        if name in (left, right):
            raise WorkspaceError("A join cannot reference itself.")

        left_columns = self.get_frame(left).columns
        right_columns = self.get_frame(right).columns
        left_on = resolve_columns(
            spec.get("left_on"), left_columns, table=left, error_type=WorkspaceError
        )
        right_on = resolve_columns(
            spec.get("right_on"), right_columns, table=right, error_type=WorkspaceError
        )
        if how != "cross":
            if not left_on or len(left_on) != len(right_on):
                raise WorkspaceError("Join keys are required and must pair up.")

        entry = _apply_provenance(
            {
                "name": name,
                "left": left,
                "right": right,
                "how": how,
                "left_on": left_on,
                "right_on": right_on,
            },
            spec,
        )
        # Validate by executing once before persisting.
        self.joins.append(entry)
        try:
            self.get_frame(name)
        except Exception:
            self.joins.remove(entry)
            raise
        self.save()
        return entry

    def remove_join(self, name: str) -> None:
        entry = self._join_entry(name)
        if entry is None:
            raise WorkspaceError(f"No join named '{name}'.")
        self.remove_table(name)

    # --------------------------------------------------------------- analyses
    # A saved analysis pins a *spec*, never data: it is recomputed on load, so
    # it stays live when files change and every analysis is reproducible. It
    # comes from either the predefined library (kind 'analytics') or
    # AI-assisted code (kind 'python').
    @staticmethod
    def _outcome_policy(value: object) -> dict:
        """Validate the audit meaning declared for a procedure's returned rows.

        ``exception_rows`` says every returned row is a potential exception, so
        an empty result is the clean outcome. ``informational`` says the rows are
        context and carry no verdict of their own. The distinction decides what
        an execution concludes, so an unrecognized mode is rejected rather than
        silently read as informational.
        """
        mode = str((value or {}).get("mode") or "").strip()
        if mode not in {"exception_rows", "informational"}:
            raise WorkspaceError(
                "Analysis outcome policy mode must be 'exception_rows' or "
                "'informational'."
            )
        return {"mode": mode}

    def _analytics_default_viz(self, table: str | None, spec: dict) -> dict | None:
        """The chart the chosen analytics test naturally suggests, if any."""
        test_id = str(spec.get("test") or "")
        if not table or not test_id:
            return None
        from . import analytics

        try:
            frame = self.get_frame(table)
        except Exception:
            return None
        return analytics.suggested_viz(frame, test_id, dict(spec.get("params") or {}))

    def add_analysis(self, payload: dict) -> dict:
        kind = payload.get("kind")
        if kind not in ("analytics", "python"):
            raise WorkspaceError("Analysis kind must be 'analytics' or 'python'.")
        table = payload.get("table")
        from .analysis_inputs import for_analysis
        input_workspace = for_analysis(self, payload)
        # Python analyses carry their own code and may reference any table(s),
        # so a bound table is optional (and only a label) for them.
        if kind == "python":
            table = table if table in input_workspace.table_names() else None
        elif table not in input_workspace.table_names():
            raise WorkspaceError(f"Unknown table '{table}'.")
        title = str(payload.get("title") or "").strip()
        if not title:
            raise WorkspaceError("Analysis title is required.")
        if kind == "python" and not str((payload.get("spec") or {}).get("code") or "").strip():
            raise WorkspaceError("A Python analysis needs code.")

        spec = dict(payload.get("spec") or {})
        viz = payload.get("viz")
        if not isinstance(viz, dict) and kind == "analytics":
            # The test itself knows its natural chart — computed once here so
            # a saved definition's own viz is meaningful without recomputing,
            # instead of always defaulting to a table.
            viz = input_workspace._analytics_default_viz(table, spec)

        analysis = _apply_provenance(
            {
                "id": str(payload.get("id") or uuid.uuid4().hex[:10]),
                "title": title,
                "kind": kind,
                "table": table,
                "spec": spec,
                **({"alignment": input_workspace._input_recipes[table]} if payload.get("alignment") else {}),
                "viz": dict(viz or {"type": "table"}),
                "note": str(payload.get("note") or "").strip(),
                "source": payload.get("source") or ("ai" if kind == "python" else "library"),
                "created": date.today().isoformat(),
                **(
                    {"outcome_policy": self._outcome_policy(payload["outcome_policy"])}
                    if isinstance(payload.get("outcome_policy"), dict)
                    else {}
                ),
            },
            payload,
        )
        if payload.get("provenance"):
            analysis["provenance"] = dict(payload["provenance"])
        elif not payload.get("agent_run_id"):
            analysis["provenance"] = artifact_provenance.authored_by_person(
                user_id=_editor_id()
            )
        self.analyses.append(analysis)
        self.save()
        return analysis

    def _analysis(self, analysis_id: str) -> dict:
        analysis = next((a for a in self.analyses if a["id"] == analysis_id), None)
        if analysis is None:
            raise WorkspaceError("Analysis not found.")
        return analysis

    def update_analysis(
        self,
        analysis_id: str,
        changes: dict,
        *,
        agent: bool = False,
        run_id: str | None = None,
    ) -> dict:
        analysis = self._analysis(analysis_id)
        if agent:
            edited = artifact_provenance.edited_by_run(analysis, run_id=run_id)
        else:
            edited = artifact_provenance.edited_by_person(analysis, user_id=_editor_id())
        if not agent:
            _user_touch(analysis)
        if "title" in changes:
            title = str(changes["title"] or "").strip()
            if not title:
                raise WorkspaceError("Analysis title is required.")
            analysis["title"] = title
        if "note" in changes:
            analysis["note"] = str(changes["note"] or "").strip()
        # Unlike a tile, an analysis is an editing surface: params (library) and
        # code (AI) are re-saved by rewriting its spec.
        spec_changed = False
        if "spec" in changes and isinstance(changes["spec"], dict):
            if analysis["kind"] == "python" and not str(changes["spec"].get("code") or "").strip():
                raise WorkspaceError("A Python analysis needs code.")
            spec = dict(changes["spec"])
            if spec != (analysis.get("spec") or {}):
                analysis["spec"] = spec
                spec_changed = True
                # A result belongs to an exact procedure definition. Do not
                # carry an old conclusion forward after changing its code or
                # parameters — but re-saving an unchanged definition (a title
                # edit, a second press of Save) is not a change and must not
                # discard a current result.
                analysis.pop("last_result", None)
                self._drop_analysis_evidence(analysis_id)
        if "viz" in changes and isinstance(changes["viz"], dict):
            analysis["viz"] = dict(changes["viz"])
        elif spec_changed and analysis["kind"] == "analytics":
            # An edited spec may now name a different test, so its chart
            # preference is recomputed the same way a new definition's is —
            # never left holding what the previous spec suggested.
            viz = self._analytics_default_viz(analysis.get("table"), analysis["spec"])
            analysis["viz"] = dict(viz or {"type": "table"})
        if "outcome_policy" in changes and isinstance(changes["outcome_policy"], dict):
            policy = self._outcome_policy(changes["outcome_policy"])
            if policy != (analysis.get("outcome_policy") or {}):
                # The policy is part of what the result means, so a changed
                # policy invalidates the conclusion drawn under the old one.
                analysis["outcome_policy"] = policy
                analysis.pop("last_result", None)
                self._drop_analysis_evidence(analysis_id)
        analysis["provenance"] = edited
        self.save()
        return analysis

    def _drop_analysis_evidence(self, analysis_id: str) -> None:
        """Discard the flagged rows a superseded result concluded about.

        Exception evidence belongs to one exact execution of one exact
        definition. Whenever the conclusion it supported is dropped — an edited
        spec, a changed outcome policy, a deleted procedure — the rows go with
        it, so nothing can later read evidence that no recorded result claims.
        """
        analysis_evidence_path(self.root, analysis_id).unlink(missing_ok=True)

    def remove_analysis(self, analysis_id: str) -> None:
        self.analyses.remove(self._analysis(analysis_id))
        self._drop_analysis_evidence(analysis_id)
        self.save()

    # ---------------------------------------------------------------- rulesets
    # A rule set is the validation sibling of an analysis: field-wise checks
    # bound to a table by name, stored as a spec and recomputed live — so a
    # replaced or refreshed table re-validates with the same saved rules.
    def _normalize_rules(self, rules: list, table: str | None = None) -> list[dict]:
        from . import validation

        normalized = []
        for rule in rules or []:
            check = validation.canonical_check_id((rule or {}).get("check"))
            meta = validation.CHECKS.get(check)
            if meta is None:
                raise WorkspaceError(f"Unknown check '{check}'.")
            column = str(rule.get("column") or "").strip() or None
            if meta["scope"] == "column" and not column:
                raise WorkspaceError(f"Check '{check}' needs a column.")
            severity = rule.get("severity")
            normalized.append(
                {
                    "id": rule.get("id") or uuid.uuid4().hex[:10],
                    "column": column if meta["scope"] == "column" else None,
                    "check": check,
                    "params": dict(rule.get("params") or {}),
                    "severity": severity if severity in validation.SEVERITIES else "fail",
                    "enabled": rule.get("enabled") is not False,
                }
            )
        if table in self.table_names():
            normalized = validation.canonicalize_rules(
                self.get_frame(table), normalized, resolve=self.get_frame, strict=False
            )
        return normalized

    def add_ruleset(self, payload: dict) -> dict:
        table = payload.get("table")
        if table not in self.table_names():
            raise WorkspaceError(f"Unknown table '{table}'.")
        title = str(payload.get("title") or "").strip()
        if not title:
            raise WorkspaceError("Rule set title is required.")
        ruleset = _apply_provenance(
            {
                "id": str(payload.get("id") or uuid.uuid4().hex[:10]),
                "title": title,
                "table": table,
                "rules": self._normalize_rules(payload.get("rules") or [], table),
                "note": str(payload.get("note") or "").strip(),
                "created": date.today().isoformat(),
            },
            payload,
        )
        self.rulesets.append(ruleset)
        self.save()
        return ruleset

    def _ruleset(self, ruleset_id: str) -> dict:
        ruleset = next((r for r in self.rulesets if r["id"] == ruleset_id), None)
        if ruleset is None:
            raise WorkspaceError("Rule set not found.")
        return ruleset

    def update_ruleset(self, ruleset_id: str, changes: dict) -> dict:
        ruleset = self._ruleset(ruleset_id)
        _user_touch(ruleset)
        if "title" in changes:
            title = str(changes["title"] or "").strip()
            if not title:
                raise WorkspaceError("Rule set title is required.")
            ruleset["title"] = title
        if "note" in changes:
            ruleset["note"] = str(changes["note"] or "").strip()
        # Rebinding to another table is allowed even when some rule columns
        # don't exist there — missing columns degrade to per-rule errors at
        # run time, which is the point of re-running on evolving data.
        if "table" in changes:
            if changes["table"] not in self.table_names():
                raise WorkspaceError(f"Unknown table '{changes['table']}'.")
            ruleset["table"] = changes["table"]
        if "rules" in changes:
            ruleset["rules"] = self._normalize_rules(changes["rules"], ruleset["table"])
        elif "table" in changes:
            ruleset["rules"] = self._normalize_rules(
                ruleset.get("rules") or [], ruleset["table"]
            )
        self.save()
        return ruleset

    def remove_ruleset(self, ruleset_id: str) -> None:
        self.rulesets.remove(self._ruleset(ruleset_id))
        self.save()

    RUN_HISTORY_MAX = 20

    def record_run(self, ruleset_id: str, run: dict) -> list[dict]:
        """Append a summary-only entry (never row data) to the rule set's run
        history — enough for a 2025-vs-2026 trend without a second store of
        results. Only runs of the *saved* spec are recorded; draft runs are not
        evidence."""
        ruleset = self._ruleset(ruleset_id)
        runs = ruleset.setdefault("runs", [])
        runs.append(
            {
                "run_at": run["run_at"],
                "table": run["table"],
                "rows": run["rows"],
                "verdict": run["verdict"],
                "counts": dict(run["counts"]),
            }
        )
        del runs[: -self.RUN_HISTORY_MAX]
        self.save()
        return runs

    # -------------------------------------------------------------- provenance
    def find_semantic(self, collection: str, semantic_id: str) -> dict | None:
        """Find a saved item by its agent semantic id ('analyses',
        'rulesets', 'joins', 'rcm', or 'procedures'). Used by agent reruns to reconcile instead of
        duplicating outputs."""
        items = {
            "analyses": self.analyses,
            "rulesets": self.rulesets,
            "joins": self.joins,
            "rcm": self.rcm,
            "data_tests": self.data_tests,
            "procedures": self.work_program,
            "work_program": self.work_program,
            "findings": self.findings,
        }.get(collection, [])
        return next((i for i in items if i.get("semantic_id") == semantic_id), None)

    # --------------------------------------------------------------- planning
    @staticmethod
    def _updated_now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def update_planning(self, changes: dict, *, agent: bool = False) -> dict:
        allowed = {
            "context", "apm_markdown", "cycle", "agent_run_id", "created_by",
            "workflow_basis_sha1", "workflow_parents", "provenance",
            "context_provenance",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise WorkspaceError(f"Unknown planning field: {sorted(unknown)[0]}.")
        # ``workflow_parents`` is the memorandum's record of which artifacts it
        # was drafted against, written by the executor from the very hashes its
        # commit was guarded on. It is provenance, so an auditor's own save
        # never touches it and never clears it.
        if not agent and (
            {
                "agent_run_id", "created_by", "workflow_basis_sha1", "workflow_parents",
                "provenance", "context_provenance",
            }
            & set(changes)
        ):
            raise WorkspaceError("Planning provenance is managed by the workbench.")
        had_apm = bool(str(self.planning.get("apm_markdown") or "").strip())
        apm_changed = (
            "apm_markdown" in changes
            and changes["apm_markdown"] != self.planning.get("apm_markdown")
        )
        if "context" in changes:
            context = changes["context"]
            if not isinstance(context, dict):
                raise WorkspaceError("Planning context must be an object.")
            self.planning["context"].update(context)
            # The context's own provenance (framework 1c), beside the
            # memorandum's: the run that synthesised it, or the person who
            # edited it. Kept outside the context's fields, which are what
            # the context page draws and what ``planning:context`` hashes.
            if "context_provenance" in changes:
                self.planning["context_provenance"] = dict(changes["context_provenance"] or {})
            elif not agent:
                self.planning["context_provenance"] = artifact_provenance.edited_by_person(
                    {"provenance": self.planning.get("context_provenance")}
                    if self.planning.get("context_provenance")
                    else None,
                    user_id=_editor_id(),
                )
        if "cycle" in changes:
            self.planning["cycle"] = self._stamped_cycle(changes["cycle"], agent=agent)
        for key in (
            "apm_markdown", "agent_run_id", "created_by", "workflow_basis_sha1",
        ):
            if key in changes:
                self.planning[key] = changes[key]
        if "workflow_parents" in changes:
            self.planning["workflow_parents"] = {
                str(ref): str(value)
                for ref, value in dict(changes["workflow_parents"] or {}).items()
            }
        # The memorandum's provenance block (file model 1c): the planning
        # object's own provenance fields already belong to the APM.
        if "provenance" in changes:
            self.planning["provenance"] = dict(changes["provenance"] or {})
        elif "workflow_parents" in changes:
            synced = artifact_provenance.with_parents(
                self.planning, self.planning["workflow_parents"]
            )
            if synced is not None:
                self.planning["provenance"] = synced
        elif agent and apm_changed and changes.get("agent_run_id"):
            self.planning["provenance"] = artifact_provenance.edited_by_run(
                self.planning, run_id=changes.get("agent_run_id")
            )
        elif not agent and apm_changed:
            if (
                not had_apm
                and not self.planning.get("provenance")
                and not self.planning.get("created_by")
            ):
                self.planning["provenance"] = artifact_provenance.authored_by_person(
                    user_id=_editor_id()
                )
            else:
                self.planning["provenance"] = artifact_provenance.edited_by_person(
                    self.planning, user_id=_editor_id()
                )
        if not agent and apm_changed and self.planning.get("created_by") == "agent":
            self.planning["created_by"] = "user"
        # ``updated`` is part of the ``planning:apm`` artifact projection, so
        # bumping it restamps the memorandum's identity and conflicts every
        # commit guarded on it. The cycle is its own artifact with its own
        # provenance and its own ``updated``; writing one says nothing about
        # when the memorandum was last touched, and saying it anyway made
        # designing the cycle invalidate the matrix drafted from the same memo.
        if set(changes) - {"cycle"}:
            self.planning["updated"] = self._updated_now()
        self.save()
        return self.planning

    def _stamped_cycle(self, payload: object, *, agent: bool) -> dict:
        """Validate a cycle shape and stamp the provenance it does not own.

        The cycle carries its own ``created_by``/``agent_run_id``/``apm_sha1``
        rather than sharing the planning object's, which belong to the APM: a
        cycle commit that wrote them would clear the marker that stops an agent
        run from overwriting an auditor's memorandum.

        An auditor's edit *is* the confirmation — there is no separate confirmed
        state — and it keeps the memorandum hash the shape was drafted against,
        so edits survive until the memorandum itself moves. A shape an auditor
        authors from nothing takes the memorandum in front of them.
        """
        cycle = validate_cycle(self, payload)
        stored = self.planning.get("cycle") or {}
        supplied = payload if isinstance(payload, dict) else {}
        # ``workflow_parents`` follows ``apm_sha1`` exactly: the agent writes
        # the parent hashes its commit was guarded on, and an auditor's edit
        # keeps the ones the shape was drafted against rather than silently
        # re-basing it onto whatever the memorandum says now.
        if agent:
            cycle["created_by"] = str(supplied.get("created_by") or "agent")
            cycle["agent_run_id"] = supplied.get("agent_run_id") or stored.get(
                "agent_run_id"
            )
            cycle["apm_sha1"] = str(
                supplied.get("apm_sha1") or planning_apm_sha1(self)
            )
            parents = supplied.get("workflow_parents") or stored.get(
                "workflow_parents"
            )
        else:
            cycle["created_by"] = "user"
            cycle["agent_run_id"] = stored.get("agent_run_id")
            cycle["apm_sha1"] = str(
                stored.get("apm_sha1") or planning_apm_sha1(self)
            )
            parents = stored.get("workflow_parents")
        cycle["workflow_parents"] = {
            str(ref): str(value) for ref, value in dict(parents or {}).items()
        }
        # The same rule for the file model's block: the agent's commit writes
        # the one it was given, a person's edit keeps it and says who edited.
        if agent:
            block = supplied.get("provenance") or artifact_provenance.with_parents(
                stored, cycle["workflow_parents"]
            )
            if block:
                cycle["provenance"] = dict(block)
        else:
            cycle["provenance"] = artifact_provenance.edited_by_person(
                stored, user_id=_editor_id()
            )
        # The induced schemas the cycle's rules were proposed against. Written
        # by the design commit; an auditor's edit to the steps keeps it, since
        # editing the shape proposes no rules and changes no vocabulary.
        basis = (
            supplied.get("schema_basis", stored.get("schema_basis"))
            if agent
            else stored.get("schema_basis")
        )
        if basis is not None:
            cycle["schema_basis"] = str(basis)
        cycle["updated"] = self._updated_now()
        return cycle

    def _planning_record(self, collection: list[dict], item_id: str, label: str) -> dict:
        item = next((row for row in collection if row.get("id") == item_id), None)
        if item is None:
            raise WorkspaceError(f"{label} '{item_id}' not found.")
        return item

    def add_rcm(self, payload: dict, *, save: bool = True) -> dict:
        process = str(payload.get("process") or "").strip()
        risk = str(payload.get("risk") or "").strip()
        if not risk:
            raise WorkspaceError("RCM risk is required.")
        now = self._updated_now()
        item = {
            "id": str(payload.get("id") or f"RCM-{uuid.uuid4().hex[:6].upper()}"),
            "semantic_id": str(payload.get("semantic_id") or f"rcm:{slugify(process)}:{slugify(risk)}"),
            "created_by": "agent" if payload.get("agent_run_id") else "user",
            "agent_run_id": payload.get("agent_run_id"),
            "process": process,
            "risk": risk,
            "risk_rating": str(payload.get("risk_rating") or "medium").lower(),
            "business_cycle": str(payload.get("business_cycle") or ""),
            "control_attributes": list(payload.get("control_attributes") or []),
            "control": str(payload.get("control") or ""),
            "control_type": str(payload.get("control_type") or ""),
            "control_owner": str(payload.get("control_owner") or ""),
            "criteria": str(payload.get("criteria") or ""),
            "criteria_refs": list(payload.get("criteria_refs") or []),
            "test_refs": _validate_test_refs(self, payload.get("test_refs") or []),
            "execution_rollup": dict(payload.get("execution_rollup") or {}),
            "finding_refs": [str(ref) for ref in (payload.get("finding_refs") or [])],
            "evidence_refs": list(payload.get("evidence_refs") or []),
            "prepared_by": payload.get("prepared_by"),
            "review_status": str(payload.get("review_status") or "draft"),
            "workflow_parent_sha1": str(payload.get("workflow_parent_sha1") or "") or None,
            # Which artifacts this row was drafted against, keyed by parent
            # ref. Deliberately outside the material projection that defines a
            # row's identity: stamping a row must not restamp it.
            "workflow_parents": {
                str(ref): str(value)
                for ref, value in dict(payload.get("workflow_parents") or {}).items()
            },
            "updated": now,
        }
        # The file model's block: a run's draft brings its own; a row an
        # auditor adds is theirs.
        if payload.get("provenance"):
            item["provenance"] = dict(payload["provenance"])
        elif not payload.get("agent_run_id"):
            item["provenance"] = artifact_provenance.authored_by_person(
                user_id=_editor_id()
            )
        if item["risk_rating"] not in ("low", "medium", "high", "critical"):
            raise WorkspaceError("Risk rating must be low, medium, high, or critical.")
        matrix = str(payload.get("file_id") or "").strip()
        if matrix and matrix != "default":
            if not any(record.get("id") == matrix for record in self.rcm_files):
                raise WorkspaceError(f"Risk and control matrix '{matrix}' was not found.")
            item["file_id"] = matrix
        if any(row.get("id") == item["id"] for row in self.rcm):
            raise WorkspaceError(f"RCM row '{item['id']}' already exists.")
        item = _normalize_rcm_row(item, now=now)
        if not payload.get("agent_run_id"):
            # An auditor adding a risk back is the decision that un-retires it,
            # in the matrix it is added to.
            self.lift_rcm_retirements({item["semantic_id"]}, _rcm_matrix(item))
        self.rcm.append(item)
        if save:
            self.save()
        return item

    def update_rcm(
        self,
        item_id: str,
        changes: dict,
        *,
        agent: bool = False,
        run_id: str | None = None,
    ) -> dict:
        item = self._planning_record(self.rcm, item_id, "RCM row")
        allowed = {
            "process", "risk", "risk_rating", "business_cycle", "control_attributes",
            "attributes_status", "attributes_error",
            "control", "control_type",
            "control_owner", "criteria", "criteria_refs", "test_refs",
            "evidence_refs", "prepared_by", "review_status",
            "workflow_parent_sha1", "workflow_parents", "provenance",
        }
        if set(changes) - allowed or (
            {"workflow_parent_sha1", "workflow_parents", "provenance"} & set(changes)
            and not agent
        ):
            raise WorkspaceError("Unknown RCM field.")
        # Sign-off says who has read the row, not what it asserts, so marking a
        # row reviewed is not an edit of it.
        if not agent and set(changes) - {"review_status", "prepared_by"}:
            edited = artifact_provenance.edited_by_person(item, user_id=_editor_id())
        elif (
            agent
            and run_id
            and "provenance" not in changes
            and set(changes) - {"review_status", "prepared_by", "workflow_parent_sha1", "workflow_parents"}
        ):
            edited = artifact_provenance.edited_by_run(item, run_id=run_id)
        else:
            edited = None
        if "risk_rating" in changes and changes["risk_rating"] not in ("low", "medium", "high", "critical"):
            raise WorkspaceError("Risk rating must be low, medium, high, or critical.")
        if "test_refs" in changes:
            changes = {**changes, "test_refs": _validate_test_refs(self, changes["test_refs"])}
        if "review_status" in changes and changes["review_status"] not in REVIEW_STATUSES:
            raise WorkspaceError("Unknown RCM review status.")
        if "control_attributes" in changes or "business_cycle" in changes:
            candidate = _normalize_rcm_row(
                {**item, **changes}, now=self._updated_now()
            )
            changes = {
                **changes,
                "control_attributes": candidate["control_attributes"],
                "business_cycle": candidate["business_cycle"],
                "attributes_status": candidate["attributes_status"],
                "attributes_error": candidate["attributes_error"],
            }
        from .evidence import normalize_many
        was_reviewed = item.get("review_status") == "reviewed"
        for key, value in changes.items():
            if key in ("test_refs", "criteria_refs"):
                item[key] = [str(ref) for ref in (value or [])]
            elif key == "control_attributes":
                item[key] = [dict(attribute) for attribute in value]
            elif key == "evidence_refs":
                item[key] = normalize_many(value or [], require_hash=True)
            elif key == "prepared_by":
                item[key] = str(value).strip() if value not in (None, "") else None
            elif key == "workflow_parents":
                item[key] = {
                    str(ref): str(parent)
                    for ref, parent in dict(value or {}).items()
                }
            elif key == "provenance":
                item[key] = dict(value or {})
            else:
                item[key] = str(value or "")
        if "review_status" in changes:
            _record_review(item, was_reviewed=was_reviewed, agent=agent, now=self._updated_now())
        if edited is not None:
            item["provenance"] = edited
        elif "workflow_parents" in changes and "provenance" not in changes:
            synced = artifact_provenance.with_parents(item, item["workflow_parents"])
            if synced is not None:
                item["provenance"] = synced
        if not agent:
            _user_touch(item)
        item["updated"] = self._updated_now()
        self.save()
        return item

    def export_rcm_rows(self) -> list[dict]:
        """Flatten RCM rows to the plain content columns a reimport accepts."""
        return [
            {
                "id": row["id"],
                **{
                    field: (
                        json.dumps(row.get(field) or [], sort_keys=True)
                        if field == "control_attributes"
                        else row.get(field, "")
                    )
                    for field in RCM_IMPORT_FIELDS
                },
            }
            for row in self.rcm
        ]

    def import_rcm(self, rows: list[dict]) -> dict:
        """Update RCM row content from a reuploaded export.

        Rows are matched by ``id``; only the plain content fields are
        accepted. No row is added or removed — an id absent from the
        workspace is reported as unmatched rather than inserted, and any
        existing row missing from the file is left untouched.
        """
        by_id = {row["id"]: row for row in self.rcm}
        planned: list[tuple[dict, dict]] = []
        unmatched: list[str] = []
        for raw in rows:
            row_id = str(raw.get("id") or "").strip()
            if not row_id:
                continue
            item = by_id.get(row_id)
            if item is None:
                unmatched.append(row_id)
                continue
            changes: dict = {}
            for field in RCM_IMPORT_FIELDS:
                if field not in raw:
                    continue
                value = raw[field]
                if field == "risk_rating":
                    value = str(value or "medium").lower()
                    if value not in ("low", "medium", "high", "critical"):
                        raise WorkspaceError(
                            f"Row {row_id}: risk rating must be low, medium, high, or critical."
                        )
                elif field == "review_status":
                    value = str(value or "draft").lower()
                    if value not in REVIEW_STATUSES:
                        raise WorkspaceError(f"Row {row_id}: unknown review status '{value}'.")
                elif field == "prepared_by":
                    value = str(value).strip() if value not in (None, "") else None
                elif field == "control_attributes":
                    try:
                        parsed = json.loads(str(value or "[]"))
                    except json.JSONDecodeError as error:
                        raise WorkspaceError(
                            f"Row {row_id}: control_attributes must be valid JSON."
                        ) from error
                    from . import cycle_vouching
                    try:
                        value = cycle_vouching.validate_control_attributes(parsed)
                    except cycle_vouching.CycleSchemaError as error:
                        raise WorkspaceError(f"Row {row_id}: {error}") from error
                else:
                    value = str(value) if value is not None else ""
                changes[field] = value
            if "control_attributes" in changes or "business_cycle" in changes:
                try:
                    normalized = _normalize_rcm_row(
                        {**item, **changes}, now=self._updated_now()
                    )
                except WorkspaceError as error:
                    raise WorkspaceError(f"Row {row_id}: {error}") from error
                changes["control_attributes"] = normalized["control_attributes"]
                changes["business_cycle"] = normalized["business_cycle"]
                changes["attributes_status"] = normalized["attributes_status"]
                changes["attributes_error"] = normalized["attributes_error"]
            planned.append((item, changes))

        now = self._updated_now()
        changed = 0
        for item, changes in planned:
            if any(item.get(field) != value for field, value in changes.items()):
                item.update(changes)
                _user_touch(item)
                item["updated"] = now
                changed += 1
        if changed:
            self.save()
        return {"updated": changed, "matched": len(planned), "unmatched": unmatched}

    def remove_rcm(
        self,
        item_id: str,
        *,
        reason: str = "",
        run_id: str | None = None,
        merged_into: str | None = None,
    ) -> None:
        """Delete one RCM row, unlinking — never deleting — the tests it linked.

        A test is a durable artifact in its own right, so losing its row leaves
        it as an unlinked test rather than destroying the work.

        The removal is also recorded as a retirement. A row someone deleted is a
        decision about the matrix, and without a record of it the next redraft
        from the memorandum proposes the same risk again and quietly undoes it.
        """
        from . import doc_tests

        item = self._planning_record(self.rcm, item_id, "RCM row")
        self._record_rcm_retirement(
            item, reason=reason, run_id=run_id, merged_into=merged_into
        )
        self.rcm.remove(item)
        for procedure in self.work_program:
            procedure["rcm_refs"] = [ref for ref in procedure.get("rcm_refs", []) if ref != item_id]
        for test in self.data_tests:
            if test.get("rcm_id") == item_id:
                test["rcm_id"] = None
        doc_tests.unlink_rcm(self, item_id)
        # Findings keep their references on purpose. A finding is the record of
        # what a control showed, and a row regenerated under a new id does not
        # change what was found; stripping the ref here is what left every
        # agent-drafted finding in a regenerated engagement with an empty
        # ``rcm_refs`` and no process to sit under. The dangling ref surfaces as
        # an ``evidence_warnings`` entry and a support issue instead, and the
        # ``rcm_semantic_refs`` beside it still name the process.
        self.save()

    def merge_rcm(
        self,
        item_id: str,
        into_id: str,
        *,
        reason: str = "",
        run_id: str | None = None,
    ) -> dict:
        """Fold one RCM row into another and retire it.

        What the merged row carried moves to the row it was folded into: its
        tests are relinked rather than left unlinked, and every finding that
        cited it also cites the survivor. Findings keep the old reference too —
        the same rule :meth:`remove_rcm` follows — because what a control showed
        does not change when the matrix is reorganised around it.
        """
        from . import doc_tests

        from . import criteria

        if item_id == into_id:
            raise WorkspaceError("An RCM row cannot be merged into itself.")
        merged = self._planning_record(self.rcm, item_id, "RCM row")
        survivor = self._planning_record(self.rcm, into_id, "RCM row")
        survivor["test_refs"] = list(
            dict.fromkeys(
                [*(survivor.get("test_refs") or []), *(merged.get("test_refs") or [])]
            )
        )
        for test in self.data_tests:
            if test.get("rcm_id") == item_id:
                test["rcm_id"] = into_id
        doc_tests.relink_rcm(self, item_id, into_id)
        for procedure in self.work_program:
            refs = procedure.get("rcm_refs") or []
            if item_id in refs:
                procedure["rcm_refs"] = list(
                    dict.fromkeys(into_id if ref == item_id else ref for ref in refs)
                )
        for finding in self.findings:
            refs = [str(ref) for ref in finding.get("rcm_refs") or []]
            if item_id in refs and into_id not in refs:
                finding["rcm_refs"] = [*refs, into_id]
                criteria.sync_finding_refs(finding)
        self.remove_rcm(item_id, reason=reason, run_id=run_id, merged_into=into_id)
        return survivor

    def record_rcm_considered(self, rows: list[dict], *, run_id: str | None) -> None:
        """Replace the list of risks the matrix's last draft did not carry.

        Read before it is written: the save writes an artifact object only once
        it has been hydrated, and an assignment alone never hydrates it.
        """
        previous = self.rcm_considered or {}
        self.rcm_considered = {
            **({"previous_run_id": previous.get("run_id")} if previous.get("run_id") else {}),
            "rows": [dict(item) for item in rows],
            "run_id": run_id,
            "updated": self._updated_now(),
        }

    def retired_rcm_rows(self, matrix: str | None = None) -> list[dict]:
        """Every RCM row removed from a matrix, oldest first; one matrix's
        where one is named (framework 4f). An entry records its matrix as
        ``file_id`` the way a row does, absent for the default."""
        return [
            dict(entry)
            for entry in (self.rcm_retired or {}).get("rows") or []
            if isinstance(entry, dict)
            and (matrix is None or _rcm_matrix(entry) == (str(matrix or "").strip() or "default"))
        ]

    def lift_rcm_retirements(
        self, semantic_ids: list[str] | set[str], matrix: str | None = None
    ) -> list[dict]:
        """Forget the retirements of these risks, so they may be drafted again.

        Only a person's request lifts one: an auditor adding the row back, or a
        revision they asked for. Regeneration never does. Within one matrix
        where one is named: a risk retired from one matrix is not another's.
        """
        wanted = {str(value) for value in semantic_ids if str(value or "").strip()}
        if not wanted:
            return []
        named = None if matrix is None else (str(matrix or "").strip() or "default")
        kept, lifted = [], []
        for entry in self.retired_rcm_rows():
            (
                lifted
                if str(entry.get("semantic_id") or "") in wanted
                and (named is None or _rcm_matrix(entry) == named)
                else kept
            ).append(entry)
        if lifted:
            self.rcm_retired = {**(self.rcm_retired or {}), "rows": kept}
        return lifted

    def _record_rcm_retirement(
        self,
        item: dict,
        *,
        reason: str,
        run_id: str | None,
        merged_into: str | None,
    ) -> None:
        semantic_id = str(
            item.get("semantic_id")
            or f"rcm:{slugify(str(item.get('process') or ''))}:{slugify(str(item.get('risk') or ''))}"
        )
        matrix = _rcm_matrix(item)
        rows = [
            entry
            for entry in self.retired_rcm_rows()
            if str(entry.get("semantic_id") or "") != semantic_id or _rcm_matrix(entry) != matrix
        ]
        rows.append(
            {
                **({"file_id": matrix} if matrix != "default" else {}),
                "rcm_id": str(item.get("id") or ""),
                "semantic_id": semantic_id,
                "process": str(item.get("process") or ""),
                "risk": str(item.get("risk") or ""),
                "reason": str(reason or "").strip(),
                "merged_into": merged_into,
                "retired_by": "agent" if run_id else "user",
                "run_id": run_id,
                "retired_at": self._updated_now(),
            }
        )
        self.rcm_retired = {**(self.rcm_retired or {}), "rows": rows}

    def add_procedure(self, payload: dict) -> dict:
        from .evidence import normalize_many
        objective = str(payload.get("objective") or "").strip()
        if not objective:
            raise WorkspaceError("Procedure objective is required.")
        item = {
            "id": str(payload.get("id") or f"PROC-{uuid.uuid4().hex[:6].upper()}"),
            "semantic_id": str(payload.get("semantic_id") or f"procedure:{slugify(objective)}"),
            "created_by": "agent" if payload.get("agent_run_id") else "user",
            "agent_run_id": payload.get("agent_run_id"),
            "rcm_refs": [str(ref) for ref in (payload.get("rcm_refs") or [])],
            "objective": objective,
            "criteria": str(payload.get("criteria") or ""),
            "steps": [str(step) for step in (payload.get("steps") or []) if str(step).strip()],
            "method": str(payload.get("method") or ""),
            "expected_evidence": str(payload.get("expected_evidence") or ""),
            "test_refs": _validate_test_refs(self, payload.get("test_refs") or []),
            "evidence_refs": normalize_many(payload.get("evidence_refs") or [], require_hash=True),
            "methodology_refs": list(payload.get("methodology_refs") or []),
            "result_summary": str(payload.get("result_summary") or ""),
            "conclusion": str(payload.get("conclusion") or ""),
            "scope_limitations": str(payload.get("scope_limitations") or ""),
            "updated": self._updated_now(),
        }
        self.work_program.append(item)
        self.save()
        return item

    def update_procedure(self, item_id: str, changes: dict, *, agent: bool = False) -> dict:
        from .evidence import normalize_many
        item = self._planning_record(self.work_program, item_id, "Procedure")
        allowed = {"rcm_refs", "objective", "criteria", "steps", "method", "expected_evidence", "test_refs", "evidence_refs", "methodology_refs", "result_summary", "conclusion", "scope_limitations"}
        if set(changes) - allowed:
            raise WorkspaceError("Unknown procedure field.")
        if "test_refs" in changes:
            changes = {**changes, "test_refs": _validate_test_refs(self, changes["test_refs"])}
        for key, value in changes.items():
            if key in ("rcm_refs", "steps", "test_refs"):
                item[key] = [str(entry) for entry in (value or [])]
            elif key == "evidence_refs":
                item[key] = normalize_many(value or [], require_hash=True)
            elif key == "methodology_refs":
                item[key] = list(value or [])
            else:
                item[key] = str(value or "")
        if not agent:
            _user_touch(item)
        item["updated"] = self._updated_now()
        self.save()
        return item

    def remove_procedure(self, item_id: str) -> None:
        item = self._planning_record(self.work_program, item_id, "Procedure")
        self.work_program.remove(item)
        for finding in self.findings:
            finding["procedure_refs"] = [
                ref for ref in finding.get("procedure_refs", []) if ref != item_id
            ]
        self.save()

    # ------------------------------------------------------------------ frames
    def get_frame(self, name: str, _seen: frozenset = frozenset()) -> pl.DataFrame:
        if name in _seen:
            raise WorkspaceError(f"Join '{name}' references itself in a cycle.")

        entry = self._table_entry(name)
        if entry is not None:
            return loader.read_table(self.data_dir / entry["file"])

        join = self._join_entry(name)
        if join is None:
            from .analysis_inputs import saved_input, InputWorkspace
            recipe = saved_input(self, name)
            if recipe:
                return InputWorkspace(self, [recipe]).get_frame(name)
            raise WorkspaceError(f"No table named '{name}'.")

        seen = _seen | {name}
        left = self.get_frame(join["left"], seen)
        right = self.get_frame(join["right"], seen)
        if join["how"] == "cross":
            return left.join(
                right,
                how="cross",
                suffix=join_suffix(
                    left.columns, right.columns, (), str(join["right"])
                ),
            )
        return left.join(
            right,
            how=join["how"],
            left_on=join["left_on"],
            right_on=join["right_on"],
            coalesce=True,
            # A join built on a join already carries suffixed columns, so the
            # default suffix can collide a second time. Derived from the two
            # frames, so a join that never collides keeps the names it has.
            suffix=join_suffix(
                left.columns,
                right.columns,
                join["right_on"],
                str(join["right"]),
            ),
        )

    def _table_signature(self, name: str, _seen: frozenset = frozenset()) -> tuple:
        """A hashable fingerprint of a table's content: the source file's
        size and digest for base tables (`loader.file_signature`), or the join
        spec plus both sides' signatures, recursively. Used to key the on-disk
        profile cache and every persisted judgement about a table, so it must
        not move when the workspace does.

        Callers across data_tests/doc_tests/findings/analysis_results each
        re-derive this for overlapping sets of tables, and joins-of-joins
        re-derive shared base tables again on every recursive branch. Cached
        per name for the life of this instance, since a Workspace is rebuilt
        fresh on every load and the underlying files can't change out from
        under it mid-request.
        """
        cached = self._table_signature_cache.get(name)
        if cached is not None:
            return cached
        if name in _seen:
            raise WorkspaceError(f"Join '{name}' references itself in a cycle.")

        entry = self._table_entry(name)
        if entry is not None:
            signature = ("file", loader.file_signature(self.data_dir / entry["file"]))
            self._table_signature_cache[name] = signature
            return signature

        join = self._join_entry(name)
        if join is None:
            from .analysis_inputs import saved_input, InputWorkspace
            recipe = saved_input(self, name)
            if recipe:
                return InputWorkspace(self, [recipe])._table_signature(name)
            raise WorkspaceError(f"No table named '{name}'.")

        seen = _seen | {name}
        signature = (
            "join",
            join["how"],
            tuple(join["left_on"]),
            tuple(join["right_on"]),
            self._table_signature(join["left"], seen),
            self._table_signature(join["right"], seen),
        )
        self._table_signature_cache[name] = signature
        return signature

    def content_signature(self, name: str) -> tuple:
        """Public fingerprint of a frame's content, for callers caching beside it.

        Anything derived from a frame and stored outside the manifest — a
        profile, a diagnosis about a pair of tables — needs to know when the
        frame it was derived from stopped being the same frame.
        """
        return self._table_signature(name)

    # ---------------------------------------------------------------- profile
    def _cache_dir(self) -> Path:
        return self.data_dir / loader.CACHE_DIRNAME

    def _profile_cache_path(self, name: str, sig: tuple) -> Path:
        # The profiler's schema version is part of the key: the signature covers
        # the table's *content*, so on its own it would keep serving a profile
        # written in an older payload shape long after the shape changed.
        digest = hashlib.sha1(
            repr((profiler.SCHEMA_VERSION, sig)).encode()
        ).hexdigest()[:16]
        return self._cache_dir() / f"{name}.{digest}.profile.json"

    def _clear_profile_cache(self, name: str) -> None:
        cache_dir = self._cache_dir()
        if not cache_dir.exists():
            return
        for stale in cache_dir.glob(f"{name}.*.profile.json"):
            stale.unlink(missing_ok=True)

    def get_profile(self, name: str) -> dict:
        """Column/dataset profile for a table, cached on disk by content
        signature — profiling a large frame is expensive and the result
        never changes until the underlying file (or join input) does."""
        sig = self._table_signature(name)
        cache_file = self._profile_cache_path(name, sig)
        if cache_file.exists():
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass

        profile = profiler.profile_table(self.get_frame(name))
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            # Written through the temp-file + rename path because capabilities
            # that fan their units out resolve context concurrently, and two
            # threads profiling the same table would otherwise be free to
            # interleave writes to this one path.
            write_json_atomic(cache_file, profile)
            for stale in cache_file.parent.glob(f"{name}.*.profile.json"):
                if stale != cache_file:
                    stale.unlink(missing_ok=True)
        except OSError:
            pass  # best-effort: an unwritable cache dir shouldn't break profiling
        return profile

    # ----------------------------------------------------------------- summary
    def identity(self) -> dict:
        """Who and what this workspace is, without reading any table."""
        return {
            "id": self.id,
            "kind": self.kind,
            "revision": self.revision,
            "name": self.name,
            "description": self.description,
            "created": self.created,
            "modified": self.last_modified,
        }

    def summary(self) -> dict:
        tables = []
        for entry in self.tables:
            info = {"name": entry["name"], "kind": "file", "source": entry.get("source", entry["file"])}
            try:
                frame = self.get_frame(entry["name"])
                info.update(rows=frame.height, columns=frame.width, error=None)
            except Exception as error:
                info.update(rows=None, columns=None, error=str(error))
            tables.append(info)
        for join in self.joins:
            info = {
                "name": join["name"],
                "kind": "join",
                "source": f"{join['left']} {join['how']} join {join['right']}",
                "join": join,
            }
            try:
                frame = self.get_frame(join["name"])
                info.update(rows=frame.height, columns=frame.width, error=None)
            except Exception as error:
                info.update(rows=None, columns=None, error=str(error))
            tables.append(info)
        return {
            "id": self.id,
            "kind": self.kind,
            "revision": self.revision,
            "name": self.name,
            "description": self.description,
            "created": self.created,
            "modified": self.last_modified,
            "tables": tables,
            "document_count": len(self.documents),
            "finding_count": len(self.findings),
        }


# -------------------------------------------------------------------- registry
#
# ``open_workspace`` is the single authorized path from a workspace reference to
# a filesystem root.  No other module may join a path under the data root; the
# architecture test in ``test_tenancy.py`` enforces that.
#
# The ``actor``-less forms below are the request-boundary convenience: they use
# the ambient principal, which in single-user mode is the local account.  They
# are what let 200 endpoints and the existing suite keep their signatures while
# the tenancy seam lands.  Phase 3 gives routes an explicit ``Principal``
# dependency, after which these become the offline/CLI forms.


def _actor(actor=None):
    from .auth import current_principal

    return actor or current_principal()


def normalize_workspace_kind(kind: str | None) -> str:
    value = str(kind or DEFAULT_WORKSPACE_KIND).strip() or DEFAULT_WORKSPACE_KIND
    if value not in WORKSPACE_KINDS:
        raise WorkspaceError(
            f"Unknown workspace kind '{value}'. Expected one of: {', '.join(WORKSPACE_KINDS)}."
        )
    return value


def open_workspace(
    actor, workspace_ref: str, *, expected_kind: str | None = None
) -> Workspace:
    """Resolve a reference to a workspace this actor is allowed to open.

    A reference the actor may not open — or one whose ``kind`` does not match
    ``expected_kind`` — is reported as missing rather than forbidden, so
    identifiers are not enumerable across tenants or workspace kinds.
    """
    from .registry import accessible, resolve_ref, workspace_root

    row = resolve_ref(actor.user_id, workspace_ref)
    if row is None or not accessible(actor, row):
        raise WorkspaceError(f"Workspace '{workspace_ref}' not found.")
    root = workspace_root(row["owner_id"], row["dir_name"])
    if not workspace_manifest.exists(root):
        raise WorkspaceError(f"Workspace '{workspace_ref}' not found.")
    from .workspace_transactions import recover_linked_writes

    recover_linked_writes(root)
    ws = Workspace(root)
    if expected_kind is not None and ws.kind != expected_kind:
        raise WorkspaceError(f"Workspace '{workspace_ref}' not found.")
    if ws.kind == DEFAULT_WORKSPACE_KIND and not ws.status_store and stage_status.ENABLED:
        # The flag is adopted on disk after the kind is known; the instance
        # handed back must carry it too, or the first open reads as unflagged.
        _adopt_status_store(root)
        ws = Workspace(root)
    if ws.status_store:
        # Once per workspace per process: a status file left by an older build
        # moves into the database the first time the workspace is reached.
        stage_status.adopt_legacy(root)
    return ws


def _adopt_status_store(root: Path) -> None:
    """Give a workspace that predates the stored stage status its flag.

    Without it the record re-runs every capability's readiness on each
    uncached read — 1.3 seconds on the procurement engagement, most of it
    building join routes for the analysis row. With it, that sweep is stored
    and refreshed in the background after writes; see `stage_status`.

    Written the way `_migrate_artifacts` upgrades a manifest on open: under the
    workspace's write lock and without advancing the revision. The flag
    changes how status is computed, not what the engagement holds, so an
    open tab's ETag must not go stale because somebody else opened it.
    """
    if not stage_status.ENABLED:
        return

    def unflagged() -> bool:
        try:
            definition = workspace_manifest.read(root)
        except (sqlite3.Error, ValueError):
            return False
        return not definition.get(stage_status.FLAG)

    if not unflagged():
        return
    with workspace_write_lock(root):
        # Another opener may have adopted it while we waited.
        if unflagged():
            workspace_manifest.update(root, **{stage_status.FLAG: True})


def list_workspaces(actor=None, *, kind: str | None = None) -> list[dict]:
    from .registry import list_visible, workspace_root

    kind_filter = normalize_workspace_kind(kind) if kind is not None else None
    items = []
    for row in list_visible(_actor(actor).user_id, kind=kind_filter):
        try:
            ws = Workspace(workspace_root(row["owner_id"], row["dir_name"]))
        except Exception:
            # A registered folder that has gone missing or unreadable must not
            # take down the whole listing.
            continue
        if kind_filter is not None and ws.kind != kind_filter:
            continue
        if ws.status_store:
            stage_status.adopt_legacy(ws.root)
        if ws.kind == AUDIT_PLAN_WORKSPACE_KIND:
            items.append(
                {
                    "id": ws.id,
                    "kind": ws.kind,
                    "name": ws.name,
                    "description": ws.description,
                    "created": ws.created,
                    "modified": ws.last_modified,
                    "revision": ws.revision,
                    "table_count": 0,
                    "progress": None,
                    "plan_summary": _listed_plan_summary(ws),
                }
            )
            continue
        items.append(
            {
                "id": ws.id,
                "kind": ws.kind,
                "name": ws.name,
                "description": ws.description,
                "created": ws.created,
                "modified": ws.last_modified,
                "revision": ws.revision,
                **_listed_brief(ws),
                "table_count": len(ws.tables) + len(ws.joins),
                # Where the engagement stands, for the index card's phase
                # strip. Same rule as the folder above: a workspace whose
                # status cannot be derived still lists, without one.
                "progress": _listed_progress(ws),
                "overview_progress": _listed_overview_progress(ws),
            }
        )
    return items


def _listed_brief(workspace: "Workspace") -> dict:
    """The engagement's entity and period, as the brief recorded them."""
    try:
        context = workspace.planning.get("context") or {}
    except Exception:
        context = {}
    return {
        "entity": str(context.get("entity") or ""),
        "period": str(context.get("period") or ""),
    }


def _listed_plan_summary(workspace: "Workspace") -> dict | None:
    try:
        from .audit_plan import store as plan_store

        return plan_store.workspace_card_summary(workspace)
    except Exception:
        return None


def _listed_progress(workspace: "Workspace") -> dict | None:
    from . import engagement_progress

    try:
        return engagement_progress.progress(workspace)
    except Exception:
        return None


def _listed_overview_progress(workspace: "Workspace") -> dict | None:
    from . import engagement_overview

    try:
        return engagement_overview.card_progress(workspace)
    except Exception:
        return None


def load_workspace(
    workspace_id: str, actor=None, *, expected_kind: str | None = None
) -> Workspace:
    return open_workspace(_actor(actor), workspace_id, expected_kind=expected_kind)


def workspace_root_of(workspace_id: str, actor=None) -> Path:
    """The root a reference resolves to for ``actor``, without loading it.

    The same resolution and access check as :func:`open_workspace`, minus the
    artifact hydration: for middleware that needs to know where a workspace is
    and nothing else.
    """
    from .registry import accessible, resolve_ref, workspace_root

    row = resolve_ref(_actor(actor).user_id, workspace_id)
    if row is None or not accessible(_actor(actor), row):
        raise WorkspaceError(f"Workspace '{workspace_id}' not found.")
    return workspace_root(row["owner_id"], row["dir_name"])


def read_revision(workspace_id: str, actor=None) -> int:
    """The stored revision, without hydrating the workspace's artifacts.

    Constructing a ``Workspace`` globs and parses every artifact collection
    under the root — hundreds of files — which the revision contract in
    ``main`` does not need: it compares an integer and stamps an ETag.  Reading
    the definition alone keeps that middleware off the artifact-hydration path,
    which it was otherwise paying for twice on every workspace request.

    Recovery is deliberately not run here.  ``recover_linked_writes`` resolves
    interrupted artifact writes but never rewrites the manifest, so the
    revision it would leave behind is the one already on disk; the route's own
    ``load_workspace`` still performs the recovery pass before reading anything.
    """
    root = workspace_root_of(workspace_id, actor)
    try:
        return workspace_manifest.read_revision(root)
    except (sqlite3.Error, ValueError, OSError) as error:
        raise WorkspaceError(f"Workspace '{workspace_id}' not found.") from error


def create_workspace(
    name: str,
    description: str = "",
    actor=None,
    *,
    kind: str = DEFAULT_WORKSPACE_KIND,
) -> Workspace:
    from .registry import new_workspace_uid, register, user_workspaces_dir, workspace_root

    principal = _actor(actor)
    workspace_kind = normalize_workspace_kind(kind)
    name = _require_free_name(principal.user_id, name)
    user_workspaces_dir(principal.user_id).mkdir(parents=True, exist_ok=True)
    dir_name = _free_dir_name(principal.user_id, slugify(name))
    root = workspace_root(principal.user_id, dir_name)
    _clear_leftover(root)
    uid = new_workspace_uid()
    if workspace_kind == AUDIT_PLAN_WORKSPACE_KIND:
        (root / "Plan").mkdir(parents=True)
    else:
        (root / "Data").mkdir(parents=True)
    workspace_manifest.create(
        root,
        {
            "schema_version": SCHEMA_VERSION,
            "revision": 0,
            "id": uid,
            "uid": uid,
            "owner_id": principal.user_id,
            "kind": workspace_kind,
            "name": name,
            "description": str(description).strip(),
            "created": date.today().isoformat(),
            "modified": _utc_now_seconds(),
            "tables": [],
            "joins": [],
            **(
                {stage_status.FLAG: True}
                if stage_status.ENABLED and workspace_kind == DEFAULT_WORKSPACE_KIND
                else {}
            ),
        },
    )
    register(principal.user_id, uid, dir_name, name=name, kind=workspace_kind)
    return Workspace(root)


def _require_free_name(owner_id: str, name: str, *, except_uid: str | None = None) -> str:
    """The name, stripped, if no other live workspace of this owner uses it.

    Names compare without case: two engagements a person can only tell apart
    by capitalisation are one too many. Trashed workspaces do not count, so a
    deleted name can be reused at once.
    """
    from .registry import list_for_owner

    name = str(name or "").strip()
    if not name:
        raise WorkspaceError("Workspace name is required.")
    if len(name) > 200:
        raise WorkspaceError("Workspace name is too long (200 characters at most).")
    wanted = name.casefold()
    for row in list_for_owner(owner_id):
        if row["uid"] != except_uid and str(row["name"] or "").strip().casefold() == wanted:
            raise WorkspaceError(f"A workspace named '{name}' already exists.")
    return name


def _free_dir_name(owner_id: str, base: str) -> str:
    """A folder name for a new workspace that no registration, trashed ones
    included, holds and no manifest occupies: ``base``, else ``base-2``, ...

    A folder holding no manifest is not counted: it is the remains of a
    delete that could not finish, and :func:`_clear_leftover` takes it.
    """
    from .registry import dir_name_taken, workspace_root

    base = (base or "workspace")[:56].strip("-") or "workspace"
    candidate, suffix = base, 2
    while dir_name_taken(owner_id, candidate) or workspace_manifest.exists(
        workspace_root(owner_id, candidate)
    ):
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _clear_leftover(root: Path) -> None:
    if not root.exists():
        return
    # No manifest means no workspace: the remains of an earlier delete that
    # could not finish.  Clear them rather than blocking the name forever.
    from . import telemetry_db

    telemetry_db.close_workspace(root)
    _remove_tree(root)


#: Brief fields the engagement's details can set, kept in planning context.
DETAIL_BRIEF_FIELDS = ("entity", "period")


def update_workspace_details(workspace_id: str, changes: dict, actor=None) -> Workspace:
    """Rename a workspace, or change its description, entity or period.

    The name is held twice — in the manifest and in the registry the listing
    reads — and both change here. The folder keeps its name: links carry the
    uid, never the folder. Entity and period are planning context, as the
    brief recorded them, and only an engagement has them.
    """
    from .registry import rename

    if not isinstance(changes, dict):
        raise WorkspaceError("Workspace details must be an object.")
    allowed = {"name", "description", *DETAIL_BRIEF_FIELDS}
    unknown = set(changes) - allowed
    if unknown:
        raise WorkspaceError(f"Unknown workspace field: {sorted(unknown)[0]}.")
    ws = open_workspace(_actor(actor), workspace_id)
    renamed = False
    if "name" in changes:
        name = _require_free_name(ws.owner_id, changes["name"], except_uid=ws.uid)
        renamed = name != ws.name
        ws.name = name
    if "description" in changes:
        ws.description = str(changes.get("description") or "").strip()
    context_changes: dict[str, str] = {}
    if ws.kind == DEFAULT_WORKSPACE_KIND:
        context = ws.planning.get("context") or {}
        for field in DETAIL_BRIEF_FIELDS:
            if field in changes:
                value = str(changes.get(field) or "").strip()
                if value != str(context.get(field) or ""):
                    context_changes[field] = value
    # One save, so a request carrying If-Match commits exactly one revision.
    if context_changes:
        ws.update_planning({"context": context_changes})
    else:
        ws.save()
    if renamed:
        rename(ws.uid, ws.name)
    return ws


#: Top-level folders and files a duplicate leaves behind: the source's history
#: (agent runs, chats, telemetry, restore points), work in flight (staged
#: imports, write journals), none of which describes the engagement's content.
DUPLICATE_EXCLUDED = frozenset({
    "AgentRuns", "AssistantChats", ".Checkpoints", ".Transactions", "Imports",
    "telemetry.db", "telemetry.db-shm", "telemetry.db-wal", "telemetry.db-journal",
})


def _duplicate_ignore(source_root: Path):
    top = str(source_root)

    def ignore(directory: str, names: list[str]) -> set[str]:
        if directory != top:
            return set()
        return {
            name for name in names
            if name in DUPLICATE_EXCLUDED or workspace_manifest.is_manifest_file(name)
        }

    return ignore


def duplicate_workspace(workspace_id: str, name: str, actor=None) -> Workspace:
    """Copy a workspace under a new identity, owned by the actor.

    Everything that is the engagement comes along — data, documents, planning,
    the matrices, tests and their results, findings, the report, files and
    skills. Its history does not (see :data:`DUPLICATE_EXCLUDED`), and derived
    state is recomputed against the copy. The copy is taken under the
    source's write lock, so no commit lands halfway through it.
    """
    from .registry import new_workspace_uid, register, user_workspaces_dir, workspace_root

    principal = _actor(actor)
    source = open_workspace(principal, workspace_id)
    name = _require_free_name(principal.user_id, name)
    user_workspaces_dir(principal.user_id).mkdir(parents=True, exist_ok=True)
    dir_name = _free_dir_name(principal.user_id, slugify(name))
    root = workspace_root(principal.user_id, dir_name)
    _clear_leftover(root)
    uid = new_workspace_uid()
    try:
        with workspace_write_lock(source.root):
            shutil.copytree(source.root, root, ignore=_duplicate_ignore(source.root))
            workspace_manifest.copy_to(
                source.root,
                root,
                id=uid,
                uid=uid,
                owner_id=principal.user_id,
                legacy_slug=None,
                trashed_at=None,
                name=name,
                created=date.today().isoformat(),
                modified=_utc_now_seconds(),
                revision=0,
            )
    except Exception as error:
        shutil.rmtree(root, ignore_errors=True)
        if isinstance(error, WorkspaceError):
            raise
        raise WorkspaceError(f"Could not duplicate workspace: {error}") from error
    register(principal.user_id, uid, dir_name, name=name, kind=source.kind)
    return Workspace(root)


def trash_workspace(workspace_id: str, actor=None) -> None:
    """Move a workspace to the trash: unlisted and unopenable, folder kept.

    A plan line linked to an engagement is released now, as a delete would
    release it, so the plan never points at something nobody can open;
    restoring does not re-link it.
    """
    from .registry import trash

    principal = _actor(actor)
    ws = open_workspace(principal, workspace_id)
    _release_plan_link(ws, principal)
    when = _utc_now_seconds()
    workspace_manifest.update(ws.root, trashed_at=when)
    trash(ws.uid, when)


def _trashed_row(workspace_id: str, actor=None) -> dict:
    from .registry import find_trashed

    principal = _actor(actor)
    row = find_trashed(str(workspace_id or ""))
    if row is None or row["owner_id"] != principal.user_id:
        raise WorkspaceError(f"Workspace '{workspace_id}' is not in the trash.")
    return row


def list_trashed_workspaces(actor=None) -> list[dict]:
    from .registry import list_trashed, workspace_root

    items = []
    for row in list_trashed(_actor(actor).user_id):
        description = ""
        created = ""
        try:
            definition = workspace_manifest.read(workspace_root(row["owner_id"], row["dir_name"]))
            description = str(definition.get("description") or "")
            created = str(definition.get("created") or "")
        except Exception:
            pass
        items.append({
            "id": row["uid"],
            "kind": row["kind"],
            "name": row["name"],
            "description": description,
            "created": created,
            "deleted_at": row["deleted_at"],
        })
    return items


def restore_workspace(workspace_id: str, actor=None) -> Workspace:
    from .registry import restore, unregister, workspace_root

    row = _trashed_row(workspace_id, actor)
    root = workspace_root(row["owner_id"], row["dir_name"])
    if not workspace_manifest.exists(root):
        # The folder went while it sat in the trash: nothing to restore.
        unregister(row["uid"])
        raise WorkspaceError("This workspace's folder is gone; it cannot be restored.")
    workspace_manifest.update(root, trashed_at=None)
    restore(row["uid"])
    return Workspace(root)


def purge_workspace(workspace_id: str, actor=None) -> None:
    """Delete a trashed workspace for good."""
    from .registry import unregister, workspace_root

    row = _trashed_row(workspace_id, actor)
    root = workspace_root(row["owner_id"], row["dir_name"])
    if workspace_manifest.exists(root):
        _destroy(Workspace(root))
    else:
        shutil.rmtree(root, ignore_errors=True)
        unregister(row["uid"])


def delete_workspace(workspace_id: str, actor=None) -> None:
    """Delete a live workspace for good, without passing through the trash."""
    principal = _actor(actor)
    ws = open_workspace(principal, workspace_id)
    _release_plan_link(ws, principal)
    _destroy(ws)


def _release_plan_link(ws: Workspace, principal) -> None:
    if ws.kind != DEFAULT_WORKSPACE_KIND:
        return
    try:
        from .audit_plan import engagements as plan_engagements

        plan_engagements.on_audit_workspace_deleted(ws, actor=principal)
    except Exception:
        pass


def _destroy(ws: Workspace) -> None:
    from .registry import unregister

    from . import telemetry_db

    for entry in ws.tables:
        path = ws.data_dir / entry["file"]
        if path.exists():
            loader.clear_cache(path)
    # Every thread keeps its own connection to telemetry.db; on Windows an open
    # handle makes the file undeletable, which used to leave the folder behind.
    telemetry_db.close_workspace(ws.root)
    # The manifest goes first: a folder without one is not a workspace, so if
    # the rest cannot be removed the workspace is still gone and the leftover
    # is recognisable as one (see ``create_workspace``).
    try:
        workspace_manifest.remove(ws.root)
    except OSError as error:
        raise WorkspaceError(f"Could not delete workspace: {error}") from error
    _remove_tree(ws.root)
    unregister(ws.uid)


def _remove_tree(root: Path) -> None:
    """Remove a folder, retrying briefly (antivirus and indexers hold files open
    for a moment on Windows), and say so if it cannot be removed."""
    for attempt in range(5):
        shutil.rmtree(root, ignore_errors=True)
        if not root.exists():
            return
        time.sleep(0.2 * (attempt + 1))
    raise WorkspaceError(
        f"The workspace was deleted but its folder '{root.name}' could not be "
        "fully removed (a file is in use). Close anything using it and try again."
    )
