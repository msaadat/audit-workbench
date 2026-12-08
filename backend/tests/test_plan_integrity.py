"""Integrity rules of the audit plan store that a single happy path does not
exercise: a stale writer changes nothing, the base coverage cycles can be
chosen while the methodology marks a scenario active, an override policy holds
when the scores beneath it move, and import never moves a year onto another
methodology version unchecked.
"""

from __future__ import annotations

import copy
import io

import pytest
import xlsxwriter
from fastapi.testclient import TestClient

from app import main, workspaces
from app.audit_plan import store
from tests.test_plan_engine import _ir_cr_factors
from tests.test_plan_methodology import weighted_sum_methodology

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _plan(client: TestClient, methodology: dict | None = None) -> str:
    ws_id = client.post(
        "/api/workspaces", json={"name": "Plan integrity", "kind": "audit_plan"}
    ).json()["id"]
    assert client.put(
        f"/api/plan/{ws_id}/methodology", json=methodology or weighted_sum_methodology()
    ).status_code == 200
    assert client.post(f"/api/plan/{ws_id}/assessments", json={"year": 2026}).status_code == 200
    return ws_id


def _up_only() -> dict:
    meth = weighted_sum_methodology()
    meth["override"] = {"allowed": True, "justification_required": True, "direction": "up_only"}
    return meth


def _unit(client: TestClient, ws_id: str, uid: str, ir: int, cr: int, **score) -> None:
    assert client.post(
        f"/api/plan/{ws_id}/assessments/2026/units", json={"id": uid, "name": uid.upper()}
    ).status_code == 200
    r = client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={"unit_id": uid, "factors": _ir_cr_factors(ir, cr), **score},
    )
    assert r.status_code == 200, r.text


def _workbook(sheets: dict[str, list[list]]) -> bytes:
    buf = io.BytesIO()
    with xlsxwriter.Workbook(buf, {"in_memory": True}) as wb:
        for name, rows in sheets.items():
            sheet = wb.add_worksheet(name)
            for idx, row in enumerate(rows):
                sheet.write_row(idx, 0, row)
    return buf.getvalue()


def test_a_stale_writer_is_refused_before_it_writes():
    client = TestClient(main.create_app())
    ws_id = _plan(client)
    stale = workspaces.load_workspace(ws_id, expected_kind="audit_plan")
    fresh = workspaces.load_workspace(ws_id, expected_kind="audit_plan")
    store.add_unit(fresh, 2026, {"id": "a", "name": "A"})

    with pytest.raises(workspaces.WorkspaceConflict):
        store.add_unit(stale, 2026, {"id": "b", "name": "B"})

    units = [u["id"] for u in store._load_raw(fresh, 2026)["units"]]
    assert units == ["a"]


def test_the_base_cycles_can_be_chosen_over_an_active_methodology_scenario():
    client = TestClient(main.create_app())
    meth = weighted_sum_methodology()
    meth["coverage_scenarios"] = [
        {"id": "tight", "name": "Every year", "cycle_years": {"H": 1, "M": 1, "L": 1}, "active": True},
    ]
    ws_id = _plan(client, meth)
    _unit(client, ws_id, "u1", 20, 4)  # L: cycle 5 by default, 1 under "tight"
    client.post(
        f"/api/plan/{ws_id}/assessments/2026/history",
        json={"unit_id": "u1", "year": 2024, "opinion": "Fair"},
    )

    following = client.get(f"/api/plan/{ws_id}/assessments/2026").json()
    assert following["active_scenario_id"] == "tight"
    assert following["units"][0]["due"] is True

    chosen = client.put(f"/api/plan/{ws_id}/assessments/2026/scenarios/default/activate").json()
    assert chosen["active_scenario_id"] == "default"
    assert chosen["cycle_years"] == {"H": 1, "M": 3, "L": 5}
    assert chosen["units"][0]["due"] is False

    rows = client.get(f"/api/plan/{ws_id}/assessments/2026/scenarios").json()["scenarios"]
    assert {r["id"]: r["active"] for r in rows} == {"default": True, "tight": False}


def test_default_is_a_reserved_scenario_id():
    client = TestClient(main.create_app())
    meth = weighted_sum_methodology()
    meth["coverage_scenarios"] = [
        {"id": "default", "name": "Clash", "cycle_years": {"H": 1, "M": 1, "L": 1}},
    ]
    ws_id = client.post(
        "/api/workspaces", json={"name": "Reserved", "kind": "audit_plan"}
    ).json()["id"]
    r = client.post(f"/api/plan/{ws_id}/methodology/validate", json=meth).json()
    assert r["ok"] is False
    assert any("reserved" in e["message"] for e in r["errors"])


