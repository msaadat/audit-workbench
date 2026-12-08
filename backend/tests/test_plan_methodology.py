"""Phase 1 tests: safe score formula parser, methodology validation, effective
weights, immutable versioning, and methodology Excel import/export round-trip.
"""

from __future__ import annotations

import io

import polars as pl
import pytest
import xlsxwriter

from app import workspaces
from app.audit_plan import excel_io, formula, methodology as meth_mod
from app.workspaces import WorkspaceError


def weighted_sum_methodology() -> dict:
    """The §3.7 worked-example weighted-sum methodology."""
    ir_factors = [
        ("materiality", "Materiality / Criticality"),
        ("change_people", "Change / People"),
        ("strategic_governance", "Strategic / Governance"),
        ("financial", "Financial Risks"),
        ("operational", "Operational"),
        ("technology_is", "Technology & IS"),
        ("regulatory", "Regulatory"),
        ("financial_reporting", "Financial Reporting"),
        ("fraud", "Fraud"),
        ("conduct_reputational_legal", "Conduct / Reputational & Legal"),
    ]
    cr_factors = [
        ("control_environment", "Control Environment & Systems"),
        ("prior_ia_results", "Prior IA / Inspection Results"),
    ]
    return {
        "name": "FM Weighted-Sum Risk Assessment",
        "groups": [
            {"id": "IR", "name": "Inherent risk", "aggregation": "sum"},
            {"id": "CR", "name": "Control risk", "aggregation": "sum"},
        ],
        "factors": [
            {
                "id": fid,
                "group": "IR",
                "name": label,
                "scale_min": 1,
                "scale_max": 10,
                "guidance": "7–10 high, 4–6 medium, 1–3 low",
            }
            for fid, label in ir_factors
        ]
        + [
            {
                "id": fid,
                "group": "CR",
                "name": label,
                "scale_min": 1,
                "scale_max": 10,
                "guidance": "7–10 weak controls, 4–6 fair, 1–3 strong",
            }
            for fid, label in cr_factors
        ],
        "score_formula": "round(IR * 0.8 + CR * 0.2)",
        "rating_rule": "bands",
        "ratings": [
            {"id": "H", "label": "High", "min_score": 58, "cycle_years": 1, "colour": "#DC2626"},
            {"id": "M", "label": "Medium", "min_score": 34, "cycle_years": 3, "colour": "#D97706"},
            {"id": "L", "label": "Low", "min_score": 0, "cycle_years": 5, "colour": "#16A34A"},
        ],
        "override": {"allowed": True, "justification_required": True, "direction": "any"},
        "coverage": {
            "never_audited": "due",
            "engagement_rating": "highest",
            "engagement_due": "any_unit_due",
        },
        "opinions": ["Satisfactory", "Fair", "Marginal", "Unsatisfactory"],
        "plan_line_types": ["Risk-based", "Regulatory", "Special", "Ad hoc", "Management request"],
        "coverage_scenarios": [
            {"id": "cycle_123", "name": "1/2/3 cycle", "cycle_years": {"H": 1, "M": 2, "L": 3}, "active": False},
            {"id": "cycle_135", "name": "1/3/5 cycle", "cycle_years": {"H": 1, "M": 3, "L": 5}, "active": True},
        ],
    }


def matrix_methodology() -> dict:
    """A 3x3 Likelihood x Impact matrix methodology with no composite score."""
    return {
        "name": "IT 3x3 Likelihood x Impact Matrix",
        "groups": [
            {"id": "LIK", "name": "Likelihood", "aggregation": "mean"},
            {"id": "IMP", "name": "Impact", "aggregation": "max"},
        ],
        "factors": [
            {"id": "threat_freq", "group": "LIK", "name": "Threat frequency", "scale_min": 1, "scale_max": 5},
            {"id": "control_gap", "group": "LIK", "name": "Control gap", "scale_min": 1, "scale_max": 5},
            {"id": "fin_impact", "group": "IMP", "name": "Financial impact", "scale_min": 1, "scale_max": 5},
            {"id": "reg_impact", "group": "IMP", "name": "Regulatory impact", "scale_min": 1, "scale_max": 5},
        ],
        "score_formula": "",
        "rating_rule": "matrix",
        "ratings": [
            {"id": "H", "label": "High", "cycle_years": 1, "colour": "#DC2626"},
            {"id": "M", "label": "Medium", "cycle_years": 2, "colour": "#D97706"},
            {"id": "L", "label": "Low", "cycle_years": 4, "colour": "#16A34A"},
        ],
        "matrix_row_group": "LIK",
        "matrix_column_group": "IMP",
        "matrix_bands": {
            "row": [
                {"band": "High", "min_score": 4.0},
                {"band": "Medium", "min_score": 2.5},
                {"band": "Low", "min_score": 0.0},
            ],
            "column": [
                {"band": "High", "min_score": 4.0},
                {"band": "Medium", "min_score": 2.5},
                {"band": "Low", "min_score": 0.0},
            ],
        },
        "rating_matrix": [
            {"row_band": "High", "column_band": "High", "rating": "H"},
            {"row_band": "High", "column_band": "Medium", "rating": "H"},
            {"row_band": "High", "column_band": "Low", "rating": "M"},
            {"row_band": "Medium", "column_band": "High", "rating": "H"},
            {"row_band": "Medium", "column_band": "Medium", "rating": "M"},
            {"row_band": "Medium", "column_band": "Low", "rating": "L"},
            {"row_band": "Low", "column_band": "High", "rating": "M"},
            {"row_band": "Low", "column_band": "Medium", "rating": "L"},
            {"row_band": "Low", "column_band": "Low", "rating": "L"},
        ],
        "override": {"allowed": True, "justification_required": True, "direction": "up_only"},
        "coverage": {"never_audited": "due", "engagement_rating": "highest", "engagement_due": "any_unit_due"},
    }


