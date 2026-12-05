"""Framework step 5: a checklist audit, end to end, with no risk and control matrix.

The path the framework was restructured for, driven through the API as the
auditor drives it:

    policy document → checklist made from its requirements → the checklist
    declared the engagement's only criteria → the auditor answers it →
    "bring the report up to date" → a finding drafted from the "No" →
    the report carrying it

The model is scripted. What is held is the shape of the run: no matrix,
cycle, ruleset or test is drafted, nothing reads a row, and the report's
finding stands on the answer.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import documents, findings, llm, report, requirement_registers, workspaces
from app.main import create_app

from conftest import FakeAgentLLM, wait_run
from test_planning import PLANNING_RESPONSES

POLICY = (
    "Branch cash policy\n"
    "1. The branch manager must count the vault cash daily.\n"
    "2. Keys to the vault must be held under dual control.\n"
    "3. Cash shortages above 500 must be reported to the regional office within one day."
)
REQUIREMENTS = [
    ("Branch manager", "Count the vault cash daily", "Daily", "", "Signed daily cash count", "c1",
     "The branch manager must count the vault cash daily."),
    ("Branch", "Hold vault keys under dual control", "", "", "Key register", "c2",
     "Keys to the vault must be held under dual control."),
    ("Branch manager", "Report cash shortages to the regional office", "Within one day", "Above 500",
     "Shortage report", "c3",
     "Cash shortages above 500 must be reported to the regional office within one day."),
]
NOTE = "The count sheet was unsigned on three of the five days visited."
FINDING = {
    "title": "Vault cash is not counted daily",
    "severity": "medium",
    "narrative": (
        "## Condition\n\nThe vault cash count was not evidenced on three of the five days visited.\n\n"
        "## Criteria\n\nThe branch manager must count the vault cash daily.\n\n"
        "## Root Cause\n\n_Root cause pending auditor follow-up._\n\n"
        "## Risk\n\nCash shortages may go undetected.\n\n"
        "## Recommendation\n\nCount and sign for the vault cash daily.\n"
    ),
}


def _chunk_reply(_user_text: str) -> dict:
    return {
        "purpose": "Branch cash controls [c1] [c2] [c3].",
        "requirements": [
            {
                "actor": actor, "action": action, "timing_or_frequency": timing,
                "threshold": threshold, "evidence_expected": evidence, "citation_ids": [cid],
            }
            for actor, action, timing, threshold, evidence, cid, _excerpt in REQUIREMENTS
        ],
        "notes": "Cash custody [c1].",
        "citations": [
            {"id": cid, "page": 1, "excerpt": excerpt}
            for *_fields, cid, excerpt in REQUIREMENTS
        ],
    }


def test_a_branch_checklist_audit_runs_end_to_end_without_a_matrix(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    fake = FakeAgentLLM({
        "agent:document_analysis_map": _chunk_reply,
        "agent:document_category": lambda _u: {
            "category": "policy", "confidence": "high", "rationale": "Policy.",
        },
        "agent:document_context": PLANNING_RESPONSES["agent:document_context"],
        "agent:apm": PLANNING_RESPONSES["agent:apm"],
        "agent:finding": {"finding": FINDING},
    })
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm, "agent_status",
        lambda: {"configured": True, "backend": "fake", "provider": "fake", "model": "fake"},
    )
    ws = workspaces.create_workspace("Branch visit")
    policy = documents.add_document(ws, "branch-cash-policy.txt", POLICY.encode(), category="policy")
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"

    # 1. The checklist, made from the policy.
    started = client.post(f"{base}/registers/checklists", json={"document_id": policy["id"]})
    assert started.status_code == 200, started.text
    assert wait_run(ws, started.json()["id"])["status"] == "completed"
    (register,) = client.get(f"{base}/registers").json()["items"]
    items = client.get(f"{base}/registers/{register['id']}").json()["content"]["items"]
    assert len(items) == 3

    # 2. Declared the engagement's only criteria.
    declared = client.put(
        f"{base}/engagement/criteria-sources",
        json={"sources": [f"requirement_register.{register['id']}"]},
    )
    assert declared.status_code == 200, declared.text

    # 3. The auditor answers it on the visit.
    def answer(item: dict, value: str, note: str = "") -> None:
        response = client.put(
            f"{base}/registers/{register['id']}/items/{item['id']}/cells/response",
            json={"value": value, "note": note, "support": [f"document:{policy['id']}"]},
        )
        assert response.status_code == 200, response.text

    answer(items[0], "No", NOTE)
    answer(items[1], "Yes")
    answer(items[2], "N/A", "No shortage arose in the period.")

    # 4. Bring the report up to date.
    preview = client.get(f"{base}/engagement/current", params={"files": "report.default"})
    assert preview.status_code == 200, preview.text
    started = client.post(f"{base}/engagement/current", json={"files": ["report.default"], "mode": "auto"})
    assert started.status_code == 200, started.text
    run = wait_run(ws, started.json()["id"])

    stages = {
        stage["capability"]: (stage["status"], len(stage.get("units") or []))
        for stage in (run.get("workflow") or {}).get("stages") or []
    }
    assert run["status"] == "completed", (run.get("error"), stages, run.get("warnings"))

    # Read, planned, rolled up, found and reported: no stage that works per
    # row of a matrix is scheduled, not even to find nothing to do.
    assert list(stages) == [
        "documents.analysis_chunks_ready", "documents.analysis_groups_merged",
        "documents.analysis_generated", "planning.context_ready", "planning.apm_ready",
        "results.rolled_up", "findings.consolidated", "findings.drafted", "report.working_draft",
    ]
    assert stages["findings.drafted"] == ("succeeded", 1)
    current = workspaces.load_workspace(ws.id)
    # No matrix, cycle, ruleset or test was drafted.
    assert current.rcm == [] and not current.planning.get("cycle")
    assert current.data_tests == []
    tags = [call["tag"] for call in fake.calls]
    assert not {"agent:rcm_controls", "agent:rcm_attributes", "agent:planning_cycle", "agent:test_generate"} & set(tags)
    # One finding, standing on the answer.
    (finding,) = current.findings
    answer_ref = requirement_registers.answer_ref(register["id"], items[0]["id"], "response")
    assert finding["execution_refs"] == [answer_ref]
    assert finding["criteria_refs"] == [f"requirement:{register['id']}/{items[0]['id']}"]
    assert findings.support_issues(current, finding) == []
    # The report carries it, confirmed on the run's authority and said so.
    assert finding["confirmed_by_kind"] == "agent"
    assert FINDING["title"] in current.report["markdown"]
    assert "confirmed by an auto-mode run" in current.report["markdown"]
    # And it reads the answers as the work done: the opening and the
    # conclusion are told three requirements were answered, not that there
    # were no controls and no tests.
    overview = _payload(fake, "agent:report_overview")
    # Work the engagement did not do is left out, not counted as zero.
    assert overview["coverage"] == {
        "requirements": 3, "requirements_answered_during_fieldwork": 3,
        "criteria_concluded": 3, "criteria": 3,
    }
    conclusion = _payload(fake, "agent:report_conclusion")
    assert conclusion["requirements"]["results"] == {
        "met": 1, "partly_met": 0, "not_met": 1, "not_applicable": 1, "no_conclusion": 0,
    }
    (not_met,) = conclusion["requirements"]["not_met_or_partly_met"]
    assert (not_met["requirement"], not_met["result"]) == (items[0]["requirement"], "not_met")
    assert conclusion["statistics"]["requirements_answered"] == 3
    assert report._recorded_work(conclusion["statistics"]) == (
        "Fieldwork recorded 1 confirmed finding across answers to 3 of 3 requirements."
    )


def _payload(fake: FakeAgentLLM, tag: str) -> dict:
    import json

    (call,) = [call for call in fake.calls if call["tag"] == tag]
    return json.loads(call["messages"][-1]["content"])


# --------------------------------------------------------------------------- #
# The same path on the real model, run by hand: it bills the provider.
#
#   STEP5_LIVE=1 STEP5_OUT=<file> pytest tests/test_step5_checklist_audit.py -k live -s
#
# The workspace is the test's own, under its temporary data root. What the run
# produced — the checklist, the stages, the finding and the report — is written
# to STEP5_OUT for reading.
# --------------------------------------------------------------------------- #

LIVE_POLICY = """Branch Cash Management Policy
Version 3.2, approved by the Board Risk Committee on 14 March 2026

