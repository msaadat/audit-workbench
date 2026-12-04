"""Framework chunk 4a′: a requirement mapping is a native file, one per basis."""

from __future__ import annotations

import json

from app import document_requirements, workspace_manifest, workspaces

BASIS_A = "a" * 40
BASIS_B = "b" * 40


def _mapping(basis: str, *, verdicts: dict | None = None) -> dict:
    return {
        "schema_version": document_requirements.REQUIREMENT_MAPPING_SCHEMA_VERSION,
        "basis": basis,
        "source_document_id": "D-REG",
        "source_title": "SBP circular",
        "target_document_ids": ["D-POL"],
        "target_documents": [{"document_id": "D-POL", "title": "Treasury policy", "category": "policy"}],
        "total_requirements": 2,
        "updated_at": "2026-12-01T00:00:00+00:00",
        "verdicts": verdicts if verdicts is not None else {
            "r1": {"requirement_key": "r1", "requirement_index": 1, "verdict": "covered"},
        },
    }


def _verdict(key: str, verdict: str = "covered") -> dict:
    return {"requirement_key": key, "requirement_index": 1, "verdict": verdict}


def test_the_mappings_folder_migrates_into_native_files(workspace_with_data):
    ws = workspace_with_data
    legacy = ws.root / "Documents" / ".requirements"
    legacy.mkdir(parents=True)
    (legacy / f"{BASIS_A}.json").write_text(json.dumps(_mapping(BASIS_A)))
    (legacy / f"{BASIS_B}.json").write_text(json.dumps(_mapping(BASIS_B)))
    (legacy / f"{'c' * 40}.json").write_text("{ not json")
    revision = workspace_manifest.read_revision(ws.root)

    fresh = workspaces.load_workspace(ws.id)
    first = document_requirements.load_mapping(fresh, BASIS_A)

    assert first["verdicts"] == _mapping(BASIS_A)["verdicts"]
    assert first["source_title"] == "SBP circular" and first["total_requirements"] == 2
    # One source against the same targets twice is two files, told apart.
    paths = sorted(item["path"] for item in document_requirements.list_mappings(fresh))
    assert paths == [
        "Files/Requirement mappings/SBP circular against Treasury policy (2).json",
        "Files/Requirement mappings/SBP circular against Treasury policy.json",
    ]
    assert json.loads((ws.root / first["path"]).read_text()) == _mapping(BASIS_A)["verdicts"]
    rows = workspace_manifest.read_files(ws.root)
    assert {row["id"] for row in rows} == {BASIS_A, BASIS_B}
    assert {row["kind"] for row in rows} == {"requirement_mapping"}
    # What could not be read is left where it was, as the old reader skipped it.
    assert [path.name for path in legacy.iterdir()] == [f"{'c' * 40}.json"]
    assert workspace_manifest.read_revision(ws.root) == revision


def test_a_verdict_lands_with_the_save_that_commits_it(workspace_with_data):
    ws = workspaces.load_workspace(workspace_with_data.id)
    meta = {key: value for key, value in _mapping(BASIS_A).items() if key != "verdicts"}

    document_requirements.save_verdict(ws, meta, _verdict("r1"), total_requirements=2)
    # Written in memory only, until the save.
    assert workspace_manifest.read_files(ws.root) == []
    ws.save()
    document_requirements.save_verdict(ws, meta, _verdict("r2", "not_found"))
    ws.save()

    stored = document_requirements.load_mapping(workspaces.load_workspace(ws.id), BASIS_A)
    assert set(stored["verdicts"]) == {"r1", "r2"} and stored["total_requirements"] == 2
    assert stored["path"] == "Files/Requirement mappings/SBP circular against Treasury policy.json"
    assert set(json.loads((ws.root / stored["path"]).read_text())) == {"r1", "r2"}
    (row,) = workspace_manifest.read_files(ws.root)
    assert row["id"] == BASIS_A and row["meta"]["source_document_id"] == "D-REG"
    assert "verdicts" not in row["meta"]


def test_deleting_a_mapping_or_its_document_removes_its_file(workspace_with_data):
    ws = workspaces.load_workspace(workspace_with_data.id)
    for basis in (BASIS_A, BASIS_B):
        meta = {key: value for key, value in _mapping(basis).items() if key != "verdicts"}
        if basis == BASIS_B:
            meta = {**meta, "source_document_id": "D-OTHER", "source_title": "Other"}
        document_requirements.save_verdict(ws, meta, _verdict("r1"))
    ws.save()
    paths = {item["basis"]: ws.root / item["path"] for item in document_requirements.list_mappings(ws)}

    assert document_requirements.delete_mapping(workspaces.load_workspace(ws.id), BASIS_A)
    assert not paths[BASIS_A].exists() and paths[BASIS_B].exists()
    assert not document_requirements.delete_mapping(workspaces.load_workspace(ws.id), BASIS_A)

    later = workspaces.load_workspace(ws.id)
    assert document_requirements.remove_mappings_for_document(later, "D-POL") == 1
    later.save()
    assert not paths[BASIS_B].exists()
    assert workspace_manifest.read_files(ws.root) == []
    assert not (ws.root / "Files" / "Requirement mappings").exists()
