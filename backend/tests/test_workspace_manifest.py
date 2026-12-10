"""Framework chunk 4a′: the manifest lives in ``workspace.sqlite``, behind one
accessor, migrated from ``workspace.json`` on open."""

from __future__ import annotations

import json
import re
from pathlib import Path

from app import checkpoints, workspace_manifest, workspaces

APP = Path(__file__).resolve().parents[1] / "app"

#: Modules allowed to name the manifest's files: the accessor itself, and the
#: kind registry, which declares them as runtime paths.
_OWNERS = {"workspace_manifest.py", "artifact_kinds.py"}


def test_only_the_accessor_names_the_manifest_files():
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        if "__pycache__" in path.parts or path.name in _OWNERS:
            continue
        source = path.read_text(encoding="utf-8")
        if re.search(r'"workspace\.(sqlite|json|legacy\.json)"', source):
            offenders.append(path.relative_to(APP).as_posix())
    assert offenders == [], (
        f"{offenders} name the manifest's files. Read and write the manifest "
        "through app.workspace_manifest."
    )


def _legacy(root: Path, **extra) -> dict:
    manifest = {
        "schema_version": 4, "revision": 7, "id": "ws_legacy", "uid": "ws_legacy",
        "owner_id": "local", "name": "Legacy", "description": "", "created": "2026-01-01",
        "tables": [{"name": "t", "file": "t.csv"}], "joins": [], **extra,
    }
    (root / "workspace.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def test_a_legacy_manifest_is_migrated_once_and_kept_as_a_backup(tmp_path):
    original = _legacy(tmp_path, status_store=True, unknown_key={"kept": True})

    first = workspace_manifest.read(tmp_path)

    assert first == original
    assert workspace_manifest.db_path(tmp_path).is_file()
    assert not (tmp_path / "workspace.json").exists()
    assert json.loads((tmp_path / workspace_manifest.LEGACY_BACKUP_FILENAME).read_text()) == original
    assert workspace_manifest.read_revision(tmp_path) == 7


def test_an_interrupted_migration_finishes_on_the_next_open(tmp_path):
    original = _legacy(tmp_path)
    workspace_manifest.read(tmp_path)
    # A crash after the database was renamed into place, before the JSON was:
    (tmp_path / workspace_manifest.LEGACY_BACKUP_FILENAME).rename(tmp_path / "workspace.json")
    # and one that left a staging file behind.
    (tmp_path / ".workspace.sqlite.migrating").write_bytes(b"partial")

    assert workspace_manifest.read(tmp_path) == original
    assert not (tmp_path / "workspace.json").exists()
    assert (tmp_path / workspace_manifest.LEGACY_BACKUP_FILENAME).is_file()


def test_writes_keep_every_key_and_the_order_of_tables(tmp_path):
    _legacy(tmp_path)
    manifest = workspace_manifest.read(tmp_path)
    manifest["tables"] = [{"name": "b", "file": "b.csv"}, {"name": "a", "file": "a.csv"}]
    manifest["revision"] = 8
    manifest["legacy_slug"] = "old"

    workspace_manifest.write(tmp_path, manifest)

    assert workspace_manifest.read(tmp_path) == manifest
    assert workspace_manifest.update(tmp_path, revision=9)["revision"] == 9
    assert [t["name"] for t in workspace_manifest.read(tmp_path)["tables"]] == ["b", "a"]


def test_the_export_round_trips(tmp_path):
    _legacy(tmp_path, status_store=True)
    data = workspace_manifest.export_bytes(tmp_path)
    workspace_manifest.update(tmp_path, name="Renamed")

    workspace_manifest.import_bytes(tmp_path, data)

    assert workspace_manifest.read(tmp_path)["name"] == "Legacy"
    assert json.loads(data)["status_store"] is True


def test_a_workspace_is_created_saved_and_deleted_through_the_database():
    ws = workspaces.create_workspace("Database backed")
    assert workspace_manifest.db_path(ws.root).is_file()
    ws.description = "Edited"
    ws.save()

    assert workspace_manifest.read_revision(ws.root) == ws.revision == 1
    assert workspaces.read_revision(ws.id) == 1
    assert workspaces.load_workspace(ws.id).description == "Edited"

    root = ws.root
    workspaces.delete_workspace(ws.id)
    assert not workspace_manifest.exists(root)


def test_the_manifest_is_checkpointed_under_its_old_name_and_restored(workspace_with_data):
    """Captured as the JSON workspace.json held, under that name, so a
    checkpoint taken before the migration — whose blob is that same JSON —
    restores through the same import."""
    ws = workspace_with_data
    summary = checkpoints.capture(ws, run_id="run-1", stage_id="s", capability="c", label="l")
    manifest = checkpoints._manifest(ws, summary["id"])
    assert "workspace.json" in manifest
    ws.description = "after the checkpoint"
    ws.save()

    plan = checkpoints.plan(ws, summary["id"])
    assert "workspace.json" in plan["changed"]
    checkpoints.restore(ws, summary["id"])

    restored = workspaces.load_workspace(ws.id)
    assert restored.description != "after the checkpoint"
    assert "workspace.json" not in checkpoints.plan(ws, summary["id"])["changed"]


def _manifest(root: Path) -> None:
    workspace_manifest.create(root, {
        "schema_version": 4, "revision": 3, "id": "ws_derived", "uid": "ws_derived",
        "owner_id": "local", "name": "Derived", "description": "", "created": "2026-01-01",
        "tables": [], "joins": [],
    })


def test_derived_state_is_outside_the_manifest(tmp_path):
    _manifest(tmp_path)
    export = workspace_manifest.export_bytes(tmp_path)
    signature = workspace_manifest.content_signature(tmp_path)

    assert workspace_manifest.read_derived(tmp_path, "stages").payload is None
    generation = workspace_manifest.advance_generation(tmp_path)
    workspace_manifest.write_derived(tmp_path, "stages", {"a": 1}, generation=generation)

    stored = workspace_manifest.read_derived(tmp_path, "stages")
    assert stored.current and stored.payload == {"a": 1}
    assert workspace_manifest.read_revision(tmp_path) == 3
    assert workspace_manifest.export_bytes(tmp_path) == export
    assert workspace_manifest.content_signature(tmp_path) == signature
    assert "stages" not in json.dumps(workspace_manifest.read(tmp_path))

    workspace_manifest.advance_generation(tmp_path)
    assert not workspace_manifest.read_derived(tmp_path, "stages").current
    # A manifest write is seen by the signature.
    workspace_manifest.update(tmp_path, name="Renamed")
    assert workspace_manifest.content_signature(tmp_path) != signature


def test_a_counter_kept_elsewhere_is_imported_without_going_backwards(tmp_path):
    _manifest(tmp_path)
    assert workspace_manifest.advance_generation(tmp_path, at_least=12) == 12
    assert workspace_manifest.advance_generation(tmp_path, at_least=4) == 12
    assert workspace_manifest.advance_generation(tmp_path) == 13