1. Purpose
This policy sets the minimum controls over physical cash held at branches.

2. Vault custody
2.1 The vault must be opened and closed under dual control by two authorised officers.
2.2 Vault keys and combinations must be held by different officers; no officer may hold both.
2.3 The key register must record every issue and return of a vault key, signed by both officers.
2.4 Vault combinations must be changed at least every six months and whenever an officer leaves.

3. Cash counts
3.1 The branch manager must count the vault cash at the close of each business day.
3.2 The count must be recorded on the daily cash count sheet and signed by the counter and a witness.
3.3 The regional cash officer must perform a surprise count at least once a quarter.

4. Holding limits
4.1 Vault cash must not exceed the branch insurance limit of 250,000.
4.2 Cash above the limit must be remitted to the regional cash centre by the next business day.

5. Differences
5.1 Any cash difference must be investigated by the branch manager on the day it is found.
5.2 Differences above 500 must be reported to the regional operations manager within one business day.
5.3 Differences must be recorded in the cash difference log with their resolution.

6. Teller cash
6.1 Teller cash drawers must be balanced at the end of each shift.
6.2 Teller cash must not exceed 20,000 per drawer during the day.
"""

#: The auditor's answers on the visit, by a word the requirement will carry.
LIVE_ANSWERS = (
    ("witness", "No", "Count sheets for 3, 4 and 6 November carried no witness signature."),
    ("surprise", "Partly", "One surprise count in Q3; none recorded in Q2."),
    ("difference log", "No", "The difference of 740 on 5 November is not in the log."),
)


def _load_dotenv(monkeypatch) -> None:
    from pathlib import Path

    from dotenv import dotenv_values

    env = Path(__file__).resolve().parents[2] / ".env"
    for key, value in dotenv_values(env).items():
        if value is not None:
            monkeypatch.setenv(key, value)


def test_live_a_branch_checklist_audit_on_the_real_model(monkeypatch):
    import json
    import os
    import time

    import pytest

    if os.environ.get("STEP5_LIVE") != "1":
        pytest.skip("bills the provider; run by hand with STEP5_LIVE=1")
    _load_dotenv(monkeypatch)
    out: dict = {}
    ws = workspaces.create_workspace("Branch visit (live)")
    policy = documents.add_document(ws, "branch-cash-policy.txt", LIVE_POLICY.encode(), category="policy")
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"

    def finish(run_id: str, label: str) -> dict:
        began = time.monotonic()
        run = wait_run(ws, run_id, timeout=1800)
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
        started = client.post(f"{base}/registers/checklists", json={"document_id": policy["id"]})
        assert started.status_code == 200, started.text
        finish(started.json()["id"], "checklist_run")
        (register,) = client.get(f"{base}/registers").json()["items"]
        items = client.get(f"{base}/registers/{register['id']}").json()["content"]["items"]
        out["checklist"] = [
            {key: item.get(key) for key in ("id", "requirement", "actor", "timing", "threshold", "evidence_expected", "section")}
            for item in items
        ]
        client.put(
            f"{base}/engagement/criteria-sources",
            json={"sources": [f"requirement_register.{register['id']}"]},
        ).raise_for_status()

        answered: dict[str, str] = {}
        for word, value, note in LIVE_ANSWERS:
            item = next(
                (
                    entry for entry in items
                    # The model may put "witness" in the actor rather than the
                    # requirement's wording: match on both.
                    if word in f"{entry.get('requirement') or ''} {entry.get('actor') or ''}".lower()
                    and entry["id"] not in answered
                ),
                None,
            )
            if item is not None:
                answered[item["id"]] = value
                client.put(
                    f"{base}/registers/{register['id']}/items/{item['id']}/cells/response",
                    json={"value": value, "note": note, "support": [f"document:{policy['id']}"]},
                ).raise_for_status()
        for item in items:
            if item["id"] not in answered:
                client.put(
                    f"{base}/registers/{register['id']}/items/{item['id']}/cells/response",
                    json={"value": "Yes"},
                ).raise_for_status()
                answered[item["id"]] = "Yes"
        out["answers"] = answered

        started = client.post(f"{base}/engagement/current", json={"files": ["report.default"], "mode": "auto"})
        assert started.status_code == 200, started.text
        run = finish(started.json()["id"], "report_run")

        current = workspaces.load_workspace(ws.id)
        out["observations"] = [
            {key: item.get(key) for key in ("id", "criterion_ref", "execution_ref", "outcome", "summary")}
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
