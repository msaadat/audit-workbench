"""A risk the matrix shows no control for reaches the findings.

A row of the risk and control matrix is a requirement — this risk is to be
controlled — and its control is the entity's answer. A row whose control says
"No control identified" is a gap in design, and the roll-up raises it as one:
an observation keyed ``control_gap:<row id>`` under the row's criterion, the
row concluded ``no_control`` whatever its tests found, and what those tests
flagged folded into the gap's finding rather than drafted as a control that
failed. Writing a control on the row resolves the observation.
"""

from __future__ import annotations

from app import control_gaps, data_tests, findings, llm, rcm_execution, report, workspaces
from app.agent import runner
from app.agent.capabilities import REGISTRY
from app.agent.capabilities import _shared
from app.agent.context import adapters
from app.agent.executors import EXECUTORS, ExecutorRequest
from app.agent.executors.reporting import FindingExecutorTarget
from app.workspace_transactions import parent_hashes

from conftest import FakeAgentLLM, wait_run

ROLLED_UP = REGISTRY.get("results.rolled_up")
NARRATIVE = (
    "## Condition\n\nNo control over duplicate payment was identified in the "
    "policies read; two payments of invoice 1006 were found.\n\n"
    "## Criteria\n\nAn invoice is paid once.\n\n"
    "## Root Cause\n\n_Root cause pending auditor follow-up._\n\n"
    "## Risk\n\nDuplicate payments may go undetected.\n\n"
    "## Recommendation\n\nDesign and implement a duplicate-invoice check, then "
    "test it; recover the duplicate payment.\n"
)
DRAFT = {"title": "No control over duplicate payment", "severity": "high", "narrative": NARRATIVE}


def _gap_row(ws, control: str = control_gaps.NO_CONTROL_TEXT) -> dict:
    return ws.add_rcm(
        {
            "process": "Accounts payable",
            "risk": "Duplicate invoices may be paid",
            "control": control,
            "risk_rating": "high",
            "control_attributes": [{
                "key": "single_payment", "assertion": "Existence",
                "requirement": "An invoice is paid once.",
                "evidence_kind": "tabular_population",
            }],
        }
    )


def _test(ws, row, *, table: str, column: str) -> dict:
    test = data_tests.create(
        ws,
        {
            "title": f"Duplicates on {table}",
            "objective": "Identify repeated identifiers.",
            "engine": "analytics",
            "table_refs": [table],
            "rcm_id": row["id"],
            "spec": {"test_id": "duplicates", "params": {"columns": [column]}},
        },
    )
    data_tests.run(ws, test["id"])
    return test


def _gaps(ws) -> list[dict]:
    return [
        item for item in ws.observations
        if item.get("classification") == rcm_execution.CONTROL_GAP_CLASSIFICATION
    ]


def _row(ws, row_id: str) -> dict:
    return next(row for row in ws.rcm if row["id"] == row_id)


def test_the_marker_is_the_control_text_said_whole():
    assert control_gaps.no_control({"control": "No control identified"})
    assert control_gaps.no_control({"control": " no controls identified. "})
    assert control_gaps.no_control({"control": "None"})
    assert control_gaps.no_control({"control_description": "Nil"})
    # Blank is unknown, not absent; a compensating control is a control.
    assert not control_gaps.no_control({"control": ""})
    assert not control_gaps.no_control({})
    assert not control_gaps.no_control(
        {"control": "No control identified, but the manager reviews the ledger monthly"}
    )
    assert control_gaps.row_id_of(control_gaps.ref("RCM-7")) == "RCM-7"
    assert control_gaps.row_id_of("answer:RCM-7") == ""


