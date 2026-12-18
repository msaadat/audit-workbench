"""The workspace database: the one accessor for a workspace's manifest.

Framework chunk 4a′ (docs/agentic-audit-framework.md). The manifest — identity,
the optimistic-concurrency revision, settings, and the table and join
declarations — used to be ``workspace.json``. It is now ``workspace.sqlite``,
one database per workspace, which will also hold the ``files`` table native
files are listed in, so that a file's row and the revision bump commit in one
transaction.

Every read and write of the manifest goes through this module, and a test fails
if another module opens the database or names the legacy file. Callers keep the
shape they always had: :func:`read` returns the dict ``workspace.json`` held,
and :func:`write` takes one.

**Migration on open.** A workspace with ``workspace.json`` and no database is
imported once, under the workspace's write lock: the database is built beside
it under a temporary name and renamed into place, and only then is the JSON
renamed to ``workspace.legacy.json`` — kept as a read-only backup, never
deleted. A crash at any point leaves either the JSON alone (the import runs
again) or the database and the JSON (the rename finishes), never neither.

**Journal mode.** ``DELETE``, not WAL: a commit lands in the database file
itself, so its size and mtime move with every revision. The projection cache
signs a workspace by exactly those, and a WAL commit can leave the main file
untouched until a later checkpoint.

**Export.** :func:`export_bytes` renders the manifest as the JSON
``workspace.json`` held, sorted and stable. Checkpoints capture it under that
name, so checkpoints taken before the migration still restore, and it keeps
"readable without the app" true.

**Files.** The ``files`` table lists the engagement's native files, one row
each: its id, kind, title, content type, where its content lives under
``Files/`` and that content's sha1, and every other field of its record in
``meta``. The content itself is a real file, never a row. :func:`write`
replaces the rows in the same transaction as the manifest, so a file's row and
the revision that publishes it commit together. :func:`read` leaves them out —
the manifest's shape is unchanged — and :func:`read_files` reads them. The
export carries them under ``files``, so a checkpoint restores them too.

**Derived state.** Answers derived from the engagement and expensive to draw —
the record's stage sweep, the index card's phase states — are kept in
``derived_state``, one row per name, each stamped with the *status generation*
it was drawn at. The generation (``derived_generation``) is advanced by every
writer that can change what those answers read, including the ones that write
only sidecars and leave the revision alone (a run's commit, the document
indexer); a row is current while its stamp equals it. Neither table is part of
the manifest: writing them never advances the revision, :func:`read` and the
export leave them out, so a checkpoint never restores a stale answer, and
:func:`content_signature` — what the projection cache signs the database by —
ignores them. Losing them costs one recompute.

The projection cache keeps its entries here too (``projection:<name>`` rows).
Those are current by the workspace signature stored in their payload, not by
the generation; their generation column is 0.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

MANIFEST_DB_FILENAME = "workspace.sqlite"
LEGACY_JSON_FILENAME = "workspace.json"
LEGACY_BACKUP_FILENAME = "workspace.legacy.json"
#: The database schema's own version, in ``PRAGMA user_version``. 2 added the
#: ``files`` table and 3 the derived-state tables; an older database is upgraded
#: on first connect.
DB_SCHEMA_VERSION = 3

#: Manifest keys stored as columns. Anything else the manifest carries is kept
#: verbatim in ``extra``, so a key this module does not know is never lost.
_COLUMNS = (
    "schema_version", "revision", "id", "uid", "owner_id", "legacy_slug",
    "name", "description", "created",
)
_LIST_KEYS = ("tables", "joins")
#: A file row's columns, in order, after ``position``. ``meta`` is a JSON
#: object holding the rest of the file's record.
FILE_COLUMNS = (
    "id", "kind", "title", "content_type", "content_path", "content_sha1",
    "size", "created", "updated", "meta",
)
#: The key the export carries the file rows under.
EXPORT_FILES_KEY = "files"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    schema_version INTEGER,
    revision INTEGER NOT NULL DEFAULT 0,
    id TEXT,
    uid TEXT,
    owner_id TEXT,
    legacy_slug TEXT,
    name TEXT,
    description TEXT,
    created TEXT,
    extra TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS tables (
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS joins (
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    content_type TEXT NOT NULL,
    content_path TEXT NOT NULL,
    content_sha1 TEXT NOT NULL,
    size INTEGER NOT NULL,
    created TEXT,
    updated TEXT,
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS derived_generation (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS derived_state (
    name TEXT PRIMARY KEY,
    generation INTEGER NOT NULL,
    computed_at TEXT,
    payload TEXT NOT NULL
);
"""

