"""Phase 1 Polars computation tests:
- §3.7 weighted-sum worked example (Units A, B, C with override, D)
- Matrix methodology fixture
- All 5 group aggregations (sum, mean, max, weighted_sum, weighted_mean)
- Boundary scores, never-audited policies, incomplete scores, out-of-scope units
- Multi-unit engagement clubbing (only due units clubbed into the engagement)
- Coverage scenarios comparison (1/2/3 vs 1/3/5)
"""

from __future__ import annotations

from app.audit_plan import engine, methodology as meth_mod
from tests.test_plan_methodology import matrix_methodology, weighted_sum_methodology


def _ir_cr_factors(ir_total: int, cr_total: int) -> dict[str, float]:
    """Distribute exact IR (10 factors) and CR (2 factors) totals within 1–10."""
    ir_ids = [
        "materiality", "change_people", "strategic_governance", "financial",
        "operational", "technology_is", "regulatory", "financial_reporting",
        "fraud", "conduct_reputational_legal",
    ]
    cr_ids = ["control_environment", "prior_ia_results"]
    ir_base, ir_rem = divmod(ir_total, len(ir_ids))
    cr_base, cr_rem = divmod(cr_total, len(cr_ids))
    out: dict[str, float] = {}
    for idx, fid in enumerate(ir_ids):
        out[fid] = ir_base + (1 if idx < ir_rem else 0)
    for idx, fid in enumerate(cr_ids):
        out[fid] = cr_base + (1 if idx < cr_rem else 0)
    return out


def test_section_3_7_worked_example_matches_exact_table():
    """Verify Units A, B, C (override), D from §3.7 row-for-row under 1/3/5."""
    meth = meth_mod.require_valid_methodology(weighted_sum_methodology())
    assessment = {
        "year": 2026,
        "units": [
            {"id": "u_a", "business_group": "Branch", "name": "Unit A", "engagement": "Unit A", "in_scope": True},
            {"id": "u_b", "business_group": "Branch", "name": "Unit B", "engagement": "Unit B", "in_scope": True},
            {"id": "u_c", "business_group": "Ops", "name": "Unit C", "engagement": "Unit C", "in_scope": True},
            {"id": "u_d", "business_group": "Ops", "name": "Unit D", "engagement": "Unit D", "in_scope": True},
        ],
        "scores": {
            "u_a": {"factors": _ir_cr_factors(31, 9)},
            "u_b": {"factors": _ir_cr_factors(55, 10)},
            "u_c": {
                "factors": _ir_cr_factors(62, 12),
                "override": "H",
                "override_justification": "Board priority due to expansion",
            },
            "u_d": {"factors": _ir_cr_factors(40, 8)},
        },
        "history": [
            {"id": "h1", "unit_id": "u_a", "year": 2025, "opinion": "Satisfactory"},
            {"id": "h2", "unit_id": "u_b", "year": 2023, "opinion": "Fair"},
            {"id": "h3", "unit_id": "u_c", "year": 2025, "opinion": "Marginal"},
            {"id": "h4", "unit_id": "u_d", "year": 2024, "opinion": "Satisfactory"},
        ],
        "plan_lines": [],
        "deferrals": [],
    }
    res = engine.compute_assessment(meth, assessment)
    by_id = {u["id"]: u for u in res["units"]}

    assert by_id["u_a"]["group_totals"] == {"IR": 31.0, "CR": 9.0}
    assert by_id["u_a"]["score"] == 27.0
    assert by_id["u_a"]["computed_rating"] == "L"
    assert by_id["u_a"]["final_rating"] == "L"
    assert by_id["u_a"]["last_audit_year"] == 2025
    assert by_id["u_a"]["years_since"] == 1
    assert by_id["u_a"]["due"] is False
    assert by_id["u_a"]["coverage"] == "covered_last_year"

    assert by_id["u_b"]["group_totals"] == {"IR": 55.0, "CR": 10.0}
    assert by_id["u_b"]["score"] == 46.0
    assert by_id["u_b"]["computed_rating"] == "M"
    assert by_id["u_b"]["final_rating"] == "M"
    assert by_id["u_b"]["last_audit_year"] == 2023
    assert by_id["u_b"]["years_since"] == 3
    assert by_id["u_b"]["due"] is True
    assert by_id["u_b"]["coverage"] == "planned"

    assert by_id["u_c"]["group_totals"] == {"IR": 62.0, "CR": 12.0}
    assert by_id["u_c"]["score"] == 52.0
    assert by_id["u_c"]["computed_rating"] == "M"
    assert by_id["u_c"]["override"] == "H"
    assert by_id["u_c"]["final_rating"] == "H"
    assert by_id["u_c"]["last_audit_year"] == 2025
    assert by_id["u_c"]["years_since"] == 1
    assert by_id["u_c"]["due"] is True
    assert by_id["u_c"]["coverage"] == "planned"

    assert by_id["u_d"]["group_totals"] == {"IR": 40.0, "CR": 8.0}
    assert by_id["u_d"]["score"] == 34.0
    assert by_id["u_d"]["computed_rating"] == "M"
    assert by_id["u_d"]["final_rating"] == "M"
    assert by_id["u_d"]["last_audit_year"] == 2024
    assert by_id["u_d"]["years_since"] == 2
    assert by_id["u_d"]["due"] is False
    assert by_id["u_d"]["coverage"] == "subsequent"

    # Override count tracked alongside rating counts
    assert res["summary"]["rating_counts"] == {"H": 1, "M": 2, "L": 1}
    assert res["summary"]["override_counts"] == {"H": 1, "M": 0, "L": 0}


