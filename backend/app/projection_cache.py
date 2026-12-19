"""Read-only projections kept between requests, keyed by what could change them.

The engagement record and the engagement status are pure functions of the
files under a workspace. Each was recomputed from those files on every request
— the whole readiness sweep, the whole document-test register — and the shell
asks for both when a workspace opens and again after every commit, several
requests at once, each slowing the others under one interpreter lock.

The key is the workspace itself: every file under its root by path, size and
modification time. Every artifact writer goes through ``write_json_atomic``,
which replaces the file rather than rewriting it in place, and a replaced file
carries a new size or time. The manifest is one of those files, so the
revision is in the key without being read. Nothing here has to be told about
a write, which is the property the request-scoped caches this sits above
could not have: they read files outside the manifest and had to die with the
call. This one reads the same files and dies with the first change to any.

Reads are single-flight. Two requests that miss on the same key wait on one
computation rather than each starting their own, which is what turns the
shell's fan-out from three slow answers into one.

**Kept across restarts.** A projection drawn for a workspace is also stored in
its database (``derived_state``, row ``projection:<name>``) beside the
signature it was drawn under, so a restarted process — every ``--reload`` —
reads it back rather than drawing it again. The signature decides currency
exactly as it does in memory, and writing the row moves no signature (the
database is signed by its manifest content). A stored row also carries the
fingerprint of the code that drew it (:func:`code_fingerprint`): the files say
whether the inputs moved, not whether the function over them did, and a
projection drawn before its shape changed was otherwise served after a
restart until something in the workspace happened to be written. Only a value that comes back from
JSON equal to what was drawn is stored: one holding a tuple, a non-string key
or a float NaN would come back different from the one memory serves, so it is
left to memory alone.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import os
import threading
from collections import OrderedDict
from concurrent.futures import Future, wait
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, TypeVar

from . import workspace_manifest
from .workspace_manifest import MANIFEST_DB_FILENAME, content_signature

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .workspaces import Workspace

T = TypeVar("T")

#: Files whose churn says nothing about a projection: the telemetry database
#: and its journal are written on every request, including the one asking.
# ``workspace.sqlite`` itself is signed by what it says rather than by its size
# and mtime (``workspace_manifest.content_signature``): the database also holds
# derived state — the stored stage sweep and phase states, and the status
# generation every write advances — and rewriting those changes no projection.
# Its transient rollback journal and staging files are not signed at all.
_IGNORED_PREFIXES = ("telemetry.db", "workspace.sqlite-", ".workspace.sqlite.")

#: Enough for every open workspace's handful of projections. A payload is a
#: few tens of kilobytes; the bound is against a long-lived process browsing
#: many workspaces, not against size.
MAX_ENTRIES = 64

_entries: "OrderedDict[tuple[str, str], tuple[str, object]]" = OrderedDict()
_entries_lock = threading.Lock()
_inflight: dict[tuple[str, str], threading.Lock] = {}
_scans: dict[str, Future[str]] = {}


def _shared_signature(root: Path | str) -> str:
    """Batch callers waiting behind the walk already running for this root.

    A walk may already have passed a file that changed before a new reader
    arrived. Only join a queued walk, never one that has started. There is
    no time window in which a completed signature can be reused.
    """
    key = str(root)
    with _entries_lock:
        previous = _scans.get(key)
        if previous is not None and not previous.running() and not previous.done():
            queued = previous
        else:
            queued = None
            scan = _scans[key] = Future()
    if queued is not None:
        return queued.result()
    try:
        if previous is not None:
            wait([previous])
        scan.set_running_or_notify_cancel()
        signature = workspace_signature(root)
    except BaseException as error:
        scan.set_exception(error)
        raise
    else:
        scan.set_result(signature)
        return signature
    finally:
        with _entries_lock:
            if _scans.get(key) is scan:
                del _scans[key]


def workspace_signature(root: Path | str) -> str:
    """One hash over every file under ``root``: its path, size and mtime.

    A directory walk with the metadata the listing already carries — on
    Windows ``DirEntry.stat`` costs no further call — so a three-thousand-file
    engagement signs in well under a tenth of a second, against the seconds
    the projections it guards take to draw.
    """
    digest = hashlib.sha1()
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in sorted(entries, key=lambda item: item.name):
                    if entry.name.startswith(_IGNORED_PREFIXES):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        continue
                    if entry.name == MANIFEST_DB_FILENAME:
                        content = content_signature(current)
                        if content is not None:
                            digest.update(f"{entry.path}|manifest|{content}\n".encode("utf-8"))
                            continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        # A file that vanished between the listing and the
                        # stat is a write in progress; its absence signs too.
                        digest.update(f"{entry.path}|gone\n".encode("utf-8"))
                        continue
                    digest.update(
                        f"{entry.path}|{info.st_size}|{info.st_mtime_ns}\n".encode("utf-8")
                    )
        except OSError:
            digest.update(f"{current}|unreadable\n".encode("utf-8"))
    return digest.hexdigest()


#: The ``derived_state`` row a projection is stored under.
_ROW_PREFIX = "projection:"
#: The package whose source a stored projection was drawn by.
_CODE_ROOT = Path(__file__).resolve().parent
_code_fingerprint: str | None = None


def code_fingerprint() -> str:
    """The backend's source as this process loaded it: every module under
    ``app`` by path, size and modification time, taken once per process.

    A process runs the code it imported, so one reading at first use is the
    code every projection it stores was drawn by. Any edit, checkout or
    upgrade — which is what restarts a process — changes it, and every stored
    projection is then drawn again once: the cost of a cold start, never a
    projection of the wrong shape.
    """
    global _code_fingerprint
    if _code_fingerprint is None:
        digest = hashlib.sha1()
        for path in sorted(_CODE_ROOT.rglob("*.py")):
            try:
                info = path.stat()
            except OSError:
                continue
            relative = path.relative_to(_CODE_ROOT).as_posix()
            digest.update(f"{relative}|{info.st_size}|{info.st_mtime_ns}\n".encode("utf-8"))
        _code_fingerprint = digest.hexdigest()
    return _code_fingerprint
_STORE_ERRORS = (OSError, ValueError, TypeError, sqlite3.Error)
#: Every (root, name) this process read a stored projection for or stored
#: one under, so :func:`clear` can forget those too.
_touched: set[tuple[str, str]] = set()


def _stored(root: Path | str, name: str, signature: str) -> tuple[bool, object]:
    """The projection the database holds for ``signature``, if it holds one."""
    if not workspace_manifest.db_path(root).is_file():
        return False, None
    with _entries_lock:
        _touched.add((str(root), name))
    try:
        payload = workspace_manifest.read_derived(root, _ROW_PREFIX + name).payload
    except _STORE_ERRORS:
        return False, None
    if (
        isinstance(payload, dict)
        and payload.get("signature") == signature
        and payload.get("code") == code_fingerprint()
        and "value" in payload
    ):
        return True, payload["value"]
    return False, None


def _store(root: Path | str, name: str, signature: str, value: object) -> None:
    """File ``value`` in the database under ``signature``, if JSON keeps it."""
    if not workspace_manifest.db_path(root).is_file():
        return
    try:
        if json.loads(json.dumps(value)) != value:
            return
        with _entries_lock:
            _touched.add((str(root), name))
        # The generation stamp is not what decides currency here; the
        # signature in the payload is.
        workspace_manifest.write_derived(
            root,
            _ROW_PREFIX + name,
            {"signature": signature, "code": code_fingerprint(), "value": value},
            generation=0,
        )
    except _STORE_ERRORS:
        log.debug("Projection %s not stored for %s", name, root, exc_info=True)


def cached(
    root: Path | str,
    name: str,
    compute: Callable[[], T],
    *,
    also: Iterable[Path | str] = (),
) -> T:
    """``compute()``'s value for the workspace at ``root`` as it stands now.

    ``also`` names folders outside the workspace the projection reads — an
    auditor's reusable skills — signed with it, so a change there misses too.

    Answered from memory while nothing under ``root`` has changed since it was
    computed, else from the database if it stored the value under the same
    signature; computed once, by the first of any concurrent callers, otherwise.
    The value handed back is shared: a caller must treat it as read-only.

    The signature is taken before computing and the value is filed under it.
    A write that lands while the projection is being drawn leaves a value that
    may describe either side of it, filed under a signature the write has
    already invalidated — so the next caller draws again rather than reading
    a projection that might straddle a change.
    """
    key = (str(root), name)
    signature = _shared_signature(root)
    for folder in also:
        signature += ":" + _shared_signature(folder)
    with _entries_lock:
        hit = _entries.get(key)
        if hit is not None and hit[0] == signature:
            _entries.move_to_end(key)
            return hit[1]  # type: ignore[return-value]
        gate = _inflight.setdefault(key, threading.Lock())
    with gate:
        with _entries_lock:
            hit = _entries.get(key)
            if hit is not None and hit[0] == signature:
                _entries.move_to_end(key)
                return hit[1]  # type: ignore[return-value]
        found, value = _stored(root, name, signature)
        if not found:
            value = compute()
            _store(root, name, signature, value)
        with _entries_lock:
            _entries[key] = (signature, value)
            _entries.move_to_end(key)
            while len(_entries) > MAX_ENTRIES:
                _entries.popitem(last=False)
        return value


def cached_for_workspace(
    workspace: "Workspace",
    name: str,
    compute: Callable[["Workspace"], T],
) -> T:
    """``compute(workspace)`` kept between calls while nothing it reads moves.

    Shared contract for projections that depend on files under the workspace
    and the auditor's reusable skills: bypasses the cache when ``workspace``
    has unsaved changes, falls outside the registry layout, or is at a
    revision behind/ahead of disk.
    """
    if workspace.has_unsaved_changes():
        return compute(workspace)
    from . import skills
    from .workspaces import Workspace

    try:
        reusable = skills.reusable_root(workspace)
    except Exception:
        return compute(workspace)
    root = workspace.root

    # A dict, not a tuple: JSON keeps it, so the database can store it too.
    def draw() -> dict:
        fresh = Workspace(root)
        return {"revision": fresh.revision, "value": compute(fresh)}

    drawn = cached(root, name, draw, also=(reusable,))
    if drawn["revision"] != workspace.revision:
        return compute(workspace)
    return drawn["value"]


def clear() -> None:
    """Forget every cached projection — in memory, and the ones this process
    stored or read in a workspace database. For tests, and for a process that
    knows it is about to read a workspace it did not write."""
    with _entries_lock:
        _entries.clear()
        touched = list(_touched)
        _touched.clear()
    for root, name in touched:
        if not workspace_manifest.db_path(root).is_file():
            continue
        try:
            workspace_manifest.delete_derived(root, _ROW_PREFIX + name)
        except _STORE_ERRORS:
            pass