#: Databases already brought to :data:`DB_SCHEMA_VERSION` by this process, so
#: the version is read once per database rather than on every connect.
_current_schema: set[str] = set()
_schema_guard = threading.Lock()


class ManifestError(ValueError):
    """The manifest is missing or unreadable."""


def db_path(root: Path | str) -> Path:
    return Path(root) / MANIFEST_DB_FILENAME


def exists(root: Path | str) -> bool:
    """Whether ``root`` holds a workspace: its database, or JSON not yet migrated."""

    base = Path(root)
    return (base / MANIFEST_DB_FILENAME).is_file() or (base / LEGACY_JSON_FILENAME).is_file()


@contextmanager
def _connect(path: Path):
    connection = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        yield connection
    finally:
        connection.close()


def _initialise(connection: sqlite3.Connection) -> None:
    connection.executescript(_SCHEMA)
    connection.execute(f"PRAGMA user_version={DB_SCHEMA_VERSION}")


def _upgrade(path: Path) -> None:
    """Bring an older database's schema up to date, once per process.

    Every table is ``CREATE ... IF NOT EXISTS``, so the upgrade from any earlier
    version is the schema script itself; no existing row is touched.
    """

    key = str(path.resolve())
    if key in _current_schema:
        return
    with _schema_guard:
        if key in _current_schema:
            return
        with _connect(path) as connection:
            (version,) = connection.execute("PRAGMA user_version").fetchone()
            if int(version or 0) < DB_SCHEMA_VERSION:
                # ``executescript`` commits as it goes; every statement is
                # idempotent, so an interrupted upgrade simply runs again.
                _initialise(connection)
        _current_schema.add(key)


def _store(connection: sqlite3.Connection, manifest: dict) -> None:
    """Replace the whole manifest inside the caller's transaction."""

    extra = {
        key: value
        for key, value in manifest.items()
        if key not in _COLUMNS and key not in _LIST_KEYS
    }
    connection.execute("DELETE FROM workspace")
    connection.execute(
        "INSERT INTO workspace(singleton, schema_version, revision, id, uid, owner_id,"
        " legacy_slug, name, description, created, extra)"
        " VALUES(1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            manifest.get("schema_version"),
            int(manifest.get("revision") or 0),
            manifest.get("id"),
            manifest.get("uid"),
            manifest.get("owner_id"),
            manifest.get("legacy_slug"),
            manifest.get("name"),
            manifest.get("description"),
            manifest.get("created"),
            json.dumps(extra, sort_keys=True, default=str),
        ),
    )
    for key in _LIST_KEYS:
        connection.execute(f"DELETE FROM {key}")
        connection.executemany(
            f"INSERT INTO {key}(position, name, body) VALUES(?, ?, ?)",
            [
                (position, str((entry or {}).get("name") or ""), json.dumps(entry, default=str))
                for position, entry in enumerate(manifest.get(key) or [])
            ],
        )


def _load(connection: sqlite3.Connection) -> dict:
    row = connection.execute(
        "SELECT schema_version, revision, id, uid, owner_id, legacy_slug, name,"
        " description, created, extra FROM workspace WHERE singleton = 1"
    ).fetchone()
    if row is None:
        raise ManifestError("The workspace database holds no manifest.")
    manifest: dict = {}
    for key, value in zip(_COLUMNS, row[:-1]):
        if value is not None or key in ("name", "description", "created"):
            manifest[key] = value
    manifest.update(json.loads(row[-1] or "{}"))
    for key in _LIST_KEYS:
        manifest[key] = [
            json.loads(body)
            for (body,) in connection.execute(f"SELECT body FROM {key} ORDER BY position")
        ]
    return manifest


