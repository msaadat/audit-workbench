"""The review queue: everything a person still owes a sign-off, across the acts.

The six acts (``app.sign_off``) are read into one list grouped by act. A
record is owed while it is open or has changed since it was signed, and a
moved one leads its act. Nothing in the queue signs: each item goes through
its own kind's act, as the sign-off route already does. A finding that cannot
be confirmed yet says why instead of offering an act that would refuse.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import findings, free_files, sign_off, skills
from app.main import create_app

SKILL_MD = """---
name: row-count
description: Count rows.
mode: script
inputs:
  - name: table
    kind: table
---
Counts rows.
"""


def _queue(ws) -> dict:
    response = TestClient(create_app()).get(f"/api/workspaces/{ws.id}/sign-off/queue")
    assert response.status_code == 200, response.text
    return response.json()


def _group(queue: dict, kind: str) -> dict | None:
    return next((group for group in queue["groups"] if group["kind"] == kind), None)


def test_an_engagement_with_nothing_signable_owes_nothing(workspace_with_data):
    assert _queue(workspace_with_data) == {"groups": [], "count": 0}


def test_the_queue_lists_what_awaits_a_person_by_act(workspace_with_data):
    ws = workspace_with_data
    ws.add_rcm({"process": "Payables", "risk": "Duplicate payments"})
    ws.add_rcm({"process": "Payables", "risk": "Unapproved vendors"})
    note = free_files.add(ws, free_files.build(title="Follow-ups", content="# Notes\n", content_type="markdown"))
    skills.save_skill(
        ws, skill_md=SKILL_MD, script="result = transactions.head(1)",
        by_run={"run_id": "run_a", "action": "draft_skill"},
    )
    finding = findings.add(ws, {"title": "Late approvals"})
    ws = ws.reload()

    queue = _queue(ws)
    assert [group["kind"] for group in queue["groups"]] == ["finding", "rcm_matrix", "file", "skill"]
    assert queue["count"] == 4

    # The matrix is reviewed as a whole: one item, not one per row.
    (matrix,) = _group(queue, "rcm_matrix")["items"]
    assert _group(queue, "rcm_matrix")["act"] == "reviewed"
    assert matrix["ref"] == "rcm_matrix:default" and matrix["title"] == "Risk and control matrix"
    assert matrix["sha1"] and matrix["detail"] == {"rows": 2, "reviewed": 0, "changed_since": []}

    (file_item,) = _group(queue, "file")["items"]
    assert file_item["title"] == "Follow-ups" and file_item["id"] == note["id"]
    (skill_item,) = _group(queue, "skill")["items"]
    assert skill_item["act"] == "accepted" and skill_item["prepared_by"]["by"] == "agent"

    # A finding with no support says why, rather than offer a refused act.
    (finding_item,) = _group(queue, "finding")["items"]
    assert finding_item["id"] == finding["id"]
    assert "no criteria reference" in finding_item["blocked"]


def test_signing_the_matrix_reviews_every_row_and_a_change_puts_it_back(workspace_with_data):
    ws = workspace_with_data
    first = ws.add_rcm({"process": "Payables", "risk": "A duplicate payment"})
    second = ws.add_rcm({"process": "Payables", "risk": "B unapproved vendor"})
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}/sign-off"

    (item,) = _group(_queue(ws), "rcm_matrix")["items"]
    assert client.post(base, json={"ref": item["ref"], "sha1": item["sha1"]}).status_code == 200
    assert _queue(ws)["count"] == 0
    ws = ws.reload()
    assert all(row["review_status"] == "reviewed" for row in ws.rcm)
    assert sign_off.of(ws, f"rcm:{second['id']}")["state"] == "signed"

    # One row edited after review: the matrix is owed again, as changed.
    ws.update_rcm(first["id"], {"review_status": "reviewed", "risk": "A duplicate or split payment"})
    (owed,) = _group(_queue(ws.reload()), "rcm_matrix")["items"]
    assert owed["state"] == "changed_since"
    assert owed["detail"]["changed_since"] == [f"rcm:{first['id']}"]

    # A row added after review leaves the matrix not reviewed as a whole.
    assert client.post(base, json={"ref": owed["ref"]}).status_code == 200
    ws = ws.reload()
    ws.add_rcm({"process": "Payables", "risk": "C split purchase"})
    (owed,) = _group(_queue(ws.reload()), "rcm_matrix")["items"]
    assert owed["state"] == "open" and owed["detail"]["reviewed"] == 2

    # Withdrawn: every row is draft again.
    assert client.post(f"{base}/withdraw", json={"ref": owed["ref"]}).status_code == 200
    assert all(row["review_status"] == "draft" for row in ws.reload().rcm)


def test_a_document_reading_is_never_owed(workspace_with_data):
    from app import documents

    ws = workspace_with_data
    documents.add_document(ws, "memo.txt", b"A memo.")
    assert _group(_queue(ws.reload()), "document_analysis") is None


def test_an_absorbed_finding_is_not_owed(workspace_with_data):
    ws = workspace_with_data
    lead = findings.add(ws, {"title": "Lead"})
    absorbed = findings.add(ws, {"title": "Member"})
    ws = ws.reload()
    record = next(item for item in ws.findings if item["id"] == absorbed["id"])
    record["consolidation"] = {"role": "absorbed", "into": lead["id"]}
    ws.save()

    owed = {item["id"] for item in _group(_queue(ws.reload()), "finding")["items"]}
    assert owed == {lead["id"]}


def test_the_queue_signs_nothing_itself(workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments"})
    _queue(ws)
    _queue(ws)
    assert sign_off.of(ws.reload(), f"rcm:{row['id']}")["state"] == "open"


def test_batch_sign_off_approves_all_eligible_findings_and_skips_blocked_or_stale(workspace_with_data):
    from test_report import complete_finding_payload, linked_workspace

    ws, rcm, procedure, execution, _analysis, anchor = linked_workspace(workspace_with_data)
    payload = complete_finding_payload(rcm, procedure, execution, anchor)
    first = findings.add(ws, {**payload, "title": "First finding", "auditor_confirmed": False})
    second = findings.add(ws, {**payload, "title": "Second finding", "auditor_confirmed": False})
    blocked = findings.add(ws, {"title": "Unsupported finding"})
    ws = ws.reload()

    queue = _queue(ws)
    finding_items = {item["id"]: item for item in _group(queue, "finding")["items"]}
    assert set(finding_items) == {first["id"], second["id"], blocked["id"]}

    client = TestClient(create_app())
    response = client.post(
        f"/api/workspaces/{ws.id}/sign-off/batch",
        json={
            "items": [
                {"ref": finding_items[first["id"]]["ref"], "sha1": finding_items[first["id"]]["sha1"]},
                {"ref": finding_items[second["id"]]["ref"], "sha1": "0" * 40},
                {"ref": finding_items[blocked["id"]]["ref"], "sha1": finding_items[blocked["id"]]["sha1"]},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["signed_count"] == 1
    assert body["signed"][0]["ref"] == f"finding:{first['id']}"
    assert body["skipped_count"] == 2
    by_ref = {entry["ref"]: entry for entry in body["skipped"]}
    assert by_ref[f"finding:{second['id']}"]["conflict"] is True
    assert by_ref[f"finding:{blocked['id']}"]["conflict"] is False

    # Now approve the second finding with its real hash.
    second_resp = client.post(
        f"/api/workspaces/{ws.id}/sign-off/batch",
        json={"items": [{"ref": finding_items[second["id"]]["ref"], "sha1": finding_items[second["id"]]["sha1"]}]},
    )
    assert second_resp.status_code == 200
    assert second_resp.json()["signed_count"] == 1
    remaining = {item["id"] for item in _group(_queue(ws.reload()), "finding")["items"]}
    assert remaining == {blocked["id"]}


def test_batch_sign_off_works_across_files_and_skills(workspace_with_data):
    ws = workspace_with_data
    first_note = free_files.add(ws, free_files.build(title="Notes 1", content="# One\n", content_type="markdown"))
    second_note = free_files.add(ws, free_files.build(title="Notes 2", content="# Two\n", content_type="markdown"))
    ws = ws.reload()

    file_group = _group(_queue(ws), "file")
    assert file_group["count"] == 2

    client = TestClient(create_app())
    response = client.post(
        f"/api/workspaces/{ws.id}/sign-off/batch",
        json={"items": [{"ref": item["ref"], "sha1": item["sha1"]} for item in file_group["items"]]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["signed_count"] == 2
    assert body["skipped_count"] == 0
    assert _group(_queue(ws.reload()), "file") is None
    assert sign_off.of(ws.reload(), f"file:{first_note['id']}")["state"] == "signed"
    assert sign_off.of(ws.reload(), f"file:{second_note['id']}")["state"] == "signed"
