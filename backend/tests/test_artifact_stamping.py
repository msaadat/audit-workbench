"""File model steps 1c and 1d: commits stamp one provenance block, edits keep
it, and every listed artifact can say whether its inputs have moved.
"""

from __future__ import annotations

from types import SimpleNamespace

from app import (
    artifact_currency,
    artifact_provenance,
    cycle_rulesets,
    data_tests,
    doc_tests,
    document_schemas,
    documents,
    findings,
    markdown_artifacts,
)
from app.agent import action_tools
from app.agent.executors import EXECUTORS, ExecutorRequest
from app.agent.executors import analysis as analysis_executors
from app.agent.executors.planning import RCM_PARENT_REF, RcmExecutorTarget
from app.agent.executors.reporting import FindingExecutorTarget
from app.agent.executors.tests import TestGenerateExecutorTarget
from app.workspace_transactions import parent_hashes
from conftest import stamp_planning_cycle, wait_run
from test_agent_loop import APM_DRAFT, configured
from test_agent_planning_executor import _rcm_request, _rcm_row, _rcm_workspace
from test_agent_tests_generate_executor import (
    _data_test as _gen_data_test,
    _document_test as _gen_document_test,
    _request as _gen_request,
    _workspace as _gen_workspace,
)
from test_finding_consolidation import CONSOLIDATED_NARRATIVE, _lead_and_member, _two_drafts


def _drafted_row():
    workspace = _rcm_workspace("Stamping")
    request = _rcm_request(workspace, [_rcm_row()])
    target = RcmExecutorTarget(workspace, "run-rcm")
    EXECUTORS.execute(request, target)
    return target.workspace.reload(), target.workspace.rcm[0], request


# --------------------------------------------------------------------------- #
# 1c — the block on write
# --------------------------------------------------------------------------- #
def test_a_stamp_names_the_work_and_derives_from_the_commit_guard():
    request = SimpleNamespace(
        capability_id="planning.rcm_ready",
        unit_id="rcm",
        executor_id="planning.rcm",
        proposal_hash="sha256:" + "a" * 64,
        expected_parents={"planning:apm": "p1"},
        activity={"producer": {"worker_id": "planning.rcm", "worker_definition_hash": "sha256:w"}},
    )

    block = artifact_provenance.stamp(request, run_id="run-1")
    narrower = artifact_provenance.stamp(request, run_id="run-1", derived_from={"rcm:R-1": "x"})

    assert block["schema"] == artifact_provenance.STAMP_SCHEMA
    assert block["produced_by"] == {
        "by": "agent", "run_id": "run-1", "capability": "planning.rcm_ready",
        "unit_id": "rcm", "executor": "planning.rcm", "worker": "planning.rcm",
        "worker_hash": "sha256:w", "proposal_hash": "sha256:" + "a" * 64,
    }
    assert block["derived_from"] == {"planning:apm": "p1"}
    assert narrower["derived_from"] == {"rcm:R-1": "x"}


def test_a_drafted_row_carries_the_block_beside_its_legacy_stamp():
    workspace, row, _request = _drafted_row()

    block = row["provenance"]
    assert block["produced_by"]["by"] == "agent"
    assert block["produced_by"]["run_id"] == "run-rcm"
    assert block["produced_by"]["capability"] == "planning.rcm_ready"
    # The same guard the legacy field holds, so reading either agrees.
    assert block["derived_from"] == row["workflow_parents"]
    assert artifact_provenance.parents_of(row) == row["workflow_parents"]
    read = artifact_provenance.provenance("rcm", row)
    assert read["source"] == "stamped" and read["coverage"] == "parents"


def test_stamping_is_not_a_change_of_what_the_artifact_asserts():
    workspace, row, _request = _drafted_row()
    before = parent_hashes(workspace, [f"rcm:{row['id']}"])

    workspace.rcm[0]["provenance"] = {**row["provenance"], "at": "2030-01-01T00:00:00+00:00"}

    assert parent_hashes(workspace, [f"rcm:{row['id']}"]) == before


def test_a_person_editing_a_row_keeps_what_it_was_derived_from():
    workspace, row, _request = _drafted_row()
    drafted = dict(row["provenance"])

    edited = workspace.update_rcm(row["id"], {"control": "Two-person duplicate review"})

    assert edited["provenance"]["produced_by"] == drafted["produced_by"]
    assert edited["provenance"]["derived_from"] == drafted["derived_from"]
    assert edited["provenance"]["edited_by"]["by"] == "person"
    # Marking a row reviewed is sign-off, not an edit of what it says.
    reviewed = workspace.update_rcm(row["id"], {"review_status": "reviewed"})
    assert reviewed["provenance"]["edited_by"] == edited["provenance"]["edited_by"]


