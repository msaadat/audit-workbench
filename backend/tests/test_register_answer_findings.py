"""A checklist answered "No" reaches the findings.

On a branch visit the answer *is* the procedure: the vault was counted, the key
register was looked at. The roll-up raises an observation from each answer that
records an exception — not met, or partly met — keyed by the answer's
``answer:<register>/<item>/<column>`` reference and raised under the
requirement. A finding drafted from it cites the requirement as its criterion
and the answer as its execution and evidence, where a tested criterion cites a
test and its result. Changing the answer resolves the observation, and the
finding drafted from it stops being supported.
"""

from __future__ import annotations

from app import (
    documents,
    findings,
    llm,
    rcm_execution,
    requirement_registers as registers,
    workspaces,
)
from app.agent import runner
from app.agent.capabilities import REGISTRY
from app.agent.capabilities import _shared

from conftest import FakeAgentLLM, wait_run
from test_requirement_registers import POLICY

ROLLED_UP = REGISTRY.get("results.rolled_up")
NOTE = "Not counted on three of the five days visited."
DRAFT = {
    "title": "Petty cash is not counted daily",
    "severity": "medium",
    "narrative": (
        "## Condition\n\nPetty cash was not counted on three of the five days visited.\n\n"
        "## Criteria\n\nPetty cash is counted daily.\n\n"
        "## Root Cause\n\n_Root cause pending auditor follow-up._\n\n"
        "## Risk\n\nShortfalls may go undetected.\n\n"
        "## Recommendation\n\nCount petty cash daily and record the count.\n"
    ),
}


def _answered(ws, value: str = "No", *, item_id: str = "4.3", support=()) -> dict:
    record = registers.create(ws, title="Branch visit checklist", items=POLICY)
    registers.set_cell(
        ws, record["id"], item_id, "response",
        {"value": value, "note": NOTE, "support": list(support)},
    )
    return registers.get(ws, record["id"])


def _answer_observations(ws) -> list[dict]:
    return [
        item for item in ws.observations
        if item.get("classification") == rcm_execution.ANSWER_CLASSIFICATION
    ]


def test_a_no_is_an_observation_raised_under_the_requirement(workspace_with_data):
    ws = workspace_with_data
    visit = documents.add_document(ws, "visit-notes.txt", b"Cash count sheets for the visit.")
    record = _answered(ws, support=[f"document:{visit['id']}"])
    answer = registers.answer_ref(record["id"], "4.3", "response")
    assert ROLLED_UP.readiness(ws, {}).state == "missing"

    rcm_execution.rollup(ws)

    (observation,) = _answer_observations(ws)
    assert observation["execution_ref"] == observation["observation_key"] == answer
    assert observation["criterion_ref"] == f"requirement:{record['id']}/4.3"
    assert observation["outcome"] == "exception" and observation["exception_count"] == 1
    assert observation["rcm_id"] == "" and observation["test_id"] == ""
    assert observation["summary"] == f"Response: No — Petty cash is counted daily. {NOTE}"
    # The answer itself, then the document named beside it.
    assert [(anchor["source_kind"], anchor["source_id"]) for anchor in observation["evidence_refs"]] == [
        ("answer", answer.partition(":")[2]), ("document", visit["id"]),
    ]
    assert ROLLED_UP.readiness(ws, {}).state == "satisfied"
    # Draftable: in scope, eligible, and nothing the finding would inherit is wrong.
    assert _shared.eligible_observations(ws, {}) == [observation]
    assert findings.observation_support_issues(ws, observation) == []
    # A second roll-up over the same answers changes nothing.
    revision = ws.reload().revision
    rcm_execution.rollup(ws.reload())
    assert ws.reload().revision == revision


def test_a_partly_is_an_exception_and_a_stale_gap_verdict_is_not(workspace_with_data):
    ws = workspace_with_data
    record = _answered(ws, "Partly", item_id="4.1")
    policy = documents.add_document(ws, "policy.txt", b"Payments policy.", category="policy")
    # A model's coverage verdict judged against nothing it can show today.
    column = registers.gap_column(ws, record["id"], [policy["id"]])
    registers.set_cell(ws, record["id"], "4.2", column["id"], {"value": "not found"}, by="model")
    assert registers.answer_state(registers.find_item(registers.get(ws, record["id"]), "4.2")) == "not_met"

    rcm_execution.rollup(ws)

    (observation,) = _answer_observations(ws)
    assert observation["criterion_ref"].endswith("/4.1")
    assert observation["answer"]["state"] == "partly_met"
    assert _design_gaps(ws) == []


