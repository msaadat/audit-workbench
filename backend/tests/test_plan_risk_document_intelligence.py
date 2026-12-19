"""Integration and FM Plan acceptance tests for Annual Plan risk revision
consuming shared document intelligence (Roadmap Items 1 & 2).
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app import document_analysis, documents, main, workspaces
from app.agent.capabilities import RISK_ASSESSMENT_REGISTRY
from app.agent.context import ContextResolver, PRESETS
from app.agent.context.document_intelligence import (
    DocumentIntelligenceRequest,
    read_document_intelligence,
)
from app.agent.context.model import ContextBudget, ContextSource, ContextSpec
from app.agent.context.risk_scope import (
    RISK_DOCUMENTS_SOURCE_ID,
    RISK_DOCUMENT_READINGS_SOURCE_ID,
    risk_universe_scope_with_intelligence,
)
from app.agent.workers import WorkerRequest, WorkerResponseValidationError
from app.agent.workers.risk_revision import (
    RISK_REVISION_WORKER_ID,
    validate_risk_revision,
)
from app.audit_plan import methodology as meth_mod, store as plan_store
from tests.test_plan_engine import _ir_cr_factors
from tests.test_plan_methodology import weighted_sum_methodology


SBP_PASSAGES = [
    "1. Monetary Policy Committee kept the policy rate unchanged at 11 percent on 10 August 2026.",
    "2. Global energy prices increased amid Middle East transit bottlenecks.",
    "3. Maritime freight and marine insurance costs rose by 18 percent in Q2 2026.",
    "4. Supply chain disruptions lengthened import lead times for industrial inputs.",
    "5. Headline inflation is projected in the 5 to 7 percent range during FY27.",
    "6. Real GDP growth is forecast between 3.25 and 4.25 percent for FY27.",
    "7. El Nino weather patterns elevate the risk of monsoon flooding in river basins.",
    "8. Flooding could interrupt regional road transport, warehouses, and agricultural suppliers.",
    "9. Fiscal consolidation depends on timely tax and energy-sector structural reforms.",
    "10. Delays to structural reforms could weigh on export growth and productivity.",
    "11. Current account deficit is projected between 0.5 and 1.5 percent of GDP in FY27.",
    "12. Foreign exchange reserves remain sensitive to external financing inflows.",
]


def _seed_fm_plan_workspace() -> tuple[workspaces.Workspace, str]:
    """Disposable FM Plan fixture with methodology, units, and SBP PR-10-August-2026-1."""
    ws = workspaces.create_workspace("FM Plan SBP Fixture", kind="audit_plan")
    meth_mod.save_methodology(ws, weighted_sum_methodology())
    plan_store.create_assessment(ws, 2026, as_of="2026-08-10")
    for unit in (
        {
            "id": "u_supply",
            "business_group": "Operations",
            "name": "Procurement & Import Supply Chain",
            "engagement": "Procurement & Import Supply Chain",
            "description": "Manages imported raw materials, sea freight contracts, and marine insurance.",
        },
        {
            "id": "u_facilities",
            "business_group": "Operations",
            "name": "Facilities & Regional Logistics",
            "engagement": "Facilities & Regional Logistics",
            "description": "Operates regional plants, river-basin warehouses, and distribution routes.",
        },
        {
            "id": "u_exports",
            "business_group": "Commercial",
            "name": "Export Growth & Productivity",
            "engagement": "Export Growth & Productivity",
            "description": "Executes multi-year export expansion and productivity targets.",
        },
    ):
        plan_store.add_unit(ws, 2026, unit)
        plan_store.add_history_entry(ws, 2026, {"unit_id": unit["id"], "year": 2025, "opinion": "Fair"})
    plan_store.update_scores(
        ws,
        2026,
        [
            {"unit_id": "u_supply", "factors": _ir_cr_factors(50, 10), "rationale": "Baseline supply risk"},
            {"unit_id": "u_facilities", "factors": _ir_cr_factors(45, 10), "rationale": "Baseline facilities risk"},
            {"unit_id": "u_exports", "factors": _ir_cr_factors(45, 10), "rationale": "Baseline export risk"},
        ],
    )
    body = "\n".join(SBP_PASSAGES).encode("utf-8")
    doc = documents.add_document(ws, "PR-10-August-2026-1.txt", body)
    return ws.reload(), doc["id"]


def _persist_sbp_reading(
    ws: workspaces.Workspace,
    doc_id: str,
    *,
    action: str = "analyze",
    extra_prose_number: str = "",
) -> dict:
    doc = next(d for d in ws.documents if d["id"] == doc_id)
    extracted = documents.extract_document(ws, doc_id)
    page_text = extracted["pages"][0]["text"]
    citations = []
    for idx, line in enumerate(SBP_PASSAGES, start=1):
        start = page_text.find(line)
        citations.append(
            {
                "id": f"c{idx}",
                "page": 1,
                "excerpt": line,
                "start_character": start,
                "end_character": start + len(line),
                "source_sha1": doc["sha1"],
            }
        )
    planning_reading = {
        "executive_summary": {
            "text": (
                "SBP held the policy rate at 11 percent on 10 August 2026 while highlighting "
                f"external cost, weather, and reform risks.{extra_prose_number}"
            ),
            "citation_ids": ["c1", "c5", "c6"],
        },
        "developments": [
            {"text": "Energy, freight, and insurance costs rose by 18 percent with longer import lead times.", "citation_ids": ["c2", "c3", "c4"]},
            {"text": "El Nino increases monsoon flooding risks for transport and suppliers.", "citation_ids": ["c7", "c8"]},
            {"text": "Structural reform delays threaten export growth and productivity.", "citation_ids": ["c9", "c10"]},
        ],
        "outlook": [
            {"text": "FY27 inflation projected at 5-7 percent and GDP growth at 3.25-4.25 percent.", "citation_ids": ["c5", "c6"]},
            {"text": "FY27 current account deficit projected at 0.5-1.5 percent of GDP.", "citation_ids": ["c11", "c12"]},
        ],
        "uncertainties": [
            {"text": "External financing inflows and global energy prices remain volatile.", "citation_ids": ["c2", "c12"]},
        ],
        "risk_drivers": [
            {
                "driver": "Energy, freight and insurance costs and supply disruptions",
                "possible_exposure": "If operations rely on imported inputs or sea lanes, landed costs and lead times could rise.",
                "planning_question": "Which activities depend on imported inputs or shipping routes, and how material is the exposure?",
                "citation_ids": ["c2", "c3", "c4"],
            },
            {
                "driver": "El Nino and flooding",
                "possible_exposure": "If facilities or suppliers sit in flood-prone basins, operations could be interrupted.",
                "planning_question": "Which facilities, suppliers or routes could be interrupted?",
                "citation_ids": ["c7", "c8"],
            },
            {
                "driver": "Delays to structural reforms",
                "possible_exposure": "If commercial plans assume rapid export expansion, targets could slip.",
                "planning_question": "Which plans depend on export growth or productivity assumptions?",
                "citation_ids": ["c9", "c10"],
            },
        ],
    }
    return document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "abstract_markdown": "SBP held policy rate at 11% on 10 August 2026. [c1]",
            "summary_markdown": "## Executive summary\n\nSBP held policy rate at 11% on 10 August 2026. [c1]",
            "audit_notes_markdown": "\n".join(
                f"- {d['possible_exposure']} {d['planning_question']} [{d['citation_ids'][0]}]"
                for d in planning_reading["risk_drivers"]
            ),
            "citations": citations,
            "planning_reading": planning_reading,
        },
        action=action,
        provider="fake",
        model="fake-model",
    )


def _wait_for_status(client: TestClient, ws_id: str, year: int, run_id: str, target: set[str], timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        resp = client.get(f"/api/plan/{ws_id}/assessments/{year}/revisions/{run_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last.get("status") in target:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not reach {target}; last={last.get('status')} error={last.get('error')}")


def test_fm_plan_pending_candidate_fallback_then_acceptance():
    """With a stale active reading and a pending replacement, risk_scope falls back
    without silent acceptance; once accepted, all 3 implications and 12 passages flow in."""
    ws, doc_id = _seed_fm_plan_workspace()
    first = _persist_sbp_reading(ws, doc_id, action="analyze")
    active_id = first["effective"]["id"]

    # Create a fresh replacement candidate via refresh, then stale the active record.
    refreshed = _persist_sbp_reading(ws, doc_id, action="refresh")
    cand_id = refreshed["candidate"]["id"]
    active_path = ws.root / "Documents" / ".analysis" / doc_id / "generated" / f"{active_id}.json"
    active_data = json.loads(active_path.read_text(encoding="utf-8"))
    active_data["source_sha1"] = "stale_sha1"
    active_path.write_text(json.dumps(active_data), encoding="utf-8")

    # 1. Before acceptance: fallback to raw_pages, zero document_readings, no silent acceptance.
    scope_before, _, intel_before = risk_universe_scope_with_intelligence(
        ws.reload(),
        year=2026,
        instruction="Review SBP August 2026 release.",
        document_ids=[doc_id],
    )
    assert scope_before.candidates[RISK_DOCUMENT_READINGS_SOURCE_ID] == ()
    assert len(scope_before.candidates[RISK_DOCUMENTS_SOURCE_ID]) == 1
    assert "raw_pages" in scope_before.candidates[RISK_DOCUMENTS_SOURCE_ID][0].representations
    assert intel_before.items[0].fallback_reason == "stale_active_reading_with_pending_candidate"
    assert intel_before.items[0].blocker == "candidate_pending_acceptance"
    assert intel_before.blockers()[0]["blocker"] == "candidate_pending_acceptance"
    assert intel_before.items[0].pending_candidate_id == cand_id

    # Reading alone changes no drivers, scores, or assessments.
    assess_before = plan_store.get_assessment(ws.reload(), 2026)
    assert assess_before["drivers"] == []

    # 2. Accept candidate and repeat: reading + 12 verified source passages supplied.
    loaded = document_analysis.load_analysis(ws.reload(), doc_id)
    document_analysis.accept_candidate(
        ws.reload(),
        doc_id,
        {
            "index_revision": loaded["index_revision"],
            "review_revision": loaded["review_revision"],
        },
    )
    scope_after, _, intel_after = risk_universe_scope_with_intelligence(
        ws.reload(),
        year=2026,
        instruction="Review SBP August 2026 release.",
        document_ids=[doc_id],
    )
    assert len(scope_after.candidates[RISK_DOCUMENT_READINGS_SOURCE_ID]) == 1
    reading_payload = scope_after.candidates[RISK_DOCUMENT_READINGS_SOURCE_ID][0].representations["summary"]
    assert reading_payload["analysis_id"] == cand_id
    assert len(reading_payload["reading"]["risk_drivers"]) == 3
    assert len(scope_after.candidates[RISK_DOCUMENTS_SOURCE_ID]) == 12
    assert all(
        "excerpt" in c.representations for c in scope_after.candidates[RISK_DOCUMENTS_SOURCE_ID]
    )
    assert intel_after.items[0].mode == "reading"


def test_prose_only_figure_rejected_and_truncation_safe_citation_accepted():
    """Indicator figures present only in generated reading prose are rejected,
    while figures backed by a cited source passage pass even under tight excerpt budgets."""
    ws, doc_id = _seed_fm_plan_workspace()
    # Inject a synthetic figure "42.5%" ONLY into generated reading prose (not in any source passage).
    _persist_sbp_reading(
        ws,
        doc_id,
        action="analyze",
        extra_prose_number=" Unverified synthetic figure 42.5 percent in prose only.",
    )

    scope, _, intel = risk_universe_scope_with_intelligence(
        ws.reload(),
        year=2026,
        instruction="Assess SBP implications for FY27.",
        document_ids=[doc_id],
    )
    preset = PRESETS.get("risk.universe")
    _, bundle = ContextResolver().resolve(
        ws.reload(),
        {"id": "risk.revised", "context_spec": preset.spec},
        {"id": "risk:2026:grounding", "kind": "risk_revision"},
        scope,
    )
    req = WorkerRequest(
        worker_id=RISK_REVISION_WORKER_ID,
        capability_id="risk.revised",
        unit_id="risk:2026:grounding",
        context=bundle,
        unit_input={
            "year": 2026,
            "verified_citation_excerpts": intel.verified_excerpts_by_document(),
        },
    )

    # 1. Reject indicator figure present ONLY in generated prose (42.5).
    bad_prose_proposal = {
        "summary": "Propose driver with prose-only figure.",
        "drivers": [
            {
                "ref": "drv_bad",
                "action": "add",
                "area": "Macro",
                "risk_factors": "Cost spike",
                "assessment": "Review supply chain",
                "indicators": [{"metric": "Synthetic", "prior": "11%", "current": "42.5%", "note": ""}],
                "impacted_units": [{"unit_id": "u_supply", "impact": "Higher cost", "direction": "increased"}],
                "sources": [doc_id],
                "source_excerpts": [{"document_id": doc_id, "citation_id": "c1", "page": 1}],
            }
        ],
        "unit_changes": [],
    }
    with pytest.raises(WorkerResponseValidationError, match="42.5"):
        validate_risk_revision(bad_prose_proposal, req)

    # 2. Reject unknown citation_id in source_excerpts.
    bad_cid_proposal = {
        "summary": "Propose driver with unknown citation.",
        "drivers": [
            {
                "ref": "drv_cid",
                "action": "add",
                "area": "Freight",
                "risk_factors": "Freight cost rose 18%",
                "assessment": "Review supply chain",
                "indicators": [{"metric": "Freight", "prior": "", "current": "18% in Q2 2026", "note": ""}],
                "impacted_units": [],
                "sources": [doc_id],
                "source_excerpts": [{"document_id": doc_id, "citation_id": "c999", "page": 1}],
            }
        ],
        "unit_changes": [],
    }
    with pytest.raises(WorkerResponseValidationError, match="unknown citation 'c999'"):
        validate_risk_revision(bad_cid_proposal, req)

    # 3. Tight excerpt budget trims most excerpts from the prompt bundle, yet
    # a figure from a cited source passage (c5: "5 to 7 percent range during FY27")
    # still validates cleanly via verified_citation_excerpts without false rejection.
    tight_sources = tuple(
        ContextSource(
            id=s.id,
            source_type=s.source_type,
            required=s.required,
            selector=s.selector,
            representations=s.representations,
            budget=ContextBudget(max_items=2, max_characters=400) if s.id == RISK_DOCUMENTS_SOURCE_ID else s.budget,
            contiguous=s.contiguous,
        )
        for s in preset.spec.sources
    )
    tight_spec = ContextSpec(sources=tight_sources, budget=preset.spec.budget, privacy=preset.spec.privacy)
    _, tight_bundle = ContextResolver().resolve(
        ws.reload(),
        {"id": "risk.revised", "context_spec": tight_spec},
        {"id": "risk:2026:tight", "kind": "risk_revision"},
        scope,
    )
    # Confirm c5 was actually trimmed out of the prompt bundle.
    prompt_doc_cids = {
        item.content.get("citation_id")
        for item in tight_bundle.items
        if item.source_id == RISK_DOCUMENTS_SOURCE_ID and isinstance(item.content, dict)
    }
    assert "c5" not in prompt_doc_cids

    tight_req = WorkerRequest(
        worker_id=RISK_REVISION_WORKER_ID,
        capability_id="risk.revised",
        unit_id="risk:2026:tight",
        context=tight_bundle,
        unit_input={
            "year": 2026,
            "verified_citation_excerpts": intel.verified_excerpts_by_document(),
        },
    )
    valid_trimmed_proposal = {
        "summary": "FY27 inflation outlook remains 5-7%.",
        "drivers": [
            {
                "ref": "drv_ok",
                "action": "add",
                "area": "Inflation outlook",
                "risk_factors": "Headline inflation projected at 5-7% in FY27.",
                "assessment": "Monitor procurement cost inflation.",
                "indicators": [{"metric": "FY27 inflation", "prior": "11%", "current": "5-7% in FY27", "note": "SBP forecast"}],
                "impacted_units": [{"unit_id": "u_supply", "impact": "Cost pressure", "direction": "increased"}],
                "sources": [doc_id],
                "source_excerpts": [{"document_id": doc_id, "citation_id": "c5", "page": 1}],
            }
        ],
        "unit_changes": [],
    }
    validated = validate_risk_revision(valid_trimmed_proposal, tight_req)
    assert validated["drivers"][0]["source_excerpts"][0]["citation_id"] == "c5"
    # Even under the tight budget, the prose-only figure 42.5 is STILL rejected.
    with pytest.raises(WorkerResponseValidationError, match="42.5"):
        validate_risk_revision(bad_prose_proposal, tight_req)


def test_fm_plan_end_to_end_revision_reuses_reading_with_zero_doc_analysis_calls(monkeypatch):
    """End-to-end FM Plan revision consumes all 3 SBP implications, preserves excerpt links,
    makes zero document-analysis calls, and respects permission-mode rejection."""
    ws, doc_id = _seed_fm_plan_workspace()
    _persist_sbp_reading(ws, doc_id, action="analyze")

    # Guard: document-analysis persistence must never be invoked during risk revision.
    def fail_if_reanalyzed(*args, **kwargs):
        raise AssertionError("Document analysis must not be repeated during risk.revised")

    monkeypatch.setattr(document_analysis, "persist_analysis", fail_if_reanalyzed)

    captured_prompts: list[str] = []
    canned = {
        "summary": "Applied all three SBP August 2026 risk signals with cited source passages.",
        "drivers": [
            {
                "ref": "drv_freight",
                "action": "add",
                "area": "Energy, freight and insurance costs",
                "risk_factors": "Freight and marine insurance rose 18% in Q2 2026 with longer import lead times.",
                "assessment": "Elevate procurement and import supply chain review.",
                "indicators": [{"metric": "Freight & insurance", "prior": "", "current": "18% in Q2 2026", "note": "SBP Q2 increase"}],
                "impacted_units": [{"unit_id": "u_supply", "impact": "Imported inputs exposure", "direction": "increased"}],
                "sources": [doc_id],
                "source_excerpts": [
                    {"document_id": doc_id, "citation_id": "c2", "page": 1},
                    {"document_id": doc_id, "citation_id": "c3", "page": 1},
                    {"document_id": doc_id, "citation_id": "c4", "page": 1},
                ],
            },
            {
                "ref": "drv_flood",
                "action": "add",
                "area": "El Nino and flooding",
                "risk_factors": "Monsoon flooding risks disrupting river-basin facilities and suppliers.",
                "assessment": "Review regional logistics resilience.",
                "indicators": [],
                "impacted_units": [{"unit_id": "u_facilities", "impact": "River-basin warehouse interruption", "direction": "increased"}],
                "sources": [doc_id],
                "source_excerpts": [
                    {"document_id": doc_id, "citation_id": "c7", "page": 1},
                    {"document_id": doc_id, "citation_id": "c8", "page": 1},
                ],
            },
            {
                "ref": "drv_reforms",
                "action": "add",
                "area": "Delays to structural reforms",
                "risk_factors": "Reform delays could weigh on FY27 GDP (3.25-4.25%) and export growth.",
                "assessment": "Challenge export expansion assumptions.",
                "indicators": [{"metric": "FY27 GDP forecast", "prior": "", "current": "3.25-4.25% for FY27", "note": "SBP projection"}],
                "impacted_units": [{"unit_id": "u_exports", "impact": "Export growth assumptions", "direction": "increased"}],
                "sources": [doc_id],
                "source_excerpts": [
                    {"document_id": doc_id, "citation_id": "c6", "page": 1},
                    {"document_id": doc_id, "citation_id": "c9", "page": 1},
                    {"document_id": doc_id, "citation_id": "c10", "page": 1},
                ],
            },
        ],
        "unit_changes": [
            {
                "unit_id": "u_supply",
                "driver_ref": "drv_freight",
                "factor_changes": [
                    {"factor": "operational", "from": 5, "to": 8, "reason": "18% freight & insurance cost surge and import delays (c3, c4)."}
                ],
                "rationale": "Elevated imported input and shipping risk per SBP 10 Aug 2026.",
            }
        ],
    }

    def fake_chat(messages, **kwargs):
        captured_prompts.append("\n".join(str(m.get("content") or "") for m in messages))
        return {
            "content": json.dumps(canned),
            "usage": {"prompt_tokens": 500, "completion_tokens": 300},
            "model": "mock-model",
            "provider": "mock",
        }

    monkeypatch.setattr("app.llm.chat", fake_chat)

    client = TestClient(main.create_app())
    # 1. Rejecting a proposal in permission mode leaves the assessment unchanged.
    rej_start = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions",
        json={"instruction": "Evaluate SBP 10 August 2026 release.", "document_ids": [doc_id]},
    )
    assert rej_start.status_code == 200
    rej_run_id = rej_start.json()["run_id"]
    _wait_for_status(client, ws.id, 2026, rej_run_id, {"awaiting_approval"})
    rej_decide = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions/{rej_run_id}/decide",
        json={"accepted_item_ids": []},
    )
    assert rej_decide.status_code == 200
    _wait_for_status(client, ws.id, 2026, rej_run_id, {"completed", "completed_with_open_items", "cancelled"})
    after_reject = plan_store.get_assessment(ws.reload(), 2026)
    assert after_reject["drivers"] == []
    assert next(u for u in after_reject["units"] if u["id"] == "u_supply")["factors"]["operational"] == 5

    # Confirm the worker prompt received both the structured planning reading and source passages.
    assert len(captured_prompts) == 1
    assert "Attached document planning readings" in captured_prompts[0]
    assert "Attached document source passages:" in captured_prompts[0]
    assert "Which activities depend on imported inputs or shipping routes" in captured_prompts[0]

    # 2. Accepting all items commits all 3 drivers with excerpt links and the unit change.
    acc_start = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions",
        json={"instruction": "Apply SBP 10 August 2026 release.", "document_ids": [doc_id]},
    )
    assert acc_start.status_code == 200
    acc_run_id = acc_start.json()["run_id"]
    waiting = _wait_for_status(client, ws.id, 2026, acc_run_id, {"awaiting_approval"})
    approval_items = waiting["pending_approval"]["items"]
    assert len(approval_items) == 4  # 3 drivers + 1 unit change
    acc_decide = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions/{acc_run_id}/decide",
        json={"accepted_item_ids": [item["id"] for item in approval_items]},
    )
    assert acc_decide.status_code == 200
    done = _wait_for_status(client, ws.id, 2026, acc_run_id, {"completed", "completed_with_open_items", "failed"})
    assert done["status"] in {"completed", "completed_with_open_items"}, done.get("error")

    final_assess = plan_store.get_assessment(ws.reload(), 2026)
    assert len(final_assess["drivers"]) == 3
    by_area = {d["area"]: d for d in final_assess["drivers"]}
    assert [e["citation_id"] for e in by_area["Energy, freight and insurance costs"]["source_excerpts"]] == ["c2", "c3", "c4"]
    assert [e["citation_id"] for e in by_area["El Nino and flooding"]["source_excerpts"]] == ["c7", "c8"]
    assert [e["citation_id"] for e in by_area["Delays to structural reforms"]["source_excerpts"]] == ["c6", "c9", "c10"]
    assert next(u for u in final_assess["units"] if u["id"] == "u_supply")["factors"]["operational"] == 8


def test_editing_active_reading_while_proposal_awaits_approval_blocks_commit(monkeypatch):
    """If the consumed reading's effective overrides change before commit,
    parent-hash verification detects the drift and blocks committing stale output."""
    ws, doc_id = _seed_fm_plan_workspace()
    saved = _persist_sbp_reading(ws, doc_id, action="analyze")

    canned = {
        "summary": "Raise supply chain operational risk.",
        "drivers": [],
        "unit_changes": [
            {
                "unit_id": "u_supply",
                "factor_changes": [
                    {"factor": "operational", "from": 5, "to": 7, "reason": "Supply disruption."}
                ],
                "rationale": "Updated.",
            }
        ],
    }

    monkeypatch.setattr(
        "app.llm.chat",
        lambda messages, **kwargs: {
            "content": json.dumps(canned),
            "usage": {"prompt_tokens": 100, "completion_tokens": 80},
            "model": "mock-model",
            "provider": "mock",
        },
    )

    client = TestClient(main.create_app())
    started = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions",
        json={"instruction": "Update supply risk.", "document_ids": [doc_id]},
    )
    run_id = started.json()["run_id"]
    waiting = _wait_for_status(client, ws.id, 2026, run_id, {"awaiting_approval"})
    item_id = waiting["pending_approval"]["items"][0]["id"]

    # Auditor edits the active reading while the proposal is waiting for approval!
    document_analysis.patch_review(
        ws.reload(),
        doc_id,
        {
            "review_revision": saved["review_revision"],
            "summary_markdown": "Auditor override: exposure already hedged for 2026. [c1]",
        },
    )

    decided = client.post(
        f"/api/plan/{ws.id}/assessments/2026/revisions/{run_id}/decide",
        json={"accepted_item_ids": [item_id]},
    )
    assert decided.status_code == 200
    done = _wait_for_status(client, ws.id, 2026, run_id, {"completed", "completed_with_open_items", "failed", "conflict"})
    assert done["status"] in {"failed", "conflict"}
    # Score was NOT overwritten by the stale proposal.
    assert next(u for u in plan_store.get_assessment(ws.reload(), 2026)["units"] if u["id"] == "u_supply")["factors"]["operational"] == 5


def test_missing_methodology_or_eligible_units_reports_blocked():
    """Without a methodology or eligible in-scope units, risk.revised reports blocked."""
    # 1. Missing assessment / methodology.
    ws_empty = workspaces.create_workspace("Empty Plan", kind="audit_plan")
    state_empty = RISK_ASSESSMENT_REGISTRY.workflow_state(
        ws_empty, {"instruction": "Review SBP release."}
    )
    assert state_empty["risk.revised"]["state"] == "blocked"
    assert state_empty["risk.revised"]["reasons"]

    # 2. Assessment exists, but zero eligible in-scope units.
    ws_no_units = workspaces.create_workspace("No Units Plan", kind="audit_plan")
    meth_mod.save_methodology(ws_no_units, weighted_sum_methodology())
    plan_store.create_assessment(ws_no_units, 2026, as_of="2026-08-10")
    state_no_units = RISK_ASSESSMENT_REGISTRY.workflow_state(
        ws_no_units.reload(), {"year": 2026, "instruction": "Review SBP release."}
    )
    assert state_no_units["risk.revised"]["state"] == "blocked"
    assert "no in-scope units" in state_no_units["risk.revised"]["reasons"][0].lower()

    # Read-only intelligence check still works cleanly without methodology/units.
    doc = documents.add_document(ws_empty, "note.txt", b"Policy note text.")
    intel = read_document_intelligence(
        ws_empty.reload(),
        DocumentIntelligenceRequest(
            document_ids=(doc["id"],),
            profile=document_analysis.ANNUAL_PLANNING,
            include=("executive_summary",),
            fallback="raw_pages",
        ),
    )
    assert intel.items[0].mode == "fallback_raw_pages"
