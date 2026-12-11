"""Step 4 gate: the agent engine is a durable, budgeted, gated tool loop.

The loop steers; the registry gates. Every test here is about one half of that:
that the loop can decide and carry work out through ordinary child runs, and
that what it may decide is bounded by code rather than by its prompt.
"""

from __future__ import annotations

import json

import pytest

from app import assistant, assistant_chats, llm, workspaces
from app.agent import agent_loop, ledger, loop_tools, routing, runner, store
from app.workspaces import WorkspaceError
from conftest import FakeAgentLLM, stamp_planning_cycle, wait_run


APM_OUTCOME = "planning.apm_ready"


class LoopScript:
    """A scripted sequence of ``agent:loop`` turns, one per call."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls = 0
        self.conversations: list[list[dict]] = []

    def __call__(self, _user: str) -> dict:
        index = min(self.calls, len(self.turns) - 1)
        self.calls += 1
        turn = self.turns[index]
        return turn(self) if callable(turn) else turn


def tool_turn(name: str, args: dict, call_id: str = "call_1") -> dict:
    return {
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def finish_turn(summary: str, **extra) -> dict:
    return tool_turn("finish", {"summary": summary, **extra}, call_id="call_finish")


#: A memorandum that passes the template gate, for tests whose subject is the
#: loop rather than the planning worker.
COMPLETE_APM = (
    "# Audit Planning Memorandum\n\n## Engagement\n\nEntity and scope.\n\n"
    "## Introduction and background\n\nPayments background.\n\n"
    "## Process flow and understanding\n\nRequisition through payment.\n\n"
    "## Prior audit findings\n\nNo information available.\n\n"
    "## Data analytics performed\n\nNo data analysis has been performed.\n\n"
    "## Fraud risk and management override\n\nManagement override is presumed.\n\n"
    "## Key risks and planned response\n\nTest approval compliance.\n\n"
    "## Planning assumptions and matters reported\n- Policy currency is assumed."
)
APM_DRAFT = {"apm_markdown": COMPLETE_APM}


def configured(monkeypatch, script, extra: dict | None = None) -> FakeAgentLLM:
    fake = FakeAgentLLM({"agent:loop": script, "agent:apm": APM_DRAFT, **(extra or {})})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "backend": "fake", "model": "fake"},
    )
    return fake


def start_loop(ws, text="Get the planning memorandum in order.", context=None) -> dict:
    return runner.start_command_run(
        ws,
        "auto",
        {"source": store.LOOP_COMMAND_SOURCE, "text": text},
        context=context,
    )


def start_loop_with_limits(ws, limits: dict, text="Do the planning work.") -> dict:
    """Start a loop whose budgets are set before its thread reads them.

    Editing ``run.json`` after ``start_command_run`` races the worker, which
    holds the record in memory and saves over it on its first transition.
    """

    run = store.new_command_run(
        ws,
        "auto",
        {"source": store.LOOP_COMMAND_SOURCE, "text": text},
        limits=limits,
    )
    routing.resolve_route(ws, run)
    return runner.resume_run(ws, run["id"])


def loop_calls(fake: FakeAgentLLM) -> list[dict]:
    return [call for call in fake.calls if call["tag"] == "agent:loop"]


# --------------------------------------------------------------------------- #
# The engine
# --------------------------------------------------------------------------- #
def test_a_loop_command_routes_to_the_agent_engine_before_any_phrase_match():
    ws = workspaces.create_workspace("Loop routing")
    # The text is a registered workflow phrase. Source wins: the coordinator
    # already decided this one needs the loop.
    run = store.new_command_run(
        ws, "auto", {"source": "loop", "text": "Draft the APM"}
    )

    assert routing.resolve_route(ws, run) == store.AGENT_ENGINE
    persisted = store.load_run(ws, run["id"])
    assert persisted["engine"] == store.AGENT_ENGINE
    assert persisted["route"]["decided_by"] == "loop_source"
    assert persisted["route"]["requested_outcomes"] == []
    # Since step 7 a sentence is the loop's whatever its source; what still
    # routes deterministically to the workflow engine is a command that names
    # its outcomes, which is what the chat's own phrase table supplies.
    assert routing.classify_command(
        {"source": "tab_button", "text": "Draft the APM", "requested_outcomes": [APM_OUTCOME]}
    )["engine"] == store.WORKFLOW_ENGINE


def test_a_loop_run_carries_its_own_budgets():
    ws = workspaces.create_workspace("Loop budgets")
    run = store.new_command_run(ws, "auto", {"source": "loop", "text": "Do a thing"})

    assert run["limits"]["max_loop_turns"] == 24
    assert run["limits"]["max_child_runs"] == 6
    assert run["limits"]["max_tool_calls"] == 60
    assert run["limits"]["max_auditor_questions"] == 3


# --------------------------------------------------------------------------- #
# Answering, planning, running
# --------------------------------------------------------------------------- #
def test_a_loop_that_answers_without_tools_completes_with_one_message(
    monkeypatch, workspace_with_data
):
    script = LoopScript({"content": "Nothing needed doing: the APM is current."})
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"])

    assert run["status"] == "completed"
    assert not run["children"]
    agent_messages = [item for item in run["messages"] if item["role"] == "agent"]
    assert len(agent_messages) == 1
    assert "current" in agent_messages[0]["content"]


def test_plan_then_run_produces_one_child_run_and_a_closing_summary(
    monkeypatch, workspace_with_data
):
    script = LoopScript(
        tool_turn("plan_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}, "call_2"),
        finish_turn("The planning memorandum is drafted."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed"
    assert len(run["children"]) == 1
    child = store.load_run(workspace_with_data, run["children"][0])
    assert child["engine"] == store.WORKFLOW_ENGINE
    assert child["parent_run_id"] == run["id"]
    assert child["status"] == "completed"
    assert child["workflow"]["requested_outcomes"] == [APM_OUTCOME]
    # The model's prose, then the ledger's own account of what committed.
    closing = run["messages"][-1]["content"]
    assert closing.startswith("The planning memorandum is drafted.")
    assert "What the runs actually did:" in closing
    assert "1 item committed" in closing
    assert APM_OUTCOME in {
        item["capability"] for item in run["committed_account"][0]["committed"]
    }
    assert workspace_with_data.reload().planning.get("apm_markdown")


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("run_outcomes", {"requested_outcomes": [APM_OUTCOME], "plan_only": True}),
        # The retired name still answers, for a conversation that predates it.
        ("plan_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
    ],
)
def test_a_plan_reads_without_starting_anything(monkeypatch, workspace_with_data, tool, args):
    script = LoopScript(
        tool_turn(tool, args),
        finish_turn("Here is what that would involve."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed"
    assert run["children"] == []
    # The plan reached the model as a tool result, with the stages it would run.
    conversation = agent_loop.ConversationStore(
        workspace_with_data, run["id"]
    ).load()["messages"]
    plan = json.loads(
        next(item for item in conversation if item["role"] == "tool")["content"]
    )
    assert plan["definition"] == "audit_workflow_v3"
    assert [stage["capability"] for stage in plan["stages"]]
    assert plan["estimated_model_turns"] >= 1


# --------------------------------------------------------------------------- #
# Guards that are not prompt-only
# --------------------------------------------------------------------------- #
def test_whole_workspace_force_is_refused_without_the_auditors_own_words(
    monkeypatch, workspace_with_data
):
    script = LoopScript(
        tool_turn(
            "run_outcomes",
            {
                "requested_outcomes": [APM_OUTCOME],
                "target_refs": ["workspace:current"],
                "generation_mode": "force",
            },
        ),
        finish_turn("I did not redo everything; say the word if you want that."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["children"] == []
    conversation = agent_loop.ConversationStore(workspace_with_data, run["id"]).load()["messages"]
    refusal = json.loads(
        next(item for item in conversation if item["role"] == "tool")["content"]
    )
    assert "whole workspace" in refusal["error"]


def test_confirmed_force_is_allowed_through(monkeypatch, workspace_with_data):
    script = LoopScript(
        tool_turn(
            "run_outcomes",
            {
                "requested_outcomes": [APM_OUTCOME],
                "target_refs": ["workspace:current"],
                "generation_mode": "force",
            },
        ),
        finish_turn("Redrafted from scratch, as you asked."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data, context={"force_confirmed": True})
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert len(run["children"]) == 1
    child = store.load_run(workspace_with_data, run["children"][0])
    assert child["workflow"]["generation_mode"] == "force"


def test_the_child_budget_stops_a_loop_that_keeps_starting_runs(
    monkeypatch, workspace_with_data
):
    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}, "call_1"),
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}, "call_2"),
        finish_turn("One run was as far as this request goes."),
    )
    configured(monkeypatch, script)

    started = start_loop_with_limits(
        workspace_with_data, {"max_child_runs": 1}, "Draft and redraft the APM"
    )
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert len(run["children"]) == 1
    conversation = agent_loop.ConversationStore(workspace_with_data, run["id"]).load()["messages"]
    results = [json.loads(item["content"]) for item in conversation if item["role"] == "tool"]
    assert any("limit" in str(item.get("error") or "") for item in results)


def test_a_loop_that_only_reads_is_made_to_decide_and_then_stopped(
    monkeypatch, workspace_with_data
):
    """The second live run's failure: reading forever, committing nothing.

    Reading always looks like progress and never commits, so a request no
    registered outcome can carry out never ends on its own. One nudge, then a
    stop — long before the turn budget spends twenty-four turns learning
    nothing.
    """

    script = LoopScript(tool_turn("get_audit_progress", {}))
    configured(monkeypatch, script)

    started = start_loop_with_limits(workspace_with_data, {"max_read_turns": 2})
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed_with_open_items"
    assert run["children"] == []
    assert "without finding work I could carry out" in run["messages"][-1]["content"]
    # Two reads, a nudge, two more, and it stops — not the 24-turn budget.
    assert run["usage"]["llm_turns"] == 4
    conversation = agent_loop.ConversationStore(workspace_with_data, run["id"]).load()[
        "messages"
    ]
    assert any(
        "turns that only read" in str(item.get("content"))
        for item in conversation
        if item["role"] == "user"
    )


def test_a_turn_that_acts_clears_the_read_counter(monkeypatch, workspace_with_data):
    script = LoopScript(
        tool_turn("get_audit_progress", {}),
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}, "call_2"),
        tool_turn("get_audit_progress", {}, "call_3"),
        finish_turn("Drafted it."),
    )
    configured(monkeypatch, script)

    started = start_loop_with_limits(workspace_with_data, {"max_read_turns": 2})
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed"
    assert len(run["children"]) == 1


def test_the_turn_budget_ends_the_request_with_open_items(
    monkeypatch, workspace_with_data
):
    # A loop that only ever reads never calls finish.
    script = LoopScript(tool_turn("get_audit_progress", {}))
    configured(monkeypatch, script)

    started = start_loop_with_limits(workspace_with_data, {"max_loop_turns": 2})
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed_with_open_items"
    assert "as far as one request goes" in run["messages"][-1]["content"]
    assert run["children"] == []


def test_an_action_its_gating_refuses_does_not_block_later_actions(
    monkeypatch, workspace_with_data
):
    """One refused proposal settles as failed and leaves the ledger usable.

    It used to stay ``proposed``; the pump resolves the first proposed action
    on every call, so each later action re-raised the first one's error.
    """

    table = workspace_with_data.table_names()[0]
    column = workspace_with_data.get_frame(table).columns[0]
    script = LoopScript(
        tool_turn(
            "create_validation_rules",
            {"args": {
                "title": "Missing code",
                "table": table,
                "rules": [{"check": "expression", "column": column, "params": {}}],
            }},
        ),
        tool_turn(
            "run_analytics",
            {"args": {"table": table, "test": "completeness", "params": {"columns": [column]}}},
            "call_2",
        ),
        finish_turn("Checked completeness."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data, text="Check completeness.")
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    refused, analytic = run["actions"]
    assert refused["status"] == "failed"
    assert "Expression needs Polars code" in refused["error"]
    assert analytic["status"] == "succeeded"
    results = [
        json.loads(item["content"])
        for item in agent_loop.ConversationStore(workspace_with_data, run["id"]).load()["messages"]
        if item["role"] == "tool"
    ]
    assert "Expression needs Polars code" not in json.dumps(results[1])


def test_an_action_whose_target_does_not_exist_fails_back_to_the_loop(
    monkeypatch, workspace_with_data
):
    """The loop chose the target, so the loop hears it does not exist.

    It used to open a contextless "Which artifact should this action affect?"
    question to the auditor from inside the tool call, and the run waited on it.
    """

    script = LoopScript(
        tool_turn(
            "run_action",
            {
                "action_type": "edit_finding",
                "target": {"kind": "finding", "id": "F-NOSUCH"},
                "args": {"changes": {"severity": "low"}},
            },
        ),
        finish_turn("That finding does not exist."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data, text="Lower F-NOSUCH to low.")
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed"
    assert not [item for item in run.get("interactions") or [] if item["status"] == "pending"]
    (action,) = run["actions"]
    assert action["status"] == "failed"
    assert "No current finding is 'F-NOSUCH'" in action["error"]
    result = json.loads(
        next(
            item for item in agent_loop.ConversationStore(
                workspace_with_data, run["id"]
            ).load()["messages"]
            if item["role"] == "tool"
        )["content"]
    )
    assert result["status"] == "failed"
    assert "list_artifacts" in result["error"]


def test_a_revision_is_planned_with_the_instruction_it_will_run_with(
    monkeypatch, workspace_with_data
):
    """Previewed without its instruction, every revision read as blocked."""

    ws, _document_id = _assessed_workspace(workspace_with_data)
    row = f"rcm:{ws.rcm[0]['id']}"
    script = LoopScript(
        tool_turn(
            "plan_outcomes",
            {"requested_outcomes": ["planning.rcm_revised"], "target_refs": [row]},
        ),
        tool_turn(
            "plan_outcomes",
            {
                "requested_outcomes": ["planning.rcm_revised"],
                "target_refs": [row],
                "instruction": "Rate this risk medium.",
            },
            "call_2",
        ),
        finish_turn("Planned."),
    )
    configured(monkeypatch, script)

    started = start_loop(ws, text="Rate the duplicate payments risk medium.")
    run = wait_run(ws, started["id"], timeout=60)

    plans = [
        json.loads(item["content"])
        for item in agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
        if item["role"] == "tool" and item["content"].startswith('{"definition"')
    ]
    without, with_instruction = plans
    assert [entry["capability"] for entry in without["blocked"]] == ["planning.rcm_revised"]
    assert not with_instruction["blocked"]
    assert run["children"] == []

def test_a_retry_of_a_failed_action_is_not_a_duplicate_intent(workspace_with_data):
    ws = workspace_with_data
    run = store.new_command_run(ws, "auto", {"source": "loop", "text": "Do work"})
    table = ws.table_names()[0]
    proposal = {"type": "run_analytics", "args": {"table": table, "test": "completeness"}}
    first = ledger.append_actions(run, [proposal])[0]
    first["status"] = "failed"

    retried = ledger.append_actions(run, [proposal])

    assert len(retried) == 1 and len(run["actions"]) == 2
    with pytest.raises(WorkspaceError, match="duplicate action intent"):
        ledger.append_actions(run, [proposal])


def test_a_finish_with_an_unfinished_child_is_refused(workspace_with_data, monkeypatch):
    """The guard, unit-tested: ``finish`` reads the children's real statuses."""

    ws = workspace_with_data
    parent = store.new_command_run(ws, "auto", {"source": "loop", "text": "Do work"})
    child = store.new_command_run(ws, "auto", {"source": "follow_up", "text": "Some work"})
    child["status"] = "executing"
    store.save_run(ws, child)
    parent["children"] = [child["id"]]
    store.save_run(ws, parent)

    class _Loop:
        def __init__(self):
            self.ws = ws
            self.run = parent
            self.finished = None

        def save(self):
            store.save_run(ws, parent)

        def request_finish(self, summary, suggestions):
            self.finished = summary

    tools = loop_tools.LoopTools(_Loop())
    with pytest.raises(loop_tools.ToolError):
        tools.finish({"summary": "All done."})


