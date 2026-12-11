"""A checklist is a register answered per instance; scoping says which of its
requirements are.

A checklist and a gap assessment are the same first stage and different
second ones:

    source (a register, or one document in any format the pipeline reads)
      → documents.requirements_registered: the register, with a column to
        answer it in
      → documents.checklist_scoped: one model turn per fixed batch of twenty
        requirements, each judged checkable against one instance (with the
        question to ask and what to inspect) or entity-wide (with why), into
        the register's Review scope column

The register keeps every requirement, the scope sits outside its material
hash, and a gap assessment never runs. The model is scripted.
"""

from __future__ import annotations

import json

import pytest

from app import documents, requirement_registers, workspaces
from app.agent.workers.checklist_scope import _checklist_scope_response_schema
from app.agent.workers.model import WorkerResponseValidationError

from conftest import wait_run
from test_document_requirement_mapping import _seed_regulation_and_targets

TAG = "agent:checklist_scope"
INSTRUCTION = (
    "A checklist for reviewing individual outsourcing arrangements, without "
    "entity-wide design-level requirements."
)
RATIONALE = "The Bank's policy states it in section 5.3 [T1] and again in annex B [T2]."


def _requirement(index: int) -> str:
    # Every third requirement is entity-wide; the rest are per arrangement.
    if index % 3 == 0:
        return f"Approve the outsourcing policy and review it annually ({index})."
    return f"Include a right-to-audit clause in the outsourcing agreement ({index})."


def _register(ws, count: int) -> dict:
    """A gap-assessed register: requirements and a coverage column, nothing
    to answer them in yet."""
    record = requirement_registers.create(
        ws,
        title="Outsourcing Circular — requirements",
        columns=[],
        items=[
            {
                "id": f"R-{index}",
                "requirement": _requirement(index),
                "actor": "FIs",
                "section": "IV. Materiality",
                "citation": f"p. {index}",
            }
            for index in range(1, count + 1)
        ],
    )
    column = requirement_registers.add_column(ws, record["id"], {
        "title": "Design coverage",
        "type": "result",
        "scale": "coverage",
        "assessment": {"kind": "gap", "target_document_ids": ["doc1"], "target_titles": ["Policy"]},
    })
    record = requirement_registers.get(ws, record["id"])
    for item in requirement_registers.items(record):
        requirement_registers.record_assessment(
            record, item["id"], column["id"],
            verdict="partly_covered", note="The policy does not set a timeline.",
            support=[], detail={"rationale": RATIONALE, "target_citations": [{"excerpt": "x" * 2_000}]},
        )
    ws.save()
    return requirement_registers.get(ws, record["id"])


def _payload(user_text: str) -> dict:
    start = user_text.index("{")
    return json.JSONDecoder().raw_decode(user_text[start:])[0]


def _decide(user_text: str) -> dict:
    decisions = []
    for item in _payload(user_text)["requirements"]:
        text = item["requirement"].lower()
        if "policy" in text and "approve" in text:
            decisions.append({
                "item_id": item["item_id"], "decision": "exclude",
                "reason": "About the entity's policy, not any one arrangement.",
            })
        else:
            decisions.append({
                "item_id": item["item_id"], "decision": "include",
                "question": f"Does this arrangement meet it? ({item['item_id']})",
                "evidence": "The signed outsourcing agreement.",
            })
    return {"items": decisions}


def _start(ws, ref: str, *, instruction: str | None = INSTRUCTION):
    from app.agent import runner

    return runner.start_command_run(
        ws,
        "auto",
        {
            "text": "Make a checklist for reviewing one arrangement at a time.",
            "requested_outcomes": ["documents.checklist_scoped"],
            "target_refs": [ref],
        },
        context={"instruction": instruction} if instruction else None,
    )


def _calls(fake) -> list[dict]:
    return [call for call in fake.calls if call["tag"] == TAG]


def _scope_cells(record: dict) -> dict[str, dict]:
    column = requirement_registers.scope_column(record)
    return {
        str(item["id"]): dict(item.get("cells") or {}).get(column["id"]) or {}
        for item in requirement_registers.items(record)
    }


@pytest.fixture
def scripted(fake_agent_llm):
    fake_agent_llm.overrides[TAG] = _decide
    return fake_agent_llm


