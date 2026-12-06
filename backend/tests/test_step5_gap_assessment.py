"""Framework step 5, the gap half: a regulation assessed against the policies,
end to end, with no risk and control matrix.

    regulation and policies → gap assessment (a register made from the
    regulation, its coverage column filled requirement by requirement) →
    the register declared the engagement's only criteria → "bring the report
    up to date" → a finding drafted from the requirement the policies do not
    cover → the report carrying it

A coverage verdict is a result of design, not of operation: the requirement
the policies do not cover raises an observation the way a checklist "No"
does, and the finding drafted from it says what the policies do not require,
citing the regulation as its criterion and the policies read as its
evidence. The report counts the requirements as assessed for design, never
as answered during fieldwork.

The model is scripted.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app import documents, findings, llm, rcm_execution, report, requirement_registers, workspaces
from app.main import create_app

from conftest import FakeAgentLLM, wait_run
from test_planning import PLANNING_RESPONSES

REGULATION = (
    "Outsourcing regulation\n"
    "1. The Board of Directors must approve the Outsourcing Policy annually.\n"
    "2. Prior to onboarding a cloud service provider, Information Security must perform "
    "a technical risk evaluation.\n"
    "3. Exit plans for critical cloud providers must be tested at least once every two years."
)
POLICY = (
    "Outsourcing Policy\n"
    "Section 3.1 Governance: The Board of Directors reviews and approves this Outsourcing "
    "Policy every year.\n"
    "Section 8.1 Due Diligence: All cloud service providers undergo a technical risk "
    "evaluation by Information Security before engagement."
)
SOP = (
    "Outsourcing SOP\n"
    "4.7.1 Onboarding: Information Security completes a technical risk evaluation before "
    "onboarding any cloud hosting provider."
)
REQUIREMENTS = [
    ("Board of Directors", "Approve the Outsourcing Policy annually", "Annually",
     "Board approval minutes", "c1",
     "The Board of Directors must approve the Outsourcing Policy annually."),
    ("Information Security", "Perform a technical risk evaluation before onboarding a cloud service provider",
     "Prior to onboarding", "Technical risk evaluation", "c2",
     "Prior to onboarding a cloud service provider, Information Security must perform a technical risk evaluation."),
    ("Business Continuity", "Test exit plans for critical cloud providers every two years", "Biennially",
     "Exit plan test report", "c3",
     "Exit plans for critical cloud providers must be tested at least once every two years."),
]
GAP = "Neither document requires exit plans for critical cloud providers to be tested."
FINDING = {
    "title": "The outsourcing policies do not require exit plans to be tested",
    "severity": "medium",
    "narrative": (
        "## Condition\n\nNeither the outsourcing policy nor the outsourcing SOP requires exit plans "
        "for critical cloud providers to be tested.\n\n"
        "## Criteria\n\nThe outsourcing regulation requires exit plans for critical cloud providers "
        "to be tested at least once every two years.\n\n"
        "## Root Cause\n\n_Root cause pending auditor follow-up._\n\n"
        "## Risk\n\nAn exit from a critical provider may fail when it is needed.\n\n"
        "## Recommendation\n\nAmend the policy to require biennial exit plan testing, then test "
        "that it operates.\n"
    ),
}


def _chunk_reply(user_text: str) -> dict:
    if "Exit plans for critical cloud providers" in user_text:
        return {
            "purpose": "Outsourcing obligations [c1] [c2] [c3].",
            "requirements": [
                {
                    "actor": actor, "action": action, "timing_or_frequency": timing,
                    "threshold": "", "evidence_expected": evidence, "citation_ids": [cid],
                }
                for actor, action, timing, evidence, cid, _excerpt in REQUIREMENTS
            ],
            "notes": "Regulatory baseline [c1].",
            "citations": [
                {"id": cid, "page": 1, "excerpt": excerpt}
                for *_fields, cid, excerpt in REQUIREMENTS
            ],
        }
    excerpt = next(line for line in user_text.splitlines() if "technical risk evaluation" in line)
    return {
        "purpose": "Outsourcing practice [c1].",
        "requirements": [],
        "notes": "Policy [c1].",
        "citations": [{"id": "c1", "page": 1, "excerpt": excerpt.strip()[:200]}],
    }


def _mapping_reply(user_text: str) -> dict:
    if "Test exit plans" in user_text:
        return {
            "verdict": "not_found",
            "rationale": "Neither the policy nor the SOP mentions exit plan testing.",
            "gap": GAP,
            "cited_candidate_ids": [],
            "target_coverage": [],
        }
    return {
        "verdict": "covered",
        "rationale": "The policy states it [T1].",
        "gap": "",
        "cited_candidate_ids": ["T1"],
        "target_coverage": [],
    }


def _payload(fake: FakeAgentLLM, tag: str) -> dict:
    (call,) = [call for call in fake.calls if call["tag"] == tag]
    return json.loads(call["messages"][-1]["content"])


def test_a_regulation_assessed_against_the_policies_reports_its_gap_as_a_finding(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    fake = FakeAgentLLM({
        "agent:document_analysis_map": _chunk_reply,
        "agent:document_category": lambda _u: {
            "category": "policy", "confidence": "high", "rationale": "Policy.",
        },
        "agent:document_requirement_mapping": _mapping_reply,
        "agent:document_context": PLANNING_RESPONSES["agent:document_context"],
        "agent:apm": PLANNING_RESPONSES["agent:apm"],
        "agent:finding": {"finding": FINDING},
    })
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm, "agent_status",
        lambda: {"configured": True, "backend": "fake", "provider": "fake", "model": "fake"},
    )
    ws = workspaces.create_workspace("Outsourcing review")
    regulation = documents.add_document(
        ws, "outsourcing-regulation.txt", REGULATION.encode(), category="regulation"
    )
    policy = documents.add_document(ws, "outsourcing-policy.txt", POLICY.encode(), category="policy")
    sop = documents.add_document(ws, "outsourcing-sop.txt", SOP.encode(), category="policy")
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"

    # 1. The gap assessment: the register made from the regulation, its
    # coverage column filled against the two policies.
    started = client.post(f"{base}/registers/assessments", json={
        "source_document_id": regulation["id"],
        "target_document_ids": [policy["id"], sop["id"]],
    })
    assert started.status_code == 200, started.text
    assert wait_run(ws, started.json()["id"])["status"] == "completed"
    (register,) = client.get(f"{base}/registers").json()["items"]
    page = client.get(f"{base}/registers/{register['id']}").json()
    items = page["content"]["items"]
    (column_id,) = page["assessments"]
    assert [item["cells"][column_id]["value"] for item in items] == ["covered", "covered", "not_found"]
    exit_plans = items[2]

    # 2. Declared the engagement's only criteria.
    declared = client.put(
        f"{base}/engagement/criteria-sources",
        json={"sources": [f"requirement_register.{register['id']}"]},
    )
    assert declared.status_code == 200, declared.text

    # 3. Bring the report up to date.
    mapped = len([call for call in fake.calls if call["tag"] == "agent:document_requirement_mapping"])
    started = client.post(f"{base}/engagement/current", json={"files": ["report.default"], "mode": "auto"})
    assert started.status_code == 200, started.text
    run = wait_run(ws, started.json()["id"])
    stages = {
        stage["capability"]: (stage["status"], len(stage.get("units") or []))
        for stage in (run.get("workflow") or {}).get("stages") or []
    }
    assert run["status"] == "completed", (run.get("error"), stages, run.get("warnings"))
    assert stages["findings.drafted"] == ("succeeded", 1)
    # The coverage stands as it was assessed: nothing is assessed again, and
    # nothing about a matrix is drafted.
    tags = [call["tag"] for call in fake.calls]
    assert tags.count("agent:document_requirement_mapping") == mapped
    assert not {"agent:rcm_controls", "agent:planning_cycle", "agent:test_generate"} & set(tags)
    current = workspaces.load_workspace(ws.id)
    assert current.rcm == [] and current.data_tests == []

    # One design gap, the requirement the policies do not cover.
    (gap,) = [
        item for item in current.observations
        if item.get("classification") == rcm_execution.DESIGN_GAP_CLASSIFICATION
    ]
    gap_ref = requirement_registers.answer_ref(register["id"], exit_plans["id"], column_id)
    assert gap["execution_ref"] == gap_ref and gap["outcome"] == "exception"

    # The finding drafted from it stands on the verdict, with no test.
    (finding,) = current.findings
    assert finding["execution_refs"] == [gap_ref] and not finding.get("test_refs")
    assert finding["criteria_refs"] == [f"requirement:{register['id']}/{exit_plans['id']}"]
    assert findings.support_issues(current, finding) == []
    # Drafted as a design gap: the regulation is the criterion, the policies
    # read are named by name, and nothing says anything failed in operation.
    (call,) = [call for call in fake.calls if call["tag"] == "agent:finding"]
    material = json.loads(call["messages"][-1]["content"])
    text = json.dumps(material)
    assert "design coverage" in text and GAP in text
    # Each named by the title it states, not its file name read as words.
    assert "Outsourcing Policy" in text and "Outsourcing SOP" in text
    assert "outsourcing sop" not in text and "[T1]" not in text
    assert "outsourcing-policy.txt" not in text
    assert "design coverage" in call["messages"][0]["content"]
    # Carried into the report, confirmed on the run's authority.
    assert finding["confirmed_by_kind"] == "agent"
    assert FINDING["title"] in current.report["markdown"]

    # The report counts the work as a design assessment, not as answers.
    overview = _payload(fake, "agent:report_overview")
    assert overview["coverage"] == {
        "requirements": 3,
        "requirements_assessed_against_policies_for_design_only": 3,
        "criteria_concluded": 3, "criteria": 3,
    }
    # What a design assessment leaves open is said once, and is all the
    # opening is given to disclose: not "operating evidence was not supplied".
    design_only = (
        "3 requirements were assessed against the policies for design only: "
        "whether they are met in operation was not tested."
    )
    assert overview["scope_limitations"] == [design_only]
    conclusion = _payload(fake, "agent:report_conclusion")
    assert conclusion["scope_limitations"] == [design_only]
    assert conclusion["requirements"]["answered_during_fieldwork"] == 0
    assert conclusion["requirements"]["assessed_against_policies_for_design_only"] == 3
    assert report._recorded_work(conclusion["statistics"]) == (
        "Fieldwork recorded 1 confirmed finding across a design assessment of 3 of "
        "3 requirements against the policies named."
    )


def test_only_requirements_read_in_the_policies_alone_carry_the_design_limitation():
    assert report._design_only_limitation({"requirements_design_only": 0}) == []
    assert report._design_only_limitation(None) == []
    assert report._design_only_limitation({"requirements_design_only": 1}) == [
        "1 requirement was assessed against the policies for design only: "
        "whether it is met in operation was not tested."
    ]


# --------------------------------------------------------------------------- #
# The same path on the real model, run by hand: it bills the provider (a call
# per requirement for the assessment, then the report run).
#
#   STEP5_LIVE=1 STEP5_OUT=<file> pytest tests/test_step5_gap_assessment.py -k live -s
#
# The workspace is the test's own, under its temporary data root. What the run
# produced — the register and its verdicts, the stages, the findings and the
# report — is written to STEP5_OUT for reading.
# --------------------------------------------------------------------------- #

LIVE_REGULATION = """Regulation on Outsourcing and Cloud Services
Issued by the supervisory authority, effective 1 January 2026