def test_a_unit_is_only_rerun_once_per_request(workspace_with_data):
    ws = workspace_with_data
    parent = store.new_command_run(ws, "auto", {"source": "loop", "text": "Fix it"})
    child = store.new_command_run(ws, "auto", {"source": "follow_up", "text": "Draft"})
    child["workflow"] = {
        "requested_outcomes": [APM_OUTCOME],
        "target_refs": ["workspace:current"],
        "stages": [
            {
                "capability": APM_OUTCOME,
                "title": "Planning memorandum",
                "units": [
                    {
                        "id": "apm:1",
                        "status": "failed",
                        "parent_refs": ["planning:current"],
                        "error": "narrative section 'Condition' is empty",
                    }
                ],
            }
        ],
    }
    child["status"] = "completed_with_failures"
    store.save_run(ws, child)
    parent["children"] = [child["id"]]
    parent["repairs"] = [{"unit_id": "apm:1", "from_run_id": child["id"]}]
    store.save_run(ws, parent)

    class _Loop:
        ws = workspace_with_data
        run = parent

        def save(self):
            store.save_run(workspace_with_data, parent)

    tools = loop_tools.LoopTools(_Loop())
    with pytest.raises(loop_tools.ToolError) as error:
        tools.rerun_units({"run_id": child["id"], "unit_ids": ["apm:1"]})
    assert "already been run again once" in str(error.value)


