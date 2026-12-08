"""What the step 7 real-model evaluation found the agent was never told.

1. A script skill is given its tables under their own names, which the
   draft_skill action now says; and the sandbox has ``next`` and ``iter``,
   which a script finding its tables by their columns reached for.
2. What awaits a person's sign-off is readable in aggregate: area ``review``
   of ``inspect_audit_artifacts``, the review page's queue, bounded.
3. The loop is told to look for a fitting skill before doing a skill's work,
   to say what a skill's output holds, and that changing a signed-off file
   lapses its sign-off.
"""

from __future__ import annotations

import polars as pl

from app import assistant, free_files, sandbox, skills
from app.agent import actions, prompts


def test_a_script_can_find_its_tables_by_their_columns():
    frames = {
        "02_expense_claims": pl.DataFrame({"claim_id": [1, 2], "employee_id": ["E1", "E2"]}),
        "01_employees": pl.DataFrame({"employee_id": ["E1", "E2"], "employee_name": ["A", "B"]}),
    }
    code = (
        "claims = next(t for t in tables.values() if 'claim_id' in t.columns)\n"
        "people = next(iter(t for t in tables.values() if 'employee_name' in t.columns))\n"
        "result = claims.join(people, on='employee_id')"
    )
    result, _ = sandbox.execute_locally(code, frames)
    assert result.height == 2 and "employee_name" in result.columns


def test_draft_skill_says_how_a_script_sees_its_tables():
    description = actions.REGISTRY.get("draft_skill").description
    assert "tables['<table name>']" in description
    assert "never by the input's name" in description
    assert "result" in description


def _review(ws) -> dict:
    content, _artifact = assistant._Session(ws).inspect_audit_artifacts({"area": "review"})
    return content


def test_the_agent_reads_what_awaits_review_by_act(workspace_with_data):
    ws = workspace_with_data
    for index in range(3):
        ws.add_rcm({"process": "Payables", "risk": f"Risk {index}"})
    note = free_files.create(ws.reload(), title="Request list", content="1. Ledger\n")
    free_files.sign_off(ws.reload(), note["id"])
    free_files.revise(
        ws.reload(), note["id"],
        expected_sha1=free_files.content_sha1(free_files.get(ws.reload(), note["id"])),
        content="1. Ledger\n2. Vendor master\n",
    )
    skills.save_skill(
        ws.reload(),
        skill_md=(
            "---\nname: row-count\ndescription: Count rows.\nmode: script\n"
            "inputs:\n  - name: table\n    kind: table\n---\nCounts rows.\n"
        ),
        script="result = df.head(1)",
        by_run={"run_id": "run_a", "action": "draft_skill"},
    )

    review = _review(ws.reload())
    # Three rows are one matrix, reviewed as a whole: one item, not three.
    assert review["awaiting"] == 3
    by_kind = {act["kind"]: act for act in review["acts"]}
    assert by_kind["rcm_matrix"]["count"] == 1 and by_kind["rcm_matrix"]["act"] == "reviewed"
    assert "rcm" not in by_kind
    assert by_kind["file"]["changed_since"] == 1
    (file_item,) = by_kind["file"]["items"]
    assert file_item["state"] == "changed_since" and file_item["ref"] == f"file:{note['id']}"
    assert by_kind["skill"]["items"][0]["prepared_by"] == "agent"
    assert "no tool here signs" in review["note"]


def test_the_review_listing_is_bounded_but_its_counts_are_whole(workspace_with_data):
    ws = workspace_with_data
    total = assistant._Session.REVIEW_ITEMS_PER_ACT + 4
    for index in range(total):
        free_files.create(ws.reload(), title=f"Note {index:02d}", content="A note.\n")
    (rows,) = _review(ws.reload())["acts"]
    assert rows["count"] == total
    assert len(rows["items"]) == assistant._Session.REVIEW_ITEMS_PER_ACT
    assert rows["items_withheld"] == 4


def test_the_loop_looks_for_a_skill_and_reads_the_review_area():
    prompt = " ".join(prompts.LOOP_SYSTEM.split())
    assert "list_artifacts kinds [skill] first" in prompt
    assert "say what the output" in prompt
    assert "sign-off" in prompt and "no longer covers it" in prompt
    assert "inspect_audit_artifacts area review" in prompt
