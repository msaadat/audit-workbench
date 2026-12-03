"""File model step 1a: every artifact kind is declared once, and the workspace
folder holds nothing no declaration claims.

The registry is only worth having if it is complete. A folder added later by
someone who never opened ``artifact_kinds.py`` is exactly how "the folder is
the data model" would quietly stop being true — so completeness is asserted
over the code that writes the folders, not documented.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import artifact_hashes, artifact_kinds, documents, findings, workspaces
from app.agent import artifact_index
from app.workspaces import WorkspaceError

APP = Path(__file__).resolve().parents[1] / "app"
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"

#: ``root / "X"`` and ``workspace.root / "X"`` — a literal joined onto a root.
_LITERAL_JOIN = re.compile(r'\broot\s*/\s*"([^"]+)"')
#: ``workspace.root / CONSTANT`` — any module constant joined onto a workspace
#: root — and ``Path(root) / X_DIRNAME`` or ``root / X_FILENAME``, where the
#: constant's own name says it is a top-level folder or file. A bare ``root``
#: joined to any other constant is often a folder of the module's own.
_CONSTANT_JOIN = re.compile(
    r"(?:\.root\)?\s*/\s*([A-Z_][A-Z0-9_]*)\b"
    r"|\broot\)?\s*/\s*([A-Z_]*(?:DIRNAME|DB_FILENAME)))\b"
)
_CONSTANT = r'^{name}\s*(?::\s*str)?\s*=\s*"([^"]+)"'

#: Modules whose ``root`` is the data root or a folder of their own rather
#: than a workspace root.
_NOT_WORKSPACE_ROOTS = {"registry.py", "config.py", "db.py", "assistant_settings.py"}


def _sources():
    for path in sorted(APP.rglob("*.py")):
        if "__pycache__" in path.parts or path.name in _NOT_WORKSPACE_ROOTS:
            continue
        yield path, path.read_text(encoding="utf-8")


def _workspace_paths_the_code_writes() -> dict[str, str]:
    """Each workspace-relative path the code joins onto a workspace root, with
    the module that names it."""

    found: dict[str, str] = {}
    for path, source in _sources():
        module = path.relative_to(APP).as_posix()
        for literal in _LITERAL_JOIN.findall(source):
            found.setdefault(literal, module)
        for groups in _CONSTANT_JOIN.findall(source):
            name = next(value for value in groups if value)
            match = re.search(_CONSTANT.format(name=re.escape(name)), source, re.MULTILINE)
            if match:
                found.setdefault(match.group(1), module)
    # The artifact collections are joined through a variable, so they are read
    # from their own declarations rather than from the source text.
    for directory, _ in workspaces._ARTIFACT_COLLECTIONS.values():
        found.setdefault(directory, "workspaces.py")
    for relative in workspaces._ARTIFACT_OBJECTS.values():
        found.setdefault(relative, "workspaces.py")
    found.setdefault(workspaces._ANALYSIS_EVIDENCE_DIRNAME, "workspaces.py")
    return found


def test_every_folder_the_code_writes_is_claimed_by_a_kind_or_the_runtime():
    paths = _workspace_paths_the_code_writes()
    # The scan is only evidence if it finds the folders everyone knows exist.
    assert {
        "Findings", "AgentRuns", "Documents", "Planning", "CycleRulesets",
        "WorkingPapers", "DocumentMasters", ".status", ".Transactions", "telemetry.db",
    } <= {
        value.split("/")[0] for value in paths
    }
    unclaimed = {
        value: module
        for value, module in paths.items()
        if not artifact_kinds.is_claimed(value)
    }
    assert unclaimed == {}, (
        f"{unclaimed} write workspace paths no artifact kind or runtime path "
        "claims. Declare the kind in app/artifact_kinds.py, or add the path to "
        "RUNTIME_PATHS with the reason it holds no artifact."
    )


def test_a_populated_workspace_holds_nothing_unclaimed(workspace_with_data):
    ws = workspace_with_data
    findings.add(ws, {"title": "Late approvals"})
    documents.add_document(ws, "policy.txt", b"Approvals above 50,000 need two signatures.")
    ws.update_planning({"apm_markdown": "# Memo\n\n## Scope\n\nPayments."})
    ws.add_rcm({"process": "Payments", "risk": "Duplicate payment", "control": "Duplicate check"})

    unclaimed = sorted(
        path.relative_to(ws.root).as_posix()
        for path in ws.root.rglob("*")
        if not artifact_kinds.is_claimed(path.relative_to(ws.root).as_posix())
        # A lock or a temporary file beside the manifest is not a folder.
        and not path.name.startswith((".workspace", "workspace.json."))
        and not path.name.endswith((".lock", ".tmp", "-wal", "-shm", "-journal"))
    )
    assert unclaimed == []


def test_the_deepest_claim_owns_a_path():
    assert artifact_kinds.owner_of("Findings/F-1.json") == "finding"
    assert artifact_kinds.owner_of("Findings/.consolidation/abc.json") == "consolidation"
    assert artifact_kinds.owner_of("Documents/.analysis/doc-1/result.json") == "document_analysis"
    assert artifact_kinds.owner_of("Documents/.inventory/doc-1.json") == "document"
    assert artifact_kinds.owner_of("Analyses/.summary.json") == "analysis_summary"
    assert artifact_kinds.owner_of("AgentRuns/run-1/run.json") == "runtime"
    assert artifact_kinds.owner_of("Elsewhere/thing.json") is None
    # A folder that only holds claimed paths is claimed, though no kind owns it.
    assert artifact_kinds.owner_of("Planning") is None
    assert artifact_kinds.is_claimed("Planning")
    assert not artifact_kinds.is_claimed("Elsewhere")


def test_every_listed_kind_is_registered_and_listable(workspace_with_data):
    ws = workspace_with_data
    findings.add(ws, {"title": "Late approvals"})
    ws.add_rcm({"process": "Payments", "risk": "Duplicate payment", "control": "Duplicate check"})

    kinds = {entry["kind"] for entry in artifact_index.build(ws)["entries"]}

    assert kinds <= set(artifact_kinds.indexed_kinds())
    assert {"planning", "rcm", "finding", "table"} <= kinds


def test_the_index_refuses_a_kind_the_registry_does_not_know():
    with pytest.raises(KeyError, match="Unregistered artifact kind 'checklist'"):
        artifact_index._entry("checklist", "C-1", "Branch visit", {})


def test_every_kind_hashes_and_an_unknown_one_is_named(workspace_with_data):
    # File model 1d: a kind cannot be declared without saying what it hashes
    # to, so anything stamped against it can have its currency assessed.
    assert artifact_hashes.projectable_kinds() == set(artifact_kinds.KIND_BY_NAME)
    with pytest.raises(WorkspaceError, match="not an artifact kind"):
        artifact_hashes.artifact_projection(workspace_with_data, "checklist:C-1")
    # A fixed-id kind still refuses an id it does not have.
    with pytest.raises(WorkspaceError, match="Unsupported parent reference"):
        artifact_hashes.artifact_projection(workspace_with_data, "planning:nothing")
    with pytest.raises(WorkspaceError, match="Unsupported parent reference"):
        artifact_hashes.artifact_projection(workspace_with_data, "report:nothing")
    # Declared fixed report ids project normally.
    assert artifact_hashes.parent_hashes(workspace_with_data, ["report:working", "report:draft"])
    # An absent artifact of a known kind hashes as absent rather than failing.
    hashes = artifact_hashes.parent_hashes(
        workspace_with_data, ["working_paper:RCM-NONE", "template:finding"]
    )
    assert set(hashes) == {"working_paper:RCM-NONE", "template:finding"}


def test_every_viewer_is_a_frontend_destination():
    source = (FRONTEND / "composables" / "useWorkspaceNavigation.ts").read_text(encoding="utf-8")
    table = source[source.index("const DESTINATIONS"):]
    table = table[: table.index("\n}\n")]
    destinations = set(re.findall(r"^\s*'?([a-z][a-z-]*)'?\s*:\s*\{", table, re.MULTILINE))
    assert {"apm", "rcm", "findings"} <= destinations
    viewers = {kind.viewer for kind in artifact_kinds.KINDS if kind.viewer}
    assert viewers - destinations == set()


def test_members_name_a_registered_parent_and_bundles_a_label():
    for kind in artifact_kinds.KINDS:
        if kind.shape == "member":
            assert artifact_kinds.is_registered(kind.parent)
        if kind.shape == "bundle":
            assert kind.bundle_label