def test_an_outcome_set_no_workflow_owns_starts_nothing(monkeypatch, workspace_with_data):
    """A refusal is a tool result, and leaves no half-created run behind."""

    script = LoopScript(
        # Both are registered outcomes, but of two different workflows.
        tool_turn(
            "run_outcomes",
            {
                "requested_outcomes": [
                    "analysis.definitions_ready",
                    "doc_tests.dispositioned",
                ]
            },
        ),
        finish_turn("Those two do not belong to one workflow."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["children"] == []
    conversation = agent_loop.ConversationStore(workspace_with_data, run["id"]).load()[
        "messages"
    ]
    refusal = json.loads(
        next(item for item in conversation if item["role"] == "tool")["content"]
    )
    assert "one registered workflow" in refusal["error"]


def test_reading_a_run_is_open_and_changing_one_is_not(workspace_with_data):
    """Review is a read; rerunning someone else's units needs that read first."""

    ws = workspace_with_data
    parent = store.new_command_run(ws, "auto", {"source": "loop", "text": "Look"})
    other = store.new_command_run(ws, "auto", {"source": "chat", "text": "Elsewhere"})
    other["workflow"] = {
        "requested_outcomes": [APM_OUTCOME],
        "target_refs": ["workspace:current"],
        "stages": [
            {
                "capability": APM_OUTCOME,
                "title": "Planning memorandum",
                "units": [
                    {"id": "apm:1", "status": "failed", "parent_refs": ["planning:current"]}
                ],
            }
        ],
    }
    other["status"] = "completed_with_failures"
    store.save_run(ws, other)

    class _Loop:
        pass

    loop = _Loop()
    loop.ws = ws
    loop.run = parent
    loop.save = lambda: store.save_run(ws, parent)
    tools = loop_tools.LoopTools(loop)

    # A run this request never started cannot be reran...
    with pytest.raises(loop_tools.ToolError):
        tools.rerun_units({"run_id": other["id"], "unit_ids": ["apm:1"]})
    # ...until it has been read, which is what "review run X" asks for.
    report = tools.inspect_run({"run_id": other["id"]})
    assert report["status"] == "completed_with_failures"
    assert store.load_run(ws, other["id"])["reviewed_by_run_id"] == parent["id"]
    # A run that does not exist is a tool error, not a crash.
    with pytest.raises(loop_tools.ToolError):
        tools.inspect_run({"run_id": "20260101-000000-nope00"})


# --------------------------------------------------------------------------- #
# The closing message is the ledger's, not the model's
# --------------------------------------------------------------------------- #
def test_a_stage_that_did_nothing_is_named_as_having_done_nothing():
    """The live-run failure, as a unit: a zero-unit stage reports success.

    `doc_tests.definitions_ready` under force expanded no units — the
    capability only defines tests it considers unusable — so the redraft never
    happened, while every status projection said the stage succeeded. The
    account is the one place that says so.
    """

    child = {
        "id": "run-1",
        "workflow": {
            "stages": [
                {
                    "capability": "doc_tests.definitions_ready",
                    "title": "Document test definitions",
                    "status": "succeeded",
                    "units": [],
                    "readiness_before": {"state": "satisfied"},
                },
                {
                    "capability": "doc_tests.executed",
                    "title": "Document test execution",
                    "status": "succeeded",
                    "units": [
                        {"id": "u1", "status": "succeeded", "result_refs": ["doctest:DT-1"]},
                        {"id": "u2", "status": "succeeded", "result_refs": ["doctest:DT-1"]},
                    ],
                },
            ]
        },
    }

    account = loop_tools.run_account(child)

    assert [item["capability"] for item in account["nothing_to_do"]] == [
        "doc_tests.definitions_ready"
    ]
    assert account["committed"] == [
        {
            "capability": "doc_tests.executed",
            "title": "Document test execution",
            "status": "succeeded",
            "units": 2,
            "of": 2,
            "skipped": 0,
            "refs": ["doctest:DT-1"],
            "more_refs": 0,
        }
    ]
    lines = loop_tools.account_sentences([account])
    assert "Document test execution: 2 items committed (doctest:DT-1)." in lines
    assert (
        "Document test definitions: nothing to do, so nothing changed." in lines
    )


def test_the_closing_message_contradicts_a_summary_that_overclaims(
    monkeypatch, workspace_with_data
):
    """A summary the runs do not support is published beside what they did."""

    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        finish_turn("I rewrote every test in the engagement from scratch."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    closing = run["messages"][-1]["content"]
    assert closing.startswith("I rewrote every test in the engagement from scratch.")
    # The claim stands as the model's, and the record's own account stands
    # beside it naming the one capability that actually committed.
    assert "What the runs actually did:" in closing
    assert "test" not in closing.split("What the runs actually did:")[1].lower()
    assert "Audit planning memorandum" in closing or "planning" in closing.lower()


# --------------------------------------------------------------------------- #
# "I uploaded a document, revise as appropriate" (step 9)
# --------------------------------------------------------------------------- #
NO_CHANGE = {
    "impact": "none",
    "summary": "The policy restates the threshold the memorandum already assumes.",
    "apm_changes": [],
    "rcm_changes": [],
}


def _assessed_workspace(ws):
    """A settled plan — memorandum, cycle, matrix row — and a new document.

    The cycle is part of what "settled" means now. ``planning.change_assessed``
    declares the memorandum and the matrix as dependencies, so a request for an
    assessment carries their closure: an engagement whose cycle had never been
    designed would have one designed, and the matrix redrawn from it, before
    anything was assessed. That is the right answer for a half-planned
    engagement and the wrong fixture for a question about assessment.
    """

    from app import documents

    ws.update_planning(
        {
            "context": {"objective": "Assess payments", "scope": "Accounts payable"},
            "apm_markdown": COMPLETE_APM,
        }
    )
    ws.add_rcm(
        {
            "process": "Accounts payable",
            "risk": "Duplicate payments",
            "control": "Invoice duplicate check",
            "risk_rating": "high",
        }
    )
    stamp_planning_cycle(ws)
    document = documents.add_document(
        ws, "policy.txt", b"Approvals above 50,000 require two signatures."
    )
    return ws.reload(), str(document["id"])


def test_assess_change_answers_without_revising_anything(
    monkeypatch, workspace_with_data
):
    """Impact "none" is a complete answer, and nothing is rewritten to prove it."""

    ws, document_id = _assessed_workspace(workspace_with_data)
    script = LoopScript(
        tool_turn("assess_change", {"document_ids": [document_id]}),
        finish_turn("Nothing needed changing."),
    )
    configured(monkeypatch, script, {"agent:delta_review": NO_CHANGE})

    started = start_loop(ws, f"I uploaded {document_id}; revise the plan as appropriate.")
    run = wait_run(ws, started["id"], timeout=90)

    assert run["status"] == "completed"
    assert len(run["children"]) == 1
    conversation = agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
    result = json.loads(
        next(item for item in conversation if item["role"] == "tool")["content"]
    )
    assert result["assessment"]["impact"] == "none"
    assert result["revise_next"] == []
    # The memorandum is untouched: the assessment is a judgment, not a rewrite.
    assert ws.reload().planning["apm_markdown"] == COMPLETE_APM


def test_assess_change_names_the_revisions_to_run_and_their_order(
    monkeypatch, workspace_with_data
):
    ws, document_id = _assessed_workspace(workspace_with_data)
    row_id = str(ws.rcm[0]["id"])
    assessment = {
        "impact": "both",
        "summary": "The policy raises the approval threshold.",
        "apm_changes": [
            {
                "section": "Key risks and planned response",
                "change": "State the new threshold.",
                "reason": "The policy changed.",
                "citation": document_id,
            }
        ],
        "rcm_changes": [
            {
                "rcm_id": row_id,
                "change": "revise",
                "summary": "Reflect the two-signature rule.",
                "reason": "The policy changed.",
            }
        ],
    }
    script = LoopScript(
        tool_turn("assess_change", {"document_ids": [document_id]}),
        finish_turn("Both need revising; say the word."),
    )
    configured(monkeypatch, script, {"agent:delta_review": assessment})

    started = start_loop(ws, f"What does {document_id} change?")
    run = wait_run(ws, started["id"], timeout=90)

    conversation = agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
    result = json.loads(
        next(item for item in conversation if item["role"] == "tool")["content"]
    )
    # The matrix reads the memorandum, so a plan that revises both revises them
    # in that order — through the revisions, which apply the assessment by its
    # basis rather than redrafting either artifact from scratch.
    assert result["revise_next"] == ["planning.apm_revised", "planning.rcm_revised"]
    assert result["basis_sha1"]
    # And the exact calls that apply it, so the basis cannot be left behind.
    assert result["apply_with"] == [
        {"requested_outcomes": ["planning.apm_revised"], "from_assessment": result["basis_sha1"]},
        {"requested_outcomes": ["planning.rcm_revised"], "from_assessment": result["basis_sha1"]},
    ]
    assert result["assessment"]["rcm_changes"][0]["rcm_id"] == row_id
    # Still nothing rewritten: naming the revisions is not making them.
    assert ws.reload().planning["apm_markdown"] == COMPLETE_APM


def test_the_same_question_is_answered_from_disk_the_second_time(
    monkeypatch, workspace_with_data
):
    """Readiness is honest: the assessment is keyed by what it was made against."""

    from app import planning_delta

    ws, document_id = _assessed_workspace(workspace_with_data)
    script = LoopScript(
        tool_turn("assess_change", {"document_ids": [document_id]}),
        tool_turn("assess_change", {"document_ids": [document_id]}, "call_2"),
        finish_turn("Asked and answered."),
    )
    fake = configured(monkeypatch, script, {"agent:delta_review": NO_CHANGE})

    started = start_loop(ws, f"Assess {document_id}")
    run = wait_run(ws, started["id"], timeout=90)

    assert run["status"] == "completed"
    # Two child runs, one model turn: the second found the answer on file.
    assert len(run["children"]) == 2
    assert [call["tag"] for call in fake.calls].count("agent:delta_review") == 1
    stored = planning_delta.load(
        ws.reload(), planning_delta.basis_sha1(ws.reload(), [document_id])
    )
    assert stored["impact"] == "none"
    assert stored["document_ids"] == [document_id]


def test_an_assessment_is_offered_for_a_document_the_plan_never_saw(
    workspace_with_data,
):
    ws, document_id = _assessed_workspace(workspace_with_data)
    chat = assistant_chats.create_chat(ws)

    labels = [item["label"] for item in assistant_chats.get_chat(ws, chat["id"])["suggestions"]]

    assert any(label.startswith("Assess what") for label in labels)


# --------------------------------------------------------------------------- #
# Failure is an observation
# --------------------------------------------------------------------------- #
def test_a_failed_unit_is_reported_with_its_validator_errors_and_rerun_once(
    monkeypatch, workspace_with_data
):
    """The evidence's own failure class, end to end.

    The APM worker is scripted to answer with something the executor refuses,
    then — once the loop has read the rejection and said what to fix — with
    something usable. The loop's second child is an ordinary linked retry
    carrying the instruction as declared context.
    """

    ws = workspace_with_data
    attempts = {"count": 0}

    def apm(_user: str) -> dict:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            # A memorandum missing its template sections: refused after the
            # model turn, by the validator, exactly as in the evidence.
            return {"apm_markdown": "# Audit Planning Memorandum\n\nScope."}
        return {"apm_markdown": COMPLETE_APM}

    inspected: dict = {}

    def after_run(script: LoopScript) -> dict:
        return tool_turn(
            "inspect_run",
            {"run_id": script.last_child},
            "call_inspect",
        )

    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        after_run,
        lambda script: tool_turn(
            "rerun_units",
            {
                "run_id": script.last_child,
                "unit_ids": script.failed_units,
                "instruction": "Every template section must contain text.",
            },
            "call_rerun",
        ),
        finish_turn("Redrafted the memorandum after the first attempt was rejected."),
    )

    # The script needs to read the loop's own tool results to name the run and
    # the units, the same way the model does.
    def read_back(fake: FakeAgentLLM) -> None:
        for call in loop_calls(fake):
            for message in call["messages"]:
                if message.get("role") != "tool":
                    continue
                payload = json.loads(message["content"])
                if isinstance(payload, dict) and payload.get("run_id"):
                    script.last_child = payload["run_id"]
                    units = payload.get("unsettled_units") or []
                    if units:
                        script.failed_units = [unit["unit_id"] for unit in units]
                        inspected.update(units[0])

    class _Fake(FakeAgentLLM):
        def __call__(self, messages, **kwargs):
            read_back(self)
            return super().__call__(messages, **kwargs)

    fake = _Fake({"agent:loop": script, "agent:apm": apm})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "backend": "fake", "model": "fake"},
    )
    script.last_child = ""
    script.failed_units = []

    started = start_loop(ws, "The memorandum came back empty; sort it out.")
    run = wait_run(ws, started["id"], timeout=90)

    assert len(run["children"]) == 2
    first, second = (store.load_run(ws, run_id) for run_id in run["children"])
    assert first["status"] in {"failed", "completed_with_failures"}
    # The loop saw the validator's own words, not just "a unit failed".
    assert inspected.get("validation_errors") or inspected.get("error")
    # The rerun is a linked retry carrying the instruction as declared context.
    assert second["context"]["instruction"] == "Every template section must contain text."
    assert second["parent_run_id"] == run["id"]
    assert run["repairs"] and run["repairs"][0]["unit_id"] in script.failed_units


