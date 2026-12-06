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
    first = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments"})
    second = ws.add_rcm({"process": "Payables", "risk": "Unapproved vendors"})
    note = free_files.add(ws, free_files.build(title="Follow-ups", content="# Notes\n", content_type="markdown"))
    skills.save_skill(
        ws, skill_md=SKILL_MD, script="result = transactions.head(1)",
        by_run={"run_id": "run_a", "action": "draft_skill"},
    )
    finding = findings.add(ws, {"title": "Late approvals"})
    ws = ws.reload()

    queue = _queue(ws)
    assert [group["kind"] for group in queue["groups"]] == ["finding", "rcm", "file", "skill"]
    assert queue["count"] == 5

    rows = _group(queue, "rcm")
    assert rows["act"] == "reviewed" and rows["label"] == "Reviewed"
    assert {item["ref"] for item in rows["items"]} == {f"rcm:{first['id']}", f"rcm:{second['id']}"}
    # Named as the index names them, with what the act is checked against.
    assert all(item["title"] != item["id"] and item["sha1"] for item in rows["items"])

    (file_item,) = _group(queue, "file")["items"]
    assert file_item["title"] == "Follow-ups" and file_item["id"] == note["id"]
    (skill_item,) = _group(queue, "skill")["items"]
    assert skill_item["act"] == "accepted" and skill_item["prepared_by"]["by"] == "agent"

    # A finding with no support says why, rather than offer a refused act.
    (finding_item,) = _group(queue, "finding")["items"]
    assert finding_item["id"] == finding["id"]
    assert "no criteria reference" in finding_item["blocked"]


def test_signing_takes_a_record_off_and_a_change_puts_it_back_first(workspace_with_data):
    ws = workspace_with_data
    first = ws.add_rcm({"process": "Payables", "risk": "A duplicate payment"})
    ws.add_rcm({"process": "Payables", "risk": "B unapproved vendor"})
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}/sign-off"

    (item, _other) = sorted(_group(_queue(ws), "rcm")["items"], key=lambda value: value["title"])
    assert item["id"] == first["id"]
    assert client.post(base, json={"ref": item["ref"], "sha1": item["sha1"]}).status_code == 200
    assert [value["id"] for value in _group(_queue(ws), "rcm")["items"]] != [first["id"]]
    assert _queue(ws)["count"] == 1

    # Edited after review: owed again, and ahead of what was never reviewed.
    ws = ws.reload()
    ws.update_rcm(first["id"], {"review_status": "reviewed", "risk": "A duplicate or split payment"})
    rows = _group(_queue(ws.reload()), "rcm")["items"]
    assert [value["state"] for value in rows] == ["changed_since", "open"]
    assert rows[0]["id"] == first["id"]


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
