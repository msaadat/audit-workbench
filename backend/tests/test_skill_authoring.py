"""Framework S6: writing a skill with the agent.

The agent drafts ``SKILL.md`` and the schema or script, runs the draft on a
sample through ``skills.ran``, and shows the result. A person accepts it —
by saving it, adjusted or as it stands, or by accepting it, optionally
keeping one of its outputs as ``example.json``. Acceptance is read as the
skill's sign-off. The agent never accepts, and never writes over a skill a
person has accepted.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import engagement_files, sign_off, skills
from app.agent import artifact_index, loop_tools
from app.main import create_app

from conftest import wait_run
from test_agent_actions import _configured_loop, _finish_turn, _loop_action_turn, _start_loop

DRAFT_MD = """---
name: customer-count
description: Count rows per customer.
mode: script
inputs:
  - name: table
    kind: table
---
Counts rows per customer.
"""
SCRIPT = "result = customers.group_by('customer').agg(pl.len().alias('rows')).sort('customer')"


def _draft(ws, *, run_id: str = "run_a", skill_md: str = DRAFT_MD, script: str = SCRIPT) -> dict:
    return skills.save_skill(
        ws, skill_md=skill_md, script=script, by_run={"run_id": run_id, "action": "draft_skill"}
    )


def test_draft_skill_is_offered_through_run_action():
    assert "draft_skill" in loop_tools.callable_action_names()
    top_level = {schema["function"]["name"] for schema in loop_tools.tool_schemas()}
    assert "draft_skill" not in top_level


def test_the_loop_drafts_a_skill_and_tries_it_on_a_sample(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    _configured_loop(
        monkeypatch,
        _loop_action_turn("run_action", {
            "action_type": "draft_skill",
            "args": {"skill_md": DRAFT_MD, "script": SCRIPT},
        }),
        _loop_action_turn("run_outcomes", {
            "requested_outcomes": ["skills.ran"],
            "target_refs": ["skill:customer-count", "table:customers"],
        }),
        _finish_turn("Drafted customer-count and ran it on customers; it awaits your acceptance."),
    )
    run = wait_run(ws, _start_loop(ws, "write me a skill that counts rows per customer")["id"], timeout=90)

    assert run["status"] == "completed", run.get("summary_markdown")
    (drafted,) = run["actions"]
    assert drafted["status"] == "succeeded", drafted.get("error")
    assert drafted["receipt"]["result"]["status"] == "draft"

    ws = ws.reload()
    (meta,) = skills.list_skills(ws)
    assert meta["status"] == "draft" and meta["scope"] == "workspace"
    assert meta["draft"]["run_id"] == run["id"]
    assert meta["provenance"]["produced_by"] == {
        "by": "agent", "run_id": run["id"], "action": "draft_skill",
    }
    # The trial ran the draft: its output is filed against the draft's version.
    (trial,) = ws.files
    assert trial["skill"]["name"] == "customer-count"
    assert trial["skill"]["version"] == meta["version"]

    # A draft awaits the auditor, wherever it is read.
    assert sign_off.of(ws, "skill:customer-count")["state"] == "open"
    (entry,) = [item for item in artifact_index.build(ws)["entries"] if item["ref"] == "skill:customer-count"]
    assert entry["status"].startswith("draft")
    skills_folder = next(folder for folder in engagement_files.tree(ws)["folders"] if folder["id"] == "skills")
    (item,) = skills_folder["items"]
    assert item["sign_off"] == "open"


def test_a_person_accepts_a_draft_keeping_an_output_as_its_example(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    draft = _draft(ws)
    _configured_loop(monkeypatch, _finish_turn())
    trial = wait_run(ws, TestClient(create_app()).post(
        f"/api/workspaces/{ws.id}/skills/customer-count/run", json={"inputs": ["table:customers"]},
    ).json()["id"], timeout=90)
    assert trial["status"] == "completed", trial.get("error")
    (output,) = ws.reload().files

    client = TestClient(create_app())
    read = client.get(f"/api/workspaces/{ws.id}/skills/customer-count").json()
    assert read["sign_off"]["state"] == "open" and read["sign_off"]["act"] == "accepted"
    assert [item["id"] for item in read["outputs"]] == [output["id"]]
    assert read["outputs"][0]["current"] is True

    # Accepting against a version that moved since is refused.
    stale = client.post(
        f"/api/workspaces/{ws.id}/skills/customer-count/accept",
        json={"version": "sha256:" + "0" * 64},
    )
    assert stale.status_code == 409

    accepted = client.post(
        f"/api/workspaces/{ws.id}/skills/customer-count/accept",
        json={"version": draft["version"], "example_file": output["id"]},
    )
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["meta"]["status"] == "accepted"
    assert body["example"]["inputs"] == ["table:customers"]
    assert body["example"]["output"] == output["content"]
    assert body["example"]["from_version"] == draft["version"]
    # Keeping the example is a new version, the person's, and accepted.
    assert body["version"] != draft["version"]
    assert body["sign_off"]["state"] == "signed"
    assert body["meta"]["accepted"]["version"] == body["version"]
    # Produced by the agent, accepted by a person.
    assert body["meta"]["provenance"]["produced_by"]["by"] == "agent"
    assert body["meta"]["provenance"]["edited_by"]["by"] == "person"


def test_a_persons_save_of_a_draft_accepts_it(workspace_with_data):
    ws = workspace_with_data
    draft = _draft(ws)

    # As it stands: the same files, no new version, but now accepted.
    same = skills.save_skill(ws, skill_md=DRAFT_MD, script=SCRIPT)
    assert same["version"] == draft["version"] and same["status"] == "accepted"
    assert sign_off.of(ws, "skill:customer-count")["state"] == "signed"

    # Adjusted: a new version, accepted as the person saved it.
    adjusted = skills.save_skill(ws, skill_md=DRAFT_MD.replace("Counts rows", "Counts the rows"), script=SCRIPT)
    assert adjusted["status"] == "accepted" and adjusted["accepted"]["version"] == adjusted["version"]


def test_the_agent_never_writes_over_an_accepted_skill(workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=DRAFT_MD, script=SCRIPT)
    with pytest.raises(skills.SkillError, match="accepted"):
        _draft(ws, script=SCRIPT.replace("rows", "n"))
    # Nor shadows a reusable one, nor drafts outside the workspace.
    with pytest.raises(skills.SkillError, match="workspace"):
        skills.save_skill(
            ws, skill_md=DRAFT_MD.replace("customer-count", "other-count"), script=SCRIPT,
            scope="reusable", by_run={"run_id": "run_a"},
        )


def test_the_agent_may_revise_its_own_draft(workspace_with_data):
    ws = workspace_with_data
    first = _draft(ws)
    second = _draft(ws, run_id="run_b", skill_md=DRAFT_MD.replace("Counts rows", "Counts rows, sorted"))
    assert second["version"] != first["version"] and second["status"] == "draft"
    assert second["draft"]["run_id"] == "run_b"
    assert second["provenance"]["edited_by"]["run_id"] == "run_b"


def test_a_skill_saved_before_acceptance_was_recorded_reads_as_accepted(workspace_with_data):
    ws = workspace_with_data
    meta = skills.save_skill(ws, skill_md=DRAFT_MD, script=SCRIPT)
    # As a pre-S6 save left it: no acceptance recorded.
    path = ws.root / "Skills" / "customer-count" / "skill.json"
    import json

    stored = json.loads(path.read_text(encoding="utf-8"))
    stored.pop("accepted")
    path.write_text(json.dumps(stored), encoding="utf-8")

    read = sign_off.of(ws, "skill:customer-count")
    assert read["state"] == "signed" and read["sha1_at_sign_off"] == meta["version"]


def test_an_output_of_another_skill_is_not_an_example(workspace_with_data):
    from app import free_files

    ws = workspace_with_data
    _draft(ws)
    other = free_files.add(ws, free_files.build(
        title="Other", content={"rows": []}, skill={"name": "something-else", "version": "x"},
    ))
    with pytest.raises(skills.SkillError, match="not an output"):
        skills.accept(ws, "customer-count", example_file=other["id"])