def test_a_register_is_made_a_checklist_and_scoped_one_batch_at_a_time(scripted):
    ws = workspaces.create_workspace("Outsourcing review")
    source = _register(ws, 25)
    before = requirement_registers.material(source)

    run = wait_run(ws, _start(ws, f"requirement_register:{source['id']}")["id"])
    assert run["status"] == "completed", (run.get("error"), run.get("warnings"))
    # Stage one made it a checklist; no gap assessment was run.
    assert [stage["capability"] for stage in run["workflow"]["stages"]] == [
        "documents.requirements_registered", "documents.checklist_scoped",
    ]

    # Two turns: the first twenty requirements, then the last five — each
    # seeing the instruction, each requirement with its design verdict and gap
    # but never the rationale and citations behind them.
    calls = _calls(scripted)
    assert len(calls) == 2
    first, second = sorted(
        (_payload(call["messages"][-1]["content"]) for call in calls),
        key=lambda payload: int(payload["requirements"][0]["position"]),
    )
    assert [item["item_id"] for item in first["requirements"]] == [f"R-{i}" for i in range(1, 21)]
    assert [item["item_id"] for item in second["requirements"]] == [f"R-{i}" for i in range(21, 26)]
    assert first["auditor_instruction"] == INSTRUCTION
    assert first["requirements"][0]["design_coverage"] == [{
        "column": "Design coverage", "verdict": "partly_covered",
        "gap": "The policy does not set a timeline.",
    }]
    sent = json.dumps([call["messages"] for call in calls])
    assert RATIONALE not in sent and "x" * 200 not in sent

    record = requirement_registers.get(ws.reload(), source["id"])
    # One register: every requirement kept, answered beside its coverage and
    # scoped beside both.
    assert [item["id"] for item in requirement_registers.items(record)] == [f"R-{i}" for i in range(1, 26)]
    assert [column["title"] for column in requirement_registers.columns(record)] == [
        "Design coverage", "Response", "Review scope",
    ]
    scope = _scope_cells(record)
    assert scope["R-1"]["value"] == "per_instance" and scope["R-1"]["by"] == "model"
    assert scope["R-1"]["note"] == "Does this arrangement meet it? (R-1)"
    assert scope["R-1"]["detail"]["evidence"] == "The signed outsourcing agreement."
    assert scope["R-3"]["value"] == "entity_wide"
    assert scope["R-3"]["note"] == "About the entity's policy, not any one arrangement."
    held = requirement_registers.scope_summary(record)
    assert held["per_instance"] == 17 and held["instruction"] == INSTRUCTION
    assert [entry["item_id"] for entry in held["entity_wide"]] == [f"R-{i}" for i in range(3, 26, 3)]

    # The scope is how the register is read, not what it asserts: no state,
    # no answer, and outside the material hash — which moved only for the
    # Response column stage one added.
    assert all("state" not in cell for cell in scope.values())
    assert requirement_registers.answer_state(requirement_registers.items(record)[0]) == "partly_met"
    after = requirement_registers.material(record)
    assert after["items"] == before["items"]
    assert [column["title"] for column in after["columns"]] == ["Design coverage", "Response"]

    assert "- Requirements checked per instance: 17" in run["summary_markdown"]
    assert "- Left out: R-3, R-6, R-9" in run["summary_markdown"]

    # Asked again with nothing changed, nothing is scoped again — and a run
    # that says nothing keeps the instruction the scope was filled under.
    run = wait_run(ws, _start(ws, f"requirement_register:{source['id']}", instruction=None)["id"])
    assert run["status"] == "completed", run.get("error")
    assert len(_calls(scripted)) == 2


def test_a_reworded_requirement_is_scoped_again_and_nothing_else(scripted):
    ws = workspaces.create_workspace("Outsourcing review")
    source = _register(ws, 25)
    ref = f"requirement_register:{source['id']}"
    assert wait_run(ws, _start(ws, ref)["id"])["status"] == "completed"
    requirement_registers.update_item(
        ws.reload(), source["id"], "R-22",
        {"requirement": "Include an exit clause in the outsourcing agreement."},
    )

    assert wait_run(ws, _start(ws, ref)["id"])["status"] == "completed"
    calls = _calls(scripted)
    assert len(calls) == 3
    assert [item["item_id"] for item in _payload(calls[-1]["messages"][-1]["content"])["requirements"]] == [
        f"R-{i}" for i in range(21, 26)
    ]


