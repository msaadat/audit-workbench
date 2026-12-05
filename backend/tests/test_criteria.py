"""Framework chunk 4c: the ``criteria`` interface, with the RCM its first provider.

Findings, the report and consolidation read criteria through ``app.criteria``;
these tests hold the RCM provider to what a row says, the typed references to
the bare ids they stand beside, and the readers to the interface.
"""

from __future__ import annotations

import pytest

from app import criteria, data_tests, findings, rcm_execution, report, workspaces
from app.workspace_transactions import material_projection

from test_finding_coverage import NARRATIVE, _BY_CUSTOMER, _commit_finding, _polars_test, _row


def _second_row(ws):
    return ws.add_rcm({
        "process": "Payments",
        "risk": "Payments may be released without approval",
        "risk_rating": "medium",
        "control": "Dual release",
        "criteria": "Every payment is released by two people.",
    })


def test_a_row_is_an_item_with_its_criterion_procedures_and_result(workspace_with_data):
    ws = workspace_with_data
    row = _row(ws)
    other = _second_row(ws)
    test = _polars_test(ws, row, title="Customer C1", code=_BY_CUSTOMER)

    before = {item.ref: item for item in criteria.items(ws)}
    assert set(before) == {f"rcm:{row['id']}", f"rcm:{other['id']}"}
    item = before[f"rcm:{row['id']}"]
    assert item.kind == "rcm" and item.id == row["id"] and item.file_id == "rcm.default"
    # No stated criteria: the control is what should be true.
    assert item.criterion == "Automated validation" and item.group == "Procurement"
    assert item.semantic_id == row["semantic_id"] and item.rating == "high"
    assert item.procedure_refs == (f"datatest:{test['id']}",)
    assert item.result.state == "no_conclusion" and not item.result.concluded
    assert before[f"rcm:{other['id']}"].criterion == "Every payment is released by two people."
    assert before[f"rcm:{other['id']}"].procedures == ()

    data_tests.run_all(ws)
    rcm_execution.rollup(ws)
    after = criteria.resolve(ws, row["id"])
    assert after is not None and after.ref == item.ref
    rolled = next(r for r in ws.rcm if r["id"] == row["id"])["execution_rollup"]
    assert after.result.label == rolled["control_conclusion"]
    assert after.result.state == criteria.RCM_STATES[rolled["control_conclusion"]]
    assert after.result.exceptions == rolled["exceptions"] > 0
    # Placing an item reads no test.
    light = criteria.items(ws, procedures=False)
    assert [value.ref for value in light] == [value.ref for value in criteria.items(ws)]
    assert all(value.procedures == () for value in light)


def test_references_parse_and_name_what_they_cite():
    assert criteria.parse("RCM-1") == ("rcm", "RCM-1")
    assert criteria.parse("rcm:RCM-1") == ("rcm", "RCM-1")
    assert criteria.normalize_many(["RCM-1", "rcm:RCM-1", "", "RCM-2"]) == ["rcm:RCM-1", "rcm:RCM-2"]
    assert criteria.label("RCM-1") == "RCM row 'RCM-1'"
    assert criteria.RCM_STATES.keys() >= rcm_execution.CONCLUDED_CONTROL_CONCLUSIONS
    assert set(criteria.RCM_STATES.values()) == set(criteria.RESULT_STATES)


class _Checklist:
    """A second provider, standing in for 4d's checklist."""

    kind = "checklist"

    def ids(self, workspace):
        return ["C-1"]

    def items(self, workspace, tests):
        return [criteria.Item(ref="checklist:C-1", kind="checklist", id="C-1",
                              file_id="checklist.default", criterion="Cash is counted daily.")]


@pytest.fixture
def checklist(monkeypatch):
    monkeypatch.setitem(criteria.PROVIDERS, "checklist", _Checklist())
    monkeypatch.setattr(criteria, "KINDS", (*criteria.KINDS, "checklist"))