# ------------------------------------------------------------------ formula
def test_formula_half_away_from_zero_scalar_and_polars():
    expr = "round(IR * 0.8 + CR * 0.2)"
    cases = [
        (31, 9, 27.0),   # 26.6 -> 27
        (55, 10, 46.0),  # 46.0 -> 46
        (62, 12, 52.0),  # 52.0 -> 52
        (40, 8, 34.0),   # 33.6 -> 34
        (41, 3.5, 34.0), # 32.8 + 0.7 = 33.5 -> 34 (half-away-from-zero!)
        (71, 3.5, 58.0), # 56.8 + 0.7 = 57.5 -> 58 (half-away-from-zero!)
    ]
    for ir, cr, expected in cases:
        assert formula.evaluate_scalar(expr, {"IR": ir, "CR": cr}) == expected

    df = pl.DataFrame(
        {"g_ir": [float(c[0]) for c in cases], "g_cr": [float(c[1]) for c in cases]}
    )
    result = df.select(score=formula.to_polars_expr(expr, {"IR": "g_ir", "CR": "g_cr"}))["score"].to_list()
    assert result == [c[2] for c in cases]

    # Negative half-away-from-zero
    assert formula.evaluate_scalar("round(A)", {"A": -2.5}) == -3.0
    neg_df = pl.DataFrame({"a": [-2.5, 2.5, 0.5, -0.5]})
    assert neg_df.select(r=formula.to_polars_expr("round(A)", {"A": "a"}))["r"].to_list() == [
        -3.0, 3.0, 1.0, -1.0
    ]


def test_formula_supports_min_max_abs_and_round_ndigits():
    assert formula.evaluate_scalar("max(IR, CR, 10)", {"IR": 5, "CR": 8}) == 10.0
    assert formula.evaluate_scalar("min(IR, CR)", {"IR": 5, "CR": 8}) == 5.0
    assert formula.evaluate_scalar("abs(IR - CR)", {"IR": 5, "CR": 12}) == 7.0
    assert formula.evaluate_scalar("round(IR / 3, 2)", {"IR": 10}) == 3.33


@pytest.mark.parametrize(
    "bad_expr",
    [
        "__import__('os').system('echo pwn')",
        "eval('1+1')",
        "IR ** 2",
        "IR // 2",
        "IR % 2",
        "UNKNOWN + IR",
        "round(IR, CR)",
        "round(IR, ndigits=1)",
        "min(IR)",
        "abs(IR, CR)",
        "True + IR",
        "'hello'",
        "[IR, CR]",
        "IR.real",
    ],
)
def test_formula_rejects_unsafe_or_invalid_expressions(bad_expr):
    with pytest.raises(formula.FormulaError):
        formula.parse_formula(bad_expr, ["IR", "CR"])


# -------------------------------------------------------------- methodology
def test_weighted_sum_validation_and_effective_weights():
    m = meth_mod.require_valid_methodology(weighted_sum_methodology())
    weights = {w["group_id"]: w for w in meth_mod.effective_weights(m)}
    assert weights["IR"]["max_group_value"] == 100.0
    assert weights["IR"]["max_contribution"] == 80.0
    assert weights["CR"]["max_group_value"] == 20.0
    assert weights["CR"]["max_contribution"] == 4.0
    assert round(weights["IR"]["effective_share"], 3) == 0.952
    assert round(weights["CR"]["effective_share"], 3) == 0.048