# --------------------------------------------------------------------------- #
# Steering
# --------------------------------------------------------------------------- #
def test_steering_a_live_loop_reaches_its_next_turn(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    delivered: list[str] = []

    def first(script: LoopScript) -> dict:
        # Steer while this turn is being decided; the loop reads it next turn.
        runner.steer(ws, script.run_id, "Skip the second row.")
        return tool_turn("get_audit_progress", {})

    def second(script: LoopScript) -> dict:
        return finish_turn("Noted.")

    script = LoopScript(first, second)

    class _Fake(FakeAgentLLM):
        def __call__(self, messages, **kwargs):
            if str(messages[0]["content"]).startswith("[agent:loop]"):
                delivered.append(
                    " | ".join(
                        str(item.get("content") or "")
                        for item in messages
                        if item.get("role") == "user"
                    )
                )
            return super().__call__(messages, **kwargs)

    fake = _Fake({"agent:loop": script})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )

    started = start_loop(ws)
    script.run_id = started["id"]
    run = wait_run(ws, started["id"], timeout=60)

    assert run["status"] == "completed"
    assert "Skip the second row." not in delivered[0]
    assert "Skip the second row." in delivered[-1]


def test_steer_delivers_to_the_loop_rather_than_queueing_a_command(
    monkeypatch, workspace_with_data
):
    """A live loop takes a message as steering; a workflow run queues it."""

    ws = workspace_with_data
    held = {"release": False}

    def waiting(script: LoopScript) -> dict:
        if script.calls == 1:
            while not held["release"]:
                pass
        return finish_turn("Done.")

    script = LoopScript(waiting)
    configured(monkeypatch, script)
    started = start_loop(ws)
    handle = None
    while handle is None:
        handle = runner.get_handle(started["id"])
    response = runner.steer(ws, started["id"], "Also check the treasury row.")
    held["release"] = True
    run = wait_run(ws, started["id"], timeout=60)

    assert response["handled"] == "steering"
    assert store.load_run(ws, started["id"])["pending_commands"] == []
    assert any(
        item["role"] == "user" and "treasury" in item["content"]
        for item in run["messages"]
    )


