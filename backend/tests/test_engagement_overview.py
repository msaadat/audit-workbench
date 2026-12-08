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

from app import engagement_overview, requirement_registers, workspaces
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
