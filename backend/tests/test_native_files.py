"""Framework chunk 4a′, second part: native files are a row in the workspace
database's ``files`` table and a real content file under ``Files/<id>/``."""

from __future__ import annotations

import json
import sqlite3

import pytest

from app import checkpoints, free_files, workspace_manifest, workspaces


def _add(ws, title="Checklist", content=None):
    record = free_files.build(
        title=title,
        content={"items": [1, 2]} if content is None else content,
        skill={"name": "checklist", "scope": "workspace", "version": "abc"},
        input_refs=["document:DOC-1"],
    )
    return free_files.add(ws, record)


def test_a_free_file_is_a_row_and_a_content_file_at_a_readable_path():
    ws = workspaces.create_workspace("Native files")
    item = _add(ws)

    assert item["path"] == "Files/Skill outputs/Checklist.json"
    assert json.loads((ws.root / item["path"]).read_text()) == {"items": [1, 2]}
    (row,) = workspace_manifest.read_files(ws.root)
    assert row["id"] == item["id"] and row["kind"] == "free"
    assert row["title"] == "Checklist" and row["content_path"] == item["path"]
    assert row["meta"]["skill"]["name"] == "checklist"
    assert "content" not in row["meta"] and "path" not in row["meta"]
    # Read back in exactly the shape it was written.
    assert ws.reload().files == [item]


def test_two_files_of_one_title_get_distinct_paths():
    ws = workspaces.create_workspace("Same title")
    first = _add(ws)
    second = _add(ws.reload(), content={"other": True})

    assert first["path"] == "Files/Skill outputs/Checklist.json"
    assert second["path"] == "Files/Skill outputs/Checklist (2).json"
    assert json.loads((ws.root / second["path"]).read_text()) == {"other": True}


def test_a_title_is_made_safe_for_a_file_name():
    ws = workspaces.create_workspace("Unsafe title")
    item = _add(ws, title='SBP C6: "limits" / exceptions?')

    assert item["path"] == "Files/Skill outputs/SBP C6 limits exceptions.json"
    assert (ws.root / item["path"]).is_file()


def test_renaming_a_file_moves_its_content_and_keeps_its_id():
    ws = workspaces.create_workspace("Rename")
    item = _add(ws)
    old = ws.root / item["path"]

    renamed = free_files.rename(ws.reload(), item["id"], "Renamed")

    assert renamed["id"] == item["id"]
    assert renamed["path"] == "Files/Skill outputs/Renamed.json"
    assert not old.exists()
    assert json.loads((ws.root / renamed["path"]).read_text()) == {"items": [1, 2]}
    assert workspace_manifest.read_files(ws.root)[0]["content_path"] == renamed["path"]
    assert ws.reload().files[0]["title"] == "Renamed"


def test_removing_a_file_removes_its_row_content_and_emptied_folder():
    ws = workspaces.create_workspace("Remove")
    item = _add(ws)

    free_files.remove(ws.reload(), item["id"])

    assert workspace_manifest.read_files(ws.root) == []
    assert not (ws.root / item["path"]).exists()
    assert not (ws.root / "Files" / "Skill outputs").exists()
    assert ws.reload().files == []


def test_a_row_keeps_whatever_path_it_has_until_retitled():
    """The path is presentation: an older id-named path still reads."""
    ws = workspaces.create_workspace("Old path")
    item = _add(ws)
    old_path = f"Files/{item['id']}/content.json"
    (ws.root / old_path).parent.mkdir(parents=True)
    (ws.root / item["path"]).rename(ws.root / old_path)
    (row,) = workspace_manifest.read_files(ws.root)
    workspace_manifest.write_files(ws.root, [{**row, "content_path": old_path}])
    workspaces.clear_artifact_cache(ws.root)

    fresh = ws.reload()
    assert fresh.files[0]["path"] == old_path and fresh.files[0]["content"] == {"items": [1, 2]}
    fresh.files[0]["input_refs"] = ["document:DOC-2"]
    fresh.save()
    assert workspace_manifest.read_files(ws.root)[0]["content_path"] == old_path


def test_a_failed_commit_leaves_neither_row_nor_content(monkeypatch):
    ws = workspaces.create_workspace("Failed commit")

    def fail(root, payload, **_):
        raise OSError("simulated manifest failure")

    with monkeypatch.context() as patch:
        patch.setattr(workspace_manifest, "write", fail)
        with pytest.raises(OSError, match="manifest failure"):
            _add(ws)

    assert workspace_manifest.read_files(ws.root) == []
    assert not list(ws.root.glob("Files/**/*.json"))
    assert workspaces.load_workspace(ws.id).files == []


