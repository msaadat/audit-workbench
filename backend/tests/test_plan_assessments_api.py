"""Phase 2 end-to-end backend API tests on ``/api/plan/{workspace_id}/...``:
- Assessment creation, units/scores/overrides/history CRUD
- Plan lines (due, scoped_in, other, frequency-based occurrences, cancel occurrence, deferrals)
- Lock / unlock + approved plan snapshot + post-approval plan amendments
- Methodology version upgrades (preview before -> after, explicit apply)
- Deterministic carry-forward (2026 -> 2027) with recurring lines & completion outcomes
- Coverage scenario comparison & activation
- Change log filtering
- Full Excel import/export round-trip & ETag optimistic concurrency
"""

from __future__ import annotations

import io

import xlsxwriter
from fastapi.testclient import TestClient

from app import main
from tests.test_plan_engine import _ir_cr_factors
from tests.test_plan_methodology import weighted_sum_methodology


def _setup_workspace_and_2026(client: TestClient) -> tuple[str, dict]:
    ws = client.post(
        "/api/workspaces",
        json={"name": "FM Annual Audit Plan", "kind": "audit_plan"},
    ).json()
    ws_id = ws["id"]

    r = client.put(f"/api/plan/{ws_id}/methodology", json=weighted_sum_methodology())
    assert r.status_code == 200
    assert r.json()["methodology"]["version"] == 1

    r = client.post(f"/api/plan/{ws_id}/assessments", json={"year": 2026, "as_of": "2025-12-15"})
    assert r.status_code == 200
    return ws_id, r.json()