def _store_files(connection: sqlite3.Connection, rows: list[dict]) -> None:
    """Replace every file row inside the caller's transaction."""

    connection.execute("DELETE FROM files")
    connection.executemany(
        f"INSERT INTO files(position, {', '.join(FILE_COLUMNS)})"
        f" VALUES(?, {', '.join('?' for _ in FILE_COLUMNS)})",
        [
            (
                position,
                *(
                    json.dumps(row.get("meta") or {}, sort_keys=True, default=str)
                    if column == "meta"
                    else int(row.get(column) or 0)
                    if column == "size"
                    else row.get(column)
                    for column in FILE_COLUMNS
                ),
            )
            for position, row in enumerate(rows)
        ],
    )


def _load_files(connection: sqlite3.Connection) -> list[dict]:
    rows = []
    for values in connection.execute(
        f"SELECT {', '.join(FILE_COLUMNS)} FROM files ORDER BY position"
    ):
        row = dict(zip(FILE_COLUMNS, values))
        row["meta"] = json.loads(row["meta"] or "{}")
        rows.append(row)
    return rows


def _lock_for(root: Path) -> threading.RLock:
    # The workspace write lock lives in ``workspaces``, which imports this
    # module; a migration takes it through a late import.
    from .workspaces import workspace_write_lock

    return workspace_write_lock(root)


def _migrate(root: Path) -> None:
    """Import ``workspace.json`` into a new database, once, under the write lock."""

    with _lock_for(root):
        database = root / MANIFEST_DB_FILENAME
        legacy = root / LEGACY_JSON_FILENAME
        if database.is_file():
            # Built by an earlier open; finish the rename it may have missed.
            if legacy.is_file():
                os.replace(legacy, root / LEGACY_BACKUP_FILENAME)
            return
        if not legacy.is_file():
            raise ManifestError(f"No workspace manifest in {root.name}.")
        try:
            manifest = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ManifestError(f"workspace.json is unreadable: {error}") from error
        if not isinstance(manifest, dict):
            raise ManifestError("workspace.json must hold an object.")
        staged = root / f".{MANIFEST_DB_FILENAME}.migrating"
        staged.unlink(missing_ok=True)
        with _connect(staged) as connection:
            _initialise(connection)
            connection.execute("BEGIN IMMEDIATE")
            _store(connection, manifest)
            connection.execute("COMMIT")
        os.replace(staged, database)
        os.replace(legacy, root / LEGACY_BACKUP_FILENAME)


def _database(root: Path | str) -> Path:
    base = Path(root)
    database = base / MANIFEST_DB_FILENAME
    if not database.is_file() or (base / LEGACY_JSON_FILENAME).is_file():
        _migrate(base)
    _upgrade(database)
    return database


def read(root: Path | str) -> dict:
    """The manifest, in the shape ``workspace.json`` held."""

    with _connect(_database(root)) as connection:
        return _load(connection)


def read_revision(root: Path | str) -> int:
    """The revision alone: one indexed read, no lists parsed."""

    with _connect(_database(root)) as connection:
        row = connection.execute("SELECT revision FROM workspace WHERE singleton = 1").fetchone()
    if row is None:
        raise ManifestError("The workspace database holds no manifest.")
    return int(row[0] or 0)


def read_files(root: Path | str) -> list[dict]:
    """Every native file's row, in order. ``meta`` is parsed."""

    with _connect(_database(root)) as connection:
        return _load_files(connection)


