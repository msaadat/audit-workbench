"""The engagement record's stage status, stored instead of re-derived per read.

Every row on the record takes its state from its capability's ``readiness()``.
That function answers the scheduler's question — what work is left, unit by
unit — and some of those answers are expensive: the analysis stages resolve
their table scope, and resolving it builds every join route between every pair
of tables. The record only wants the state, and it asked on every open.

A workspace whose manifest carries ``status_store`` keeps that answer in its
database, as the ``stages`` row of ``derived_state``
(``workspace_manifest.read_derived``). The answer is the same ``readiness()``
sweep, with no rule of its own; what changes is when it is computed. Nothing is
compared to decide whether it is current. Writers announce themselves instead:
every write path calls :func:`mark_dirty`, which advances the workspace's status
generation, and a background worker recomputes the sweep and records which
generation it read. The answer is current while the two agree. The index card's
phase states (``engagement_progress``) are stored beside it against the same
generation.

The writers that announce are the ones that can change a workspace: the HTTP
middleware after any state-changing request on a workspace, ``Workspace.save``,
an agent run after each commit and when it ends, and the document indexer. A
writer that does not announce leaves a stored answer looking current when it is
not — which is why the hooks are on those shared paths rather than on
individual artifact writers. Some of them write only sidecars and leave the
revision where it was, which is why the generation, not the revision, is what a
stored answer is checked against.

The answer used to be kept in ``.status/stages.json``. A workspace that still
has that file has its counter carried into the database the first time this
process touches it, and the file removed; the answer is swept again once.

Workspaces created before this module are given the flag the first time they
are opened (``workspaces.open_workspace``), so the sweep they paid on every
read is paid once more and then stored. A workspace never opened since keeps
no flag and is read exactly as it was: the record sweeps on every read.
"""

from __future__ import annotations

import json
import sqlite3
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

#: Manifest key marking a workspace that keeps its status here.
FLAG = "status_store"
#: What a stored sweep covers (``engagement_record._swept``). Part of the row's
#: name, so an answer stored over a different set of capabilities is never read
#: as current: the first read under a new version sweeps again.
SWEEP_VERSION = 2
#: The ``derived_state`` row the sweep is stored under.
NAME = f"stages:v{SWEEP_VERSION}"
#: Rows earlier versions stored, dropped when the current one is written.
_RETIRED_NAMES = ("stages",)
#: Where the sweep was kept before it moved into the database; imported and
#: removed on first touch (:func:`adopt_legacy`).
LEGACY_DIRNAME = ".status"
LEGACY_FILENAME = "stages.json"

#: Whether ``create_workspace`` sets the flag and ``open_workspace`` gives it to
#: a workspace that predates it. Off only in tests that exercise the record
#: without the store.
ENABLED = True

#: Serve a stored answer that is out of date, marked as refreshing, rather than
#: recompute it inside the request. Off, a read of an out-of-date answer waits
#: for the sweep as every read did before this module.
SERVE_STALE = True

#: How long a scheduled refresh waits, so that the burst of writes one import
#: or one run stage makes is read once. A refresh is never pushed back further
#: by later writes, so a steady stream of commits cannot starve it.
DEBOUNCE_SECONDS = 1.0

#: What a missing, deleted or unreadable workspace database raises here.
_UNREADABLE = (OSError, ValueError, sqlite3.Error)


@dataclass(frozen=True)
class Stored:
    """What the store holds: the last sweep, and whether it is still current."""

    stages: dict | None
    current: bool


def _key(root: Path | str) -> str:
    return str(Path(root).resolve())


def _is_workspace(root: Path | str) -> bool:
    from . import workspace_manifest

    return workspace_manifest.exists(root)


def enabled(root: Path | str) -> bool:
    """Whether the workspace at ``root`` keeps a stored status."""
    from . import workspace_manifest

    try:
        definition = workspace_manifest.read(root)
    except _UNREADABLE:
        return False
    return isinstance(definition, dict) and bool(definition.get(FLAG))


_refresh_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_adopted: set[str] = set()
_adopt_guard = threading.Lock()


def _lock(table: dict[str, threading.Lock], root: Path | str) -> threading.Lock:
    with _locks_guard:
        return table.setdefault(_key(root), threading.Lock())


