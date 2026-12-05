"""Framework step 6c: files the agent writes.

A Markdown free file is what the auditor asks the agent to write that no
artifact of its own kind holds — a note, a summary, a request list. The loop
creates one with ``create_file`` and revises it with ``revise_file`` or, one
passage at a time, ``edit_document_text``; each write is stamped as the run's.
A file is a draft until a person signs it off, the state is derived from the
hash the person signed, and no action signs anything off.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import (
    artifact_currency,
    artifact_hashes,
    artifact_provenance,
    free_files,
    markdown_artifacts,
    requirement_registers as registers,
)
from app.agent import artifact_index, loop_tools
from app.main import create_app

from test_agent_actions import _configured_loop, _finish_turn, _loop_action_turn, _start_loop
from test_requirement_registers import POLICY
from conftest import wait_run

NOTE = "# Follow-ups\n\n## Requests\n\n- Approval evidence for PO-17.\n"


def _drive(monkeypatch, ws, *turns, text="do it") -> dict:
    _configured_loop(monkeypatch, *turns, _finish_turn("Done."))
    return wait_run(ws, _start_loop(ws, text)["id"])


def _file(ws, content: str = NOTE, **fields) -> dict:
    record = free_files.build(
        title=fields.pop("title", "Follow-ups"), content=content,
        content_type=fields.pop("content_type", "markdown"), **fields,
    )
    return free_files.add(ws, record)


def _target(file_id: str) -> dict:
    return {"kind": "file", "id": file_id}


def test_the_file_actions_are_offered_through_run_action():
    offered = loop_tools.callable_action_names()
    assert {"create_file", "revise_file"} <= offered
    top_level = {schema["function"]["name"] for schema in loop_tools.tool_schemas()}
    assert not {"create_file", "revise_file"} & top_level
    # A passage edit is the one already at the top level.
    assert "edit_document_text" in loop_tools.action_tool_names()


def test_the_loop_writes_a_draft_file_from_what_it_read(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Payments checklist", items=POLICY[:2])
    source = f"requirement_register:{register['id']}"
    run = _drive(
        monkeypatch, ws,
        _loop_action_turn("run_action", {
            "action_type": "create_file",
            "args": {"title": "Follow-ups", "content": NOTE, "input_refs": [source]},
        }),
        text="write up the follow-ups from the checklist",
    )

    assert run["status"] == "completed", run.get("summary_markdown")
    (created,) = run["actions"]
    assert created["status"] == "succeeded", created.get("error")
    (record,) = ws.reload().files
    assert record["content_type"] == "markdown" and record["content"] == NOTE
    # A real Markdown file a person can open without the app.
    assert record["path"] == "Files/Working files/Follow-ups.md"
    assert (ws.root / record["path"]).read_text(encoding="utf-8") == NOTE
    # The run's work, derived from what it read.
    stamp = record["provenance"]
    assert stamp["produced_by"] == {"by": "agent", "run_id": run["id"], "action": "create_file"}
    assert list(stamp["derived_from"]) == [source]
    # A draft until signed off, and listed as one.
    result = created["receipt"]["result"]
    assert result["review"] == {"state": "draft"}
    assert result["sha1"] == markdown_artifacts.text_sha1(NOTE)
    (entry,) = [
        item for item in artifact_index.build(ws.reload())["entries"]
        if item["ref"] == f"file:{record['id']}"
    ]
    assert entry["status"].startswith("draft")


def test_a_file_written_from_a_register_is_stale_once_the_register_moves(workspace_with_data):
    ws = workspace_with_data
    register = registers.create(ws, title="Payments checklist", items=POLICY[:2])
    source = f"requirement_register:{register['id']}"
    stamp = artifact_provenance.authored_by_run(run_id="run_x", action="create_file")
    stamp["derived_from"] = artifact_hashes.parent_hashes(ws, [source])
    record = _file(ws, input_refs=[source], provenance=stamp)
    assert artifact_currency.assess(ws, record)["state"] == "current"

    registers.add_items(ws, register["id"], [{"requirement": "Pay within terms."}])

    assert artifact_currency.assess(ws.reload(), record)["state"] == "stale"


def test_the_loop_edits_a_passage_then_rewrites_the_file(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    record = _file(ws)
    edited = NOTE.replace("## Requests", "## Requests to management")
    rewritten = "# Follow-ups\n\nNone outstanding.\n"
    run = _drive(
        monkeypatch, ws,
        # A file's headings are its own: a passage edit may rename one.
        _loop_action_turn("edit_document_text", {
            "target": _target(record["id"]),
            "args": {
                "old_str": "## Requests\n", "new_str": "## Requests to management\n",
                "sha1": markdown_artifacts.text_sha1(NOTE),
            },
        }),
        _loop_action_turn("run_action", {
            "action_type": "revise_file", "target": _target(record["id"]),
            "args": {
                "content": rewritten, "title": "Follow-ups (closed)",
                "sha1": markdown_artifacts.text_sha1(edited),
            },
        }),
        text="close out the follow-ups note",
    )

    assert run["status"] == "completed", run.get("summary_markdown")
    assert [item["status"] for item in run["actions"]] == ["succeeded", "succeeded"], [
        item.get("error") for item in run["actions"]
    ]
    (stored,) = ws.reload().files
    assert stored["content"] == rewritten and stored["title"] == "Follow-ups (closed)"
    assert (ws.root / stored["path"]).read_text(encoding="utf-8") == rewritten
    edit = stored["provenance"]["edited_by"]
    assert edit["by"] == "agent" and edit["run_id"] == run["id"] and edit["action"] == "revise_file"


def test_a_revision_against_text_it_did_not_read_is_refused(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    record = _file(ws)
    run = _drive(
        monkeypatch, ws,
        _loop_action_turn("run_action", {
            "action_type": "revise_file", "target": _target(record["id"]),
            "args": {"content": "Something else.", "sha1": "0" * 40},
        }),
    )

    (action,) = run["actions"]
    assert action["status"] == "failed"
    assert "changed since it was read" in str(action.get("error"))
    assert ws.reload().files[0]["content"] == NOTE


def test_a_file_is_a_draft_until_a_person_signs_it_off(workspace_with_data):
    ws = workspace_with_data
    record = _file(ws)
    ref = f"file:{record['id']}"
    assert free_files.review_state(record) == {"state": "draft"}
    material = artifact_hashes.parent_hashes(ws, [ref])

    signed = free_files.sign_off(ws, record["id"])

    assert free_files.review_state(signed)["state"] == "signed_off"
    # Signing off is about the file, not part of it: nothing derived from the
    # file reads as stale because a person signed it.
    assert artifact_hashes.parent_hashes(ws, [ref]) == material
    # The model sees the state, not the stored annotation.
    view = free_files.model_view(signed)
    assert view["review"]["state"] == "signed_off" and "sign_off" not in view

    changed = free_files.revise(
        ws, record["id"], expected_sha1=free_files.content_sha1(signed), content=NOTE + "\nMore.\n",
        provenance=artifact_provenance.edited_by_run(signed, run_id="run_x", action="revise_file"),
    )
    assert free_files.review_state(changed)["state"] == "changed_since_sign_off"

    assert free_files.review_state(free_files.withdraw_sign_off(ws, record["id"])) == {"state": "draft"}


def test_a_skill_output_is_not_rewritten_as_text(workspace_with_data):
    ws = workspace_with_data
    record = _file(ws, content={"answer": 1}, content_type="json", title="Answer")

    try:
        free_files.revise(ws, record["id"], expected_sha1=free_files.content_sha1(record), content="x")
    except Exception as error:  # noqa: BLE001
        assert "only a Markdown file" in str(error)
    else:  # pragma: no cover
        raise AssertionError("a JSON output was revised as text")
    try:
        markdown_artifacts.document_text(ws, f"file:{record['id']}")
    except Exception as error:  # noqa: BLE001
        assert "not text" in str(error)
    else:  # pragma: no cover
        raise AssertionError("a JSON output was read as a document")
    # Stored where skill outputs always were.
    assert record["path"] == "Files/Skill outputs/Answer.json"


def test_the_routes_edit_and_sign_off_a_file(workspace_with_data):
    ws = workspace_with_data
    record = _file(ws)
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}/files/{record['id']}"

    read = client.get(base).json()
    assert read["review"] == {"state": "draft"} and read["sha1"] == markdown_artifacts.text_sha1(NOTE)

    stale = client.patch(base, json={"content": "New text.", "sha1": "0" * 40})
    assert stale.status_code >= 400
    edited = client.patch(base, json={"content": "New text.", "sha1": read["sha1"]})
    assert edited.status_code == 200, edited.text
    assert edited.json()["provenance"]["edited_by"]["by"] == "person"

    refused = client.post(f"{base}/sign-off", json={"sha1": read["sha1"]})
    assert refused.status_code == 409
    signed = client.post(f"{base}/sign-off", json={"sha1": markdown_artifacts.text_sha1("New text.")})
    assert signed.status_code == 200, signed.text
    assert signed.json()["review"]["state"] == "signed_off"
    assert client.delete(f"{base}/sign-off").json()["review"] == {"state": "draft"}
