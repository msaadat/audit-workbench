"""The binder's Overview: one state per heading, from the files present.

An engagement shows the headings it holds and nothing it does not owe: a
checklist engagement has a register and no matrix, and nothing is ``next``
where choosing is the auditor's.
"""

from __future__ import annotations

import io

import httpx2 as httpx
import polars as pl
import pytest

from app import data_tests, engagement_overview, requirement_registers, workspaces
from app.main import create_app


def _rows(payload: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for section in payload["sections"]:
        for row in section["rows"]:
            out[row["id"]] = row
            for child in row.get("children", []):
                out[child["id"]] = child
    return out


def test_an_empty_engagement_has_nothing_next_and_no_fork():
    ws = workspaces.create_workspace("Empty")

    payload = engagement_overview.overview(ws)

    assert [section["id"] for section in payload["sections"]] == ["sources", "workpapers"]
    rows = _rows(payload)
    assert rows["documents"]["state"] == "not_started"
    assert rows["data"]["state"] == "not_started"
    assert rows["rcm"]["empty"] and rows["registers"]["empty"]
    assert payload["next"] is None
    assert payload["fork"] is False
    assert sum(1 for row in rows.values() if row["state"] == "next") == 0


def test_sources_in_and_no_workpaper_is_a_fork_not_a_next():
    ws = workspaces.create_workspace("Tables only")
    buffer = io.BytesIO()
    pl.DataFrame({"vendor_id": [1, 2], "name": ["A", "B"]}).write_csv(buffer)
    ws.add_table("vendors.csv", buffer.getvalue())

    payload = engagement_overview.overview(workspaces.load_workspace(ws.id))

    rows = _rows(payload)
    assert rows["data"]["state"] == "done"
    assert rows["data"]["figures"] == ["1 table"]
    assert rows["analysis"]["state"] == "not_started"
    assert payload["fork"] is True
    assert payload["next"] is None


def test_a_matrix_with_untested_rows_makes_testing_next():
    ws = workspaces.create_workspace("Matrix")
    ws.add_rcm({"process": "Accounts payable", "risk": "Duplicate payments", "control": "Three-way match"})

    payload = engagement_overview.overview(workspaces.load_workspace(ws.id))

    rows = _rows(payload)
    assert rows["rcm.default"]["kind"] == "rcm"
    assert rows["rcm.default"]["figures"][0] == "1 row"
    assert "rcm" not in rows  # the placeholder goes once a matrix holds rows
    assert rows["registers"]["empty"]
    assert payload["next"] == "testing"
    assert rows["testing"]["state"] == "next"
    assert sum(1 for row in rows.values() if row["state"] == "next") == 1


def test_tests_linked_and_run_count_before_any_roll_up(monkeypatch):
    """Testing reads the linked tests as they stand: a matrix whose tests ran
    but were never rolled up has tests, not "no tests yet"."""

    ws = workspaces.create_workspace("Unrolled")
    row = ws.add_rcm({"process": "Accounts payable", "risk": "Duplicate payments", "control": "Three-way match"})
    ran = data_tests.create_draft(ws, {"title": "Duplicates", "objective": "Find duplicates", "rcm_id": row["id"]})
    data_tests.create_draft(ws, {"title": "Splits", "objective": "Find split orders", "rcm_id": row["id"]})
    ws = workspaces.load_workspace(ws.id)
    stored = next(test for test in ws.data_tests if test["id"] == ran["id"])
    stored["status"] = "completed_with_exception"
    stored["last_run"] = {"id": "run-1", "exception_count": 3}
    ws.save()
    # The stages' readiness would re-derive this hand-made record (no spec, no
    # stored result) as a draft; what is under test is the count alone.
    monkeypatch.setattr(engagement_overview, "_readiness", lambda workspace: {})

    rows = _rows(engagement_overview.overview(workspaces.load_workspace(ws.id)))

    assert rows["testing"]["figures"] == ["1/2 run", "3 exceptions"]
    assert rows["testing"]["state"] == "next"
    assert rows["rcm.default"]["figures"] == ["1 row", "0 concluded"]


def test_a_risk_with_no_control_is_counted_apart_on_its_matrix():
    ws = workspaces.create_workspace("Gap")
    ws.add_rcm({"process": "Payroll", "risk": "Ghost employees", "control": "No control identified"})

    rows = _rows(engagement_overview.overview(workspaces.load_workspace(ws.id)))

    assert rows["rcm.default"]["bar"] == {"no_control": 1}
    assert rows["rcm.default"]["state"] == "attention"


def test_a_checklist_engagement_shows_its_register_and_no_matrix_row():
    ws = workspaces.create_workspace("Checklist")
    register = requirement_registers.create(ws, title="Branch visit")

    rows = _rows(engagement_overview.overview(workspaces.load_workspace(ws.id)))

    assert rows[f"requirement_register.{register['id']}"]["label"] == "Branch visit"
    assert rows["rcm"]["empty"]
    assert "registers" not in rows


@pytest.mark.anyio
async def test_the_route_serves_the_overview():
    ws = workspaces.create_workspace("Route")
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/api/workspaces/{ws.id}/engagement/overview")

    assert response.status_code == 200
    assert response.json()["name"] == "Route"


def test_card_progress_derives_adaptive_segments_from_overview():
    empty = workspaces.create_workspace("Empty Card")
    empty_card = engagement_overview.card_progress(workspaces.load_workspace(empty.id))
    assert [seg["state"] for seg in empty_card["segments"]] == [
        "not_started", "not_started", "not_started", "not_started"
    ]

    checklist = workspaces.create_workspace("Checklist Card")
    requirement_registers.create(checklist, title="ISO 27001 Gap")
    checklist.findings.append({"id": "F-1", "title": "Missing policy", "severity": "medium", "auditor_confirmed": True})
    checklist.save()
    card = engagement_overview.card_progress(workspaces.load_workspace(checklist.id))
    assert [(seg["label"], seg["state"]) for seg in card["segments"]] == [
        ("Sources", "not_started"),
        ("Criteria", "in_progress"),
        ("Findings", "complete"),
        ("Report", "in_progress"),
    ]


def test_overview_needs_a_person_groups_pending_items_by_kind():
    from app import findings, free_files

    ws = workspaces.create_workspace("Consolidated Review")
    findings.add(ws, {"title": "First finding"})
    findings.add(ws, {"title": "Second finding"})
    findings.add(ws, {"title": "Third finding"})
    note = free_files.add(ws, free_files.build(title="Notes", content="# Notes\n", content_type="markdown"))

    payload = engagement_overview.overview(workspaces.load_workspace(ws.id))
    needs = payload["needs_a_person"]
    assert needs["count"] == 4
    assert [(item["kind"], item["count"]) for item in needs["items"]] == [
        ("finding", 3),
        ("file", 1),
    ]
    assert needs["items"][1]["id"] == note["id"]
    assert needs["items"][1]["title"] == "Notes"


def test_overview_testing_metrics_distinguish_run_waiting_and_concluded_unrun(monkeypatch):
    from app import doc_tests, documents

    ws = workspaces.create_workspace("Testing Breakdown")
    row = ws.add_rcm({"process": "Procurement", "risk": "Pricing", "control": "PO approval"})
    doc = documents.add_document(ws, "po.txt", b"PO 100")

    # 1 executed data test with 2 exceptions
    dt = data_tests.create_draft(ws, {"title": "PO duplicates", "objective": "Duplicates", "rcm_id": row["id"]})
    ws = workspaces.load_workspace(ws.id)
    stored_dt = next(item for item in ws.data_tests if item["id"] == dt["id"])
    stored_dt["status"] = "completed_with_exception"
    stored_dt["last_run"] = {"id": "run-1", "exception_count": 2}
    ws.save()

    # 1 executed Q&A doc test in review_required (inconclusive) -> still counts as run
    ran_doc = doc_tests.create_test(ws, {
        "kind": "qa", "title": "Check pricing", "rcm_id": row["id"],
        "items": [{"label": "Q1", "question": "Supported?", "document_ids": [doc["id"]]}],
    })
    loaded_ran = doc_tests.load_test(ws, ran_doc["id"])
    doc_tests.record_evaluation(ws, loaded_ran, loaded_ran["items"][0], "inconclusive", "Unclear")
    doc_tests.refresh_test_status(loaded_ran)
    doc_tests.save_test(ws, loaded_ran)

    # 1 unrun doc test blocked on evidence
    blocked_doc = doc_tests.create_test(ws, {
        "kind": "qa", "title": "Waiting doc", "rcm_id": row["id"],
        "items": [{"label": "Q2", "question": "Missing?", "document_ids": []}],
    })
    loaded_blocked = doc_tests.load_test(ws, blocked_doc["id"])
    loaded_blocked["status"] = "blocked"
    loaded_blocked["scope_limitations"] = "Missing invoice."
    doc_tests.save_test(ws, loaded_blocked)

    # 1 unrun doc test concluded by auditor without attaching a document
    concluded_doc = doc_tests.create_test(ws, {
        "kind": "qa", "title": "Concluded unrun", "rcm_id": row["id"],
        "items": [{"label": "Q3", "question": "No doc?", "document_ids": []}],
    })
    doc_tests.update_test(ws, concluded_doc["id"], {"control_conclusion": "effective"})

    monkeypatch.setattr(engagement_overview, "_readiness", lambda workspace: {})
    rows = _rows(engagement_overview.overview(workspaces.load_workspace(ws.id)))
    metrics = rows["testing"]["testing"]

    assert metrics == {
        "specified": 4,
        "data_tests": 1,
        "doc_tests": 3,
        "run": 2,
        "exceptions": 2,
        "waiting_evidence": 1,
        "concluded_unrun": 1,
    }