def write(root: Path | str, manifest: dict, *, files: list[dict] | None = None) -> None:
    """Replace the manifest in one transaction. The caller holds the write lock.

    ``files``, when given, replaces every file row in the same transaction;
    ``None`` leaves them as they are.
    """

    with _connect(_database(root)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _store(connection, manifest)
            if files is not None:
                _store_files(connection, files)
        except Exception:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")


def write_files(root: Path | str, rows: list[dict]) -> None:
    """Replace the file rows alone, the revision untouched: for a migration that
    moves storage without changing what the files hold."""

    with _connect(_database(root)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _store_files(connection, rows)
        except Exception:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")


def update(root: Path | str, **fields) -> dict:
    """Change named manifest fields, leaving the rest; returns the new manifest."""

    with _connect(_database(root)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            manifest = {**_load(connection), **fields}
            _store(connection, manifest)
        except Exception:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")
    return manifest


def create(root: Path | str, manifest: dict) -> None:
    """Write a new workspace's database. Refuses to overwrite one."""

    base = Path(root)
    if exists(base):
        raise ManifestError(f"{base.name} already holds a workspace.")
    staged = base / f".{MANIFEST_DB_FILENAME}.creating"
    staged.unlink(missing_ok=True)
    with _connect(staged) as connection:
        _initialise(connection)
        connection.execute("BEGIN IMMEDIATE")
        _store(connection, manifest)
        connection.execute("COMMIT")
    os.replace(staged, base / MANIFEST_DB_FILENAME)


def last_written(root: Path | str) -> str | None:
    """When the workspace database was last written (UTC, ISO seconds).

    A stand-in for the manifest's own ``modified`` on a workspace not saved
    since that was recorded: derived state is written here too, but only after
    something changed, so it is close to the last change.
    """

    try:
        stamp = (Path(root) / MANIFEST_DB_FILENAME).stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")


def is_manifest_file(name: str) -> bool:
    """Whether a file name at a workspace's top level belongs to the manifest,
    so a copy of the folder can leave it to :func:`copy_to`."""

    return name in {
        MANIFEST_DB_FILENAME, LEGACY_JSON_FILENAME, LEGACY_BACKUP_FILENAME,
    } or name.startswith((f"{MANIFEST_DB_FILENAME}-", f".{MANIFEST_DB_FILENAME}."))


def copy_to(source: Path | str, target: Path | str, **overrides) -> dict:
    """Write a new workspace database at ``target`` holding ``source``'s manifest
    and file rows, with ``overrides`` applied (``None`` drops a key).

    Derived state is not copied: it is recomputed against the copy. Returns the
    manifest written.
    """

    with _connect(_database(source)) as connection:
        manifest = _load(connection)
        rows = _load_files(connection)
    for key, value in overrides.items():
        if value is None:
            manifest.pop(key, None)
        else:
            manifest[key] = value
    create(target, manifest)
    if rows:
        write_files(target, rows)
    return manifest


def remove(root: Path | str) -> None:
    """Delete the manifest — first, so a half-deleted folder is no workspace."""

    base = Path(root)
    for name in (MANIFEST_DB_FILENAME, LEGACY_JSON_FILENAME):
        try:
            (base / name).unlink()
        except FileNotFoundError:
            pass


def export_bytes(root: Path | str) -> bytes:
    """The manifest as the JSON ``workspace.json`` held, sorted and stable, with
    the file rows under ``files`` when there are any."""

    with _connect(_database(root)) as connection:
        manifest = _load(connection)
        rows = _load_files(connection)
    if rows:
        manifest[EXPORT_FILES_KEY] = rows
    return json.dumps(manifest, indent=2, sort_keys=True, default=str).encode("utf-8")


def import_bytes(root: Path | str, data: bytes) -> None:
    """Replace the manifest and the file rows from an export.

    An export with no ``files`` — one taken before there were any, or a
    pre-migration ``workspace.json`` — leaves no rows; a checkpoint of that age
    restores ``Files/`` as it was then, and the next read migrates it.
    """

    manifest = json.loads(data.decode("utf-8"))
    if not isinstance(manifest, dict):
        raise ManifestError("A manifest export must hold an object.")
    rows = manifest.pop(EXPORT_FILES_KEY, None) or []
    write(root, manifest, files=list(rows))


# --------------------------------------------------------------------------- #
# Derived state: outside the manifest, never part of a revision.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Derived:
    """A stored answer and whether the workspace has moved since it was drawn."""

    #: The workspace's status generation now.
    generation: int
    #: The stored answer, or ``None`` when there is none.
    payload: object
    #: The generation the answer was drawn at, or ``None``.
    computed: int | None
    computed_at: str | None

    @property
    def current(self) -> bool:
        return self.payload is not None and self.computed == self.generation


def _generation(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        "SELECT generation FROM derived_generation WHERE singleton = 1"
    ).fetchone()
    return int(row[0]) if row else 0


def read_generation(root: Path | str) -> int:
    """The status generation: how many changes have been announced."""

    with _connect(_database(root)) as connection:
        return _generation(connection)


def advance_generation(root: Path | str, *, at_least: int | None = None) -> int:
    """Announce a change; returns the new generation. The revision is untouched.

    ``at_least`` raises the generation to that value instead, if it is higher,
    without counting a change: for importing a counter kept elsewhere.
    """

    with _connect(_database(root)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            current = _generation(connection)
            target = current + 1 if at_least is None else max(current, int(at_least))
            connection.execute(
                "INSERT INTO derived_generation(singleton, generation) VALUES(1, ?)"
                " ON CONFLICT(singleton) DO UPDATE SET generation = excluded.generation",
                (target,),
            )
        except Exception:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")
    return target


def read_derived(root: Path | str, name: str) -> Derived:
    """The answer stored under ``name``, beside the generation now."""

    with _connect(_database(root)) as connection:
        generation = _generation(connection)
        row = connection.execute(
            "SELECT generation, computed_at, payload FROM derived_state WHERE name = ?",
            (name,),
        ).fetchone()
    if row is None:
        return Derived(generation, None, None, None)
    try:
        payload = json.loads(row[2])
    except ValueError:
        return Derived(generation, None, None, None)
    return Derived(generation, payload, int(row[0]), row[1])


def write_derived(root: Path | str, name: str, payload: object, *, generation: int) -> None:
    """Store ``payload`` under ``name`` as drawn at ``generation``.

    ``generation`` is the one read *before* drawing it: a change announced
    while it was being drawn leaves it stored but not current.
    """

    with _connect(_database(root)) as connection:
        connection.execute(
            "INSERT INTO derived_state(name, generation, computed_at, payload) VALUES(?, ?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET generation = excluded.generation,"
            " computed_at = excluded.computed_at, payload = excluded.payload",
            (
                name,
                int(generation),
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                json.dumps(payload, sort_keys=True, default=str),
            ),
        )


def delete_derived(root: Path | str, name: str) -> None:
    """Drop the answer stored under ``name``, if there is one."""

    with _connect(_database(root)) as connection:
        connection.execute("DELETE FROM derived_state WHERE name = ?", (name,))


def content_signature(root: Path | str) -> str | None:
    """A hash over the manifest and the file rows — what the engagement says —
    leaving the derived-state tables out. ``None`` when there is no readable
    database at ``root``. Never migrates or upgrades: it only reads."""

    database = db_path(root)
    if not database.is_file():
        return None
    digest = hashlib.sha1()
    try:
        with _connect(database) as connection:
            for table, order in (
                ("workspace", "singleton"), ("tables", "position"),
                ("joins", "position"), ("files", "position"),
            ):
                for row in connection.execute(f"SELECT * FROM {table} ORDER BY {order}"):
                    digest.update(json.dumps([table, *row], default=str).encode("utf-8"))
                    digest.update(b"\n")
    except sqlite3.Error:
        return None
    return digest.hexdigest()


__all__ = [
    "DB_SCHEMA_VERSION",
    "Derived",
    "EXPORT_FILES_KEY",
    "FILE_COLUMNS",
    "LEGACY_BACKUP_FILENAME",
    "LEGACY_JSON_FILENAME",
    "MANIFEST_DB_FILENAME",
    "ManifestError",
    "advance_generation",
    "content_signature",
    "create",
    "db_path",
    "delete_derived",
    "exists",
    "export_bytes",
    "import_bytes",
    "read",
    "read_derived",
    "read_files",
    "read_generation",
    "read_revision",
    "remove",
    "update",
    "write",
    "write_derived",
    "write_files",
]