def test_cancelling_during_a_child_stops_both_and_keeps_committed_work(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        finish_turn("Never reached."),
    )
    state: dict = {}

    def apm(_user: str) -> dict:
        # Cancel while the child's own worker turn is in flight: the loop and
        # the child share one cancel event, so both must stop.
        runner.cancel_run(ws, state["run_id"])
        return APM_DRAFT

    configured(monkeypatch, script, {"agent:apm": apm})
    started = start_loop(ws)
    state["run_id"] = started["id"]
    run = wait_run(ws, started["id"], timeout=60)

    assert run["status"] == "cancelled"
    # The loop stopped where it was told to; it did not go on deciding.
    assert not any("Never reached" in str(item.get("content")) for item in run["messages"])
    child = store.load_run(ws, run["children"][0])
    assert child["status"] in store.TERMINAL_STATUSES
    # Work the child had already committed when the cancel arrived is kept.
    if child["status"] == "completed":
        assert ws.reload().planning.get("apm_markdown")


def test_a_child_handle_shares_stopping_and_owns_answering():
    """Cancel and pause are the request's; approvals and steering are the run's."""

    parent = runner.RunHandle("ws", "parent-run")
    child = runner.RunHandle.child_of(parent, "child-run")

    assert child.cancel is parent.cancel
    assert child.pause_requested is parent.pause_requested
    assert child.resume is parent.resume
    parent.cancel.set()
    assert child.cancel.is_set()

    assert child.inbox is not parent.inbox
    assert child.command_queue is not parent.command_queue
    assert child.decisions is not parent.decisions
    assert child.interaction_responses is not parent.interaction_responses
    assert child.interaction_resolved is not parent.interaction_resolved


# --------------------------------------------------------------------------- #
# The conversation sidecar
# --------------------------------------------------------------------------- #
def test_the_conversation_is_persisted_beside_the_run(monkeypatch, workspace_with_data):
    script = LoopScript(
        tool_turn("get_audit_progress", {}),
        finish_turn("Nothing to do."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    path = store.run_dir(workspace_with_data, run["id"]) / "conversation.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema"] == 1
    roles = [item["role"] for item in payload["messages"]]
    assert roles[0] == "user"
    assert "tool" in roles
    assert roles[-1] == "tool"


def test_a_long_conversation_drops_old_tool_bodies_and_keeps_decisions():
    messages = [{"role": "user", "content": "Do the work"}]
    for index in range(12):
        messages.append(
            {"role": "assistant", "content": f"decision {index}", "tool_calls": []}
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": f"call_{index}",
                "content": json.dumps({"rows": "x" * 8_000}),
            }
        )

    bounded = agent_loop.bounded_conversation(messages)

    assert len(json.dumps(bounded)) <= agent_loop.MAX_CONVERSATION_CHARS
    assert [item["content"] for item in bounded if item["role"] == "assistant"] == [
        f"decision {index}" for index in range(12)
    ]
    kept = [item for item in bounded if item["role"] == "tool"]
    assert json.loads(kept[-1]["content"]).get("omitted") is None
    assert json.loads(kept[0]["content"])["omitted"] is True