def test_any_json_value_is_restored_exactly_on_rollback(monkeypatch):
    ws = workspaces.create_workspace("Preimage")
    item = _add(ws, content=[])
    fresh = ws.reload()
    fresh.files[0]["content"] = ["changed"]

    def fail(root, payload, **_):
        raise OSError("simulated manifest failure")

    with monkeypatch.context() as patch:
        patch.setattr(workspace_manifest, "write", fail)
        with pytest.raises(OSError):
            fresh.save()

    assert json.loads((ws.root / item["path"]).read_text()) == []


def test_the_old_collection_is_migrated_on_first_read():
    ws = workspaces.create_workspace("Legacy files")
    folder = ws.root / "Files"
    folder.mkdir(exist_ok=True)
    records = [
        {"id": "FILE-B", "title": "Second", "content_type": "json", "content": {"b": 1},
         "output_kind": "generic", "input_refs": [], "created": "2026-01-01", "updated": "2026-01-01"},
        {"id": "FILE-A", "title": "First", "content_type": "table",
         "content": {"columns": ["x"], "dtypes": ["Int64"], "rows": [[1]], "row_count": 1, "rows_withheld": 0},
         "output_kind": "generic", "input_refs": [], "run_key": "rk", "created": "2026-01-01",
         "updated": "2026-01-02"},
    ]
    for record in records:
        (folder / f"{record['id']}.json").write_text(json.dumps(record))
    (folder / ".index.json").write_text(json.dumps({"ids": ["FILE-B", "FILE-A"]}))
    revision = workspace_manifest.read_revision(ws.root)

    loaded = workspaces.load_workspace(ws.id).files

    assert [item["id"] for item in loaded] == ["FILE-B", "FILE-A"]
    assert [item.pop("path") for item in loaded] == [
        "Files/Skill outputs/Second.json", "Files/Skill outputs/First.json",
    ]
    assert loaded == [json.loads(json.dumps(record, sort_keys=True)) for record in records]
    assert not list(folder.glob("*.json")) and not (folder / ".index.json").exists()
    assert workspace_manifest.read_revision(ws.root) == revision
    assert [{k: v for k, v in item.items() if k != "path"} for item in workspaces.load_workspace(ws.id).files] == loaded


def test_checkpoints_restore_the_rows_with_the_content():
    ws = workspaces.create_workspace("Checkpointed files")
    kept = _add(ws, title="Kept")
    summary = checkpoints.capture(ws.reload(), run_id="run-1", stage_id="s", capability="c", label="l")

    fresh = ws.reload()
    free_files.remove(fresh, kept["id"])
    _add(fresh.reload(), title="Added later")
    assert "workspace.json" in checkpoints.plan(ws.reload(), summary["id"])["changed"]

    checkpoints.restore(ws.reload(), summary["id"])

    assert [item["title"] for item in workspaces.load_workspace(ws.id).files] == ["Kept"]
    assert [row["title"] for row in workspace_manifest.read_files(ws.root)] == ["Kept"]


def test_a_version_one_database_gains_the_files_table(tmp_path):
    database = tmp_path / workspace_manifest.MANIFEST_DB_FILENAME
    with sqlite3.connect(database) as connection:
        connection.executescript(
            "CREATE TABLE workspace (singleton INTEGER PRIMARY KEY, schema_version INTEGER,"
            " revision INTEGER NOT NULL DEFAULT 0, id TEXT, uid TEXT, owner_id TEXT,"
            " legacy_slug TEXT, name TEXT, description TEXT, created TEXT,"
            " extra TEXT NOT NULL DEFAULT '{}');"
            "CREATE TABLE tables (position INTEGER NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL);"
            "CREATE TABLE joins (position INTEGER NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL);"
            "INSERT INTO workspace(singleton, revision, id, name) VALUES (1, 5, 'ws', 'Old');"
            "PRAGMA user_version=1;"
        )

    assert workspace_manifest.read_files(tmp_path) == []
    assert workspace_manifest.read_revision(tmp_path) == 5
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == workspace_manifest.DB_SCHEMA_VERSION