def test_a_persons_scope_stands_under_a_new_instruction(scripted):
    ws = workspaces.create_workspace("Outsourcing review")
    source = _register(ws, 4)
    ref = f"requirement_register:{source['id']}"
    assert wait_run(ws, _start(ws, ref)["id"])["status"] == "completed"
    record = requirement_registers.get(ws.reload(), source["id"])
    column = requirement_registers.scope_column(record)
    # The auditor puts R-3 back on the checklist.
    requirement_registers.set_cell(
        ws.reload(), source["id"], "R-3", column["id"],
        {"value": "per_instance", "note": "Was this arrangement approved under the current policy?"},
    )

    scripted.overrides[TAG] = lambda text: {
        "items": [
            {"item_id": item["item_id"], "decision": "exclude", "reason": "Out of scope now."}
            for item in _payload(text)["requirements"]
        ]
    }
    run = wait_run(ws, _start(ws, ref, instruction="Only IT outsourcing.")["id"])
    assert run["status"] == "completed", run.get("error")
    record = requirement_registers.get(ws.reload(), source["id"])
    scope = _scope_cells(record)
    assert scope["R-3"]["value"] == "per_instance" and scope["R-3"]["by"] == "auditor"
    assert {scope[item]["value"] for item in ("R-1", "R-2", "R-4")} == {"entity_wide"}
    assert requirement_registers.scope_summary(record)["instruction"] == "Only IT outsourcing."


def test_a_document_is_made_a_register_then_scoped(scripted):
    ws, reg, _pol, _sop = _seed_regulation_and_targets()

    run = wait_run(ws, _start(ws, f"document:{reg['id']}")["id"])
    assert run["status"] == "completed", (run.get("error"), run.get("warnings"))

    record = requirement_registers.document_register(ws.reload(), reg["id"])
    assert record is not None
    # The document's extracted requirements, answered in a Response column
    # and scoped beside it; never a coverage column.
    assert [column["title"] for column in requirement_registers.columns(record)] == [
        "Response", "Review scope",
    ]
    scope = _scope_cells(record)
    assert [cell["value"] for cell in scope.values()] == ["entity_wide", "per_instance", "per_instance"]
    assert len(_calls(scripted)) == 1


def test_a_register_with_nothing_in_it_is_said_so(scripted):
    ws = workspaces.create_workspace("Outsourcing review")
    empty = requirement_registers.create(ws, title="Empty", columns=[], items=[])

    run = wait_run(ws, _start(ws, f"requirement_register:{empty['id']}")["id"])
    assert "holds no requirements to scope" in run["summary_markdown"]
    assert _calls(scripted) == []


def test_every_supplied_requirement_is_decided_exactly_once():
    from types import SimpleNamespace

    from app.agent.workers.checklist_scope import validate_checklist_scope_proposal

    request = SimpleNamespace(context=SimpleNamespace(items=[
        SimpleNamespace(source_id="requirements", content={"item_id": "R-1"}),
        SimpleNamespace(source_id="requirements", content={"item_id": "R-2"}),
    ]))
    shaped = _checklist_scope_response_schema(json.dumps({"items": [
        {"item_id": "R-1", "decision": "include", "question": "Q?", "evidence": "E"},
        {"item_id": "R-9", "decision": "exclude", "reason": "Entity-wide."},
    ]}))
    with pytest.raises(WorkerResponseValidationError) as raised:
        validate_checklist_scope_proposal(shaped, request)
    assert "R-9" in str(raised.value) and "no decision for: R-2" in str(raised.value)

    with pytest.raises(WorkerResponseValidationError, match="needs its question"):
        _checklist_scope_response_schema({"items": [{"item_id": "R-1", "decision": "include"}]})


def test_a_batch_always_fits_its_context_budget():
    from app.agent.context.presets import PRESETS

    spec = PRESETS.get("documents.checklist_scope").spec
    (requirements,) = [source for source in spec.sources if source.id == "requirements"]
    assert requirements.budget.max_items == requirement_registers.SCOPE_BATCH_SIZE


def test_an_html_page_is_read_as_a_document_with_its_headings():
    ws = workspaces.create_workspace("Outsourcing review")
    page = (
        b"<html><head><title>x</title><style>p{}</style></head><body><nav>Home</nav>"
        b"<h1>Outsourcing framework</h1><p>Banks <b>shall</b> obtain board approval.</p>"
        b"<h2>Contracts</h2><ul><li>Right to audit</li><li>Exit plan</li></ul>"
        b"<table><tr><th>Item</th><th>Limit</th></tr><tr><td>Cloud</td><td>5%</td></tr></table>"
        b"<script>track()</script></body></html>"
    )
    document = documents.add_document(ws, "circular.html", page, category="regulation")

    extracted = documents.extract_document(ws, document["id"])

    text = extracted["pages"][0]["text"]
    assert text.startswith("# Outsourcing framework\n\nBanks shall obtain board approval.")
    assert "## Contracts" in text and "- Right to audit" in text
    assert "| Item | Limit |\n| --- | --- |\n| Cloud | 5% |" in text
    assert "Home" not in text and "track()" not in text and "p{}" not in text