def test_matrix_methodology_validation_and_errors():
    m = meth_mod.require_valid_methodology(matrix_methodology())
    assert m["rating_rule"] == "matrix"
    assert m["score_formula"] == ""

    # Missing cell in rating_matrix is rejected
    broken = matrix_methodology()
    broken["rating_matrix"].pop()
    _, errors = meth_mod.validate_methodology(broken)
    assert any("missing cells" in e["message"] for e in errors)

    # Non-descending bands rejected
    bad_bands = weighted_sum_methodology()
    bad_bands["ratings"][1]["min_score"] = 60
    _, errors = meth_mod.validate_methodology(bad_bands)
    assert any("strictly less" in e["message"] for e in errors)

    # Weighted aggregation requires positive factor weights
    bad_weight = weighted_sum_methodology()
    bad_weight["groups"][0]["aggregation"] = "weighted_sum"
    _, errors = meth_mod.validate_methodology(bad_weight)
    assert any("positive weight" in e["message"] for e in errors)


def test_methodology_versioning_is_immutable():
    ws = workspaces.create_workspace("FM Plan", kind="audit_plan")
    v1 = meth_mod.save_methodology(ws, weighted_sum_methodology(), actor="alice")
    assert v1["version"] == 1
    assert ws.revision == 1

    # Saving identical content does not create a spurious v2
    same = meth_mod.save_methodology(ws, weighted_sum_methodology(), actor="alice")
    assert same["version"] == 1
    assert ws.revision == 1

    # Changing a band creates v2 while v1 stays unchanged
    modified = weighted_sum_methodology()
    modified["ratings"][0]["min_score"] = 60
    v2 = meth_mod.save_methodology(ws, modified, actor="bob")
    assert v2["version"] == 2
    assert meth_mod.load_methodology_version(ws, 1)["ratings"][0]["min_score"] == 58.0
    assert meth_mod.load_methodology_version(ws, 2)["ratings"][0]["min_score"] == 60.0
    assert [v["version"] for v in meth_mod.list_methodology_versions(ws)] == [2, 1]


def test_methodology_excel_round_trip_both_bands_and_matrix():
    for sample in (weighted_sum_methodology(), matrix_methodology()):
        ws = workspaces.create_workspace(f"Plan {sample['rating_rule']}", kind="audit_plan")
        saved = meth_mod.save_methodology(ws, sample)
        xlsx = excel_io.export_methodology_xlsx(saved)

        ws2 = workspaces.create_workspace(f"Plan Import {sample['rating_rule']}", kind="audit_plan")
        preview = excel_io.preview_import(ws2, xlsx, methodology_only=True)
        assert preview["ok"] is True, preview["errors"]
        assert preview["methodology_change"]["action"] == "create"

        committed = excel_io.commit_import(ws2, xlsx, methodology_only=True)
        assert committed["ok"] is True
        loaded = meth_mod.load_methodology(ws2)
        assert meth_mod._strip_meta(loaded) == meth_mod._strip_meta(saved)


def test_methodology_excel_import_reports_sheet_row_column_errors():
    ws = workspaces.create_workspace("Bad Import Plan", kind="audit_plan")
    buf = io.BytesIO()
    with xlsxwriter.Workbook(buf, {"in_memory": True}) as wb:
        s1 = wb.add_worksheet("Methodology")
        s1.write_row(0, 0, ["Setting", "Value"])
        s1.write_row(1, 0, ["name", "Broken"])
        s1.write_row(2, 0, ["score_formula", "NO_SUCH_GROUP * 2"])
        s1.write_row(3, 0, ["rating_rule", "bands"])
        s2 = wb.add_worksheet("Factor groups")
        s2.write_row(0, 0, ["Group ID", "Name", "Aggregation"])
        s2.write_row(1, 0, ["IR", "Inherent", "sum"])
        s3 = wb.add_worksheet("Factors")
        s3.write_row(0, 0, ["Factor ID", "Group ID", "Name", "Scale min", "Scale max"])
        s3.write_row(1, 0, ["f1", "IR", "F1", 1, 10])
        s4 = wb.add_worksheet("Ratings")
        s4.write_row(0, 0, ["Rating ID", "Label", "Min score", "Cycle years"])
        s4.write_row(1, 0, ["H", "High", 5, "not_an_int"])

    preview = excel_io.preview_import(ws, buf.getvalue(), methodology_only=True)
    assert preview["ok"] is False
    assert any(e["sheet"] == "Methodology" and "NO_SUCH_GROUP" in e["message"] for e in preview["errors"])
    assert any(e["sheet"] == "Ratings" and e["row"] == 2 and e["column"] == "Cycle years" for e in preview["errors"])
    # Nothing was written
    assert meth_mod.load_methodology(ws) is None