def test_a_risk_with_no_control_is_an_observation_and_never_effective(workspace_with_data):
    ws = workspace_with_data
    row = _gap_row(ws)
    # A test of the risk itself that finds nothing: once, this concluded the
    # control that does not exist "effective".
    _test(ws, row, table="customers", column="id")
    assert ROLLED_UP.readiness(ws, {}).state == "missing"

    rcm_execution.rollup(ws)

    (gap,) = _gaps(ws)
    key = control_gaps.ref(row["id"])
    assert gap["execution_ref"] == gap["observation_key"] == key
    assert gap["rcm_id"] == row["id"] and gap["test_id"] == ""
    assert gap["criterion_ref"] == f"rcm:{row['id']}"
    assert gap["outcome"] == "exception" and gap["exception_count"] == 1
    assert gap["summary"] == "No control identified — Duplicate invoices may be paid."
    assert [anchor["source_kind"] for anchor in gap["evidence_refs"]] == [control_gaps.KIND]
    rollup = _row(ws, row["id"])["execution_rollup"]
    assert rollup["control_conclusion"] == control_gaps.CONCLUSION
    assert rollup["completed"] == 1
    assert ROLLED_UP.readiness(ws, {}).state == "satisfied"
    assert rcm_execution.control_gap_observations_current(ws)
    # Draftable with no test behind it: the row is the procedure's result.
    assert _shared.eligible_observations(ws, {}) == [gap]
    assert findings.observation_support_issues(ws, gap) == []
    # A second roll-up over the same matrix changes nothing.
    revision = ws.reload().revision
    rcm_execution.rollup(ws.reload())
    assert ws.reload().revision == revision


def test_a_tests_exceptions_on_the_row_are_folded_into_the_gap(workspace_with_data):
    ws = workspace_with_data
    row = _gap_row(ws)
    test = _test(ws, row, table="transactions", column="invoice_no")

    rcm_execution.rollup(ws)

    (gap,) = _gaps(ws)
    (exception,) = [item for item in ws.observations if item.get("test_id") == test["id"]]
    assert exception["outcome"] == "exception"
    assert exception["covered_by"] == gap["id"]
    # One finding to draft: the gap, standing on what its test found.
    assert _shared.eligible_observations(ws, {}) == [gap]
    assert _row(ws, row["id"])["execution_rollup"]["control_conclusion"] == "no_control"

    material = adapters._finding_observation_material(ws, gap)
    assert material["kind"] == control_gaps.KIND
    result = material["execution"]["immutable_execution_result"]
    assert result["assessment"] == "control gap"
    assert result["verdict"] == "No control identified"
    assert result["control_objective"] == "An invoice is paid once."
    assert result["risk_rating"] == "high"
    assert result["tests_completed_on_the_risk"] == 1
    (occurred,) = result["risk_occurred"]
    assert occurred["test"] == test["title"] and occurred["exception_count"] == exception["exception_count"]
    assert material["exception_rows"] is not None
    assert material["test_projection"]["title"] == "Identification of the control over the risk"
    assert material["row_projection"]["control_objective"] == "An invoice is paid once."


def test_writing_a_control_resolves_the_gap_and_clears_its_marks(workspace_with_data):
    ws = workspace_with_data
    row = _gap_row(ws)
    test = _test(ws, row, table="transactions", column="invoice_no")
    rcm_execution.rollup(ws)
    (gap,) = _gaps(ws)
    finding = findings.add(
        ws,
        {**DRAFT, "source_observation_id": gap["id"], **findings.observation_references(ws, gap)},
    )
    assert findings.support_issues(ws, finding) == []

    ws.update_rcm(row["id"], {"control": "Duplicate invoice validation"})
    ws = ws.reload()

    # Until the roll-up runs, the finding already says its gap moved.
    assert any("no longer shows the risk with no control" in issue for issue in findings.support_issues(ws, finding))
    assert ROLLED_UP.readiness(ws, {}).state == "missing"
    rcm_execution.rollup(ws)
    (gap,) = _gaps(ws)
    assert gap["outcome"] == "resolved"
    (exception,) = [item for item in ws.observations if item.get("test_id") == test["id"]]
    assert not exception.get("covered_by")
    # The test's exception is now a control failing, drafted on its own.
    assert _shared.eligible_observations(ws, {}) == [exception]
    assert _row(ws, row["id"])["execution_rollup"]["control_conclusion"] != "no_control"
    assert rcm_execution.control_gap_observations_current(ws)


