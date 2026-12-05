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
    assert "outsourcing policy" in text and "outsourcing sop" in text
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
    conclusion = _payload(fake, "agent:report_conclusion")
    assert conclusion["requirements"]["answered_during_fieldwork"] == 0
    assert conclusion["requirements"]["assessed_against_policies_for_design_only"] == 3
    assert report._recorded_work(conclusion["statistics"]) == (
        "Fieldwork recorded 1 confirmed finding across a design assessment of 3 of "
        "3 requirements against the policies named."
    )
