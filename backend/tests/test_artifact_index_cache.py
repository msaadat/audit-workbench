"""Framework chunk 4a′: the artifact index is kept between calls while nothing
it reads has changed — keyed by every file under the workspace and the
auditor's reusable skills, never served for an instance with unsaved changes."""

from __future__ import annotations

import pytest

from app import engagement_files, main, projection_cache, sign_off, skills, workspaces
from app.agent import artifact_index

from test_skills import CHECKLIST_MD, CHECKLIST_SCHEMA


@pytest.fixture(autouse=True)
def _fresh_cache():
    projection_cache.clear()
    yield
    projection_cache.clear()


@pytest.fixture
def draws(monkeypatch):
    calls: list[int] = []
    real = artifact_index._build

    def counted(workspace):
        calls.append(workspace.revision)
        return real(workspace)

    monkeypatch.setattr(artifact_index, "_build", counted)
    return calls


def _refs(index: dict) -> set[str]:
    return {entry["ref"] for entry in index["entries"]}


def test_an_unchanged_workspace_draws_its_index_once(workspace_with_data, draws):
    root = workspace_with_data.root
    first = artifact_index.build(workspaces.Workspace(root))
    again = artifact_index.build(workspaces.Workspace(root))

    assert len(draws) == 1
    assert again["revision"] == first["revision"]
    assert again == artifact_index._build(workspaces.Workspace(root))
    # Each caller gets its own list, so filtering one leaves the cache alone.
    again["entries"].clear()
    assert artifact_index.build(workspaces.Workspace(root))["entries"]


def test_a_save_draws_it_again(workspace_with_data, draws):
    ws = workspaces.Workspace(workspace_with_data.root)
    artifact_index.build(ws)
    analysis = ws.add_analysis({"kind": "analytics", "table": "transactions", "title": "Duplicates",
                                "spec": {"test": "duplicates", "params": {"columns": ["invoice_no"]}}})

    after = artifact_index.build(workspaces.Workspace(ws.root))

    assert f"analysis:{analysis['id']}" in _refs(after)
    assert len(draws) == 2


def test_a_write_outside_the_revision_draws_it_again(workspace_with_data, draws):
    ws = workspaces.Workspace(workspace_with_data.root)
    artifact_index.build(ws)
    revision = ws.revision

    # Skills are files of their own, outside the manifest and its revision —
    # the workspace's, and the auditor's reusable ones outside the workspace.
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA, scope="reusable")
    fresh = workspaces.Workspace(ws.root)
    assert fresh.revision == revision

    assert any(ref.startswith("skill:") for ref in _refs(artifact_index.build(fresh)))
    assert len(draws) == 2


def test_unsaved_changes_are_indexed_and_never_cached(workspace_with_data, draws):
    root = workspace_with_data.root
    artifact_index.build(workspaces.Workspace(root))
    ws = workspaces.Workspace(root)
    ws.findings.append({"id": "F-UNSAVED", "title": "Not yet saved"})

    assert ws.has_unsaved_changes()
    assert "finding:F-UNSAVED" in _refs(artifact_index.build(ws))
    assert "finding:F-UNSAVED" not in _refs(artifact_index.build(workspaces.Workspace(root)))
    assert len(draws) == 2


def test_an_instance_behind_the_disk_is_indexed_as_it_stands(workspace_with_data, draws):
    root = workspace_with_data.root
    behind = workspaces.Workspace(root)
    ahead = workspaces.Workspace(root)
    analysis = ahead.add_analysis({"kind": "analytics", "table": "transactions", "title": "Later",
                                   "spec": {"test": "duplicates", "params": {"columns": ["invoice_no"]}}})

    assert not behind.has_unsaved_changes()
    assert f"analysis:{analysis['id']}" not in _refs(artifact_index.build(behind))
    assert f"analysis:{analysis['id']}" in _refs(artifact_index.build(workspaces.Workspace(root)))


def test_a_save_leaves_the_instance_clean(workspace_with_data):
    ws = workspaces.Workspace(workspace_with_data.root)
    ws.description = "Changed"
    assert ws.has_unsaved_changes()
    ws.save()
    assert not ws.has_unsaved_changes()


def test_files_tree_and_sign_off_queue_reuse_projection_cache(workspace_with_data, monkeypatch):
    root = workspace_with_data.root
    tree_calls: list[int] = []
    real_tree = engagement_files._tree
    monkeypatch.setattr(
        engagement_files,
        "_tree",
        lambda ws: (tree_calls.append(ws.revision), real_tree(ws))[1],
    )
    queue_calls: list[int] = []
    real_queue = sign_off._queue
    monkeypatch.setattr(
        sign_off,
        "_queue",
        lambda ws: (queue_calls.append(ws.revision), real_queue(ws))[1],
    )

    first_tree = engagement_files.tree(workspaces.Workspace(root))
    second_tree = engagement_files.tree(workspaces.Workspace(root))
    first_queue = sign_off.queue(workspaces.Workspace(root))
    second_queue = sign_off.queue(workspaces.Workspace(root))

    assert first_tree == second_tree
    assert first_queue == second_queue
    assert len(tree_calls) == 1
    assert len(queue_calls) == 1

    # Reusable skills sit outside the workspace root and still invalidate both.
    skills.save_skill(
        workspaces.Workspace(root),
        skill_md=CHECKLIST_MD,
        schema=CHECKLIST_SCHEMA,
        scope="reusable",
    )
    engagement_files.tree(workspaces.Workspace(root))
    sign_off.queue(workspaces.Workspace(root))
    assert len(tree_calls) == 2
    assert len(queue_calls) == 2


def test_prewarm_runtime_warms_optional_loaders_and_tolerates_errors(monkeypatch):
    from app import documents, embedding

    called: list[str] = []
    monkeypatch.setattr(embedding, "get_backend", lambda: called.append("embedding"))
    monkeypatch.setattr(
        documents,
        "_load_pymupdf4llm",
        lambda: (_ for _ in ()).throw(RuntimeError("missing pymupdf")),
    )
    monkeypatch.setattr(documents, "_load_markitdown", lambda: called.append("markitdown"))

    main._prewarm_runtime()
    assert called == ["embedding", "markitdown"]