1. Governance
1.1 The Board of Directors must approve the outsourcing policy and review it at least annually.
1.2 Senior management must maintain a register of all outsourcing arrangements, identifying those that are material.

2. Due diligence
2.1 Before entering a material outsourcing arrangement, the institution must assess the provider's financial soundness, operational capability and information security controls.
2.2 For cloud services, the institution must obtain an independent assurance report (such as SOC 2 Type II) covering the services used.

3. Contracts
3.1 Every material outsourcing contract must grant the institution and the supervisory authority unrestricted rights of access and audit.
3.2 Contracts must require the provider to notify the institution of any security incident affecting its data within 24 hours.

4. Monitoring
4.1 The performance of each material provider must be reviewed against agreed service levels at least quarterly.
4.2 The institution must notify the supervisory authority at least 30 days before entering a material cloud outsourcing arrangement.

5. Exit
5.1 The institution must maintain a documented exit plan for every material outsourcing arrangement.
5.2 Exit plans for material cloud arrangements must be tested at least once every two years.
"""

LIVE_POLICY_TEXT = """Outsourcing Policy
Approved by the Board of Directors, March 2026

1. Approval and review
The Board of Directors approves this policy. It is reviewed by the Board every two years, or earlier where regulation changes.

2. Outsourcing register
The Vendor Management Office maintains a register of all outsourcing arrangements and records for each whether it is material.