def test_a_finding_drafted_before_the_gap_is_told_it_is_folded_not_duplicated(workspace_with_data):
    ws = workspace_with_data
    row = _gap_row(ws, control="Duplicate invoice validation")
    test = _test(ws, row, table="transactions", column="invoice_no")
    rcm_execution.rollup(ws)
    (exception,) = [item for item in ws.observations if item.get("test_id") == test["id"]]
    earlier = findings.add(
        ws,
        {**DRAFT, "title": "Duplicate invoice validation failed",
         "source_observation_id": exception["id"],
         **findings.observation_references(ws, exception)},
    )
    assert findings.support_issues(ws, earlier) == []

    ws.update_rcm(row["id"], {"control": "No control identified"})
    ws = ws.reload()
    rcm_execution.rollup(ws)

    (gap,) = _gaps(ws)
    issues = findings.support_issues(ws, earlier)
    (issue,) = [value for value in issues if "covered by" in value]
    assert f"missing-control observation {gap['id']}" in issue
    assert "duplicate" not in issue
    exception = next(item for item in ws.observations if item["id"] == exception["id"])
    assert any(
        "missing-control observation" in value
        for value in findings.observation_support_issues(ws, exception)
    )


def test_a_hand_made_row_states_its_objective_from_the_risk(workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({"process": "Payroll", "risk": "Ghost employees may be paid",
                      "control": "No control identified"})
    # The default attribute repeats the control text, which is no objective.
    assert control_gaps.control_objective(row) == ""
    rcm_execution.rollup(ws)
    (gap,) = _gaps(ws)
    material = adapters._finding_observation_material(ws, gap)
    assert material["test_projection"]["criteria"] == "Ghost employees may be paid"


def test_removing_the_row_resolves_its_gap(workspace_with_data):
    ws = workspace_with_data
    row = _gap_row(ws)
    rcm_execution.rollup(ws)
    ws.remove_rcm(row["id"])
    ws = ws.reload()
    assert not rcm_execution.control_gap_observations_current(ws)

    rcm_execution.rollup(ws)

    assert [item["outcome"] for item in _gaps(ws)] == ["resolved"]


def test_the_finding_executor_cites_the_gap_and_the_tests_folded_into_it(workspace_with_data):
    ws = workspace_with_data
    row = _gap_row(ws)
    test = _test(ws, row, table="transactions", column="invoice_no")
    rcm_execution.rollup(ws)
    (gap,) = _gaps(ws)
    request = ExecutorRequest(
        executor_id="reporting.finding",
        capability_id="findings.drafted",
        unit_id=f"finding:{gap['id']}",
        proposal={"finding": DRAFT},
        expected_revision=ws.revision,
        expected_parents=parent_hashes(ws, [f"observation:{gap['id']}"]),
        activity={"artifact_refs": [f"observation:{gap['id']}"]},
    )
    target = FindingExecutorTarget(ws, "run-gap", gap["id"])

    EXECUTORS.execute(request, target)

    (committed,) = target.workspace.findings
    assert committed["rcm_refs"] == [row["id"]]
    assert f"rcm:{row['id']}" in committed["criteria_refs"]
    assert control_gaps.ref(row["id"]) in committed["execution_refs"]
    assert committed["test_refs"] == [test["id"]]
    assert {anchor["source_kind"] for anchor in committed["evidence_refs"]} >= {control_gaps.KIND}
    assert findings.support_issues(target.workspace, committed) == []


def test_the_report_counts_risks_with_no_control_apart_from_controls(workspace_with_data):
    ws = workspace_with_data
    _gap_row(ws)
    ws.add_rcm({"process": "Accounts payable", "risk": "Payments to unapproved vendors",
                "control": "Vendor master approval", "risk_rating": "medium"})
    rcm_execution.rollup(ws)

    context = report.build_context(ws)

    assert context["coverage"]["risks_without_control"] == 1
    assert context["statistics"]["risks_without_control"] == 1
    work = report._recorded_work(context["statistics"])
    assert "over 1 control" in work and "1 risk with no control identified" in work
    overview = report._overview_coverage(context)
    assert overview["controls"] == 1 and overview["risks_with_no_control_identified"] == 1


def test_a_run_naming_the_row_drafts_the_gap_finding(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    ws = workspaces.create_workspace("Missing control")
    row = _gap_row(ws)
    rcm_execution.rollup(ws)
    fake = FakeAgentLLM({"agent:finding": {"finding": DRAFT}})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm, "agent_status",
        lambda: {"configured": True, "backend": "fake", "provider": "fake", "model": "fake"},
    )

    started = runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": "Draft the finding on the missing control.",
            "requested_outcomes": ["findings.drafted"],
            "target_refs": [f"rcm:{row['id']}"],
            "generation_mode": "reuse_existing",
        },
        context={"narrow_upstream": True},
    )
    run = wait_run(ws, started["id"])

    assert run["status"] == "completed", run.get("error") or run.get("summary_markdown")
    current = workspaces.load_workspace(ws.id)
    (finding,) = current.findings
    assert finding["title"] == DRAFT["title"]
    assert finding["execution_refs"] == [control_gaps.ref(row["id"])]
    assert not finding.get("test_refs")
    assert findings.support_issues(current, finding) == []
    assert [call["tag"] for call in fake.calls] == ["agent:finding"]
    (call,) = fake.calls
    prompt = "\n".join(str(message.get("content") or "") for message in call["messages"][1:])
    assert "No control identified" in prompt and "An invoice is paid once." in prompt