def test_full_phase2_assessment_plan_lock_amend_and_carry_forward():
    client = TestClient(main.create_app())
    ws_id, _ = _setup_workspace_and_2026(client)

    # 1. Add units (3 sharing Finance Audit, 1 standalone)
    for unit in (
        {"id": "u_reg", "business_group": "Finance", "name": "Regulatory Reporting", "engagement": "Finance Audit"},
        {"id": "u_cap", "business_group": "Finance", "name": "Capex & OFAMS", "engagement": "Finance Audit"},
        {"id": "u_tax", "business_group": "Finance", "name": "Taxation", "engagement": "Finance Audit"},
        {"id": "u_qa", "business_group": "Compliance", "name": "Quality Assurance", "engagement": "Quality Assurance"},
    ):
        assert client.post(f"/api/plan/{ws_id}/assessments/2026/units", json=unit).status_code == 200

    # 2. Add audit history (u_reg, u_cap, u_tax in 2023; u_qa in 2025)
    for hist in (
        {"unit_id": "u_reg", "year": 2023, "opinion": "Satisfactory"},
        {"unit_id": "u_cap", "year": 2023, "opinion": "Fair"},
        {"unit_id": "u_tax", "year": 2023, "opinion": "Satisfactory"},
        {"unit_id": "u_qa", "year": 2025, "opinion": "Satisfactory"},
    ):
        assert client.post(f"/api/plan/{ws_id}/assessments/2026/history", json=hist).status_code == 200

    # Invalid opinion rejected
    bad_op = client.post(
        f"/api/plan/{ws_id}/assessments/2026/history",
        json={"unit_id": "u_qa", "year": 2022, "opinion": "Bogus"},
    )
    assert bad_op.status_code == 400

    # 3. Score units (batch edit) + test override justification enforcement
    bad_ov = client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={
            "updates": [
                {"unit_id": "u_qa", "factors": _ir_cr_factors(30, 6), "override": "H"},
            ]
        },
    )
    assert bad_ov.status_code == 400
    assert "justification" in bad_ov.json()["detail"].lower()

    scored = client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={
            "updates": [
                {"unit_id": "u_reg", "factors": _ir_cr_factors(72, 12), "rationale": "High regulatory exposure", "reason": "Initial scoring"},
                {"unit_id": "u_cap", "factors": _ir_cr_factors(46, 10), "rationale": "Moderate spend"},
                {"unit_id": "u_tax", "factors": _ir_cr_factors(36, 8), "rationale": "Stable"},
                {"unit_id": "u_qa", "factors": _ir_cr_factors(30, 6), "rationale": "Low risk"},
            ]
        },
    )
    assert scored.status_code == 200
    data = scored.json()
    assert data["summary"]["due_units"] == 2  # u_reg (H), u_cap (M)
    assert len(data["plan_lines"]) == 1
    assert data["plan_lines"][0]["title"] == "Finance Audit"
    assert data["plan_lines"][0]["unit_ids"] == ["u_reg", "u_cap"]
    assert data["plan_lines"][0]["rating"] == "H"

    # 4. Scope in u_qa (with reason) + add frequency-based regulatory line (monthly, recurring)
    #    + add one-off ad hoc line (non-recurring)
    r_scope = client.post(
        f"/api/plan/{ws_id}/assessments/2026/plan/lines",
        json={
            "origin": "scoped_in",
            "title": "Quality Assurance",
            "type": "Risk-based",
            "unit_ids": ["u_qa"],
            "reason": "Management request after staffing change",
        },
    )
    assert r_scope.status_code == 200
    assert any(u["id"] == "u_qa" and u["coverage"] == "planned" for u in r_scope.json()["units"])

    r_monthly = client.post(
        f"/api/plan/{ws_id}/assessments/2026/plan/lines",
        json={
            "origin": "other",
            "title": "Home Remittance Claims",
            "type": "Regulatory",
            "frequency": "monthly",
            "due_days_after_period": 30,
            "recurring": True,
            "reason": "SBP monthly certification",
        },
    )
    assert r_monthly.status_code == 200
    monthly_line = next(l for l in r_monthly.json()["plan_lines"] if l["title"] == "Home Remittance Claims")
    assert len(monthly_line["occurrences"]) == 12
    assert monthly_line["occurrences"][0]["label"] == "Home Remittance Claims – Jan 2026"
    assert monthly_line["occurrences"][0]["due_date"] == "2026-03-02"
    assert monthly_line["entities"] == 12

    # Cancel a single month's occurrence without affecting the other 11
    occ_id = monthly_line["occurrences"][1]["id"]
    r_cancel_occ = client.post(
        f"/api/plan/{ws_id}/assessments/2026/plan/lines/{monthly_line['id']}/occurrences/{occ_id}/cancel",
        json={"reason": "No claims filed in Feb 2026"},
    )
    assert r_cancel_occ.status_code == 200
    updated_monthly = next(l for l in r_cancel_occ.json()["plan_lines"] if l["id"] == monthly_line["id"])
    assert sum(1 for o in updated_monthly["occurrences"] if o["status"] == "cancelled") == 1
    assert sum(1 for o in updated_monthly["occurrences"] if o["status"] == "planned") == 11

    r_adhoc = client.post(
        f"/api/plan/{ws_id}/assessments/2026/plan/lines",
        json={
            "origin": "other",
            "title": "Special Investigation",
            "type": "Ad hoc",
            "frequency": "one_off",
            "recurring": False,
            "reason": "One-off review",
        },
    )
    assert r_adhoc.status_code == 200

    # 5. Lock 2026 -> freezes scores, snapshots approved plan, allows post-approval amendments
    locked = client.post(f"/api/plan/{ws_id}/assessments/2026/lock")
    assert locked.status_code == 200
    assert locked.json()["locked"] is True
    assert locked.json()["approved_plan_snapshot"] is not None
    approved_count = locked.json()["approved_plan_snapshot"]["summary"]["planned_lines"]

    # Editing scores while locked is refused
    assert (
        client.patch(
            f"/api/plan/{ws_id}/assessments/2026/scores",
            json={"updates": [{"unit_id": "u_tax", "rationale": "Should fail"}]},
        ).status_code
        == 400
    )

    # Deferring a due unit after approval succeeds and logs an amendment!
    r_def = client.post(
        f"/api/plan/{ws_id}/assessments/2026/plan/defer",
        json={"unit_id": "u_cap", "reason": "ERP migration pushed to Q1 2027"},
    )
    assert r_def.status_code == 200
    assert len(r_def.json()["amendments"]) == 1
    assert r_def.json()["amendments"][0]["action"] == "defer"
    # Finance Audit due line now holds only u_reg (u_cap is deferred!)
    fin_line = next(l for l in r_def.json()["plan_lines"] if l["title"] == "Finance Audit")
    assert fin_line["unit_ids"] == ["u_reg"]

    # Adding a post-approval ad-hoc line records a second amendment, snapshot stays unchanged
    r_post = client.post(
        f"/api/plan/{ws_id}/assessments/2026/plan/lines",
        json={
            "origin": "other",
            "title": "Mid-year Regulatory Review",
            "type": "Regulatory",
            "reason": "New central bank circular issued in July",
        },
    )
    assert r_post.status_code == 200
    assert len(r_post.json()["amendments"]) == 2
    assert r_post.json()["approved_plan_snapshot"]["summary"]["planned_lines"] == approved_count
    assert r_post.json()["summary"]["planned_lines"] == approved_count + 1

    # Unlocking requires a reason
    assert client.post(f"/api/plan/{ws_id}/assessments/2026/unlock", json={"reason": ""}).status_code == 400
    assert (
        client.post(
            f"/api/plan/{ws_id}/assessments/2026/unlock",
            json={"reason": "Committee requested score review"},
        ).status_code
        == 200
    )

    # 6. Carry forward 2026 -> 2027 with completion outcomes
    cf = client.post(
        f"/api/plan/{ws_id}/assessments",
        json={
            "year": 2027,
            "carry_forward_from": 2026,
            "completion_outcomes": [
                {"unit_id": "u_reg", "opinion": "Fair", "engagement": "Finance Audit 2026"},
                {"unit_id": "u_qa", "opinion": "Satisfactory", "engagement": "QA 2026"},
            ],
        },
    )
    assert cf.status_code == 200
    y27 = cf.json()
    assert y27["year"] == 2027
    assert y27["carried_from_year"] == 2026
    u_reg_27 = next(u for u in y27["units"] if u["id"] == "u_reg")
    assert u_reg_27["last_audit_year"] == 2026
    assert u_reg_27["last_audit_opinion"] == "Fair"
    assert u_reg_27["years_since"] == 1
    assert u_reg_27["due"] is True  # High risk has 1-year cycle

    # Recurring monthly regulatory line carried forward with fresh 2027 occurrences;
    # one-off ad hoc lines were NOT carried forward.
    titles_27 = [l["title"] for l in y27["plan_lines"]]
    assert "Home Remittance Claims" in titles_27
    assert "Special Investigation" not in titles_27
    hrc_27 = next(l for l in y27["plan_lines"] if l["title"] == "Home Remittance Claims")
    assert hrc_27["occurrences"][0]["label"] == "Home Remittance Claims – Jan 2027"
    assert all(o["status"] == "planned" for o in hrc_27["occurrences"])

    # Change log filtering
    cf_changes = client.get(
        f"/api/plan/{ws_id}/assessments/2027/changes",
        params={"source": "carried_forward"},
    ).json()["changes"]
    assert len(cf_changes) >= 4


