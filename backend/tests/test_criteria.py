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
    """A second provider, standing in for 4d's checklist: one item, its
    result kept on the provider rather than on any workspace record."""

    kind = "checklist"

    def __init__(self):
        self.records = {"C-1": {"id": "C-1"}}

    def ids(self, workspace):
        return list(self.records)

    def items(self, workspace, tests):
        return [
            criteria.Item(
                ref=f"checklist:{item_id}", kind="checklist", id=item_id,
                file_id="checklist.default", criterion="Cash is counted daily.",
                group="Branch", procedures=tuple(tests.by_owner.get(f"checklist:{item_id}", ())),
            )
            for item_id in self.records
        ]

    def record(self, workspace, item_id):
        return self.records.get(item_id)

    def conclude(self, record, state, procedure_rollups):
        return {"response": {"met": "yes", "not_met": "no"}.get(state, "open"), "state": state}

    def store(self, workspace, record, rollup):
        record["rollup"] = rollup


@pytest.fixture
def checklist(monkeypatch):
    provider = _Checklist()
    monkeypatch.setitem(criteria.PROVIDERS, "checklist", provider)
    monkeypatch.setattr(criteria, "KINDS", (*criteria.KINDS, "checklist"))
    return provider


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


# -- the roll-up, per criterion (4c third part) ------------------------------


@pytest.mark.parametrize(
    ("states", "combined"),
    [
        ([], "no_conclusion"),
        (["met", "met"], "met"),
        (["met", "not_met", "partly_met"], "not_met"),
        (["met", "partly_met"], "partly_met"),
        (["not_applicable", "not_applicable"], "not_applicable"),
        (["met", "not_applicable"], "no_conclusion"),
        (["met", "no_conclusion"], "no_conclusion"),
    ],
)
def test_the_worst_procedure_decides_a_criterion(states, combined):
    assert criteria.combine(states) == combined


def test_the_rcm_provider_names_the_state_and_holds_it_to_the_ceiling():
    provider = criteria.PROVIDERS["rcm"]
    assert provider.conclude({}, "not_met", [])["control_conclusion"] == "ineffective"
    # Two requirements, one test naming neither: "met" is held to partly.
    row = {"control_attributes": [
        {"key": "approval", "requirement": "Invoices approved by finance director"},
        {"key": "bank", "requirement": "Vendor bank account changes verified independently"},
    ]}
    agent = {"conclusion_eligible": True, "variant": "data", "subject_tokens": ["invoice"],
             "control_conclusion": "effective", "control_conclusion_source": "agent"}
    held = provider.conclude(row, "met", [agent])
    assert held["control_conclusion"] == "partially_effective" and held["evidence_ceiling_applied"]
    # An auditor's own conclusion stands, with the ceiling stated beside it.
    signed = provider.conclude(row, "met", [{**agent, "control_conclusion_source": "auditor"}])
    assert signed["control_conclusion"] == "effective" and signed["evidence_ceiling"]
    assert not signed["evidence_ceiling_applied"]


def _linked_test(ws, criterion_ref, *, title="Customer C1"):
    step = {"label": title, "instruction": title, "table_refs": ["transactions"], "code": _BY_CUSTOMER}
    return data_tests.create(ws, {
        "title": title, "objective": title, "criterion_ref": criterion_ref,
        "engine": "polars", "table_refs": ["transactions"], "steps": [step],
        "spec": {"schema_version": 2, "steps": [step]},
    })


def test_a_test_links_to_a_criterion_by_its_typed_ref(workspace_with_data, checklist):
    ws = workspace_with_data
    row = _row(ws)

    # A row named by its typed ref is stored as ``rcm_id`` alone, as ever.
    on_row = _linked_test(ws, f"rcm:{row['id']}", title="On the row")
    assert on_row["rcm_id"] == row["id"] and "criterion_ref" not in on_row
    on_item = _linked_test(ws, "checklist:C-1", title="On the item")
    assert on_item["rcm_id"] is None and on_item["criterion_ref"] == "checklist:C-1"
    assert criteria.test_criterion(on_item) == "checklist:C-1"
    with pytest.raises(workspaces.WorkspaceError, match="checklist 'C-9' not found"):
        _linked_test(ws, "checklist:C-9", title="Nowhere")

    moved = data_tests.update(ws, on_item["id"], {"rcm_id": row["id"]})
    assert moved["rcm_id"] == row["id"] and "criterion_ref" not in moved
    back = data_tests.update(ws, on_item["id"], {"criterion_ref": "checklist:C-1"})
    assert back["rcm_id"] is None and back["criterion_ref"] == "checklist:C-1"
    # An edit that leaves the link alone keeps it.
    assert data_tests.update(ws, on_item["id"], {"title": "Renamed"})["criterion_ref"] == "checklist:C-1"


def test_a_document_test_links_to_a_criterion_by_its_typed_ref(workspace_with_data, checklist):
    from app import doc_tests

    ws = workspace_with_data
    test = doc_tests.create_test(ws, {
        "kind": "qa", "title": "Cash count", "objective": "Is cash counted daily?",
        "criterion_ref": "checklist:C-1",
    })
    stored = doc_tests.load_test(workspaces.load_workspace(ws.id), test["id"])
    assert stored["rcm_id"] is None and stored["criterion_ref"] == "checklist:C-1"
    assert criteria.Tests(ws).owner(test["id"]) == "checklist:C-1"


def test_the_roll_up_runs_per_criterion_for_every_source(workspace_with_data, checklist):
    ws = workspace_with_data
    row = _row(ws)
    _polars_test(ws, row, title="On the row", code=_BY_CUSTOMER)
    item_test = _linked_test(ws, "checklist:C-1", title="On the item")
    data_tests.run_all(ws)

    rolled = rcm_execution.rollup(ws)

    by_ref = {entry["criterion_ref"]: entry for entry in rolled["rows"]}
    assert set(by_ref) == {f"rcm:{row['id']}", "checklist:C-1"}
    assert by_ref[f"rcm:{row['id']}"]["rcm_id"] == row["id"]
    assert by_ref["checklist:C-1"]["rcm_id"] is None
    # The checklist's result is its own word, stored where it keeps results.
    stored = checklist.records["C-1"]["rollup"]
    assert stored["tests"] == 1 and stored["exceptions"] > 0
    assert stored["test_rollups"][0]["test_id"] == item_test["id"]
    assert "control_conclusion" not in stored and stored["response"] in {"yes", "no", "open"}
    # The row's roll-up counts only its own test.
    assert next(r for r in ws.rcm if r["id"] == row["id"])["execution_rollup"]["tests"] == 1

    raised = next(item for item in ws.observations if item["test_id"] == item_test["id"])
    assert raised["criterion_ref"] == "checklist:C-1" and raised["rcm_id"] == ""
    assert criteria.observation_ref(raised) == "checklist:C-1"

    # Scoping to a row leaves every other criterion alone.
    del checklist.records["C-1"]["rollup"]
    rcm_execution.rollup(ws, rcm_ids={row["id"]})
    assert "rollup" not in checklist.records["C-1"]