def test_incomplete_document_test_on_gap_row_does_not_fail_gap_finding_support(workspace_with_data):
    """A Document Test in review_required on a missing-control row must not be
    folded into the gap finding's execution_refs and trigger support failure."""
    from app import doc_tests
    from app.agent.executors import reporting as reporting_executor

    ws = workspace_with_data
    row = _gap_row(ws)
    dt = doc_tests.create_test(
        ws,
        {
            "title": "Review SOP safeguards",
            "objective": "Check whether price reasonableness process is documented.",
            "rcm_id": row["id"],
            "procedure_type": "design_review",
            "assertions": [{"id": "A1", "question": "Is price assessment documented?"}],
        },
    )
    dt["status"] = "review_required"
    doc_tests.save_test(ws, dt)
    rcm_execution.rollup(ws)
    (gap,) = _gaps(ws)
    ws.observations.append(
        {
            "id": "OBS-INCOMPLETE-DT",
            "rcm_id": row["id"],
            "criterion_ref": f"rcm:{row['id']}",
            "test_id": dt["id"],
            "execution_ref": f"doctest:{dt['id']}",
            "outcome": "exception",
            "exception_count": 1,
            "summary": "1 exception and 1 inconclusive item.",
            "covered_by": gap["id"],
        }
    )
    ws.save()

    assert findings.folded_control_gap_observations(ws, gap["id"]) == []
    material = adapters._finding_observation_material(ws, gap)
    result = material["execution"]["immutable_execution_result"]
    assert result["tests_completed_on_the_risk"] == 0
    assert result["risk_occurred"] == []

    target = reporting_executor.FindingExecutorTarget(ws, "run-gap-incomplete", gap["id"])
    request = ExecutorRequest(
        executor_id="reporting.finding",
        capability_id="findings.drafted",
        unit_id=f"finding:{gap['id']}",
        proposal={"finding": DRAFT},
        expected_revision=ws.revision,
        expected_parents=parent_hashes(ws, [f"observation:{gap['id']}"]),
        activity={"artifact_refs": [f"observation:{gap['id']}"]},
    )
    reporting_executor.execute_finding(request, target)
    (committed,) = target.workspace.findings
    assert committed["execution_refs"] == [control_gaps.ref(row["id"])]
    assert not committed.get("test_refs")
    assert findings.support_issues(target.workspace, committed) == []
