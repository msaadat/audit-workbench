"""Framework slices S1–S3: skills declared as data, run through the same
pipeline as built-in work, and filed as free files."""

from __future__ import annotations

import json

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app import artifact_currency, checkpoints, documents, free_files, skills
from app.agent import action_tools, agent_loop, runner, store
from app.agent.executors.skills import skill_file_id
from app.main import create_app
from app.skill_schema import check_schema, validate_against
from conftest import FakeAgentLLM, wait_run


CHECKLIST_MD = """---
name: policy-checklist
description: Draft a checklist of what a policy requires, with citations.
mode: single
output_kind: checklist
inputs:
  - name: policy
    kind: document
    max: 2
---
Read the policy. For each requirement, write one checklist item stating what
should be true and what evidence would show it.
"""

CHECKLIST_SCHEMA = {
    "type": "object",
    "required": ["items"],
    "additionalProperties": False,
    "properties": {
        "items": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["item", "requirement", "evidence_expected", "citation"],
                "properties": {
                    "item": {"type": "string"},
                    "requirement": {"type": "string"},
                    "evidence_expected": {"type": "string"},
                    "citation": {"type": "string"},
                },
            },
        }
    },
}

def _answer(document_id: str, page: int = 1) -> dict:
    return {
        "items": [
            {
                "item": "1",
                "requirement": "Payments above 50,000 carry two signatures",
                "evidence_expected": "Signed payment vouchers",
                "citation": f"[{document_id} p.{page}]",
            }
        ]
    }

SCRIPT_MD = """---
name: customer-count
description: Count rows per customer.
mode: script
inputs:
  - name: table
    kind: table
---
Counts rows.
"""
SCRIPT = "result = customers.group_by('customer').agg(pl.len().alias('rows')).sort('customer')"


def _configured(monkeypatch, overrides) -> FakeAgentLLM:
    from app import llm

    fake = FakeAgentLLM(overrides)
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )
    return fake


def _skill_calls(fake) -> list[dict]:
    return [
        {**call, "user": "\n".join(
            str(message.get("content") or "") for message in call["messages"][1:]
        )}
        for call in fake.calls
        if call["tag"] == "agent:skill"
    ]


def _run(ws, name, inputs, *, instruction="", force=False):
    started = runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": f"Run {name}.",
            "goal_template": "skill_run",
            "requested_outcomes": ["skills.ran"],
            "target_refs": [f"skill:{name}", *inputs],
            "generation_mode": "force" if force else "reuse_existing",
        },
        context={"instruction": instruction} if instruction else None,
    )
    return wait_run(ws, started["id"], timeout=90)


def _with_policy(ws):
    document = documents.add_document(
        ws, "policy.txt", b"Payments above 50,000 require two signatures."
    )
    return ws.reload(), str(document["id"])


# --------------------------------------------------------------------------- #
# S1 — definition and store
# --------------------------------------------------------------------------- #
def test_a_skill_round_trips_and_freezes_each_version(workspace_with_data):
    ws = workspace_with_data
    first = skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    again = skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    edited = skills.save_skill(
        ws, skill_md=CHECKLIST_MD.replace("one checklist item", "one numbered item"),
        schema=CHECKLIST_SCHEMA,
    )

    assert again["version"] == first["version"] and again["versions"] == 1
    assert edited["version"] != first["version"] and edited["versions"] == 2
    loaded = skills.load_skill(ws, "policy-checklist")
    assert loaded["mode"] == "single" and loaded["output_kind"] == "checklist"
    assert loaded["inputs"] == [
        {"name": "policy", "kind": "document", "required": True, "max": 2, "description": ""}
    ]
    old = skills.load_skill(ws, "policy-checklist", version=first["version"])
    assert "one checklist item" in old["instructions"]
    assert loaded["meta"]["provenance"]["produced_by"]["by"] == "person"