def test_methodology_upgrade_and_scenarios_and_etag():
    client = TestClient(main.create_app())
    ws_id, _ = _setup_workspace_and_2026(client)

    client.post(
        f"/api/plan/{ws_id}/assessments/2026/units",
        json={"id": "u1", "business_group": "Ops", "name": "Procurement", "engagement": "Procurement"},
    )
    client.post(
        f"/api/plan/{ws_id}/assessments/2026/history",
        json={"unit_id": "u1", "year": 2024, "opinion": "Satisfactory"},
    )
    client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={"updates": [{"unit_id": "u1", "factors": _ir_cr_factors(70, 10)}]},  # score = 58 -> H
    )

    # Switch scenario from 1/3/5 to 1/2/3 and verify compare endpoint
    sc = client.get(f"/api/plan/{ws_id}/assessments/2026/scenarios").json()["scenarios"]
    assert {s["id"] for s in sc} == {"default", "cycle_123", "cycle_135"}
    act = client.put(f"/api/plan/{ws_id}/assessments/2026/scenarios/cycle_123/activate")
    assert act.status_code == 200
    assert act.json()["active_scenario_id"] == "cycle_123"

    # Update methodology to raise H threshold from 58 -> 62 (creates v2)
    m2 = weighted_sum_methodology()
    m2["ratings"][0]["min_score"] = 62
    r_m2 = client.put(f"/api/plan/{ws_id}/methodology", json=m2)
    assert r_m2.status_code == 200
    assert r_m2.json()["methodology"]["version"] == 2

    # 2026 assessment stays pinned to v1 (u1 is still H) until explicitly upgraded
    a26 = client.get(f"/api/plan/{ws_id}/assessments/2026")
    assert a26.json()["methodology_version"] == 1
    assert a26.json()["methodology_outdated"] is True
    assert a26.json()["units"][0]["final_rating"] == "H"

    # Preview upgrade shows u1 moving H -> M
    prev = client.post(f"/api/plan/{ws_id}/assessments/2026/methodology-upgrade/preview").json()
    assert prev["moved_count"] == 1
    assert prev["moved_units"][0]["before"]["final_rating"] == "H"
    assert prev["moved_units"][0]["after"]["final_rating"] == "M"

    # Apply upgrade
    applied = client.post(
        f"/api/plan/{ws_id}/assessments/2026/methodology-upgrade/apply",
        json={"reason": "Adopted 2026 revised bands"},
    )
    assert applied.status_code == 200
    assert applied.json()["methodology_version"] == 2
    assert applied.json()["units"][0]["final_rating"] == "M"

    # ETag optimistic concurrency on /api/plan/...
    etag = applied.headers.get("etag")
    assert etag is not None
    stale = client.post(
        f"/api/plan/{ws_id}/assessments/2026/units",
        json={"id": "u2", "name": "Stale"},
        headers={"If-Match": '"rev-0"'},
    )
    assert stale.status_code == 409
    fresh = client.post(
        f"/api/plan/{ws_id}/assessments/2026/units",
        json={"id": "u2", "name": "Fresh"},
        headers={"If-Match": etag},
    )
    assert fresh.status_code == 200