def test_an_upward_only_override_holds_when_factor_scores_rise():
    client = TestClient(main.create_app())
    ws_id = _plan(client, _up_only())
    # IR 30, CR 10 -> round(24 + 2) = 26: L, overridden up to M.
    _unit(client, ws_id, "u1", 30, 10, override="M", override_justification="New product")

    # IR 80, CR 10 -> 66: H. The standing M override would now lower it.
    r = client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={"unit_id": "u1", "factors": _ir_cr_factors(80, 10)},
    )
    assert r.status_code == 400
    assert "upward-only" in r.json()["detail"]
    unit = client.get(f"/api/plan/{ws_id}/assessments/2026").json()["units"][0]
    assert unit["computed_rating"] == "L" and unit["final_rating"] == "M"

    # Raising the scores and clearing the override in one change is accepted.
    r = client.patch(
        f"/api/plan/{ws_id}/assessments/2026/scores",
        json={"unit_id": "u1", "factors": _ir_cr_factors(80, 10), "override": None},
    )
    assert r.status_code == 200, r.text
    assert r.json()["units"][0]["final_rating"] == "H"


def test_an_upgrade_that_breaks_scores_is_previewed_and_refused():
    client = TestClient(main.create_app())
    ws_id = _plan(client)
    _unit(client, ws_id, "u1", 30, 10, override="H", override_justification="Regulator focus")

    narrower = weighted_sum_methodology()
    narrower["factors"] = copy.deepcopy(narrower["factors"])
    narrower["factors"][0]["scale_max"] = 2  # u1 scores 3 on 'materiality'
    narrower["ratings"] = [r for r in narrower["ratings"] if r["id"] != "H"]
    narrower["ratings"][0]["min_score"] = 40
    narrower["coverage_scenarios"] = []
    assert client.put(f"/api/plan/{ws_id}/methodology", json=narrower).status_code == 200

    preview = client.post(
        f"/api/plan/{ws_id}/assessments/2026/methodology-upgrade/preview", json={}
    ).json()
    messages = " ".join(p["message"] for p in preview["problems"])
    assert "outside [1.0, 2.0]" in messages
    assert "override 'H' is not a rating" in messages

    applied = client.post(
        f"/api/plan/{ws_id}/assessments/2026/methodology-upgrade/apply", json={}
    )
    assert applied.status_code == 400
    year = client.get(f"/api/plan/{ws_id}/assessments/2026").json()
    assert year["methodology_version"] == 1


def test_importing_units_keeps_the_year_on_its_own_methodology_version():
    client = TestClient(main.create_app())
    ws_id = _plan(client)
    _unit(client, ws_id, "u1", 30, 10)
    newer = weighted_sum_methodology()
    newer["name"] = "FM v2"
    assert client.put(f"/api/plan/{ws_id}/methodology", json=newer).json()["methodology"]["version"] == 2

    book = _workbook({
        "Assessment": [["Setting", "Value"], ["year", 2026]],
        "Units": [["Unit ID", "Unit", "materiality"], ["u1", "U1 renamed", 4]],
    })
    preview = client.post(
        f"/api/plan/{ws_id}/import/preview", files={"file": ("u.xlsx", book, _XLSX)}
    ).json()
    assert preview["ok"], preview["errors"]
    moved = preview["assessment_preview"]
    assert (moved["methodology_version_from"], moved["methodology_version_to"]) == (1, 1)

    committed = client.post(
        f"/api/plan/{ws_id}/import/commit", files={"file": ("u.xlsx", book, _XLSX)}
    ).json()
    assert committed["assessment"]["methodology_version"] == 1


def test_an_import_bringing_a_methodology_checks_the_scores_it_carries_over():
    client = TestClient(main.create_app())
    ws_id = _plan(client)
    _unit(client, ws_id, "u1", 30, 10)

    sheets = {
        "Methodology": [["Setting", "Value"], ["name", "FM narrower"],
                        ["score_formula", "round(IR * 0.8 + CR * 0.2)"]],
        "Ratings": [["Rating ID", "Label", "Min score", "Cycle years"],
                    ["H", "High", 58, 1], ["M", "Medium", 34, 3], ["L", "Low", 0, 5]],
        "Factor groups": [["Group ID", "Name", "Aggregation"],
                          ["IR", "Inherent", "sum"], ["CR", "Control", "sum"]],
        "Factors": [["Factor ID", "Group ID", "Name", "Scale min", "Scale max"]]
        + [[f["id"], f["group"], f["name"], 1, 2 if f["id"] == "materiality" else 10]
           for f in weighted_sum_methodology()["factors"]],
        "Assessment": [["Setting", "Value"], ["year", 2026]],
        "Audit history": [["Unit ID", "Year", "Opinion"], ["u1", 2024, "Fair"]],
    }
    preview = client.post(
        f"/api/plan/{ws_id}/import/preview",
        files={"file": ("m.xlsx", _workbook(sheets), _XLSX)},
    ).json()
    assert preview["ok"] is False
    assert any(
        "Under methodology v2" in e["message"] and "outside" in e["message"]
        for e in preview["errors"]
    )