def test_a_findings_rows_come_from_rcm_refs_and_typed_refs_follow(checklist):
    # Every stored finding has ``rcm_refs``: it decides the RCM part, so a row
    # the frontend removed there is not kept alive by ``criteria_refs``, and
    # every other kind is read from ``criteria_refs``.
    stored = {"rcm_refs": ["RCM-2"], "criteria_refs": ["rcm:RCM-1", "checklist:C-1"]}
    assert criteria.finding_refs(stored) == ["rcm:RCM-2", "checklist:C-1"]
    assert criteria.finding_refs({"rcm_refs": ["RCM-2"], "criteria_refs": ["rcm:RCM-1"]}) == ["rcm:RCM-2"]
    # A payload with typed refs only is read from them.
    assert criteria.finding_refs({"criteria_refs": ["rcm:RCM-1"]}) == ["rcm:RCM-1"]
    record = {"rcm_refs": ["RCM-3"]}
    criteria.sync_finding_refs(record)
    assert record == {"rcm_refs": ["RCM-3"], "criteria_refs": ["rcm:RCM-3"]}
    criteria.sync_finding_refs(record, ["rcm:RCM-4", "RCM-5", "checklist:C-1"])
    assert record == {
        "rcm_refs": ["RCM-4", "RCM-5"],
        "criteria_refs": ["rcm:RCM-4", "rcm:RCM-5", "checklist:C-1"],
    }


def test_a_finding_is_written_with_both_forms_and_kept_in_step(workspace_with_data):
    ws = workspace_with_data
    row, other = _row(ws), _second_row(ws)

    added = findings.add(ws, {"title": "Typed", "criteria_refs": [f"rcm:{row['id']}"]})
    assert added["rcm_refs"] == [row["id"]]
    assert added["criteria_refs"] == [f"rcm:{row['id']}"]
    assert added["rcm_semantic_refs"] == [row["semantic_id"]]

    # What the frontend sends: bare row ids.
    changed = findings.update(ws, added["id"], {"rcm_refs": [other["id"]]})
    assert changed["criteria_refs"] == [f"rcm:{other['id']}"]
    changed = findings.update(ws, added["id"], {"criteria_refs": [row["id"], f"rcm:{other['id']}"]})
    assert changed["rcm_refs"] == [row["id"], other["id"]]
    assert set(findings.rollups(ws)["by_criterion"]) == {f"rcm:{row['id']}", f"rcm:{other['id']}"}
    assert set(findings.rollups(ws)["by_rcm"]) == {row["id"], other["id"]}

    with pytest.raises(workspaces.WorkspaceError, match="RCM row 'RCM-NOPE' does not exist"):
        findings.add(ws, {"title": "Bad", "criteria_refs": ["rcm:RCM-NOPE"]})


def test_a_finding_can_cite_a_criterion_of_another_kind(workspace_with_data, checklist):
    ws = workspace_with_data
    row = _row(ws)
    added = findings.add(ws, {"title": "Mixed", "criteria_refs": [f"rcm:{row['id']}", "checklist:C-1"]})
    assert added["rcm_refs"] == [row["id"]]

    # Editing the rows as the frontend does keeps the checklist item.
    changed = findings.update(ws, added["id"], {"rcm_refs": []})
    assert changed["criteria_refs"] == ["checklist:C-1"] and changed["rcm_refs"] == []
    assert findings.evidence_warnings(ws, changed) == []
    assert "no criteria reference" not in findings.support_issues(ws, changed)


def test_a_finding_written_before_4c_is_read_without_being_rewritten(workspace_with_data):
    ws = workspace_with_data
    row = _row(ws)
    ws.findings.append({"id": "F-OLD", "title": "Legacy", "rcm_refs": [row["id"]]})
    ws.save()

    fresh = workspaces.load_workspace(ws.id)
    old = next(item for item in fresh.findings if item["id"] == "F-OLD")
    # Not filled in on hydration: that would move every stored finding's hash.
    assert "criteria_refs" not in old
    assert criteria.finding_refs(old) == [f"rcm:{row['id']}"]
    assert "criteria_refs" not in material_projection(old)
    assert findings.rollups(fresh)["by_criterion"] == {
        f"rcm:{row['id']}": [{"id": "F-OLD", "title": "Legacy", "severity": None}]
    }


def test_an_observation_carries_its_criterion_and_a_finding_inherits_it(workspace_with_data):
    ws = workspace_with_data
    row = _row(ws)
    _polars_test(ws, row, title="Customer C1", code=_BY_CUSTOMER)
    data_tests.run_all(ws)
    observation = ws.observations[0]

    assert observation["criterion_ref"] == f"rcm:{row['id']}"
    assert criteria.observation_ref(observation) == f"rcm:{row['id']}"
    # One written before 4c names only its row.
    assert criteria.observation_ref({"rcm_id": row["id"]}) == f"rcm:{row['id']}"

    ws = _commit_finding(ws, observation)
    finding = ws.findings[0]
    assert finding["criteria_refs"] == [f"rcm:{row['id']}"]
    assert finding["rcm_refs"] == [row["id"]]


