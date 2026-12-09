"""Phase 5 tests: engagements started from the plan, risk assessment extract,
planning context integration, derived statuses, completion -> audit history
sync, deletion handling, frequency occurrences, access boundary, and the
Plan Dashboard (§4.7, §7).
"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import auth, main, projection_cache, registry, report as report_mod, workspaces
from app.agent.context import ContextResolver, PRESETS
from app.agent.context.adapters import apm_document_methodology_scope
from app.agent.workflow import Readiness
from app.audit_plan import engagements, methodology as meth_mod, store as plan_store


SAMPLE_METHODOLOGY = {
    "name": "FM Weighted-Sum",
    "groups": [
        {"id": "IR", "name": "Inherent risk", "aggregation": "sum"},
        {"id": "CR", "name": "Control risk", "aggregation": "sum"},
    ],
    "factors": [
        {"id": "materiality", "group": "IR", "name": "Materiality", "scale_min": 1, "scale_max": 10},
        {"id": "operational", "group": "IR", "name": "Operational", "scale_min": 1, "scale_max": 10},
        {"id": "control_env", "group": "CR", "name": "Control Env", "scale_min": 1, "scale_max": 10},
    ],
    "score_formula": "round(IR * 0.8 + CR * 0.2)",
    "rating_rule": "bands",
    "ratings": [
        {"id": "H", "label": "High", "min_score": 14, "cycle_years": 1},
        {"id": "M", "label": "Medium", "min_score": 8, "cycle_years": 3},
        {"id": "L", "label": "Low", "min_score": 0, "cycle_years": 5},
    ],
    "override": {"allowed": True, "justification_required": True, "direction": "any"},
    "coverage": {"never_audited": "due", "engagement_rating": "highest", "engagement_due": "any_unit_due"},
    "opinions": ["Satisfactory", "Fair", "Marginal", "Unsatisfactory"],
    "plan_line_types": ["Risk-based", "Regulatory", "Special"],
}


def _seed_plan_workspace():
    ws = workspaces.create_workspace(
        "FM Annual Plan", "Financial management universe", kind=workspaces.AUDIT_PLAN_WORKSPACE_KIND
    )
    meth_mod.save_methodology(ws, SAMPLE_METHODOLOGY)
    plan_store.create_assessment(ws, 2026, as_of="2025-12-15")
    # Unit 1: High risk (IR=18, CR=10 -> 16 -> H, due in 2026) -> Finance Audit
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_reg_rep",
            "business_group": "Finance",
            "name": "Regulatory Reporting",
            "engagement": "Finance Audit",
            "description": "SBP statutory returns",
            "materiality_basis": "All regulatory filings",
            "in_scope": True,
        },
    )
    plan_store.update_scores(
        ws,
        2026,
        [
            {
                "unit_id": "u_reg_rep",
                "factors": {"materiality": 9, "operational": 9, "control_env": 10},
                "rationale": "Complex statutory reporting requirements",
                "reason": "Initial scoring",
            }
        ],
    )
    plan_store.add_history_entry(
        ws, 2026, {"unit_id": "u_reg_rep", "year": 2024, "opinion": "Fair", "engagement": "Finance Audit"}
    )
    # Unit 2: Medium risk (IR=10, CR=5 -> 9 -> M, audited 2022 -> due in 2026) -> Treasury Audit
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_treasury",
            "business_group": "Treasury",
            "name": "Treasury Back Office",
            "engagement": "Treasury Audit",
            "in_scope": True,
        },
    )
    plan_store.update_scores(
        ws,
        2026,
        [
            {
                "unit_id": "u_treasury",
                "factors": {"materiality": 5, "operational": 5, "control_env": 5},
                "rationale": "Stable treasury controls",
                "reason": "Initial scoring",
            }
        ],
    )
    plan_store.add_history_entry(
        ws, 2026, {"unit_id": "u_treasury", "year": 2022, "opinion": "Satisfactory", "engagement": "Treasury Audit"}
    )
    # Unit 3: Low risk (IR=4, CR=2 -> 4 -> L, audited 2025 -> covered_last_year)
    plan_store.add_unit(
        ws,
        2026,
        {
            "id": "u_admin",
            "business_group": "Operations",
            "name": "General Admin",
            "engagement": "Admin Audit",
            "in_scope": True,
        },
    )
    plan_store.update_scores(
        ws,
        2026,
        [
            {
                "unit_id": "u_admin",
                "factors": {"materiality": 2, "operational": 2, "control_env": 2},
                "rationale": "Low complexity",
                "reason": "Initial scoring",
            }
        ],
    )
    plan_store.add_history_entry(
        ws, 2026, {"unit_id": "u_admin", "year": 2025, "opinion": "Satisfactory", "engagement": "Admin Audit"}
    )
    # Top-down driver targeting u_reg_rep
    plan_store.add_driver(
        ws,
        2026,
        {
            "area": "Regulatory environment",
            "risk_factors": "New SBP reporting circular issued.",
            "assessment": "Review reporting accuracy in 2026.",
            "impacted_units": [{"unit_id": "u_reg_rep", "impact": "New statutory schedules"}],
        },
    )
    return ws


def test_start_engagement_extract_staleness_refresh_and_planning_context():
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())

    dash0 = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard")
    assert dash0.status_code == 200
    d0 = dash0.json()
    assert d0["headline"]["planned_lines"] == 2
    assert d0["headline"]["not_started"] == 2
    fin_line = next(l for l in d0["plan_lines"] if l["title"] == "Finance Audit")
    assert fin_line["execution_status"] == "not_started"

    # Start engagement from the Finance Audit line
    started = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{fin_line['id']}/start-engagement",
        json={},
    )
    assert started.status_code == 200
    payload = started.json()
    audit_id = payload["workspace"]["id"]
    assert payload["workspace"]["name"] == "Finance Audit 2026"
    assert payload["extract"]["source"]["plan_workspace_id"] == ws.id
    assert len(payload["extract"]["units"]) == 1
    assert payload["extract"]["units"][0]["id"] == "u_reg_rep"
    assert payload["extract"]["units"][0]["final_rating"] == "H"
    assert len(payload["extract"]["drivers"]) == 1

    # Dashboard now shows Finance Audit as "planning" (linked audit exists, planning incomplete)
    fin_after = next(l for l in payload["dashboard"]["plan_lines"] if l["id"] == fin_line["id"])
    assert fin_after["execution_status"] == "planning"
    assert fin_after["linked_workspace_id"] == audit_id
    assert payload["dashboard"]["headline"]["planning"] == 1
    assert payload["dashboard"]["headline"]["not_started"] == 1

    # Audit workspace exposes read-only extract, initially fresh (not stale)
    ext = client.get(f"/api/workspaces/{audit_id}/planning/risk-extract")
    assert ext.status_code == 200
    assert ext.json()["has_extract"] is True
    assert ext.json()["stale"] is False

    # Planning APM context resolver automatically supplies the declared `risk_extract` source
    audit_ws = workspaces.load_workspace(audit_id, expected_kind="audit")
    apm_preset = PRESETS.get("planning.apm")
    scope = apm_document_methodology_scope(audit_ws)
    manifest, bundle = ContextResolver().resolve(
        audit_ws,
        {"id": "planning.apm_ready", "context_spec": apm_preset.spec},
        {"id": "apm:1", "kind": "apm"},
        scope,
    )
    extract_items = [item for item in bundle.items if item.source_id == "risk_extract"]
    assert len(extract_items) == 1
    assert extract_items[0].source_ref == "planning:risk_extract"
    assert extract_items[0].content["units"][0]["name"] == "Regulatory Reporting"

    # Mutate u_reg_rep score in the plan -> extract becomes STALE, never auto-mutates!
    upd = client.patch(
        f"/api/plan/{ws.id}/assessments/2026/scores",
        json={"unit_id": "u_reg_rep", "factors": {"operational": 10}, "reason": "Higher complexity"},
    )
    assert upd.status_code == 200
    stale_check = client.get(f"/api/workspaces/{audit_id}/planning/risk-extract").json()
    assert stale_check["stale"] is True
    assert stale_check["extract"]["units"][0]["factors"]["operational"] == 9  # snapshot unchanged!

    # Explicit refresh updates snapshot and clears stale flag
    refreshed = client.post(f"/api/workspaces/{audit_id}/planning/risk-extract/refresh")
    assert refreshed.status_code == 200
    assert refreshed.json()["stale"] is False
    assert refreshed.json()["extract"]["units"][0]["factors"]["operational"] == 10


def test_derived_completion_syncs_audit_history_home_progress_and_contrast(monkeypatch):
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())

    dash0 = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    fin_line = next(l for l in dash0["plan_lines"] if l["title"] == "Finance Audit")
    started = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{fin_line['id']}/start-engagement",
        json={"name": "Finance Audit 2026"},
    ).json()
    audit_id = started["workspace"]["id"]

    # Write a report stating a Satisfactory rating inside the audit workspace
    audit_ws = workspaces.load_workspace(audit_id, expected_kind="audit")
    audit_ws.report = {
        "markdown": "## Audit Conclusion\n\nOverall rating: **Satisfactory.** Controls operated effectively.",
        "generated_markdown": "",
    }
    audit_ws.save()
    assert report_mod.stated_rating(audit_ws) == "Satisfactory"

    # 1. Simulate planning complete -> status = fieldwork
    monkeypatch.setattr(
        "app.engagement_progress.engagement_status_payload",
        lambda _ws: {
            "phases": [
                {"id": "planning", "complete": True},
                {"id": "fieldwork", "complete": False},
                {"id": "report", "complete": False},
            ]
        },
    )
    monkeypatch.setattr(
        "app.rcm_execution.completion",
        lambda _ws, **_kw: {"status": "completed_with_open_items"},
    )
    monkeypatch.setattr(
        "app.report.quality_checks",
        lambda _ws, **_kw: {"issues": [{"severity": "error", "message": "open"}], "ok": False},
    )
    # The patched status functions read no file, so the linked audit's
    # cached facts would outlive them.
    projection_cache.clear()
    d_fw = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    assert next(l for l in d_fw["plan_lines"] if l["id"] == fin_line["id"])["execution_status"] == "fieldwork"

    # 2. Simulate fieldwork complete (not yet verified) -> status = reporting
    monkeypatch.setattr(
        "app.engagement_progress.engagement_status_payload",
        lambda _ws: {
            "phases": [
                {"id": "planning", "complete": True},
                {"id": "fieldwork", "complete": True},
                {"id": "report", "complete": False},
            ]
        },
    )
    # The patched status functions read no file, so the linked audit's
    # cached facts would outlive them.
    projection_cache.clear()
    d_rep = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    assert next(l for l in d_rep["plan_lines"] if l["id"] == fin_line["id"])["execution_status"] == "reporting"

    # 3. Simulate audit.verified satisfied + Satisfactory rating -> completed + auto history sync!
    monkeypatch.setattr(
        "app.rcm_execution.completion",
        lambda _ws, **_kw: {"status": "completed"},
    )
    monkeypatch.setattr(
        "app.report.quality_checks",
        lambda _ws, **_kw: {"issues": [], "ok": True},
    )
    # The patched status functions read no file, so the linked audit's
    # cached facts would outlive them.
    projection_cache.clear()
    d_done = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    fin_done = next(l for l in d_done["plan_lines"] if l["id"] == fin_line["id"])
    assert fin_done["execution_status"] == "completed"
    assert fin_done["audit_rating"] == "Satisfactory"
    assert d_done["headline"]["completed"] == 1
    assert d_done["headline"]["completed_total"] == 1
    assert d_done["history_synced"] is True

    # Completed ratings vs risk rating flags High-risk unit returning Satisfactory!
    comp = d_done["completed_vs_risk"]
    assert len(comp) == 1
    assert comp[0]["unit_id"] == "u_reg_rep"
    assert comp[0]["risk_rating"] == "H"
    assert comp[0]["audit_opinion"] == "Satisfactory"
    assert comp[0]["contrast"] == "high_risk_satisfactory"

    # Audit history on the 2026 assessment now has the 2026 Satisfactory entry (idempotent on reload)
    assess = client.get(f"/api/plan/{ws.id}/assessments/2026").json()
    h2026 = [h for h in assess["history"] if h["unit_id"] == "u_reg_rep" and h["year"] == 2026]
    assert len(h2026) == 1
    assert h2026[0]["opinion"] == "Satisfactory"

    d_done2 = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    assert d_done2["history_synced"] is False  # idempotent!

    # Home page workspace card shows latest year progress (1 of 2 completed)
    ws_list = client.get("/api/workspaces", params={"kind": "audit_plan"}).json()
    card = next(item for item in ws_list if item["id"] == ws.id)
    assert card["plan_summary"]["completed_lines"] == 1
    assert card["plan_summary"]["planned_lines"] == 2


def test_link_existing_delete_workspace_outside_completion_and_occurrences():
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())

    # Create an existing standalone audit workspace and advance its revision well past the plan's
    existing = workspaces.create_workspace("Existing Treasury Review", "Standalone")
    for _ in range(5):
        existing.save()
    assert existing.revision != ws.reload().revision

    avail = client.get(f"/api/plan/{ws.id}/available-engagements").json()["engagements"]
    assert any(item["id"] == existing.id for item in avail)

    dash0_resp = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard")
    plan_etag = dash0_resp.headers["etag"]
    dash0 = dash0_resp.json()
    treas_line = next(l for l in dash0["plan_lines"] if l["title"] == "Treasury Audit")

    # Linking with If-Match for the plan workspace must NOT apply the plan's revision
    # to the linked audit workspace (whose revision is completely independent)!
    linked = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{treas_line['id']}/link-engagement",
        headers={"If-Match": plan_etag},
        json={"workspace_id": existing.id},
    )
    assert linked.status_code == 200, linked.text
    assert next(l for l in linked.json()["dashboard"]["plan_lines"] if l["id"] == treas_line["id"])[
        "linked_workspace_id"
    ] == existing.id

    # Deleting the linked audit workspace returns the line to not_started with a note (§4.7)
    deleted = client.delete(f"/api/workspaces/{existing.id}")
    assert deleted.status_code == 200
    dash_after_del = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    treas_after = next(l for l in dash_after_del["plan_lines"] if l["id"] == treas_line["id"])
    assert treas_after["execution_status"] == "not_started"
    assert treas_after["linked_workspace_id"] is None
    assert "Existing Treasury Review" in (treas_after["deleted_note"] or "")

    # Mark Treasury Audit completed outside the app with opinion + reason -> writes audit history!
    bad_op = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{treas_line['id']}/complete-outside",
        json={"opinion": "NotAValidOpinion", "reason": "External review"},
    )
    assert bad_op.status_code == 400

    outside = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{treas_line['id']}/complete-outside",
        json={"opinion": "Marginal", "reason": "Co-sourced audit issued May 2026"},
    )
    assert outside.status_code == 200
    treas_out = next(l for l in outside.json()["plan_lines"] if l["id"] == treas_line["id"])
    assert treas_out["execution_status"] == "completed_outside"
    assert treas_out["audit_rating"] == "Marginal"
    assert outside.json()["headline"]["completed_outside"] == 1

    # Add a quarterly frequency-based regulatory line with due_days_after_period=30
    added = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines",
        json={
            "origin": "other",
            "title": "A-Series Review",
            "type": "Regulatory",
            "unit_ids": [],
            "reason": "Quarterly statutory certification",
            "frequency": "quarterly",
            "due_days_after_period": 30,
            "recurring": True,
        },
    )
    assert added.status_code == 200
    q_line = next(l for l in added.json()["plan_lines"] if l["title"] == "A-Series Review")
    q1_id = q_line["occurrences"][0]["id"]
    q2_id = q_line["occurrences"][1]["id"]

    # Complete Q1 outside app; leave Q2 unstarted past its due date (2026-07-30) -> overdue!
    client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{q_line['id']}/complete-outside",
        json={"occurrence_id": q1_id, "opinion": "Satisfactory", "reason": "Q1 filed on time"},
    )
    dash_aug = engagements.get_dashboard(ws.reload(), 2026, today=date(2026, 8, 15))
    q_dash = next(l for l in dash_aug["plan_lines"] if l["id"] == q_line["id"])
    assert q_dash["occurrences_completed"] == 1
    assert q_dash["occurrences_overdue"] == 1  # Q2 due 2026-07-30 is overdue on 2026-08-15!
    assert "1 of 4 completed, 1 overdue" in (q_dash["progress_summary"] or "")
    q2_occ = next(o for o in q_dash["occurrences"] if o["id"] == q2_id)
    assert q2_occ["overdue"] is True


def test_inaccessible_linked_audit_never_guesses_status():
    ws = _seed_plan_workspace()
    dash0 = engagements.get_dashboard(ws, 2026)
    fin_line = next(l for l in dash0["plan_lines"] if l["title"] == "Finance Audit")
    started = engagements.start_engagement(ws, 2026, fin_line["id"])
    audit_id = started["workspace"]["id"]

    # Another non-admin principal without access cannot inspect the linked audit
    other_user = auth.Principal(user_id="other_auditor", is_admin=False)
    derived = engagements.derive_audit_status(audit_id, workspace_name_hint="Finance Audit 2026", actor=other_user)
    assert derived["status"] == "inaccessible"
    assert derived["inaccessible"] is True
    assert derived["deleted"] is False