def test_boundary_scores_and_never_audited_policies():
    meth_due = meth_mod.require_valid_methodology(weighted_sum_methodology())
    # Exact band boundaries: 57 -> M, 58 -> H, 33 -> L, 34 -> M
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(70, 5))["score"] == 57.0
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(70, 5))["computed_rating"] == "M"
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(70, 10))["score"] == 58.0
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(70, 10))["computed_rating"] == "H"
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(40, 5))["score"] == 33.0
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(40, 5))["computed_rating"] == "L"
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(40, 10))["score"] == 34.0
    assert engine.preview_unit(meth_due, factors=_ir_cr_factors(40, 10))["computed_rating"] == "M"

    # Never audited with never_audited='due'
    never_due = engine.preview_unit(meth_due, factors=_ir_cr_factors(30, 6), last_audit_year=None)
    assert never_due["due"] is True
    assert never_due["coverage"] == "planned"

    # Never audited with never_audited='not_due'
    cfg = weighted_sum_methodology()
    cfg["coverage"]["never_audited"] = "not_due"
    meth_not_due = meth_mod.require_valid_methodology(cfg)
    never_not_due = engine.preview_unit(meth_not_due, factors=_ir_cr_factors(30, 6), last_audit_year=None)
    assert never_not_due["due"] is False
    assert never_not_due["coverage"] == "subsequent"


def test_matrix_methodology_engine():
    meth = meth_mod.require_valid_methodology(matrix_methodology())
    assessment = {
        "year": 2026,
        "units": [
            {"id": "u1", "business_group": "IT", "name": "Core Banking", "engagement": "Core Banking", "in_scope": True},
            {"id": "u2", "business_group": "IT", "name": "Intranet", "engagement": "Intranet", "in_scope": True},
            {"id": "u3", "business_group": "IT", "name": "Payments", "engagement": "Payments", "in_scope": True},
        ],
        "scores": {
            # LIK mean=(4+5)/2=4.5 (High), IMP max(3,4)=4 (High) -> H
            "u1": {"factors": {"threat_freq": 4, "control_gap": 5, "fin_impact": 3, "reg_impact": 4}},
            # LIK mean=(1+2)/2=1.5 (Low), IMP max(2,1)=2 (Low) -> L
            "u2": {"factors": {"threat_freq": 1, "control_gap": 2, "fin_impact": 2, "reg_impact": 1}},
            # LIK mean=(3+3)/2=3.0 (Medium), IMP max(3,2)=3 (Medium) -> M
            "u3": {"factors": {"threat_freq": 3, "control_gap": 3, "fin_impact": 3, "reg_impact": 2}},
        },
        "history": [
            {"id": "h1", "unit_id": "u1", "year": 2025, "opinion": "Fair"},
            {"id": "h2", "unit_id": "u2", "year": 2024, "opinion": "Satisfactory"},
            {"id": "h3", "unit_id": "u3", "year": 2024, "opinion": "Satisfactory"},
        ],
        "plan_lines": [],
        "deferrals": [],
    }
    res = engine.compute_assessment(meth, assessment)
    by_id = {u["id"]: u for u in res["units"]}
    assert by_id["u1"]["score"] is None
    assert by_id["u1"]["computed_rating"] == "H"
    assert by_id["u1"]["due"] is True  # cycle 1, last 2025 -> years_since 1 >= 1
    assert by_id["u2"]["computed_rating"] == "L"
    assert by_id["u2"]["due"] is False  # cycle 4, years_since 2 < 4
    assert by_id["u3"]["computed_rating"] == "M"
    assert by_id["u3"]["due"] is True  # cycle 2, years_since 2 >= 2


def test_weighted_sum_and_weighted_mean_aggregations():
    meth = meth_mod.require_valid_methodology({
        "name": "Weighted Aggs",
        "groups": [
            {"id": "WS", "name": "Weighted sum", "aggregation": "weighted_sum"},
            {"id": "WM", "name": "Weighted mean", "aggregation": "weighted_mean"},
        ],
        "factors": [
            {"id": "a", "group": "WS", "name": "A", "scale_min": 1, "scale_max": 5, "weight": 2},
            {"id": "b", "group": "WS", "name": "B", "scale_min": 1, "scale_max": 5, "weight": 3},
            {"id": "c", "group": "WM", "name": "C", "scale_min": 1, "scale_max": 5, "weight": 1},
            {"id": "d", "group": "WM", "name": "D", "scale_min": 1, "scale_max": 5, "weight": 3},
        ],
        "score_formula": "round(WS + WM, 2)",
        "rating_rule": "bands",
        "ratings": [
            {"id": "H", "label": "High", "min_score": 20, "cycle_years": 1},
            {"id": "L", "label": "Low", "min_score": 0, "cycle_years": 3},
        ],
    })
    row = engine.preview_unit(meth, factors={"a": 4, "b": 5, "c": 2, "d": 4})
    # WS = 4*2 + 5*3 = 23; WM = (2*1 + 4*3)/(1+3) = 14/4 = 3.5; score = 26.5
    assert row["group_totals"] == {"WS": 23.0, "WM": 3.5}
    assert row["score"] == 26.5
    assert row["computed_rating"] == "H"