def test_a_resumed_loop_continues_its_own_conversation(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    script = LoopScript(finish_turn("Carried on where I left off."))
    configured(monkeypatch, script)

    run = store.new_command_run(
        ws, "auto", {"source": store.LOOP_COMMAND_SOURCE, "text": "Do the planning"}
    )
    routing.resolve_route(ws, run)
    run = store.load_run(ws, run["id"])
    run["status"] = "interrupted"
    # Something the auditor said while the loop was down, unread by it.
    run["messages"] = [
        {"role": "user", "content": "Leave the treasury row alone.", "at": store.utcnow()}
    ]
    store.save_run(ws, run)
    agent_loop.ConversationStore(ws, run["id"]).save(
        [
            {"role": "user", "content": "Do the planning"},
            {"role": "assistant", "content": "I read the workspace first."},
        ],
        delivered_messages=0,
    )

    runner.resume_run(ws, run["id"])
    finished = wait_run(ws, run["id"], timeout=60)

    assert finished["status"] == "completed"
    conversation = agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
    assert conversation[1]["content"] == "I read the workspace first."
    assert any("resumed" in str(item.get("content")) for item in conversation)
    # The unread message is delivered rather than lost to the crash.
    assert any(
        "Leave the treasury row alone." in str(item.get("content"))
        for item in conversation
    )


# --------------------------------------------------------------------------- #
# The hand-off from the coordinator
# --------------------------------------------------------------------------- #
def test_the_coordinator_is_lent_take_action_and_seeds_the_loop(
    monkeypatch, workspace_with_data
):
    # The coordinator path, which a typed message takes with the one-agent chat off.
    monkeypatch.setenv("ASSISTANT_SINGLE_AGENT", "off")
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    assistant_chats.send_message(
        ws,
        chat["id"],
        {
            "content": "What state is the RCM in?",
            "intent": "ask",
            "mode": "auto",
            "request_id": "request-loop-context",
            "source": "composer",
        },
    )

    script = LoopScript(finish_turn("Nothing needed doing."))
    coordinator_calls: list[dict] = []

    def coordinator(messages, tools=None, **kwargs):
        coordinator_calls.append({"messages": messages, "tools": tools})
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_take",
                    "type": "function",
                    "function": {
                        "name": "take_action",
                        "arguments": json.dumps(
                            {"brief": "Redraft test DT-1 and check the result."}
                        ),
                    },
                }
            ],
        }

    fake = FakeAgentLLM({"agent:loop": script})

    def chat_llm(messages, **kwargs):
        system = str(messages[0].get("content") or "")
        if system.startswith("[agent:"):
            return fake(messages, **kwargs)
        return coordinator(messages, **kwargs)

    monkeypatch.setattr(llm, "chat", chat_llm)
    monkeypatch.setattr(
        llm, "status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )
    monkeypatch.setattr(
        llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )

    result = assistant_chats.send_message(
        ws,
        chat["id"],
        {
            "content": "Test DT-1 doesn't look right, redraft it.",
            "intent": "auto",
            "mode": "auto",
            "request_id": "request-loop-handoff",
            "source": "composer",
        },
    )

    outcome = result.get("outcome") or {}
    assert outcome["kind"] == "run_started"
    run = wait_run(ws, outcome["run_id"], timeout=60)
    assert run["engine"] == store.AGENT_ENGINE
    assert run["command"]["source"] == store.LOOP_COMMAND_SOURCE
    assert run["command"]["text"] == "Redraft test DT-1 and check the result."
    # The loop opens with the conversation that produced the brief.
    seed = run["context"]["conversation_seed"]
    assert any("What state is the RCM in?" in item["content"] for item in seed)
    conversation = agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
    user_turns = [item for item in conversation if item["role"] == "user"]
    assert user_turns[-1]["content"] == "Redraft test DT-1 and check the result."
    assert user_turns[0]["content"] == "What state is the RCM in?"
    # The tool is only offered when a launcher is bound.
    names = [
        schema["function"]["name"]
        for schema in coordinator_calls[0]["tools"] or []
    ]
    assert "take_action" in names
    # Without a bound loop launcher the coordinator keeps the one cheap path
    # and is offered nothing else.
    assert [
        schema["function"]["name"]
        for schema in assistant._command_schemas(
            assistant.Commander(catalog=(), launch_command=lambda _: {})
        )
    ] == ["start_command"]


def test_take_action_carries_coordinator_findings_and_skips_extra_ack_turn(
    monkeypatch, workspace_with_data
):
    # The coordinator path, which a typed message takes with the one-agent chat off.
    monkeypatch.setenv("ASSISTANT_SINGLE_AGENT", "off")
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    script = LoopScript(finish_turn("Used prior Polars findings."))
    coordinator_calls: list[dict] = []

    def coordinator(messages, tools=None, **kwargs):
        coordinator_calls.append({"messages": messages, "tools": tools})
        if len(coordinator_calls) == 1:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_py_fail",
                        "type": "function",
                        "function": {
                            "name": "run_python",
                            "arguments": json.dumps(
                                {
                                    "title": "Bad attempt",
                                    "code": "result = nonexistent_table.head(1)",
                                }
                            ),
                        },
                    },
                    {
                        "id": "call_py",
                        "type": "function",
                        "function": {
                            "name": "run_python",
                            "arguments": json.dumps(
                                {
                                    "title": "High-value check",
                                    "code": "filtered = transactions.filter(\n    pl.col('amount') > 0\n)\nresult = filtered",
                                }
                            ),
                        },
                    },
                ],
            }
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_take",
                    "type": "function",
                    "function": {
                        "name": "take_action",
                        "arguments": json.dumps(
                            {"brief": "Author a Data Test for positive transactions."}
                        ),
                    },
                }
            ],
        }

    fake = FakeAgentLLM({"agent:loop": script})

    def chat_llm(messages, **kwargs):
        system = str(messages[0].get("content") or "")
        if system.startswith("[agent:"):
            return fake(messages, **kwargs)
        return coordinator(messages, **kwargs)

    monkeypatch.setattr(llm, "chat", chat_llm)
    monkeypatch.setattr(
        llm, "status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )
    monkeypatch.setattr(
        llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )

    result = assistant_chats.send_message(
        ws,
        chat["id"],
        {
            "content": "Check positive transactions and make a Data Test for them.",
            "intent": "auto",
            "mode": "auto",
            "request_id": "req-handoff-notes-1",
            "source": "composer",
        },
    )

    # Short-circuited after take_action: only 2 coordinator turns (run_python + take_action), no 3rd ack turn.
    assert len(coordinator_calls) == 2
    outcome = result.get("outcome") or {}
    assert outcome["kind"] == "run_started"
    run = wait_run(ws, outcome["run_id"], timeout=60)
    notes = run["context"].get("handoff_notes") or []
    assert len(notes) == 2
    assert notes[0]["ok"] is False
    assert notes[1]["tool"] == "run_python"
    assert notes[1]["ok"] is True
    assert "\n" not in notes[1]["code"]
    assert '"rows"' not in notes[1]["excerpt"]
    conversation = agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
    opening_user = [item for item in conversation if item["role"] == "user"][-1]["content"]
    assert "Findings already gathered in chat before handoff" in opening_user
    assert "- [failed]" in opening_user
    assert "transactions.filter(" in opening_user
    # Every bullet stays single-line even when source code was multi-line.
    bullet_section = opening_user.split("Findings already gathered in chat before handoff", 1)[1]
    assert all(line.startswith("- ") for line in bullet_section.splitlines()[1:] if line.strip())


def test_agent_loop_can_run_bounded_read_only_compute_without_chat_artifacts(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    script = LoopScript(
        tool_turn(
            "run_python",
            {"title": "Row count", "code": "result = transactions.select(pl.len().alias('n'))"},
            "call_p",
        ),
        finish_turn("Checked the table directly."),
    )
    configured(monkeypatch, script)

    started = start_loop(ws, "Inspect transactions before editing a test")
    run = wait_run(ws, started["id"], timeout=60)

    assert run["status"] == "completed"
    trace = run.get("loop_trace") or []
    assert [item["tool"] for item in trace[:1]] == ["run_python"]
    assert trace[0]["ok"]
    # ReadToolSession runs with record_artifacts=False and isolate_python=True.
    loop_instance = agent_loop.AgentLoop(ws, run, None)
    assert loop_instance.reads._assistant.record_artifacts is False
    assert loop_instance.reads._assistant.isolate_python is True
    loop_instance.reads.dispatch(
        "run_python", {"code": "result = transactions.head(2)"}
    )
    assert loop_instance.reads._assistant.artifacts == []
    # Compute does not count toward max_read_turns.
    assert "run_python" not in loop_instance._read_only_turn_names
    # The declarative query stays the chat's; the loop asks run_python.
    assert "query_table" not in loop_instance._read_names
    with pytest.raises(LookupError):
        loop_instance.reads.dispatch("query_table", {"table": "transactions"})
    # Isolated subprocess enforces timeout even in single-user mode.
    monkeypatch.setenv("WORKBENCH_SANDBOX_TIMEOUT_SECONDS", "1")
    with pytest.raises(Exception, match="longer than 1s|stopped"):
        loop_instance.reads.dispatch("run_python", {"code": "while True:\n    pass\nresult = transactions"})


def test_the_finished_loops_offers_come_before_readiness_suggestions(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    script = LoopScript(
        finish_turn(
            "Drafted the memorandum.",
            suggestions=[
                {"label": "Generate the matrix next", "requested_outcomes": ["planning.rcm_ready"]},
                {"label": "Tell me what changed", "message": "What changed in the APM?"},
                {"label": "Nonsense", "requested_outcomes": ["not.a.capability"]},
            ],
        )
    )
    configured(monkeypatch, script)
    chat = assistant_chats.create_chat(ws)
    started = runner.start_command_run(
        ws,
        "auto",
        {
            "source": store.LOOP_COMMAND_SOURCE,
            "text": "Draft the planning memorandum",
            "chat_id": chat["id"],
        },
    )
    run = wait_run(ws, started["id"], timeout=60)

    # An offer naming an unregistered outcome is dropped, not persisted.
    assert [item["label"] for item in run["suggestions"]] == [
        "Generate the matrix next",
        "Tell me what changed",
    ]
    record = assistant_chats.get_chat(ws, chat["id"])
    labels = [item["label"] for item in record["suggestions"]]
    assert labels[:2] == ["Generate the matrix next", "Tell me what changed"]
    assert len(labels) > 2  # readiness still supplies the rest
    offered = record["suggestions"][1]
    assert offered["message"] == "What changed in the APM?"
    assert record["suggestions"][0]["requested_outcomes"] == ["planning.rcm_ready"]


def test_a_run_that_ended_badly_is_offered_for_review_until_it_is_read(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    failed = store.new_command_run(
        ws, "auto", {"source": "chat", "text": "Draft the APM", "chat_id": chat["id"]}
    )
    failed["status"] = "completed_with_failures"
    failed["engine"] = store.WORKFLOW_ENGINE
    store.save_run(ws, failed)

    labels = [
        item["label"] for item in assistant_chats.get_chat(ws, chat["id"])["suggestions"]
    ]
    assert "Review this run with the agent" in labels

    # Once a loop has inspected it, the offer retires.
    failed["reviewed_by_run_id"] = "20260101-000000-abc123"
    store.save_run(ws, failed)
    labels = [
        item["label"] for item in assistant_chats.get_chat(ws, chat["id"])["suggestions"]
    ]
    assert "Review this run with the agent" not in labels


def test_a_loop_run_projects_its_children_into_the_chat(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        finish_turn("Drafted."),
    )
    configured(monkeypatch, script)
    chat = assistant_chats.create_chat(ws)
    started = runner.start_command_run(
        ws,
        "auto",
        {
            "source": store.LOOP_COMMAND_SOURCE,
            "text": "Draft the planning memorandum",
            "chat_id": chat["id"],
        },
    )
    run = wait_run(ws, started["id"], timeout=60)

    record = assistant_chats.get_chat(ws, chat["id"])
    projections = {
        item["run_id"]: item
        for item in record["transcript"]
        if item.get("type") == "run"
    }
    assert projections[run["id"]]["children"] == run["children"]
    assert projections[run["id"]]["engine"] == store.AGENT_ENGINE
    assert run["children"][0] in projections


# --------------------------------------------------------------------------- #
# The prompt-token budget
# --------------------------------------------------------------------------- #
def test_a_loop_turn_is_charged_for_the_tool_definitions_it_sends(monkeypatch):
    """The estimate is of the request, and the tools are most of it."""

    ws = workspaces.create_workspace("Loop tool estimate")
    configured(monkeypatch, LoopScript(finish_turn("Nothing to do.")))

    run = wait_run(ws, start_loop(ws, "Say hello")["id"])

    schemas = agent_loop.AgentLoop(ws, run, None)._tool_schemas
    tool_characters = len(json.dumps(schemas, default=str, ensure_ascii=False))
    assert run["usage"]["request_characters"] > tool_characters


def test_a_loop_sizes_its_prompt_budget_from_what_a_turn_sends(monkeypatch):
    """Ten thousand tokens a turn ended a real request at turn fourteen."""

    ws = workspaces.create_workspace("Loop budget")
    configured(monkeypatch, LoopScript(finish_turn("Nothing to do.")))

    run = wait_run(ws, start_loop(ws, "Say hello")["id"])

    limits = run["limits"]
    per_turn = limits["max_estimated_prompt_tokens"] // limits["max_model_turns"]
    # At least the conversation cap and the tool definitions, in tokens.
    schemas = agent_loop.AgentLoop(ws, run, None)._tool_schemas
    floor = (
        agent_loop.MAX_CONVERSATION_CHARS
        + len(json.dumps(schemas, default=str, ensure_ascii=False))
    ) // 4
    assert per_turn >= floor > 10_000


def test_a_budget_a_caller_set_is_kept(monkeypatch):
    ws = workspaces.create_workspace("Loop budget kept")
    configured(monkeypatch, LoopScript(finish_turn("Nothing to do.")))

    started = start_loop_with_limits(ws, {"max_estimated_prompt_tokens": 500_000})
    run = wait_run(ws, started["id"])

    assert run["limits"]["max_estimated_prompt_tokens"] == 500_000


def test_a_request_a_limit_stops_says_whether_anything_changed(monkeypatch):
    ws = workspaces.create_workspace("Loop stopped by a limit")
    configured(monkeypatch, LoopScript(finish_turn("Unreachable.")))

    started = start_loop_with_limits(ws, {"max_estimated_prompt_tokens": 10})
    run = wait_run(ws, started["id"])

    assert run["status"] == "completed_with_open_items"
    assert "I stopped before finishing" in run["summary_markdown"]
    assert "Nothing was changed." in run["summary_markdown"]


def test_an_empty_final_turn_after_committed_work_is_not_a_failure(
    monkeypatch, workspace_with_data
):
    """The provider returning nothing ends the request, not the work.

    It fell through to the generic fault handler, so a request whose child
    run had committed what the auditor asked for closed as ``failed`` saying
    it could not finish.
    """

    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        {"content": ""},
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed_with_open_items"
    assert len(run["children"]) == 1
    closing = run["summary_markdown"]
    assert closing.startswith("I stopped before finishing")
    assert "What the runs actually did:" in closing


def test_the_turn_cap_names_actions_that_never_ran(monkeypatch, workspace_with_data):
    table = workspace_with_data.table_names()[0]
    column = workspace_with_data.get_frame(table).columns[0]
    script = LoopScript(
        tool_turn(
            "create_validation_rules",
            {"args": {
                "title": "Missing code",
                "table": table,
                "rules": [{"check": "expression", "column": column, "params": {}}],
            }},
        ),
        tool_turn("get_audit_progress", {}, "call_2"),
    )
    configured(monkeypatch, script)

    started = start_loop_with_limits(workspace_with_data, {"max_loop_turns": 2})
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    closing = run["summary_markdown"]
    assert "as far as one request goes" in closing
    assert "Actions that did not run: create_validation_rules (failed" in closing
    assert "Expression needs Polars code" in closing


def test_the_account_of_a_child_run_says_where_its_instruction_went():
    child = {
        "id": "20261107-000000-bbbbbb",
        "workflow": {
            "scope": {"instruction": "Focus on settlement."},
            "stages": [{"capability": "planning.rcm_ready", "title": "Risk and control matrix",
                        "units": [{"id": "u0"}]}],
        },
        "instruction_consumers": ["planning.rcm_ready"],
    }

    account = loop_tools.run_account(child)

    assert account["instruction"] == "Your instructions were given to: Risk and control matrix."


def test_child_run_events_are_forwarded_to_parent_loop_stream(monkeypatch, workspace_with_data):
    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        finish_turn("Done."),
    )
    configured(monkeypatch, script)

    started = start_loop(workspace_with_data)
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed"
    child_id = run["children"][0]
    parent_events = store.read_events(workspace_with_data, run["id"])
    assert any(
        ev["type"] == "child_run"
        and ev["data"].get("run_id") == child_id
        and ev["data"].get("status") == "queued"
        for ev in parent_events
    )
    forwarded = [
        ev for ev in parent_events if ev["data"].get("child_run_id") == child_id
    ]
    assert forwarded, "expected child workflow events to be forwarded to parent loop stream"
    assert any(ev["type"] == "run_status" for ev in forwarded)
    assert any(ev["type"] == "stage_update" for ev in forwarded)


def test_steering_during_a_live_child_workflow_reaches_parent_loop_inbox(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    delivered: list[str] = []
    steer_result: dict = {}

    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}),
        finish_turn("Noted the steering."),
    )

    def apm(_user: str) -> dict:
        parent = store.load_run(ws, steer_result["parent_id"])
        child_id = parent["children"][0]
        # Steer the child run directly (the exact run `_active_run` selects).
        steer_result["response"] = runner.steer(
            ws, child_id, "Also check duplicate vendor approvals."
        )
        return APM_DRAFT

    class _Fake(FakeAgentLLM):
        def __call__(self, messages, **kwargs):
            if str(messages[0]["content"]).startswith("[agent:loop]"):
                delivered.append(
                    " | ".join(
                        str(item.get("content") or "")
                        for item in messages
                        if item.get("role") == "user"
                    )
                )
            return super().__call__(messages, **kwargs)

    fake = _Fake({"agent:loop": script, "agent:apm": apm})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )

    started = start_loop(ws)
    steer_result["parent_id"] = started["id"]
    run = wait_run(ws, started["id"], timeout=60)

    assert run["status"] == "completed"
    assert steer_result["response"]["handled"] == "steering"
    assert steer_result["response"]["run"]["id"] == started["id"]
    assert "duplicate vendor approvals" in delivered[-1]