def _design_gaps(ws) -> list[dict]:
    return [
        item for item in ws.observations
        if item.get("classification") == rcm_execution.DESIGN_GAP_CLASSIFICATION
    ]


def _current_gap(ws, record, column, item_id: str, value: str = "not found") -> None:
    item = registers.find_item(registers.get(ws, record["id"]), item_id)
    basis = registers.assessment_basis(registers.targets_digest(ws, column), item)
    registers.set_cell(
        ws, record["id"], item_id, column["id"],
        {"value": value, "detail": {
            "basis": basis, "rationale": "The policy names no count.",
            "gap": "No daily count is required.",
        }},
        by="model",
    )


def test_a_current_gap_verdict_is_a_design_gap_until_its_targets_move(workspace_with_data):
    ws = workspace_with_data
    record = registers.create(ws, title="Cash regulation", items=POLICY)
    policy = documents.add_document(ws, "policy.txt", b"Payments policy.", category="policy")
    column = registers.gap_column(ws, record["id"], [policy["id"]])
    _current_gap(ws, record, column, "4.3")
    _current_gap(ws, record, column, "4.1", "covered")

    rcm_execution.rollup(ws)

    (gap,) = _design_gaps(ws)
    assert gap["execution_ref"] == registers.answer_ref(record["id"], "4.3", column["id"])
    assert gap["criterion_ref"] == f"requirement:{record['id']}/4.3"
    assert gap["answer"]["assessment"] == "gap"
    assert findings.observation_support_issues(ws, gap) == []
    assert ROLLED_UP.readiness(ws, {}).state == "satisfied"
    # Nothing answered in fieldwork: a design verdict is not an answer.
    item = registers.find_item(registers.get(ws, record["id"]), "4.3")
    assert not registers.answered_in_fieldwork(registers.get(ws, record["id"]), item)

    # The requirement is reworded: the verdict no longer stands, and its gap resolves.
    registers.update_item(ws, record["id"], "4.3", {"requirement": "Petty cash is counted twice a day."})
    ws = ws.reload()
    item = registers.find_item(registers.get(ws, record["id"]), "4.3")
    assert not registers.cell_stands(ws, item, column, item["cells"][column["id"]])
    assert ROLLED_UP.readiness(ws, {}).state == "missing"
    rcm_execution.rollup(ws)
    assert [value["outcome"] for value in _design_gaps(ws)] == ["resolved"]


def test_an_auditors_coverage_verdict_stands_whatever_the_targets(workspace_with_data):
    ws = workspace_with_data
    record = registers.create(ws, title="Cash regulation", items=POLICY)
    policy = documents.add_document(ws, "policy.txt", b"Payments policy.", category="policy")
    column = registers.gap_column(ws, record["id"], [policy["id"]])
    registers.set_cell(ws, record["id"], "4.3", column["id"], {"value": "partly covered"})

    rcm_execution.rollup(ws)

    (gap,) = _design_gaps(ws)
    assert gap["answer"]["state"] == "partly_met" and gap["answer"]["by"] != "model"


def test_changing_the_answer_resolves_the_observation_and_unsupports_its_finding(workspace_with_data):
    ws = workspace_with_data
    record = _answered(ws)
    rcm_execution.rollup(ws)
    (observation,) = _answer_observations(ws)
    finding = findings.add(
        ws,
        {
            "title": DRAFT["title"], "severity": "medium", "narrative": DRAFT["narrative"],
            "source_observation_id": observation["id"],
            **findings.observation_references(ws, observation),
        },
    )
    assert findings.support_issues(ws, finding) == []

    registers.set_cell(ws, record["id"], "4.3", "response", {"value": "Yes"})

    # Until the roll-up runs, the finding already says its answer moved.
    assert any("no longer records an exception" in issue for issue in findings.support_issues(ws, finding))
    assert ROLLED_UP.readiness(ws, {}).state == "missing"
    rcm_execution.rollup(ws)
    (observation,) = _answer_observations(ws)
    assert observation["outcome"] == "resolved"
    assert _shared.eligible_observations(ws, {}) == []
    assert any("not a current exception" in issue for issue in findings.support_issues(ws, finding))