3. Selection of providers
Before a material arrangement is entered, Procurement and Information Security assess the provider's financial statements, operational capacity and information security controls.

4. Contracts
Material outsourcing contracts must provide the bank and its regulators with rights of access and audit. Providers must report security incidents affecting bank data promptly.

5. Exit
Each material arrangement must have a documented exit plan, approved by the business owner.
"""

LIVE_SOP_TEXT = """Cloud Onboarding Standard Operating Procedure

Step 1. The business owner raises a cloud request with the Vendor Management Office.
Step 2. Information Security obtains the provider's SOC 2 Type II report and confirms it covers the services to be used.
Step 3. The Vendor Management Office records the arrangement in the outsourcing register.
Step 4. Service levels are agreed in the contract and reviewed with the provider annually.
"""


def test_live_a_gap_assessment_on_the_real_model(monkeypatch):
    import os
    import time

    import pytest

    if os.environ.get("STEP5_LIVE") != "1":
        pytest.skip("bills the provider; run by hand with STEP5_LIVE=1")
    from test_step5_checklist_audit import _load_dotenv

    _load_dotenv(monkeypatch)
    out: dict = {}
    ws = workspaces.create_workspace("Outsourcing review (live)")
    regulation = documents.add_document(
        ws, "outsourcing-and-cloud-regulation.txt", LIVE_REGULATION.encode(), category="regulation"
    )
    policy = documents.add_document(ws, "outsourcing-policy.txt", LIVE_POLICY_TEXT.encode(), category="policy")
    sop = documents.add_document(ws, "cloud-onboarding-sop.txt", LIVE_SOP_TEXT.encode(), category="policy")
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"

    def finish(run_id: str, label: str) -> dict:
        began = time.monotonic()
        run = wait_run(ws, run_id, timeout=2400)
        out[label] = {
            "status": run["status"],
            "seconds": round(time.monotonic() - began),
            "error": run.get("error"),
            "warnings": run.get("warnings"),
            "stages": [
                (stage["capability"], stage["status"], len(stage.get("units") or []))
                for stage in (run.get("workflow") or {}).get("stages") or []
            ],
            "usage": {
                key: (run.get("usage") or {}).get(key)
                for key in ("model_turns", "prompt_tokens", "completion_tokens")
            },
        }
        return run

    def dump() -> None:
        target = os.environ.get("STEP5_OUT")
        if target:
            with open(target, "w", encoding="utf-8") as handle:
                json.dump(out, handle, indent=1, default=str)

    try:
        started = client.post(f"{base}/registers/assessments", json={
            "source_document_id": regulation["id"],
            "target_document_ids": [policy["id"], sop["id"]],
        })
        assert started.status_code == 200, started.text
        finish(started.json()["id"], "assessment_run")
        (register,) = client.get(f"{base}/registers").json()["items"]
        page = client.get(f"{base}/registers/{register['id']}").json()
        (column_id,) = page["assessments"]
        out["register"] = [
            {
                **{key: item.get(key) for key in ("id", "requirement", "actor", "timing", "threshold", "section")},
                "verdict": (item.get("cells") or {}).get(column_id, {}).get("value"),
                "gap": (item.get("cells") or {}).get(column_id, {}).get("note"),
                "rationale": ((item.get("cells") or {}).get(column_id, {}).get("detail") or {}).get("rationale"),
            }
            for item in page["content"]["items"]
        ]
        client.put(
            f"{base}/engagement/criteria-sources",
            json={"sources": [f"requirement_register.{register['id']}"]},
        ).raise_for_status()

        started = client.post(f"{base}/engagement/current", json={"files": ["report.default"], "mode": "auto"})
        assert started.status_code == 200, started.text
        run = finish(started.json()["id"], "report_run")

        current = workspaces.load_workspace(ws.id)
        out["observations"] = [
            {key: item.get(key) for key in ("id", "classification", "criterion_ref", "execution_ref", "outcome", "summary")}
            for item in current.observations
        ]
        out["findings"] = [
            {
                **{key: item.get(key) for key in ("id", "title", "severity", "criteria_refs", "execution_refs", "test_refs", "confirmed_by_kind")},
                "support_issues": findings.support_issues(current, item),
                "narrative": item.get("narrative"),
            }
            for item in current.findings
        ]
        out["rcm_rows"] = len(current.rcm)
        out["report"] = (current.report or {}).get("markdown")
        assert run["status"] == "completed", run.get("error")
        assert current.rcm == [] and current.findings
        assert all(not findings.support_issues(current, item) for item in current.findings)
    finally:
        dump()