def test_full_assessment_excel_export_and_reimport_round_trip():
    client = TestClient(main.create_app())
    ws_id, _ = _setup_workspace_and_2026(client)

    client.post(
        f"/api/plan/{ws_id}/assessments/2026/units",
        json={"id": "u1", "business_group": "Finance", "name": "Reg Reporting", "engagement": "Finance Audit"},
    )
    client.post(
        f"/api/plan/{ws_id}/assessments/2026/units",
        json={"id": "u2", "business_group": "Finance", "name": "Taxation", "engagement": "Finance Audit"},
    )
    client.post(
        f"/api/plan/{ws_id}/assessments/2026/history",
        json={"unit_id": "u1", "year": 2023, "opinion": "Fair"},
    )
    client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={
            "updates": [
                {"unit_id": "u1", "factors": _ir_cr_factors(72, 12), "rationale": "Core filing"},
                {
                    "unit_id": "u2",
                    "factors": _ir_cr_factors(35, 8),
                    "override": "M",
                    "override_justification": "New tax regime",
                },
            ]
        },
    )
    client.post(
        f"/api/plan/{ws_id}/assessments/2026/plan/lines",
        json={
            "origin": "other",
            "title": "SDRP Semi-Annual",
            "type": "Regulatory",
            "frequency": "semi_annual",
            "due_days_after_period": 15,
            "recurring": True,
            "reason": "Statutory",
        },
    )

    # Export full workbook (includes computed columns on Units)
    exp = client.get(f"/api/plan/{ws_id}/assessments/2026/export")
    assert exp.status_code == 200
    xlsx_bytes = exp.content

    # Import into a brand-new audit_plan workspace
    ws2_id = client.post(
        "/api/workspaces",
        json={"name": "Imported FM Plan", "kind": "audit_plan"},
    ).json()["id"]

    prev = client.post(
        f"/api/plan/{ws2_id}/import/preview",
        files={"file": ("plan_2026.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev.status_code == 200
    assert prev.json()["ok"] is True, prev.json()["errors"]
    assert prev.json()["assessment_preview"]["year"] == 2026
    assert prev.json()["assessment_preview"]["units_added"] == 2

    commit = client.post(
        f"/api/plan/{ws2_id}/import/commit",
        files={"file": ("plan_2026.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert commit.status_code == 200
    imported = commit.json()["assessment"]
    by_id = {u["id"]: u for u in imported["units"]}
    assert by_id["u1"]["score"] == 60.0
    assert by_id["u1"]["final_rating"] == "H"
    assert by_id["u1"]["last_audit_year"] == 2023
    assert by_id["u2"]["override"] == "M"
    assert by_id["u2"]["override_justification"] == "New tax regime"
    assert any(l["title"] == "SDRP Semi-Annual" and len(l["occurrences"]) == 2 for l in imported["plan_lines"])

    # Invalid import workbook reports pinpointed errors and refuses commit
    bad_buf = io.BytesIO()
    with xlsxwriter.Workbook(bad_buf, {"in_memory": True}) as wb:
        s_a = wb.add_worksheet("Assessment")
        s_a.write_row(0, 0, ["Setting", "Value"])
        s_a.write_row(1, 0, ["year", 2026])
        s_u = wb.add_worksheet("Units")
        s_u.write_row(0, 0, ["Unit ID", "Unit", "materiality", "Override", "Override justification"])
        s_u.write_row(1, 0, ["u1", "Unit 1", 99, "H", ""])  # out of range + missing justification
        s_h = wb.add_worksheet("Audit history")
        s_h.write_row(0, 0, ["Unit ID", "Year", "Opinion"])
        s_h.write_row(1, 0, ["missing_unit", 2024, "Fair"])

    bad_prev = client.post(
        f"/api/plan/{ws2_id}/import/preview",
        files={"file": ("bad.xlsx", bad_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    ).json()
    assert bad_prev["ok"] is False
    assert any(e["sheet"] == "Units" and e["column"] == "materiality" for e in bad_prev["errors"])
    assert any(e["sheet"] == "Units" and e["column"] == "Override justification" for e in bad_prev["errors"])
    assert any(e["sheet"] == "Audit history" and e["column"] == "Unit ID" for e in bad_prev["errors"])


def test_download_blank_import_template_and_round_trip():
    import fastexcel

    client = TestClient(main.create_app())

    # 1. Brand-new workspace (no methodology saved yet) downloads a valid starter template
    ws_new = client.post(
        "/api/workspaces",
        json={"name": "Fresh Plan", "kind": "audit_plan"},
    ).json()["id"]
    resp = client.get(f"/api/plan/{ws_new}/template", params={"year": 2026})
    assert resp.status_code == 200
    assert "spreadsheetml" in resp.headers["content-type"]

    reader = fastexcel.read_excel(resp.content)
    assert {"Instructions", "Methodology", "Ratings", "Factor groups", "Factors", "Assessment", "Units", "Audit history", "Top-down", "Plan lines"} <= set(reader.sheet_names)
    units_df = reader.load_sheet_by_name("Units").to_polars()
    assert units_df.height == 0
    assert "materiality" in units_df.columns

    # The blank template validates cleanly if uploaded straight back (Instructions sheet ignored)
    prev = client.post(
        f"/api/plan/{ws_new}/import/preview",
        files={"file": ("template.xlsx", resp.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev.status_code == 200
    assert prev.json()["ok"] is True, prev.json()["errors"]
    assert prev.json()["methodology_change"]["action"] == "create"
    assert prev.json()["assessment_preview"]["year"] == 2026

    # 2. Workspace WITH saved custom methodology gets a template headed by its own Factor IDs
    ws_id, _ = _setup_workspace_and_2026(client)
    resp2 = client.get(f"/api/plan/{ws_id}/template", params={"year": 2027})
    assert resp2.status_code == 200
    reader2 = fastexcel.read_excel(resp2.content)
    units_cols = reader2.load_sheet_by_name("Units").to_polars().columns
    assert "conduct_reputational_legal" in units_cols
    assert "prior_ia_results" in units_cols



def test_assessment_carries_last_years_ratings_for_the_overview():
    client = TestClient(main.create_app())
    ws_id, first = _setup_workspace_and_2026(client)
    assert first["prior_year"] is None

    for unit in (
        {"id": "u_reg", "business_group": "Finance", "name": "Regulatory Reporting", "engagement": "Finance Audit"},
        {"id": "u_qa", "business_group": "Compliance", "name": "Quality Assurance", "engagement": "Quality Assurance"},
    ):
        assert client.post(f"/api/plan/{ws_id}/assessments/2026/units", json=unit).status_code == 200
    assert client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={"updates": [
            {"unit_id": "u_reg", "factors": _ir_cr_factors(46, 10)},
            {"unit_id": "u_qa", "factors": _ir_cr_factors(30, 6)},
        ]},
    ).status_code == 200

    created = client.post(
        f"/api/plan/{ws_id}/assessments",
        json={"year": 2027, "carry_forward_from": 2026},
    )
    assert created.status_code == 200
    raised = client.patch(
        f"/api/plan/{ws_id}/assessments/2027/scores",
        json={"updates": [{"unit_id": "u_reg", "factors": _ir_cr_factors(72, 12)}]},
    ).json()

    prior = raised["prior_year"]
    assert prior["year"] == 2026
    assert prior["ratings"] == {"u_reg": "M", "u_qa": "L"}
    now = {u["id"]: u["final_rating"] for u in raised["units"]}
    assert now == {"u_reg": "H", "u_qa": "L"}