@pytest.mark.parametrize(
    ("skill_md", "schema", "script", "message"),
    [
        (CHECKLIST_MD.replace("description: Draft", "summary: Draft"), CHECKLIST_SCHEMA, None, "'description' is required"),
        (CHECKLIST_MD.replace("policy-checklist", "Policy Checklist"), CHECKLIST_SCHEMA, None, "'name' is required"),
        (CHECKLIST_MD, None, None, "needs schema.json"),
        (CHECKLIST_MD, {"type": "object", "oneOf": []}, None, "unsupported keyword"),
        (CHECKLIST_MD, {"type": "array"}, None, "object at its top level"),
        (CHECKLIST_MD.replace("kind: document", "kind: spreadsheet"), CHECKLIST_SCHEMA, None, "has kind 'spreadsheet'"),
        (SCRIPT_MD, None, None, "needs script.py"),
        (SCRIPT_MD, None, "import os\nresult = customers", "script.py"),
        (SCRIPT_MD.replace("kind: table", "kind: document"), None, SCRIPT, "reads tables only"),
        ("no front matter", CHECKLIST_SCHEMA, None, "front matter"),
    ],
)
def test_an_invalid_skill_is_refused_with_what_is_wrong(workspace_with_data, skill_md, schema, script, message):
    with pytest.raises(skills.SkillError, match=message):
        skills.save_skill(workspace_with_data, skill_md=skill_md, schema=schema, script=script)


def test_an_example_must_match_the_schema(workspace_with_data):
    with pytest.raises(skills.SkillError, match="example.json's output"):
        skills.save_skill(
            workspace_with_data, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA,
            example={"input": "x", "output": {"items": []}},
        )


def test_a_workspace_skill_shadows_a_reusable_one(workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA, scope="reusable")
    assert skills.list_skills(ws)[0]["scope"] == "reusable"
    skills.save_skill(
        ws, skill_md=CHECKLIST_MD.replace("Read the policy.", "Read it."), schema=CHECKLIST_SCHEMA,
    )

    listed = skills.list_skills(ws)
    assert [(item["name"], item["scope"]) for item in listed] == [("policy-checklist", "workspace")]
    assert skills.load_skill(ws, "policy-checklist")["scope"] == "workspace"
    skills.remove_skill(ws, "policy-checklist")
    assert skills.load_skill(ws, "policy-checklist")["scope"] == "reusable"


def test_the_schema_subset_reports_every_failure():
    assert check_schema(CHECKLIST_SCHEMA) == []
    errors = validate_against(
        {"items": [{"item": 1, "requirement": "x"}], "extra": True}, CHECKLIST_SCHEMA
    )
    assert "$.extra is not a declared property" in errors
    assert "$.items[0].item must be string" in errors
    assert "$.items[0].citation is required" in errors


