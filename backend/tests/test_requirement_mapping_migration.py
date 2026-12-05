"""Framework chunk 4d: the requirement mappings migrate into requirement registers.

A mapping held one model's verdicts on a regulation's requirements against a
set of policies. A register holds the requirements and a coverage column per
set of policies, so each source's mappings become one register.
"""

from __future__ import annotations

import json

from app import requirement_registers as registers, workspace_manifest, workspaces

BASIS_A = "a" * 40
BASIS_B = "b" * 40
BASIS_C = "c" * 40


def _row(key: str, index: int, verdict: str, action: str, **extra) -> dict:
    return {
        "requirement_key": key,
        "requirement_index": index,
        "heading_path": ["Governance"],
        "pages": [index],
        "actor": "Board",
        "action": action,
        "timing_or_frequency": "Annually",
        "threshold": "",
        "evidence_expected": "Minutes",
        "source_citations": [{"id": "c1", "page": index, "excerpt": action}],
        "verdict": verdict,
        "rationale": f"Judged {verdict} [T1].",
        "gap": "" if verdict == "covered" else f"{action} is not stated.",
        "target_citations": [{"candidate_id": "T1", "document_id": "D-POL", "title": "Treasury policy", "page": 2}],
        "target_coverage": {},
        "candidates_considered": 3,
        "agent_run_id": "run_1",
        "unit_id": f"requirement_map:d-reg:{key}",
        "judged_at": "2026-11-01T00:00:00+00:00",
        **extra,
    }


def _mapping(basis: str, *, targets=("D-POL",), updated="2026-12-01T00:00:00+00:00", verdicts=None, total=2) -> dict:
    return {
        "schema_version": 1,
        "basis": basis,
        "source_document_id": "D-REG",
        "source_title": "SBP circular",
        "target_document_ids": list(targets),
        "target_documents": [
            {"document_id": target, "title": f"Title {target}", "category": "policy",
             "source_sha1": f"sha-{target}", "extracted_text_sha1": "x", "section_notes_sha1": "y"}
            for target in targets
        ],
        "total_requirements": total,
        "updated_at": updated,
        "model": "model-a",
        "verdicts": verdicts if verdicts is not None else {
            "k1": _row("k1", 1, "covered", "Approve the policy"),
            "k2": _row("k2", 2, "not_found", "Test the exit plan"),
        },
    }


def test_the_mappings_folder_migrates_into_one_register_per_source(workspace_with_data):
    ws = workspace_with_data
    legacy = ws.root / "Documents" / ".requirements"
    legacy.mkdir(parents=True)
    (legacy / f"{BASIS_A}.json").write_text(json.dumps(_mapping(BASIS_A)))
    (legacy / f"{'d' * 40}.json").write_text("{ not json")
    revision = workspace_manifest.read_revision(ws.root)

    fresh = workspaces.load_workspace(ws.id)
    (record,) = registers.registers(fresh)

    assert record["title"] == "SBP circular — requirements"
    assert record["source"]["document_id"] == "D-REG" and record["source"]["complete"] is True
    assert record["path"] == "Files/Requirement registers/SBP circular — requirements.json"
    first, second = registers.items(record)
    assert (first["id"], first["requirement"], first["section"]) == ("R-1", "Approve the policy", "Governance")
    assert first["origin"]["requirement_key"] == "k1" and first["citation"] == "p. 1"
    (column,) = registers.columns(record)
    assert column["title"] == "Design coverage" and column["scale"] == "coverage"
    assert column["assessment"]["target_document_ids"] == ["D-POL"]
    cell = second["cells"][column["id"]]
    assert cell["value"] == "not_found" and cell["state"] == "not_met" and cell["by"] == "model"
    assert cell["note"] == "Test the exit plan is not stated." and cell["support"] == ["document:D-POL"]
    assert cell["detail"]["rationale"] == "Judged not_found [T1]." and cell["detail"]["migrated_from"] == BASIS_A
    assert cell["at"] == "2026-11-01T00:00:00+00:00"
    # What could not be read is left where it was; no revision moved.
    assert [path.name for path in legacy.iterdir()] == [f"{'d' * 40}.json"]
    assert workspace_manifest.read_revision(ws.root) == revision
    assert {row["kind"] for row in workspace_manifest.read_files(ws.root)} == {"requirement_register"}


def test_mapping_files_migrate_best_per_target_set_and_are_removed(workspace_with_data):
    ws = workspace_with_data
    older = _mapping(BASIS_A, updated="2026-01-01T00:00:00+00:00", verdicts={
        "k1": _row("k1", 1, "not_found", "Approve the policy"),
        "k2": _row("k2", 2, "not_found", "Test the exit plan"),
    })
    newer = _mapping(BASIS_B)
    unfinished = _mapping(BASIS_C, targets=("D-POL", "D-SOP"), verdicts={
        "k3": _row("k3", 3, "partly_covered", "Report breaches"),
    }, total=3)
    workspaces._migrate_records(ws.root, workspaces._LEGACY_MAPPINGS, [
        {**mapping, "id": mapping["basis"], "title": mapping["basis"]} for mapping in (older, newer, unfinished)
    ])
    legacy_paths = [ws.root / row["content_path"] for row in workspace_manifest.read_files(ws.root)]
    assert all(path.exists() for path in legacy_paths)

    (record,) = registers.registers(workspaces.load_workspace(ws.id))

    assert [item["requirement"] for item in registers.items(record)] == [
        "Approve the policy", "Test the exit plan", "Report breaches",
    ]
    design, wider = registers.columns(record)
    assert design["assessment"]["target_document_ids"] == ["D-POL"]
    assert wider["title"] == "Design coverage — Title D-POL, Title D-SOP"
    # The newer of two finished mappings against the same policy wins.
    first = registers.items(record)[0]
    assert first["cells"][design["id"]]["value"] == "covered"
    assert wider["id"] not in first["cells"]
    assert registers.items(record)[2]["cells"][wider["id"]]["value"] == "partly_covered"
    # The unfinished mapping leaves the register to take its missing
    # requirements the next time it is made from the document.
    assert record["source"]["complete"] is False
    assert sorted(record["source"]["migrated_from"]) == [BASIS_A, BASIS_B, BASIS_C]
    assert not any(path.exists() for path in legacy_paths)
    assert not (ws.root / "Files" / "Requirement mappings").exists()
    # Migrating again (as after an interruption) writes the same register.
    again = registers.registers_from_mappings([older, newer, unfinished])
    assert [value["id"] for value in again] == [record["id"]]