def test_an_answer_observation_is_in_scope_unless_the_request_names_rows(workspace_with_data):
    ws = workspace_with_data
    record = _answered(ws)
    other = registers.create(ws, title="Another checklist", items=POLICY[:1])
    rcm_execution.rollup(ws)
    (observation,) = _answer_observations(ws)

    def scoped(*refs: str) -> list[dict]:
        return _shared.scoped_observations(ws, {"target_refs": list(refs)})

    assert scoped() == [observation]
    assert scoped(f"requirement_register:{record['id']}") == [observation]
    assert scoped(f"requirement:{record['id']}/4.3") == [observation]
    assert scoped(f"requirement:{record['id']}/4.1") == []
    assert scoped(f"requirement_register:{other['id']}") == []
    # A request about rows of the matrix is not about the checklist.
    assert scoped("rcm:R-1") == []
    # And a roll-up scoped to rows leaves the answers as they stand.
    registers.set_cell(ws, record["id"], "4.3", "response", {"value": "Yes"})
    rcm_execution.rollup(ws, rcm_ids={"R-1"})
    assert _answer_observations(ws)[0]["outcome"] == "exception"


def test_a_run_naming_the_checklist_drafts_a_finding_from_its_answer(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    ws = workspaces.create_workspace("Branch visit")
    record = _answered(ws)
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
            "text": "Draft the findings from the branch visit checklist.",
            "requested_outcomes": ["findings.drafted"],
            "target_refs": [f"requirement_register:{record['id']}"],
            "generation_mode": "reuse_existing",
        },
        context={"narrow_upstream": True},
    )
    run = wait_run(ws, started["id"])

    assert run["status"] == "completed", run.get("error") or run.get("summary_markdown")
    current = workspaces.load_workspace(ws.id)
    (finding,) = current.findings
    answer = registers.answer_ref(record["id"], "4.3", "response")
    assert finding["title"] == DRAFT["title"]
    assert finding["criteria_refs"] == [f"requirement:{record['id']}/4.3"]
    assert finding["execution_refs"] == [answer] and not finding.get("test_refs")
    assert any(anchor["source_kind"] == "answer" for anchor in finding["evidence_refs"])
    assert findings.support_issues(current, finding) == []
    # One model turn: the draft. Nothing upstream about the matrix ran.
    assert [call["tag"] for call in fake.calls] == ["agent:finding"]
    (call,) = fake.calls
    prompt = "\n".join(str(message.get("content") or "") for message in call["messages"][1:])
    assert "Petty cash is counted daily" in prompt and NOTE in prompt


def test_a_finding_is_told_what_was_found_by_name_not_by_file(workspace_with_data):
    from app.agent.context import adapters

    ws = workspace_with_data
    policy = documents.add_document(ws, "branch-cash-policy.txt", b"Count the cash daily.", category="policy")
    sheets = documents.add_document(ws, "cash_count_sheets.pdf", b"Count sheets, 1 to 5 November.")
    record = registers.create(
        ws, title="Branch visit checklist", items=POLICY,
        source={"kind": "document", "document_id": policy["id"]},
    )
    registers.set_cell(
        ws, record["id"], "4.3", "response",
        {"value": "No", "note": NOTE,
         "support": [f"document:{policy['id']}", f"document:{sheets['id']}"]},
    )
    rcm_execution.rollup(ws)
    (observation,) = _answer_observations(ws)

    material = adapters._finding_observation_material(ws, observation)

    result = material["execution"]["immutable_execution_result"]
    # The count sheets are the evidence, named as a reader would; the policy
    # the checklist was made from states the requirement and is not offered.
    assert [document["title"] for document in result["documents"]] == ["cash count sheets"]
    assert material["row_projection"]["requirement"] == "Petty cash is counted daily."
    assert material["row_projection"]["source"] == "branch cash policy"


def test_a_document_is_referred_to_by_its_name_not_its_file():
    assert documents.reference_name({"source": "branch-cash-policy.txt"}) == "branch cash policy"
    assert documents.reference_name({"source": "Minutes of Meeting - CFO.docx"}) == "Minutes of Meeting - CFO"
    assert documents.reference_name({"title": "board_minutes_2026"}) == "board minutes 2026"
    assert documents.reference_name({"source": "Policy v3.2"}) == "Policy v3.2"
