"""Framework chunk 4a′: EDA memos are native files, several per engagement,
each recording the tables it covers."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app import analysis_memos, analysis_results, apm_analytics, workspace_manifest, workspaces
from app.agent import action_tools
from app.agent.capabilities import ANALYSIS_REGISTRY
from app.agent.context import adapters
from app.agent.executors import analysis as executors
from app.agent.executors.model import ExecutorRequest
from app.main import create_app
from app.workspace_transactions import parent_hashes

DUPLICATES = {"test": "duplicates", "params": {"columns": ["invoice_no"]}}
CUSTOMERS = {"test": "duplicates", "params": {"columns": ["id"]}}
MEMO = "Lead.\n\n## Data received and its limitations\n\nTwo tables.\n"


def _saved(ws, table: str, title: str, spec: dict) -> dict:
    analysis = ws.add_analysis({"kind": "analytics", "table": table, "title": title, "spec": spec})
    analysis_results.execute_and_record(ws, analysis["id"])
    return analysis


def _capability():
    return next(item for item in ANALYSIS_REGISTRY.all() if item.id == "analysis.summarized")


def test_the_single_memo_migrates_into_the_default_memo_file(workspace_with_data):
    ws = workspace_with_data
    legacy = ws.root / "Analyses" / ".summary.json"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_text(json.dumps({
        "markdown": MEMO, "basis_sha1": "b", "generated_at": "2026-08-07", "run_id": "run-1",
        "cited_analysis_ids": ["A-1"],
    }))
    revision = workspace_manifest.read_revision(ws.root)

    memo = analysis_memos.default(workspaces.load_workspace(ws.id))

    assert memo["id"] == "current" and memo["title"] == "EDA memo" and memo["tables"] is None
    assert memo["markdown"] == MEMO and memo["cited_analysis_ids"] == ["A-1"]
    assert memo["path"] == "Files/Analysis/EDA memo.md"
    assert (ws.root / memo["path"]).read_text() == MEMO
    assert not legacy.exists()
    (row,) = workspace_manifest.read_files(ws.root)
    assert row["kind"] == "analysis_summary" and row["content_type"] == "markdown"
    assert workspace_manifest.read_revision(ws.root) == revision


def test_a_memo_scope_is_its_imported_tables(workspace_with_data):
    ws = workspace_with_data
    assert analysis_memos.scope_of(ws, None) is None
    assert analysis_memos.scope_of(ws, []) is None
    assert analysis_memos.scope_of(ws, ["transactions", "customers"]) is None
    assert analysis_memos.scope_of(ws, ["transactions"]) == ("transactions",)
    scoped = analysis_memos.memo_id(("transactions",))
    assert scoped.startswith("M-") and scoped == analysis_memos.memo_id(("transactions",))
    assert analysis_memos.memo_id(None) == "current"
    assert analysis_memos.title_for(("transactions",)) == "EDA memo – transactions"


def test_a_scoped_memo_is_stale_only_when_its_own_results_move(workspace_with_data):
    ws = workspace_with_data
    _saved(ws, "transactions", "Duplicate invoices", DUPLICATES)
    fresh = workspaces.load_workspace(ws.id)
    scoped = ("transactions",)
    analysis_memos.put(fresh, {
        "id": analysis_memos.memo_id(scoped), "tables": list(scoped), "markdown": MEMO,
        "basis_sha1": analysis_memos.basis_digest(fresh, scoped),
    })
    analysis_memos.put(fresh, {"markdown": MEMO, "basis_sha1": analysis_memos.basis_digest(fresh, None)})
    fresh.save()

    _saved(workspaces.load_workspace(ws.id), "customers", "Duplicate customers", CUSTOMERS)
    later = workspaces.load_workspace(ws.id)
    by_id = {memo["id"]: memo for memo in analysis_memos.memos(later)}

    assert analysis_memos.is_current(later, by_id[analysis_memos.memo_id(scoped)])
    assert not analysis_memos.is_current(later, by_id["current"])
    assert [memo["id"] for memo in analysis_memos.memos(later)][0] == "current"


def test_a_run_naming_its_tables_writes_that_tables_memo(workspace_with_data):
    ws = workspace_with_data
    _saved(ws, "transactions", "Duplicate invoices", DUPLICATES)
    _saved(workspaces.load_workspace(ws.id), "customers", "Duplicate customers", CUSTOMERS)
    fresh = workspaces.load_workspace(ws.id)
    capability = _capability()
    scope = {"tables": ["transactions"]}
    scoped_id = analysis_memos.memo_id(("transactions",))

    readiness = capability.readiness(fresh, scope)
    assert readiness.state == "missing" and readiness.details["memo"] == scoped_id
    assert readiness.details["analyses"] == 1
    (unit,) = capability.expand_units(fresh, scope)
    assert unit.parent_refs == (f"analysis_summary:{scoped_id}",)
    # An unscoped run is the default memo's, as it always was.
    (default_unit,) = capability.expand_units(fresh, {})
    assert default_unit.id == "analysis_summary" and default_unit.parent_refs == ("analysis_summary:current",)

    ref = analysis_memos.ref(scoped_id)
    request = ExecutorRequest(
        executor_id=executors.SUMMARY_EXECUTOR_ID, capability_id="analysis.summarized", unit_id=unit.id,
        proposal={"markdown": MEMO, "cited_analysis_ids": []},
        expected_revision=fresh.revision, expected_parents=parent_hashes(fresh, [ref]),
    )
    target = executors.AnalysisSummaryExecutorTarget(fresh, "run-1", memo_id=scoped_id, tables=("transactions",))
    executors.execute_analysis_summary(request, target)

    stored = workspaces.load_workspace(ws.id)
    memo = analysis_memos.get(stored, scoped_id)
    assert memo["title"] == "EDA memo – transactions" and memo["tables"] == ["transactions"]
    assert memo["path"] == "Files/Analysis/EDA memo – transactions.md"
    assert (ws.root / memo["path"]).read_text() == MEMO.strip() == memo["markdown"]
    assert analysis_memos.get(stored, "current") is None
    assert capability.readiness(stored, scope).state == "satisfied"
    assert capability.readiness(stored, {}).state == "missing"


def test_a_scoped_memo_is_written_from_its_own_tables_only(workspace_with_data):
    ws = workspace_with_data
    invoices = _saved(ws, "transactions", "Duplicate invoices", DUPLICATES)
    customers = _saved(workspaces.load_workspace(ws.id), "customers", "Duplicate customers", CUSTOMERS)
    fresh = workspaces.load_workspace(ws.id)

    scoped = adapters.analysis_summary_scope(fresh, tables=("transactions",))
    whole = adapters.analysis_summary_scope(fresh)

    def ids(scope):
        return {c.metadata.get("analysis_id") for c in scope.candidates[adapters.SUMMARY_RESULTS_SOURCE_ID]}

    assert ids(scoped) == {invoices["id"]}
    assert ids(whole) == {invoices["id"], customers["id"]}
    tables = {c.metadata.get("table") for c in scoped.candidates[adapters.SUMMARY_TABLE_METADATA_SOURCE_ID]}
    assert tables <= {"transactions"}


def test_the_memorandum_takes_every_memo_one_subsection_each():
    other = MEMO.replace("Two tables.", "One table.")
    memos = [("EDA memo", MEMO), ("EDA memo – transactions", other)]
    apm = "# Memo\n\n## Data analytics performed\n\nProse.\n\n## Key risks and planned response\n\nRisks.\n"

    spliced = apm_analytics.splice(apm, memos)

    assert "### EDA memo\n" in spliced and "### EDA memo – transactions" in spliced
    assert "#### Data received and its limitations" in spliced
    assert apm_analytics.state(spliced, memos) == "current"
    assert apm_analytics.state(spliced, [memos[0]]) == "stale"
    assert apm_analytics.state(spliced, [memos[0], ("EDA memo – transactions", other + "More.")]) == "stale"
    view = apm_analytics.for_model(spliced)
    assert view.count("In summary") == 2
    assert "Data received and its limitations: Two tables." in view
    assert "Data received and its limitations: One table." in view
    # One memo splices exactly as the single memo always did.
    assert apm_analytics.splice(apm, [memos[0]]) == apm_analytics.splice(apm, MEMO)


def test_every_memo_is_listed_and_read(workspace_with_data):
    ws = workspace_with_data
    _saved(ws, "transactions", "Duplicate invoices", DUPLICATES)
    fresh = workspaces.load_workspace(ws.id)
    scoped_id = analysis_memos.memo_id(("transactions",))
    analysis_memos.put(fresh, {"markdown": MEMO, "basis_sha1": "old"})
    analysis_memos.put(fresh, {
        "id": scoped_id, "tables": ["transactions"], "markdown": MEMO,
        "basis_sha1": analysis_memos.basis_digest(fresh, ("transactions",)),
    })
    fresh.save()
    client = TestClient(create_app())

    listed = client.get(f"/api/workspaces/{ws.id}/analyses/memos").json()["items"]
    assert [item["id"] for item in listed] == ["current", scoped_id]
    assert [item["stale"] for item in listed] == [True, False]
    read = client.get(f"/api/workspaces/{ws.id}/analyses/memo", params={"id": scoped_id}).json()
    assert read["tables"] == ["transactions"] and read["markdown"] == MEMO and read["stale"] is False
    assert client.get(f"/api/workspaces/{ws.id}/analyses/memo").json()["id"] == "current"
    assert client.get(f"/api/workspaces/{ws.id}/analyses/memo", params={"id": "M-NOPE"}).status_code >= 400

    session = action_tools.ActionToolSession(workspaces.load_workspace(ws.id), [])
    refs = {item["ref"] for item in session.dispatch("list_artifacts", {"kinds": ["analysis_summary"]})["artifacts"]}
    assert refs == {"analysis_summary:current", f"analysis_summary:{scoped_id}"}
    assert session.dispatch("get_artifact", {"ref": f"analysis_summary:{scoped_id}"})["record"]["tables"] == ["transactions"]

    planning = client.get(f"/api/workspaces/{ws.id}/planning").json()["planning"]
    assert [memo["id"] for memo in planning["apm_analytics"]["memos"]] == ["current", scoped_id]