def adopt_legacy(root: Path | str) -> None:
    """Retire a ``.status/stages.json`` left from before the database held it.

    Once per workspace per process. The file's counter is carried over, its
    answer is not (see :data:`SWEEP_VERSION`); then the file and its folder go.
    """
    from . import workspace_manifest

    key = _key(root)
    if key in _adopted:
        return
    with _adopt_guard:
        if key in _adopted:
            return
        legacy = Path(root) / LEGACY_DIRNAME / LEGACY_FILENAME
        if legacy.is_file() and _is_workspace(root):
            try:
                data = json.loads(legacy.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            data = data if isinstance(data, dict) else {}
            # The counter is carried over so the generation never goes back.
            # The answer itself is not: it covers the sweep of version 1, which
            # asked about fewer capabilities than the chat now reads from it.
            try:
                workspace_manifest.advance_generation(
                    root, at_least=int(data.get("generation") or 0)
                )
            except _UNREADABLE:
                return
            legacy.unlink(missing_ok=True)
            try:
                legacy.parent.rmdir()
            except OSError:
                pass
        _adopted.add(key)


def lookup(root: Path | str) -> Stored:
    from . import workspace_manifest

    adopt_legacy(root)
    try:
        stored = workspace_manifest.read_derived(root, NAME)
    except _UNREADABLE:
        return Stored(None, False)
    if not isinstance(stored.payload, dict):
        return Stored(None, False)
    return Stored(stored.payload, stored.current)


def mark_dirty(target, *, refresh: bool = True) -> None:
    """Record that a workspace changed, and schedule a refresh.

    ``target`` is a ``Workspace`` — whose flag is already loaded, so the hot
    callers (every save, every run commit) read nothing — or a root, whose
    manifest is read for it. A no-op for a workspace without the flag, and for
    one that no longer exists: a delete is a state-changing request too.
    """
    from . import workspace_manifest

    # Checked by type, not by attribute: a ``Path`` has a ``root`` of its own.
    if isinstance(target, (str, Path)):
        root, flagged = Path(target), enabled(target)
    else:
        root, flagged = target.root, bool(target.status_store)
    if not flagged:
        return
    adopt_legacy(root)
    try:
        workspace_manifest.advance_generation(root)
    except _UNREADABLE:
        return
    if refresh:
        schedule_refresh(root)


def refresh(root: Path | str, compute: Callable[[], dict] | None = None) -> dict:
    """Sweep readiness now and store it against the generation it read.

    Single-flight per workspace: a caller that arrives while another sweep is
    running waits for it, and returns that sweep if nothing was written since.
    ``compute`` lets the record sweep inside the read scope it already holds;
    without it the workspace is loaded fresh from ``root``.
    """
    from . import workspace_manifest

    with _lock(_refresh_locks, root):
        stored = lookup(root)
        if stored.current and stored.stages is not None:
            return stored.stages
        generation = workspace_manifest.read_generation(root)
        if compute is None:
            from .engagement_record import compute_readiness
            from .workspaces import Workspace

            stages = compute_readiness(Workspace(Path(root)))
        else:
            stages = compute()
        # Stored and served in the one shape, so an answer read back from the
        # database and one computed in this request cannot differ.
        stages = json.loads(json.dumps(stages, default=str))
        if not _is_workspace(root):
            return stages
        try:
            workspace_manifest.write_derived(root, NAME, stages, generation=generation)
            for retired in _RETIRED_NAMES:
                workspace_manifest.delete_derived(root, retired)
            again = workspace_manifest.read_generation(root) != generation
        except _UNREADABLE:
            return stages
    if again:
        schedule_refresh(root)
    return stages


# --------------------------------------------------------------------------- #
# Background refresher: one daemon thread for the process, one queue entry per
# workspace, so two refreshes of the same workspace never run at once.
# --------------------------------------------------------------------------- #
_pending: dict[str, float] = {}
_running: set[str] = set()
_cond = threading.Condition()
_worker: threading.Thread | None = None


def schedule_refresh(root: Path | str) -> None:
    key = _key(root)
    with _cond:
        _pending.setdefault(key, time.monotonic() + DEBOUNCE_SECONDS)
        global _worker
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, name="stage-status-refresher", daemon=True)
            _worker.start()
        _cond.notify_all()


def _next_due() -> str:
    with _cond:
        while True:
            if not _pending:
                _cond.wait()
                continue
            key, due = min(_pending.items(), key=lambda item: item[1])
            remaining = due - time.monotonic()
            if remaining > 0:
                _cond.wait(remaining)
                continue
            del _pending[key]
            _running.add(key)
            return key


def _work() -> None:
    while True:
        key = _next_due()
        try:
            if _is_workspace(key):
                refresh(key)
        except Exception:
            # The answer stays marked out of date, so the next read schedules
            # another attempt; a failure here must not end the thread.
            log.exception("Stage status refresh failed for %s", key)
        finally:
            with _cond:
                _running.discard(key)
                _cond.notify_all()


def wait_idle(timeout: float = 30.0) -> bool:
    """Block until no refresh is pending or running. For tests."""
    with _cond:
        return _cond.wait_for(lambda: not _pending and not _running, timeout)