def test_multi_unit_clubbing_tracks_only_due_units_together():
    """Finance Audit has 7 units: 3 due (1 H, 2 M) and 4 not due (4 L).
    Only the 3 due units club into the Finance Audit plan line; the other 4
    stay not planned (subsequent / covered_last_year).
    """
    meth = meth_mod.require_valid_methodology(weighted_sum_methodology())
    units = [
        {"id": "f1", "business_group": "Finance", "name": "Regulatory Reporting", "engagement": "Finance Audit", "in_scope": True},
        {"id": "f2", "business_group": "Finance", "name": "Capex & OFAMS", "engagement": "Finance Audit", "in_scope": True},
        {"id": "f3", "business_group": "Finance", "name": "Financial Accounting", "engagement": "Finance Audit", "in_scope": True},
        {"id": "f4", "business_group": "Finance", "name": "Central Payments", "engagement": "Finance Audit", "in_scope": True},
        {"id": "f5", "business_group": "Finance", "name": "Taxation", "engagement": "Finance Audit", "in_scope": True},
        {"id": "f6", "business_group": "Finance", "name": "Budgeting", "engagement": "Finance Audit", "in_scope": True},
        {"id": "f7", "business_group": "Finance", "name": "Business Analytics", "engagement": "Finance Audit", "in_scope": True},
        {"id": "out", "business_group": "Finance", "name": "Legacy Unit", "engagement": "Legacy", "in_scope": False},
        {"id": "inc", "business_group": "Finance", "name": "Unscored Unit", "engagement": "Unscored", "in_scope": True},
    ]
    scores = {
        "f1": {"factors": _ir_cr_factors(72, 12)},  # 60 -> H -> due
        "f2": {"factors": _ir_cr_factors(44, 9)},   # 37 -> M -> due (last 2023)
        "f3": {"factors": _ir_cr_factors(46, 10)},  # 39 -> M -> due (last 2023)
        "f4": {"factors": _ir_cr_factors(38, 8)},   # 32 -> L -> not due (last 2023)
        "f5": {"factors": _ir_cr_factors(38, 8)},   # 32 -> L -> not due
        "f6": {"factors": _ir_cr_factors(33, 8)},   # 28 -> L -> not due
        "f7": {"factors": _ir_cr_factors(38, 8)},   # 32 -> L -> not due (last 2025 -> covered_last_year)
        "out": {"factors": _ir_cr_factors(80, 15)},
        "inc": {"factors": {"materiality": 5}},  # incomplete
    }
    history = [
        {"id": f"h{i}", "unit_id": f"f{i}", "year": 2025 if i == 7 else 2023, "opinion": "Satisfactory"}
        for i in range(1, 8)
    ]
    assessment = {
        "year": 2026,
        "units": units,
        "scores": scores,
        "history": history,
        "plan_lines": [],
        "deferrals": [],
    }
    res = engine.compute_assessment(meth, assessment)
    by_id = {u["id"]: u for u in res["units"]}

    # Clubbed Finance Audit line covers ONLY the 3 due units, rated H
    assert len(res["plan_lines"]) == 1
    line = res["plan_lines"][0]
    assert line["title"] == "Finance Audit"
    assert line["origin"] == "due"
    assert line["unit_ids"] == ["f1", "f2", "f3"]
    assert line["unit_count"] == 3
    assert line["rating"] == "H"

    # Non-due Finance units remain not planned
    assert by_id["f4"]["coverage"] == "subsequent"
    assert by_id["f5"]["coverage"] == "subsequent"
    assert by_id["f6"]["coverage"] == "subsequent"
    assert by_id["f7"]["coverage"] == "covered_last_year"

    # Out-of-scope and incomplete units never trigger due/planned
    assert by_id["out"]["coverage"] == "out_of_scope"
    assert by_id["out"]["due"] is False
    assert by_id["inc"]["score"] is None
    assert by_id["inc"]["computed_rating"] is None
    assert by_id["inc"]["due"] is False

    # Coverage scenarios compare 1/2/3 vs 1/3/5 on the same ratings
    scenarios = {s["id"]: s for s in engine.compare_scenarios(meth, assessment)}
    # Under 1/2/3: f4, f5, f6 (L, last 2023, years_since=3 >= 3) ALSO become due!
    assert scenarios["cycle_135"]["due_units"] == 3
    assert scenarios["cycle_123"]["due_units"] == 6