def test_ask_auditor_options_resolve_choice_id_to_option_label(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    script = LoopScript(
        tool_turn(
            "ask_auditor",
            {"question": "How should I proceed?", "options": ["Keep existing", "Redraft now"]},
        ),
        finish_turn("Proceeded as asked."),
    )
    configured(monkeypatch, script)

    started = start_loop(ws)
    # Wait until the pending clarification interaction appears, then answer by choice id.
    import time
    deadline = time.monotonic() + 15
    interaction_id = None
    while time.monotonic() < deadline:
        current = store.load_run(ws, started["id"])
        pending = next(
            (item for item in current.get("interactions") or [] if item.get("status") == "pending"),
            None,
        )
        if pending is not None:
            interaction_id = pending["id"]
            break
        time.sleep(0.05)
    assert interaction_id is not None
    runner.resolve_interaction(ws, started["id"], interaction_id, {"choice": "1"})

    run = wait_run(ws, started["id"], timeout=60)
    assert run["status"] == "completed"
    conversation = agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
    tool_reply = json.loads(
        next(item for item in conversation if item["role"] == "tool")["content"]
    )
    assert tool_reply["answer"] == "Redraft now"
    # Settled on the record: a finished run showing the question still pending
    # offered the auditor something already answered.
    asked = next(item for item in run["interactions"] if item["id"] == interaction_id)
    assert asked["status"] == "resolved"
    assert asked["resolved_at"]


def test_attached_document_ids_reach_the_loop_conversation(monkeypatch, workspace_with_data):
    script = LoopScript(finish_turn("Reviewed attached docs."))
    configured(monkeypatch, script)

    started = start_loop(
        workspace_with_data,
        text="Assess what these documents change.",
        context={"document_ids": ["DOC-1", "DOC-2"]},
    )
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed"
    conversation = agent_loop.ConversationStore(workspace_with_data, run["id"]).load()["messages"]
    first_user = next(item for item in conversation if item["role"] == "user")["content"]
    assert "DOC-1, DOC-2" in first_user


def test_loop_records_tool_trace_and_ui_context(monkeypatch, workspace_with_data):
    script = LoopScript(
        tool_turn("get_audit_progress", {}),
        finish_turn("Checked progress."),
    )
    configured(monkeypatch, script)

    started = start_loop(
        workspace_with_data,
        text="Check this row.",
        context={"ui_context": {"surface": "rcm", "label": "RCM-4", "ref": "rcm:RCM-4"}},
    )
    run = wait_run(workspace_with_data, started["id"], timeout=60)

    assert run["status"] == "completed"
    trace = run.get("loop_trace") or []
    assert any(item["tool"] == "get_audit_progress" and item["ok"] for item in trace)
    conversation = agent_loop.ConversationStore(workspace_with_data, run["id"]).load()["messages"]
    first_user = next(item for item in conversation if item["role"] == "user")["content"]
    assert "Currently viewing in UI: RCM-4 · rcm:RCM-4" in first_user


def test_inspect_run_without_an_id_reads_the_latest_run(monkeypatch, workspace_with_data):
    script = LoopScript(
        tool_turn("inspect_run", {}),
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}, "call_run"),
        tool_turn("inspect_run", {}, "call_inspect"),
        finish_turn("Drafted the memorandum."),
    )
    configured(monkeypatch, script)

    run = wait_run(workspace_with_data, start_loop(workspace_with_data)["id"], timeout=60)

    assert run["status"] == "completed", run.get("summary_markdown")
    conversation = agent_loop.ConversationStore(workspace_with_data, run["id"]).load()["messages"]
    replies = [item["content"] for item in conversation if item["role"] == "tool"]
    # Nothing has run yet, and the request's own run is not the answer.
    assert "There is no run to inspect yet" in replies[0]
    inspected = json.loads(replies[2])
    assert inspected["run_id"] == run["children"][0]