def test_what_a_person_writes_from_nothing_is_theirs(workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({"process": "Payments", "risk": "Duplicate payment", "control": "Check"})
    finding = findings.add(ws, {"title": "Late approvals"})
    table = ws.table_names()[0]
    test = data_tests.create(ws, {
        "title": "Count rows", "objective": "Count", "engine": "polars",
        "spec": {"schema_version": 2, "steps": [{
            "label": "Count", "instruction": "Count", "table_refs": [table],
            "code": f"result = {table}.select(pl.len())",
        }]},
    })
    doc_test = doc_tests.create_test(ws, {"title": "Check approvals", "kind": "vouching"})
    analysis = ws.add_analysis({
        "title": "Check rows", "kind": "python", "table": table,
        "spec": {"code": f"result = {table}.select(pl.len())"},
    })

    for record in (row, finding, test, doc_test, analysis):
        assert record["provenance"]["produced_by"]["by"] == "person"
        assert record["provenance"]["derived_from"] == {}
        assert "edited_by" not in record["provenance"]


def test_confirming_a_finding_is_not_an_edit_of_it(workspace_with_data):
    ws = workspace_with_data
    finding = findings.add(ws, {"title": "Late approvals"})
    first = dict(finding["provenance"])
    assert "edited_by" not in first

    findings.update(ws, finding["id"], {"cause_pending": True})
    assert next(f for f in ws.findings if f["id"] == finding["id"])["provenance"] == first

    findings.update(ws, finding["id"], {"severity": "low"})
    assert next(f for f in ws.findings if f["id"] == finding["id"])["provenance"]["edited_by"]["by"] == "person"


def test_agent_action_edits_record_agent_not_person(workspace_with_data):
    ws = workspace_with_data
    finding = findings.add(ws, {"title": "Late approvals", "narrative": "## Condition\nOld.\n"})
    table = ws.table_names()[0]
    dtest = data_tests.create(ws, {
        "title": "Count rows", "objective": "Count", "engine": "polars",
        "spec": {"schema_version": 2, "steps": [{
            "label": "Count", "instruction": "Count", "table_refs": [table],
            "code": f"result = {table}.select(pl.len())",
        }]},
    })
    doctest = doc_tests.create_test(ws, {"title": "Check approvals", "kind": "vouching"})
    analysis = ws.add_analysis({
        "title": "Check rows", "kind": "python", "table": table,
        "spec": {"code": f"result = {table}.select(pl.len())"},
    })

    findings.update(ws, finding["id"], {"severity": "low"}, agent=True, run_id="run-a")
    data_tests.update(ws, dtest["id"], {"title": "Count rows 2"}, agent=True, run_id="run-a")
    doc_tests.update_test(ws, doctest["id"], {"title": "Check approvals 2"}, agent=True, run_id="run-a")
    ws.update_analysis(analysis["id"], {"title": "Check rows 2"}, agent=True, run_id="run-a")
    reloaded = ws.reload()
    for rec in (
        next(f for f in reloaded.findings if f["id"] == finding["id"]),
        next(t for t in reloaded.data_tests if t["id"] == dtest["id"]),
        doc_tests.load_test(reloaded, doctest["id"]),
        next(a for a in reloaded.analyses if a["id"] == analysis["id"]),
    ):
        assert rec["provenance"]["produced_by"]["by"] == "person"
        assert rec["provenance"]["edited_by"]["by"] == "agent"
        assert rec["provenance"]["edited_by"]["run_id"] == "run-a"

    # markdown_artifacts.edit with run_id also stamps the agent run, not a person.
    text, _ = markdown_artifacts.document_text(reloaded, f"finding:{finding['id']}")
    markdown_artifacts.edit(
        reloaded,
        f"finding:{finding['id']}",
        "Old.",
        "New.",
        expected_sha1=markdown_artifacts.text_sha1(text),
        run_id="run-md",
    )
    updated_finding = next(f for f in reloaded.reload().findings if f["id"] == finding["id"])
    assert updated_finding["provenance"]["edited_by"]["by"] == "agent"
    assert updated_finding["provenance"]["edited_by"]["run_id"] == "run-md"


def test_analysis_definitions_executor_persists_provenance_to_disk(workspace_with_data):
    ws = workspace_with_data
    table = ws.table_names()[0]
    ref = f"table:{table}"
    request = ExecutorRequest(
        executor_id=analysis_executors.DEFINITIONS_EXECUTOR_ID,
        capability_id="analysis.definitions_ready",
        unit_id=f"definition:{table}",
        proposal={
            "analyses": [
                {
                    "title": "Non-empty rows",
                    "kind": "python",
                    "frame": table,
                    "semantic_id": "non_empty_rows",
                    "spec": {"code": f"result = {table}.head(1)"},
                }
            ]
        },
        expected_revision=ws.revision,
        expected_parents=parent_hashes(ws, [ref]),
        activity={"producer": {"worker_id": "analysis.definitions", "worker_definition_hash": "sha256:w"}},
    )
    target = analysis_executors.AnalysisDefinitionExecutorTarget(ws, "run-ana", {table: None})

    EXECUTORS.execute(request, target)
    reloaded = target.workspace.reload()
    saved = next(item for item in reloaded.analyses if item.get("semantic_id") == "non_empty_rows")
    assert saved["provenance"]["produced_by"]["run_id"] == "run-ana"
    assert saved["provenance"]["produced_by"]["worker"] == "analysis.definitions"
    assert saved["provenance"]["derived_from"] == request.expected_parents


def test_test_generation_executor_persists_provenance_on_data_and_doc_tests():
    workspace, rcm_id, doc_id = _gen_workspace("Stamp tests")
    request = _gen_request(workspace, rcm_id, [_gen_data_test(), _gen_document_test(doc_id)])
    target = TestGenerateExecutorTarget(workspace, "run-tests", rcm_id)

    EXECUTORS.execute(request, target)
    reloaded = target.workspace.reload()
    expected_parents = parent_hashes(reloaded, [f"rcm:{rcm_id}"])
    dt = reloaded.data_tests[0]
    doct = doc_tests.load_test(reloaded, doc_tests.list_tests(reloaded)[0]["id"])
    for record in (dt, doct):
        assert record["provenance"]["produced_by"]["run_id"] == "run-tests"
        assert record["provenance"]["derived_from"] == expected_parents


def test_consolidated_lead_redraft_stamps_member_observations(workspace_with_data):
    ws = _two_drafts(workspace_with_data)
    lead, member = _lead_and_member(ws)
    findings.consolidate(
        ws, finding_ids=[lead["id"], member["id"]], lead_id=lead["id"], relation="shared_cause"
    )
    ws = ws.reload()
    lead = next(item for item in ws.findings if item["id"] == lead["id"])
    lead_obs = lead["source_observation_id"]
    member_obs = member["source_observation_id"]
    request = ExecutorRequest(
        executor_id="reporting.finding",
        capability_id="findings.drafted",
        unit_id=f"finding:{lead_obs}",
        proposal={
            "finding": {
                "title": "Redrafted lead",
                "severity": "high",
                "narrative": CONSOLIDATED_NARRATIVE,
                "cause_pending": False,
            }
        },
        expected_revision=ws.revision,
        expected_parents=parent_hashes(ws, [f"observation:{lead_obs}"]),
        activity={"artifact_refs": [f"observation:{lead_obs}"]},
    )
    target = FindingExecutorTarget(
        ws, "run-redraft", lead_obs, named_by_request=True, lead_finding_id=lead["id"]
    )
    before = ws.revision

    EXECUTORS.execute(request, target)
    reloaded = target.workspace.reload()
    # Single save for the redraft rather than a double revision bump.
    assert reloaded.revision == before + 1
    committed = next(item for item in reloaded.findings if item["id"] == lead["id"])
    assert set(committed["provenance"]["derived_from"]) == {
        f"observation:{lead_obs}",
        f"observation:{member_obs}",
    }
    assert artifact_currency.assess(reloaded, committed)["state"] == "current"

    # Mutating the member observation turns the redrafted lead stale.
    obs = next(row for row in reloaded.observations if row["id"] == member_obs)
    obs["summary"] = "Updated exception summary"
    reloaded.save()
    stale = artifact_currency.assess(reloaded.reload(), committed)
    assert stale == {"state": "stale", "moved": [f"observation:{member_obs}"]}


def test_cycle_ruleset_save_does_not_stamp_agent_proposal_as_person(workspace_with_data):
    ws = workspace_with_data
    table = ws.table_names()[0]
    column = ws.get_frame(table).columns[0]
    documents.add_document(ws, "inv.txt", b"Invoice 1")
    document_schemas.save_schema(
        ws,
        "vendor_invoice",
        [
            {"name": "invoice_no", "label": "Invoice No", "value_type": "identifier", "role": "identifier"},
            {"name": "total_amount", "label": "Total", "value_type": "amount", "role": "attribute"},
        ],
    )
    document_schemas.save_schema(
        ws,
        "purchase_order",
        [
            {"name": "order_no", "label": "Order No", "value_type": "identifier", "role": "identifier"},
            {"name": "total_amount", "label": "Total", "value_type": "amount", "role": "attribute"},
        ],
    )
    payload = {
        "cycle_label": "Procure to Pay",
        "roles": [
            {"name": "invoice", "document_type": "vendor_invoice", "cardinality": "one"},
            {"name": "order", "document_type": "purchase_order", "cardinality": "one"},
        ],
        "anchor": {"table": table, "column": column, "role": "invoice", "field": "invoice_no"},
        "join_keys": [
            {
                "id": "jk_inv",
                "left": {"role": "invoice", "field": "invoice_no"},
                "right": {"role": "order", "field": "order_no"},
                "match": "normalized_equal",
                "rationale": "Match invoice to order.",
            }
        ],
        "assertions": [
            {
                "id": "as_total",
                "requirement": "Totals must agree.",
                "label": "Totals agree",
                "left": {"role": "invoice", "field": "total_amount"},
                "right": {"role": "order", "field": "total_amount"},
            }
        ],
    }

    agent_record = cycle_rulesets.save(ws, payload, proposed_by="agent")
    assert "provenance" not in agent_record
    assert artifact_provenance.provenance("cycle_ruleset", agent_record)["produced_by"]["by"] == "agent"

    person_record = cycle_rulesets.save(ws, payload, proposed_by="auditor")
    assert person_record["provenance"]["produced_by"]["by"] == "person"
    assert "edited_by" not in person_record["provenance"]


def test_a_workflow_run_stamps_the_worker_that_wrote_the_memorandum(
    monkeypatch, workspace_with_data
):
    from app.agent import runner

    configured(monkeypatch, lambda _user: {"content": "done"}, {"agent:apm": APM_DRAFT})
    ws = workspace_with_data
    ws.update_planning({"context": {"objective": "Assess payments", "scope": "Accounts payable"}})

    started = runner.start_command_run(
        ws, "auto", {"text": "Draft the memorandum.", "requested_outcomes": ["planning.apm_ready"]}
    )
    run = wait_run(ws, started["id"], timeout=90)
    assert run["status"] == "completed", run.get("error")

    block = ws.reload().planning["provenance"]
    assert block["produced_by"]["run_id"] == run["id"]
    assert block["produced_by"]["capability"] == "planning.apm_ready"
    assert block["produced_by"]["worker"]
    assert block["produced_by"]["worker_hash"].startswith("sha256:")
    assert block["derived_from"] == ws.reload().planning["workflow_parents"]


# --------------------------------------------------------------------------- #
# 1d — currency for every listed artifact
# --------------------------------------------------------------------------- #
def test_a_row_is_current_until_a_parent_it_holds_moves():
    workspace, row, _request = _drafted_row()
    session = action_tools.ActionToolSession(workspace, [])

    fresh = session.dispatch("get_artifact", {"ref": f"rcm:{row['id']}"})["currency"]
    assert fresh["state"] == "current"
    # The memorandum is recorded but live: editing it holds nothing stale.
    assert fresh["live"] == [RCM_PARENT_REF]
    workspace.update_planning({"apm_markdown": "# Audit Planning Memorandum\n\n## Scope\nAll purchasing."})
    session = action_tools.ActionToolSession(workspace.reload(), [])
    assert session.dispatch("get_artifact", {"ref": f"rcm:{row['id']}"})["currency"]["state"] == "current"

    # A cycle designed after the row reshapes a parent the row is held to.
    stamp_planning_cycle(workspace.reload(), steps=["Accounts payable", "Payment release"])
    session = action_tools.ActionToolSession(workspace.reload(), [])
    stale = session.dispatch("get_artifact", {"ref": f"rcm:{row['id']}"})["currency"]
    assert stale == {"state": "stale", "moved": ["planning:cycle"], "live": [RCM_PARENT_REF]}

    listed = session.dispatch("list_artifacts", {"kinds": ["rcm"]})["artifacts"]
    assert listed[0]["currency"] == "stale"
    assert listed[0]["moved"] == ["planning:cycle"]


def test_an_artifact_with_no_stamp_is_unstamped_not_stale(workspace_with_data):
    ws = workspace_with_data
    session = action_tools.ActionToolSession(ws, [])
    table = ws.table_names()[0]

    read = session.dispatch("get_artifact", {"ref": f"table:{table}"})
    listed = session.dispatch("list_artifacts", {"kinds": ["table"]})["artifacts"]

    assert read["currency"] == {"state": "unstamped", "moved": []}
    assert all("currency" not in item for item in listed)


def test_a_parent_the_workspace_cannot_project_is_unverifiable(workspace_with_data):
    state = artifact_currency.assess(
        workspace_with_data, {"workflow_parents": {"planning:nothing": "x"}}
    )
    assert state["state"] == "unverifiable"