def test_skills_are_listed_and_read_as_artifacts(workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    session = action_tools.ActionToolSession(ws, [])

    listed = session.dispatch("list_artifacts", {"kinds": ["skill"]})["artifacts"]
    read = session.dispatch("get_artifact", {"ref": "skill:policy-checklist"})

    assert [item["ref"] for item in listed] == ["skill:policy-checklist"]
    assert read["record"]["mode"] == "single"
    # A skill is run rather than produced, so its record says how to run it.
    assert read["record"]["run_with"]["requested_outcomes"] == ["skills.ran"]
    assert read["record"]["run_with"]["target_refs"][0] == "skill:policy-checklist"


# --------------------------------------------------------------------------- #
# S2 — single mode
# --------------------------------------------------------------------------- #
def test_a_single_skill_runs_through_the_pipeline_and_files_its_answer(
    monkeypatch, workspace_with_data
):
    ws, document_id = _with_policy(workspace_with_data)
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    answer = _answer(document_id)
    fake = _configured(monkeypatch, {"agent:skill": answer})

    run = _run(ws, "policy-checklist", [f"document:{document_id}"])

    assert run["status"] == "completed", run.get("error")
    calls = _skill_calls(fake)
    assert len(calls) == 1
    # The document reached the model as pages, through the declared preset.
    assert "Payments above 50,000" in calls[0]["user"]
    ws = ws.reload()
    (filed,) = ws.files
    assert filed["content"] == answer
    # A one-page policy read whole says so.
    assert filed["complete"] is True
    (coverage,) = filed["coverage"]
    assert {key: value for key, value in coverage.items() if key != "title"} == {
        "document_id": document_id, "pages_held": 1, "pages_supplied": 1,
        "pages_withheld": "", "complete": True,
    }
    assert filed["output_kind"] == "checklist"
    assert filed["skill"]["name"] == "policy-checklist"
    block = filed["provenance"]
    assert block["produced_by"]["worker"] == "skills.single"
    assert block["produced_by"]["run_id"] == run["id"]
    assert set(block["derived_from"]) == {"skill:policy-checklist", f"document:{document_id}"}
    assert run["skill_run"]["file_id"] == filed["id"]
    assert artifact_currency.assess(ws, filed)["state"] == "current"

    # The same question again is answered from disk: no model call.
    again = _run(ws, "policy-checklist", [f"document:{document_id}"])
    assert again["status"] == "completed"
    assert len(_skill_calls(fake)) == 1
    assert again["skill_run"]["reused"] is True

    # An instruction makes it another question, and another file.
    third = _run(ws, "policy-checklist", [f"document:{document_id}"], instruction="Only signatures.")
    assert third["status"] == "completed"
    assert len(_skill_calls(fake)) == 2
    assert len(ws.reload().files) == 2


def test_an_edited_skill_stales_what_it_produced(monkeypatch, workspace_with_data):
    ws, document_id = _with_policy(workspace_with_data)
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    _configured(monkeypatch, {"agent:skill": _answer(document_id)})
    _run(ws, "policy-checklist", [f"document:{document_id}"])

    skills.save_skill(
        ws, skill_md=CHECKLIST_MD.replace("Read the policy.", "Read it closely."),
        schema=CHECKLIST_SCHEMA,
    )

    (filed,) = ws.reload().files
    assert artifact_currency.assess(ws.reload(), filed) == {
        "state": "stale", "moved": ["skill:policy-checklist"],
    }


def test_an_answer_off_the_schema_is_repaired_once_then_fails(monkeypatch, workspace_with_data):
    ws, document_id = _with_policy(workspace_with_data)
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    fake = _configured(monkeypatch, {"agent:skill": {"items": [{"item": "1"}]}})

    run = _run(ws, "policy-checklist", [f"document:{document_id}"])

    assert len(_skill_calls(fake)) == 2
    assert "citation is required" in _skill_calls(fake)[1]["user"]
    assert run["status"] != "completed"
    assert ws.reload().files == []


def test_inputs_the_skill_does_not_declare_are_refused(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    fake = _configured(monkeypatch, {"agent:skill": _answer("doc")})

    run = _run(ws, "policy-checklist", ["table:transactions"])

    assert not _skill_calls(fake)
    assert run["status"] != "completed"
    assert ws.reload().files == []
    stage = run["workflow"]["stages"][0]
    assert "does not read tables" in json.dumps(stage)


# --------------------------------------------------------------------------- #
# S3 — script mode
# --------------------------------------------------------------------------- #
def test_a_script_skill_runs_locally_and_files_a_table(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=SCRIPT_MD, script=SCRIPT)
    fake = _configured(monkeypatch, {})

    run = _run(ws, "customer-count", ["table:customers"])

    assert run["status"] == "completed", run.get("error")
    assert not _skill_calls(fake)
    (filed,) = ws.reload().files
    assert filed["content_type"] == "table"
    assert filed["content"]["columns"] == ["customer", "rows"]
    assert filed["content"]["row_count"] == 3
    assert filed["content"]["rows_withheld"] == 0
    assert set(filed["provenance"]["derived_from"]) == {"skill:customer-count", "table:customers"}
    # Committed through the pipeline: a receipt sits beside the run.
    unit = run["workflow"]["stages"][0]["units"][0]
    assert unit.get("receipt_sidecar")


def test_a_failing_script_says_why(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=SCRIPT_MD, script="result = customers.select(pl.col('missing'))")
    _configured(monkeypatch, {})

    run = _run(ws, "customer-count", ["table:customers"])

    assert run["status"] != "completed"
    assert "script.py" in str(run.get("error"))
    assert ws.reload().files == []


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
def test_the_routes_save_list_run_and_read(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    _configured(monkeypatch, {})
    client = TestClient(create_app())
    base = f"/api/workspaces/{ws.id}"

    saved = client.put(f"{base}/skills", json={"skill_md": SCRIPT_MD, "script": SCRIPT})
    assert saved.status_code == 200, saved.text
    assert [item["name"] for item in client.get(f"{base}/skills").json()["items"]] == ["customer-count"]
    bad = client.put(f"{base}/skills", json={"skill_md": SCRIPT_MD})
    assert bad.status_code >= 400

    started = client.post(f"{base}/skills/customer-count/run", json={"inputs": ["table:customers"]})
    assert started.status_code == 200, started.text
    run = wait_run(ws, started.json()["id"], timeout=90)
    assert run["status"] == "completed", run.get("error")

    listed = client.get(f"{base}/files").json()["items"]
    # The listing holds every file now (framework 4a); the skill's is native.
    (output,) = [item for item in listed if item["mode"] == "native"]
    assert output["rows"] == 3 and "content" not in output
    read = client.get(f"{base}/files/{output['id']}").json()
    assert read["content"]["row_count"] == 3
    assert output["id"] == skill_file_id(ws.reload().files[0]["run_key"])


# --------------------------------------------------------------------------- #
# Regression tests for S1–S3 hardening
# --------------------------------------------------------------------------- #
def test_version_path_traversal_and_cross_scope_version_lookup(workspace_with_data):
    ws = workspace_with_data
    reusable = skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA, scope="reusable")
    skills.save_skill(
        ws, skill_md=CHECKLIST_MD.replace("Read the policy.", "Workspace override."), schema=CHECKLIST_SCHEMA
    )

    for bad in ("..", "../policy-checklist", "sha256:../../etc/passwd", "not-a-hash"):
        with pytest.raises(skills.SkillError, match="Invalid skill version"):
            skills.load_skill(ws, "policy-checklist", version=bad)

    # Reading an older reusable version still works even when shadowed by a workspace skill.
    pinned = skills.load_skill(ws, "policy-checklist", version=reusable["version"])
    assert pinned["scope"] == "reusable"
    assert "Read the policy." in pinned["instructions"]

    # Corrupted files raise SkillError rather than leaking raw JSONDecodeError.
    (ws.root / "Skills" / "policy-checklist" / "schema.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(skills.SkillError, match="could not be read"):
        skills.load_skill(ws, "policy-checklist")


def test_editing_a_skill_preserves_checkpoint_hardlinks(workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    cp = checkpoints.capture(ws, run_id="run-cp", stage_id="s1", capability="skills.ran")
    assert cp is not None

    skills.save_skill(
        ws, skill_md=CHECKLIST_MD.replace("Read the policy.", "Edited instructions."), schema=CHECKLIST_SCHEMA
    )
    assert "Edited instructions." in skills.load_skill(ws, "policy-checklist")["instructions"]

    checkpoints.restore(ws, cp["id"])
    assert "Read the policy." in skills.load_skill(ws, "policy-checklist")["instructions"]


def test_schema_validation_rejects_malformed_keywords_and_enforces_additional_properties():
    assert check_schema({"type": "object", "properties": "not-a-dict"})
    assert check_schema({"type": "object", "properties": {"a": {"type": "string", "minLength": "x"}}})
    assert check_schema({"type": "object", "properties": {"a": {"type": "string", "enum": 123}}})
    assert check_schema({"type": "object", "additionalProperties": 5})

    dict_ap = {
        "type": "object",
        "properties": {"known": {"type": "integer"}},
        "additionalProperties": {"type": "string"},
    }
    assert check_schema(dict_ap) == []
    assert validate_against({"known": 1, "extra": "ok"}, dict_ap) == []
    assert validate_against({"known": 1, "extra": 99}, dict_ap) == ["$.extra must be string"]

    # Boolean True must not match integer 1 in enum.
    enum_schema = {"type": "object", "properties": {"flag": {"enum": [1, 2]}}}
    assert validate_against({"flag": True}, enum_schema) == ["$.flag must be one of [1, 2]"]

    # Boolean max in YAML front matter is refused.
    with pytest.raises(skills.SkillError, match="not an integer"):
        skills.validate_definition(
            CHECKLIST_MD.replace("max: 2", "max: true"), schema=CHECKLIST_SCHEMA
        )


def test_table_free_file_never_leaks_rows_to_models(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    skills.save_skill(ws, skill_md=SCRIPT_MD, script=SCRIPT)
    _configured(monkeypatch, {})
    run = _run(ws, "customer-count", ["table:customers"])
    assert run["status"] == "completed", run.get("error")
    ws = ws.reload()
    file_id = ws.files[0]["id"]

    # get_artifact omits raw table rows while keeping schema and row_count.
    session = action_tools.ActionToolSession(ws, [])
    read = session.dispatch("get_artifact", {"ref": f"file:{file_id}"})
    assert "rows" not in read["record"]["content"]
    assert read["record"]["content"]["rows_omitted"] is True
    assert read["record"]["content"]["row_count"] == 3

    # Passing the table file as an artifact input to a single skill also strips rows.
    art_md = """---
name: summarize-file
description: Summarize an artifact.
mode: single
inputs:
  - name: source
    kind: artifact
---
Summarize the artifact.
"""
    art_schema = {"type": "object", "required": ["summary"], "properties": {"summary": {"type": "string"}}}
    skills.save_skill(ws, skill_md=art_md, schema=art_schema)
    fake = _configured(monkeypatch, {"agent:skill": {"summary": "Three rows."}})
    run2 = _run(ws, "summarize-file", [f"file:{file_id}"])
    assert run2["status"] == "completed", run2.get("error")
    # Single skill marks its task completed too.
    tasks = [task for stage in run2["plan"]["stages"] for task in stage.get("tasks") or []]
    assert tasks
    assert all(task["status"] == "completed" for task in tasks)
    prompt = _skill_calls(fake)[0]["user"]
    assert '"rows_omitted":true' in prompt
    assert '"rows":[' not in prompt


def test_multiple_inputs_of_same_kind_and_joins_work_in_skills(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    ws.add_join(
        {
            "name": "tx_customers",
            "left": "transactions",
            "right": "customers",
            "left_on": "cust_id",
            "right_on": "id",
            "how": "left",
        }
    )
    ws = ws.reload()
    multi_md = """---
name: reconcile-two
description: Compare two tables.
mode: script
inputs:
  - name: left_table
    kind: table
    max: 1
  - name: right_table
    kind: table
    max: 1
---
Count both.
"""
    multi_script = (
        "result = pl.DataFrame({'left': [transactions.height], 'right': [tx_customers.height]})"
    )
    skills.save_skill(ws, skill_md=multi_md, script=multi_script)
    _configured(monkeypatch, {})

    # Passing only one table fails naming the missing second input.
    one = _run(ws, "reconcile-two", ["table:transactions"])
    assert one["status"] != "completed"
    assert "right_table" in str(one.get("error"))

    # Passing both a table and a join (using table:<join_name> as the index lists it) succeeds.
    both = _run(ws, "reconcile-two", ["table:transactions", "table:tx_customers"])
    assert both["status"] == "completed", both.get("error")
    (filed,) = ws.reload().files
    assert filed["content"]["rows"] == [[ws.get_frame("transactions").height, ws.get_frame("tx_customers").height]]
    assert "join:tx_customers" in filed["provenance"]["derived_from"]


def test_wide_table_content_caps_within_max_json_characters(monkeypatch):
    monkeypatch.setattr(free_files, "MAX_JSON_CHARACTERS", 600)
    frame = pl.DataFrame({"a": [f"row-{i}-" + "x" * 60 for i in range(50)]})

    content = free_files.table_content(frame)

    assert len(json.dumps(content)) <= 600
    assert content["row_count"] == 50
    assert len(content["rows"]) + content["rows_withheld"] == 50
    assert content["rows_withheld"] > 0
    # And free_files.build accepts it cleanly.
    record = free_files.build(title="Wide", content=content, content_type="table")
    assert record["content"]["rows_withheld"] == content["rows_withheld"]


# --------------------------------------------------------------------------- #
# Coverage and citations
# --------------------------------------------------------------------------- #
def _long_policy(ws, pages: int = 10, characters: int = 9_000):
    """A PDF whose text is longer than the ``skills.single`` document budget."""

    pymupdf = pytest.importorskip("pymupdf")
    pdf = pymupdf.open()
    try:
        for number in range(1, pages + 1):
            page = pdf.new_page(width=595, height=842)
            sentence = f"Clause {number} requires approval before payment. "
            page.insert_textbox(
                page.rect + (20, 20, -20, -20),
                (sentence * (characters // len(sentence) + 1))[:characters],
                fontsize=3,
            )
        payload = pdf.tobytes()
    finally:
        pdf.close()
    document = documents.add_document(ws, "long-policy.pdf", payload)
    return ws.reload(), str(document["id"])


def test_coverage_helpers_name_the_pages_left_out():
    from app.agent.context.skill_coverage import document_coverage, page_ranges, supplied_page

    assert page_ranges([9, 1, 2, 3, 7, 10]) == "1-3, 7, 9-10"
    assert page_ranges([]) == ""
    assert supplied_page("document:abc:page:00012") == ("abc", 12)
    assert supplied_page("table:customers") is None
    held = [{"id": "a", "title": "A", "pages": [1, 2, 3, 4]}, {"id": "b", "title": "B", "pages": [1, 2]}]
    coverage = document_coverage(held, [("a", 1), ("a", 2)])
    assert coverage == [
        {"document_id": "a", "title": "A", "pages_held": 4, "pages_supplied": 2,
         "pages_withheld": "3-4", "complete": False},
        # A document the budget never reached is not silently dropped.
        {"document_id": "b", "title": "B", "pages_held": 2, "pages_supplied": 0,
         "pages_withheld": "1-2", "complete": False},
    ]


def test_a_document_read_in_part_says_so_and_cites_only_pages_it_was_given(
    monkeypatch, workspace_with_data
):
    ws, document_id = _long_policy(workspace_with_data)
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)

    def reply(user: str) -> dict:
        # First answer cites the last page, which the budget left out; the
        # repair cites the first.
        return _answer(document_id, 1 if "was not supplied" in user else 10)

    fake = _configured(monkeypatch, {"agent:skill": reply})

    run = _run(ws, "policy-checklist", [f"document:{document_id}"])

    assert run["status"] == "completed", run.get("error")
    first, repair = _skill_calls(fake)
    # The model was told which pages it did not get.
    assert "supplied only in part" in first["user"]
    assert "of 10 pages supplied" in first["user"]
    assert "Clause 1 requires" in first["user"]
    assert "Clause 10 requires" not in first["user"]
    # A citation to a page it was not given is repaired, not filed.
    assert f"[{document_id} p.10] cites page 10" in repair["user"]

    (filed,) = ws.reload().files
    assert filed["content"] == _answer(document_id, 1)
    assert filed["complete"] is False
    (coverage,) = filed["coverage"]
    assert coverage["pages_held"] == 10
    assert 0 < coverage["pages_supplied"] < 10
    # Contiguous: what was read is a run of pages from the start.
    assert coverage["pages_withheld"] == f"{coverage['pages_supplied'] + 1}-10"
    # The run says so too, where an auditor reads it.
    assert "were not read" in json.dumps(run.get("warnings") or [])
    # And so does what a model reading the file later is shown.
    assert free_files.model_view(filed)["complete"] is False


def test_a_citation_to_a_document_never_supplied_is_repaired(monkeypatch, workspace_with_data):
    ws, document_id = _with_policy(workspace_with_data)
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    fake = _configured(monkeypatch, {"agent:skill": _answer("someotherdoc")})

    run = _run(ws, "policy-checklist", [f"document:{document_id}"])

    calls = _skill_calls(fake)
    assert len(calls) == 2
    assert "'someotherdoc', which is not a supplied document" in calls[1]["user"]
    assert run["status"] != "completed"
    assert ws.reload().files == []