def test_support_is_asked_of_the_criteria_a_test_serves(workspace_with_data):
    ws = workspace_with_data
    row, other = _row(ws), _second_row(ws)
    test = _polars_test(ws, row, title="Customer C1", code=_BY_CUSTOMER)
    data_tests.run_all(ws)
    ws = workspaces.load_workspace(ws.id)
    execution = next(item for item in ws.data_tests if item["id"] == test["id"])["last_run"]

    draft = {
        "narrative": NARRATIVE,
        "criteria_refs": [f"rcm:{other['id']}"],
        "test_refs": [test["id"]],
        "execution_refs": [f"datatest:{test['id']}:{execution['id']}"],
    }
    assert f"test {test['id']} is not covered by the finding's criteria links" in (
        findings.support_issues(ws, draft)
    )
    assert "no criteria reference" in findings.support_issues(ws, {"narrative": NARRATIVE})
    covered = {**draft, "criteria_refs": [f"rcm:{row['id']}"]}
    assert not any("criteria links" in issue for issue in findings.support_issues(ws, covered))


def test_the_report_reads_criteria_through_the_interface(workspace_with_data):
    ws = workspace_with_data
    row = _row(ws)
    test = _polars_test(ws, row, title="Customer C1", code=_BY_CUSTOMER)
    data_tests.run_all(ws)

    context = report.build_context(workspaces.load_workspace(ws.id))
    (entry,) = context["criteria"]
    assert entry["ref"] == f"rcm:{row['id']}" and entry["group"] == "Procurement"
    assert entry["procedures"] == [f"datatest:{test['id']}"]
    assert entry["result"]["label"] == context["rcm"][0]["control_conclusion"]
    assert context["statistics"]["tests"] == 1

    # The band reads result states; roll-up rows are read through the mapping.
    closed = {"preliminary": False, "findings": []}
    unmet = report.rating_band({**closed, "criteria": [{"result": {"state": "not_met"}}] * 3})
    from_rows = report.rating_band({**closed, "rcm": [{"control_conclusion": "ineffective"}] * 3})
    assert unmet == from_rows and unmet["ceiling"] != "satisfactory"

    finding = {"criteria_refs": [f"rcm:{row['id']}"]}
    assert report._finding_processes(context, finding) == "Procurement"


def test_a_missing_criterion_is_a_broken_reference_in_the_report(workspace_with_data):
    ws = workspace_with_data
    row = _row(ws)
    findings.add(ws, {"title": "Orphaned", "rcm_refs": [row["id"]]})
    ws.remove_rcm(row["id"])

    issues = report.quality_checks(workspaces.load_workspace(ws.id))["issues"]
    broken = [issue for issue in issues if issue["code"] == "broken_rcm_ref"]
    assert broken and f"RCM row '{row['id']}'" in broken[0]["message"]


def test_the_api_serves_typed_refs_and_the_criteria_in_scope(workspace_with_data):
    from fastapi.testclient import TestClient

    from app.main import create_app

    ws = workspace_with_data
    row = _row(ws)
    _polars_test(ws, row, title="Customer C1", code=_BY_CUSTOMER)
    data_tests.run_all(ws)
    ws.findings.append({"id": "F-OLD", "title": "Legacy", "rcm_refs": [row["id"]]})
    ws.save()
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"

    listed = client.get(f"{base}/findings").json()
    # A finding written before 4c is served with its typed refs, not rewritten.
    assert listed["items"][0]["criteria_refs"] == [f"rcm:{row['id']}"]
    (item,) = listed["criteria"]
    assert item["ref"] == f"rcm:{row['id']}" and item["title"] == row["risk"]
    assert item["procedures"] == []

    full = client.get(f"{base}/criteria").json()["items"]
    assert [value["ref"] for value in full] == [item["ref"]]
    assert len(full[0]["procedures"]) == 1

    # The Findings page writes typed refs only.
    patched = client.patch(f"{base}/findings/F-OLD", json={"criteria_refs": []}).json()
    assert patched["criteria_refs"] == [] and patched["rcm_refs"] == []

    (observation,) = client.get(f"{base}/observations").json()["items"]
    assert observation["criterion_ref"] == f"rcm:{row['id']}"
    planning = client.get(f"{base}/planning").json()
    assert planning["findings"][0]["criteria_refs"] == []
