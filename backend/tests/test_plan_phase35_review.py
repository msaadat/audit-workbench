"""Regressions from the phase 3 and 5 review: a revision that moves scores under
a standing override, a rejected driver's ref, the projection's refs, links that
must stay one-to-one, an opinion off the methodology's scale, a frequency line
completed whole, and a read that writes reporting the revision it left.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main, projection_cache, workspaces
from app.agent.context import ContextResolver, PRESETS
from app.agent.context.risk_scope import risk_universe_scope
from app.agent.workers import WorkerRequest, WorkerResponseValidationError
from app.agent.workers.risk_revision import RISK_REVISION_WORKER_ID, validate_risk_revision
from app.audit_plan import engagements, methodology as meth_mod, store as plan_store
from app.audit_plan.revision_preview import project_revision_proposal
from tests.test_plan_engine import _ir_cr_factors
from tests.test_plan_methodology import weighted_sum_methodology
from tests.test_plan_phase5_engagements import _seed_plan_workspace

IR_IDS = [
    "materiality", "change_people", "strategic_governance", "financial",
    "operational", "technology_is", "regulatory", "financial_reporting",
    "fraud", "conduct_reputational_legal",
]


# ------------------------------------------------------------------ phase 3
def _up_only_plan() -> workspaces.Workspace:
    """One unit, IR 30 / CR 10 -> 26: L, overridden up to M."""
    meth = weighted_sum_methodology()
    meth["override"] = {"allowed": True, "justification_required": True, "direction": "up_only"}
    ws = workspaces.create_workspace("Up-only plan", kind="audit_plan")
    meth_mod.save_methodology(ws, meth)
    plan_store.create_assessment(ws, 2026, as_of="2025-12-15")
    plan_store.add_unit(ws, 2026, {"id": "u1", "name": "Unit one"})
    plan_store.update_scores(ws, 2026, [{
        "unit_id": "u1",
        "factors": _ir_cr_factors(30, 10),
        "override": "M",
        "override_justification": "New product line",
    }])
    return ws.reload()


def _raise_ir(to: int) -> list[dict]:
    # _ir_cr_factors(30, 10) scores every IR factor 3.
    return [{"factor": fid, "from": 3, "to": to, "reason": "Expansion"} for fid in IR_IDS]


def _worker_request(ws: workspaces.Workspace) -> WorkerRequest:
    preset = PRESETS.get("risk.universe")
    scope, _ = risk_universe_scope(ws, year=2026, instruction="Expansion")
    _, bundle = ContextResolver().resolve(
        ws,
        {"id": "risk.revised", "context_spec": preset.spec},
        {"id": "risk:2026:review", "kind": "risk_revision"},
        scope,
    )
    return WorkerRequest(
        worker_id=RISK_REVISION_WORKER_ID,
        capability_id="risk.revised",
        unit_id="risk:2026:review",
        context=bundle,
        unit_input={"year": 2026},
    )


def test_a_revision_cannot_raise_scores_above_a_standing_upward_only_override():
    ws = _up_only_plan()
    # IR 80 / CR 10 -> 66: H, above the standing M override.
    with pytest.raises(workspaces.WorkspaceError, match="upward-only"):
        plan_store.apply_revision_commit(
            ws, 2026,
            drivers=[],
            unit_changes=[{"unit_id": "u1", "factor_changes": _raise_ir(8)}],
            run_id="run_review",
            instruction="Expansion",
        )
    unit = plan_store.get_assessment(ws.reload(), 2026)["units"][0]
    assert unit["factors"]["materiality"] == 3
    assert (unit["computed_rating"], unit["final_rating"]) == ("L", "M")


def test_the_worker_judges_overrides_against_the_rating_after_its_scores():
    ws = _up_only_plan()
    req = _worker_request(ws)

    # Scores alone: H would sit above the standing M override.
    with pytest.raises(WorkerResponseValidationError, match="standing override 'M'"):
        validate_risk_revision(
            {"unit_changes": [{"unit_id": "u1", "factor_changes": _raise_ir(8)}]}, req
        )

    # IR 50 -> 42: M. Overriding to M equals the rating after the change, which
    # an upward-only policy refuses, though it was above today's L.
    with pytest.raises(WorkerResponseValidationError, match="after the proposed scores"):
        validate_risk_revision(
            {"unit_changes": [{
                "unit_id": "u1",
                "factor_changes": _raise_ir(5),
                "override": "M",
                "override_justification": "Still elevated",
            }]},
            req,
        )

    # Raising the scores and the override together is accepted.
    validate_risk_revision(
        {"unit_changes": [{
            "unit_id": "u1",
            "factor_changes": _raise_ir(5),
            "override": "H",
            "override_justification": "Regulator focus",
        }]},
        req,
    )


def test_a_rejected_drivers_ref_never_links_to_an_accepted_one():
    ws = _up_only_plan()
    # The auditor accepted only the second driver, and a unit change that
    # pointed at the first.
    result = plan_store.apply_revision_commit(
        ws, 2026,
        drivers=[{"ref": "driver_1", "action": "add", "area": "Regulation"}],
        unit_changes=[{
            "unit_id": "u1",
            "driver_ref": "driver_0",
            "factor_changes": [{"factor": "materiality", "from": 3, "to": 4, "reason": "Growth"}],
        }],
        run_id="run_review",
        instruction="Expansion",
    )
    assert result["units_updated"] == ["u1"]
    driver = plan_store.get_assessment(ws.reload(), 2026)["drivers"][0]
    assert driver["area"] == "Regulation"
    assert driver["linked_changes"] == []


def test_the_projection_gives_every_driver_a_ref():
    ws = _up_only_plan()
    preview = project_revision_proposal(
        ws, 2026,
        {"drivers": [{"area": "A"}, {"area": "B", "ref": "drv_b"}], "unit_changes": []},
    )
    assert [d["ref"] for d in preview["drivers"]] == ["driver_0", "drv_b"]


# ------------------------------------------------------------------ phase 5
def _line(client: TestClient, ws_id: str, title: str) -> dict:
    dash = client.get(f"/api/plan/{ws_id}/assessments/2026/dashboard").json()
    return next(l for l in dash["plan_lines"] if l["title"] == title)


def _audit_count() -> int:
    return len(workspaces.list_workspaces(kind=workspaces.DEFAULT_WORKSPACE_KIND))


def test_a_refused_start_leaves_no_workspace_behind(monkeypatch):
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    line = _line(client, ws.id, "Finance Audit")
    before = _audit_count()

    def raced(*_args, **_kwargs):
        raise workspaces.WorkspaceError("This plan item is already linked to engagement 'Other'.")

    monkeypatch.setattr(engagements, "_commit_start_link", raced)
    r = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{line['id']}/start-engagement", json={}
    )
    assert r.status_code == 400
    assert _audit_count() == before


def test_links_stay_one_to_one():
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    finance = _line(client, ws.id, "Finance Audit")
    treasury = _line(client, ws.id, "Treasury Audit")
    base = f"/api/plan/{ws.id}/assessments/2026/plan/lines"

    started = client.post(f"{base}/{finance['id']}/start-engagement", json={}).json()
    audit_id = started["workspace"]["id"]
    other = workspaces.create_workspace("Other review", "Standalone")

    # The item is taken: linking another engagement over it is refused.
    r = client.post(f"{base}/{finance['id']}/link-engagement", json={"workspace_id": other.id})
    assert r.status_code == 400 and "Unlink it first" in r.json()["detail"]

    # The engagement is taken: linking it to a second item is refused, and its
    # extract still names the first.
    r = client.post(f"{base}/{treasury['id']}/link-engagement", json={"workspace_id": audit_id})
    assert r.status_code == 400 and "already linked to a plan item" in r.json()["detail"]
    audit_ws = workspaces.load_workspace(audit_id, expected_kind="audit")
    assert engagements.read_risk_extract(audit_ws)["source"]["line_id"] == finance["id"]

    # Once unlinked it can move.
    assert client.delete(f"{base}/{finance['id']}/link-engagement").status_code == 200
    r = client.post(f"{base}/{treasury['id']}/link-engagement", json={"workspace_id": audit_id})
    assert r.status_code == 200, r.text
    assert engagements.read_risk_extract(audit_ws.reload())["source"]["line_id"] == treasury["id"]


def _finish_linked_audit(monkeypatch, rating: str) -> None:
    monkeypatch.setattr(
        "app.engagement_progress.engagement_status_payload",
        lambda _ws: {"phases": [
            {"id": "planning", "complete": True},
            {"id": "fieldwork", "complete": True},
            {"id": "report", "complete": True},
        ]},
    )
    monkeypatch.setattr("app.rcm_execution.completion", lambda _ws, **_kw: {"status": "completed"})
    monkeypatch.setattr("app.report.quality_checks", lambda _ws, **_kw: {"issues": [], "ok": True})
    monkeypatch.setattr("app.report.stated_rating", lambda _ws: rating)
    projection_cache.clear()


def test_an_opinion_off_the_scale_is_shown_and_never_filed(monkeypatch):
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    finance = _line(client, ws.id, "Finance Audit")
    client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{finance['id']}/start-engagement", json={}
    )
    _finish_linked_audit(monkeypatch, "Good")

    dash = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    line = next(l for l in dash["plan_lines"] if l["id"] == finance["id"])
    assert line["execution_status"] == "completed"
    assert line["audit_rating"] == "Good"
    assert "not an opinion on this methodology's scale" in line["status_note"]
    assert dash["history_synced"] is False
    history = plan_store.get_assessment(ws.reload(), 2026)["history"]
    assert not [h for h in history if h["year"] == 2026]


def test_a_read_that_files_history_reports_the_revision_it_left(monkeypatch):
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    finance = _line(client, ws.id, "Finance Audit")
    client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{finance['id']}/start-engagement", json={}
    )
    _finish_linked_audit(monkeypatch, "Satisfactory")

    before = ws.reload().revision
    r = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard")
    assert r.json()["history_synced"] is True
    after = ws.reload().revision
    assert after > before
    assert r.headers["X-Workspace-Revision"] == str(after)

    # The client's next write, sent against that ETag, is not a conflict.
    w = client.post(
        f"/api/plan/{ws.id}/assessments/2026/drivers",
        headers={"If-Match": r.headers["ETag"]},
        json={"area": "Regulation", "risk_factors": "New circular"},
    )
    assert w.status_code == 200, w.text


def test_a_frequency_line_is_completed_per_occurrence():
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    added = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines",
        json={
            "origin": "other", "title": "NPC Certification", "type": "Regulatory",
            "unit_ids": [], "reason": "Quarterly", "frequency": "quarterly", "recurring": True,
        },
    ).json()
    line = next(l for l in added["plan_lines"] if l["title"] == "NPC Certification")
    r = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{line['id']}/complete-outside",
        json={"opinion": "Satisfactory", "reason": "Filed"},
    )
    assert r.status_code == 400
    assert "per occurrence" in r.json()["detail"]


# ------------------------------------------------------- N/A (not rated)
def test_an_engagement_with_no_rating_is_completed_as_n_a():
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    treasury = _line(client, ws.id, "Treasury Audit")
    r = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{treasury['id']}/complete-outside",
        json={"opinion": "not rated", "reason": "Special review, no opinion issued"},
    )
    assert r.status_code == 200, r.text
    line = next(l for l in r.json()["plan_lines"] if l["id"] == treasury["id"])
    assert (line["execution_status"], line["audit_rating"]) == ("completed_outside", "N/A")
    # Filed as the year's audit, its opinion off the ordered scale.
    assessment = client.get(f"/api/plan/{ws.id}/assessments/2026").json()
    filed = [h for h in assessment["history"] if h["unit_id"] == "u_treasury" and h["year"] == 2026]
    assert [h["opinion"] for h in filed] == ["N/A"]


def test_n_a_is_accepted_in_history_and_import_and_reserved_in_a_methodology():
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    r = client.post(
        f"/api/plan/{ws.id}/assessments/2026/history",
        json={"unit_id": "u_admin", "year": 2023, "opinion": "n/a"},
    )
    assert r.status_code == 200, r.text
    assert any(h["year"] == 2023 and h["opinion"] == "N/A" for h in r.json()["history"])

    import io
    import xlsxwriter
    buf = io.BytesIO()
    with xlsxwriter.Workbook(buf, {"in_memory": True}) as wb:
        sheet = wb.add_worksheet("Assessment")
        sheet.write_row(0, 0, ["Setting", "Value"])
        sheet.write_row(1, 0, ["year", 2026])
        sheet = wb.add_worksheet("Audit history")
        sheet.write_row(0, 0, ["Unit ID", "Year", "Opinion"])
        sheet.write_row(1, 0, ["u_admin", 2021, "Not applicable"])
    preview = client.post(
        f"/api/plan/{ws.id}/import/preview",
        files={"file": ("h.xlsx", buf.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    ).json()
    assert preview["ok"], preview["errors"]

    from app.audit_plan.methodology import validate_methodology
    from tests.test_plan_phase5_engagements import SAMPLE_METHODOLOGY
    _, errors = validate_methodology({**SAMPLE_METHODOLOGY, "opinions": ["Good", "N/A"]})
    assert any("reserved" in e["message"] for e in errors)


def test_a_linked_audit_whose_report_says_not_rated_completes_as_n_a(monkeypatch):
    ws = _seed_plan_workspace()
    client = TestClient(main.create_app())
    finance = _line(client, ws.id, "Finance Audit")
    started = client.post(
        f"/api/plan/{ws.id}/assessments/2026/plan/lines/{finance['id']}/start-engagement", json={}
    ).json()
    audit_ws = workspaces.load_workspace(started["workspace"]["id"], expected_kind="audit")
    audit_ws.report = {
        "markdown": "## Audit Conclusion\n\nOverall rating: N/A. This certification issues no opinion.",
        "generated_markdown": "",
    }
    audit_ws.save()
    from app import report as report_mod
    assert report_mod.stated_rating(audit_ws) == "N/A"

    real_stated = report_mod.stated_rating
    _finish_linked_audit(monkeypatch, "unused")
    monkeypatch.setattr("app.report.stated_rating", real_stated)
    projection_cache.clear()

    dash = client.get(f"/api/plan/{ws.id}/assessments/2026/dashboard").json()
    line = next(l for l in dash["plan_lines"] if l["id"] == finance["id"])
    assert (line["execution_status"], line["audit_rating"]) == ("completed", "N/A")
    assert dash["history_synced"] is True
    assert not dash["completed_vs_risk"][0]["contrast"]