def test_a_wrong_outcome_name_is_answered_with_the_nearest_right_one(workspace_with_data):
    tools = loop_tools.LoopTools.__new__(loop_tools.LoopTools)
    with pytest.raises(loop_tools.ToolError, match="Did you mean tests.specified"):
        tools.plan_outcomes({"requested_outcomes": ["tests.specify"]})


def test_a_plan_naming_a_row_leaves_unrelated_upstream_as_it_stands(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({
        "process": "Payments", "risk": "Payments may be released without approval",
        "risk_rating": "medium", "control": "Dual release",
    })
    ws.save()
    asked = {"requested_outcomes": ["tests.specified"], "target_refs": [f"rcm:{row['id']}"], "plan_only": True}
    script = LoopScript(
        tool_turn("run_outcomes", asked),
        tool_turn("run_outcomes", {**asked, "include_upstream": True}, "call_2"),
        finish_turn("Planned."),
    )
    configured(monkeypatch, script)

    run = wait_run(ws, start_loop(ws)["id"], timeout=60)

    assert run["status"] == "completed", run.get("summary_markdown")
    conversation = agent_loop.ConversationStore(ws, run["id"]).load()["messages"]
    narrowed, whole = (
        json.loads(item["content"])
        for item in conversation
        if item["role"] == "tool" and '"stages"' in item["content"]
    )
    # Only the work about the row; the memorandum and matrix chain is listed, not run.
    assert [stage["capability"] for stage in narrowed["stages"]] == ["tests.specified"]
    left = {item["capability"] for item in narrowed["left_as_is"]}
    assert "planning.apm_ready" in left
    # Asked for, the whole closure plans as before.
    assert "planning.apm_ready" in {stage["capability"] for stage in whole["stages"]}
    assert not whole["left_as_is"]
