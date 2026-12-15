"""One plan shape for every run: the graph's stages, or the agent's own steps.

The graph's plan is the scheduler's and is only projected. The agent's is the
model's to write, but wherever a step bound work the ledger decides whether it
is done: a ticked step over a run that committed nothing is the false claim
the projection exists to refuse.
"""

from __future__ import annotations

import pytest

from app.agent import execution_plan, store
from conftest import wait_run
from test_agent_loop import (
    APM_OUTCOME,
    LoopScript,
    configured,
    finish_turn,
    loop_calls,
    start_loop,
    tool_turn,
)


def plan_turn(*steps: tuple[str, str], call_id: str = "call_plan") -> dict:
    return tool_turn(
        "update_plan",
        {"steps": [{"title": title, "status": status} for title, status in steps]},
        call_id,
    )


def projected(ws, run_id: str) -> dict:
    run = store.load_run(ws, run_id)
    plan = execution_plan.project(ws, run)
    assert plan is not None
    return plan


# --------------------------------------------------------------------------- #
# The agent's steps
# --------------------------------------------------------------------------- #
def test_a_step_binds_the_run_started_while_it_was_in_progress(monkeypatch, workspace_with_data):
    script = LoopScript(
        plan_turn(("Draft the memorandum", "in_progress"), ("Report back", "pending")),
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}, "call_run"),
        plan_turn(("Draft the memorandum", "completed"), ("Report back", "completed"), call_id="call_plan2"),
        finish_turn("The memorandum is drafted."),
    )
    configured(monkeypatch, script)

    run = wait_run(workspace_with_data, start_loop(workspace_with_data)["id"], timeout=60)
    assert run["status"] == "completed"
    plan = projected(workspace_with_data, run["id"])

    assert plan["source"] == "agent"
    draft, report = plan["steps"]
    assert draft["title"] == "Draft the memorandum"
    assert draft["status"] == "done"
    assert draft["child_run_id"] == run["children"][0]
    assert draft["detail"].endswith("committed")
    # The child's own stages nest beneath the step that started it.
    [child] = draft["runs"]
    assert APM_OUTCOME in {step["capability"] for step in child["steps"]}
    # Nothing bound to it, so the model's word stands.
    assert report["status"] == "done" and not report["runs"]


def _loop_record(monkeypatch, children: dict, *, status="completed", actions=()) -> dict:
    """A finished loop whose plan bound the given child runs, by time."""

    monkeypatch.setattr(execution_plan.store, "load_run", lambda _ws, run_id: children[run_id])
    run = {"engine": "agent", "status": status, "children": list(children), "actions": list(actions)}
    execution_plan.write_steps(run, [{"title": "Draft", "status": "in_progress"}], now="t1")
    execution_plan.write_steps(run, [{"title": "Draft", "status": "completed"}], now="t9")
    return run


def _child(status: str, *stages: dict, error=None) -> dict:
    return {
        "id": f"child-{status}", "created": "t5", "status": status, "error": error,
        "command": {"text": "Draft"}, "workflow": {"stages": list(stages)},
    }


def test_a_ticked_step_whose_run_committed_nothing_is_not_done(monkeypatch):
    idle = _child("completed", {
        "id": "apm", "capability": "planning.apm_ready", "title": "Memorandum",
        "status": "succeeded", "units": [],
        "readiness_before": {"state": "satisfied", "reasons": ["The memorandum is current."]},
    })
    run = _loop_record(monkeypatch, {idle["id"]: idle})

    [step] = execution_plan.project(None, run)["steps"]
    assert step["status"] == "blocked"
    assert step["reason"] == "The memorandum is current."


def test_a_ticked_step_whose_run_failed_is_failed(monkeypatch):
    broken = _child("failed", error="The provider is unavailable.")
    run = _loop_record(monkeypatch, {broken["id"]: broken})

    [step] = execution_plan.project(None, run)["steps"]
    assert step["status"] == "failed" and step["reason"] == "The provider is unavailable."


def test_an_action_binds_to_its_step_and_its_result_decides(monkeypatch):
    run = _loop_record(monkeypatch, {}, actions=[
        {"id": "a1", "type": "create_file", "status": "succeeded", "requested_at": "t3",
         "result_refs": ["file:F-1"]},
    ])

    [step] = execution_plan.project(None, run)["steps"]
    assert step["status"] == "done" and step["artifacts"] == ["file:F-1"]
    assert [action["type"] for action in step["actions"]] == ["create_file"]


def test_work_no_step_was_in_progress_for_is_still_shown(monkeypatch, workspace_with_data):
    script = LoopScript(
        tool_turn("run_outcomes", {"requested_outcomes": [APM_OUTCOME]}, "call_run"),
        finish_turn("The memorandum is drafted."),
    )
    configured(monkeypatch, script)

    run = wait_run(workspace_with_data, start_loop(workspace_with_data)["id"], timeout=60)
    [step] = projected(workspace_with_data, run["id"])["steps"]

    assert step["unplanned"] is True
    assert step["status"] == "done"
    assert step["child_run_id"] == run["children"][0]


def test_a_turn_that_only_answers_has_no_plan(monkeypatch, workspace_with_data):
    configured(monkeypatch, LoopScript(finish_turn("Nothing to change.")))

    run = wait_run(workspace_with_data, start_loop(workspace_with_data)["id"])

    assert execution_plan.project(workspace_with_data, run) is None


def test_finishing_with_open_steps_is_answered_once(monkeypatch, workspace_with_data):
    script = LoopScript(
        plan_turn(("Read the matrix", "completed"), ("Revise the rows", "pending")),
        finish_turn("Read it."),
        finish_turn("Read it; the rows were left because the auditor must confirm."),
    )
    fake = configured(monkeypatch, script)

    run = wait_run(workspace_with_data, start_loop(workspace_with_data)["id"])

    assert run["status"] == "completed"
    assert script.calls == 3
    refusals = [
        message["content"]
        for message in loop_calls(fake)[-1]["messages"]
        if message.get("role") == "tool" and "still has steps" in str(message.get("content"))
    ]
    assert len(refusals) == 1 and "Revise the rows" in refusals[0]
    steps = projected(workspace_with_data, run["id"])["steps"]
    assert [step["status"] for step in steps] == ["done", "pending"]


def test_the_plan_tool_is_not_offered_to_a_question(monkeypatch, workspace_with_data):
    fake = configured(monkeypatch, LoopScript(finish_turn("An answer.")))

    run = wait_run(
        workspace_with_data,
        start_loop(workspace_with_data, context={"read_only": True})["id"],
    )

    assert run["status"] == "completed"
    offered = {tool["function"]["name"] for tool in loop_calls(fake)[0]["tools"]}
    assert "update_plan" not in offered and "finish" in offered


# --------------------------------------------------------------------------- #
# Writing steps
# --------------------------------------------------------------------------- #
def test_a_rewritten_plan_keeps_its_steps_and_their_windows():
    run: dict = {}
    execution_plan.write_steps(run, [{"title": "Read", "status": "in_progress"}], now="t1")
    execution_plan.write_steps(
        run,
        [{"title": "read", "status": "completed"}, {"title": "Write", "status": "in_progress"}],
        now="t2",
    )
    read, write = run["agent_plan"]["steps"]

    assert read["id"] == "step-1" and read["windows"] == [["t1", "t2"]]
    assert write["id"] == "step-2" and write["windows"] == [["t2", None]]


def test_a_dropped_step_that_started_is_kept_for_the_work_it_bound():
    run: dict = {}
    execution_plan.write_steps(run, [{"title": "Draft", "status": "in_progress"}], now="t1")
    shown = execution_plan.write_steps(run, [{"title": "Answer", "status": "pending"}], now="t2")

    assert shown == [{"title": "Answer", "status": "pending"}]
    dropped = run["agent_plan"]["steps"][-1]
    assert dropped["removed"] is True and dropped["windows"] == [["t1", "t2"]]


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ([], "whole plan"),
        ([{"title": "A", "status": "in_progress"}, {"title": "B", "status": "in_progress"}], "one step"),
        ([{"title": "A", "status": "done"}], "status"),
        ([{"title": "A"}, {"title": "a"}], "twice"),
        ([{"title": str(n)} for n in range(13)], "12 steps"),
    ],
)
def test_a_plan_the_tool_cannot_keep_is_refused_with_why(steps, message):
    with pytest.raises(ValueError, match=message):
        execution_plan.write_steps({}, steps, now="t")


# --------------------------------------------------------------------------- #
# The graph
# --------------------------------------------------------------------------- #
def _graph_run(*stages: dict, status: str = "completed", reused=()) -> dict:
    return {
        "engine": "workflow",
        "status": status,
        "command": {"text": "Plan the audit"},
        "workflow": {"stages": list(stages), "reused_capabilities": list(reused)},
    }


def test_a_stage_that_could_not_run_is_blocked_with_its_reason():
    plan = execution_plan.project(None, _graph_run({
        "id": "rcm", "capability": "planning.rcm_ready", "title": "Risk and control matrix",
        "status": "succeeded", "units": [], "started_at": "t1", "finished_at": "t2",
        "readiness_before": {"state": "missing", "reasons": ["No approved cycle."]},
    }))

    [step] = plan["steps"]
    assert step["status"] == "blocked" and step["reason"] == "No approved cycle."


def test_current_prerequisites_collapse_into_one_line():
    plan = execution_plan.project(None, _graph_run(reused=["planning.apm_ready", "planning.cycle_ready"]))

    assert plan["source"] == "graph" and plan["steps"] == []
    assert plan["reused_summary"] == "2 prerequisites already up to date"


def test_a_stage_left_running_by_a_failed_run_is_failed():
    plan = execution_plan.project(None, _graph_run({
        "id": "tests", "capability": "tests.specified", "title": "Tests",
        "status": "running", "started_at": "t1",
        "units": [
            {"id": "b", "status": "running"},
            {"id": "a", "status": "succeeded", "result_refs": ["datatest:DT-1"]},
        ],
    }, status="failed"))

    [step] = plan["steps"]
    assert step["status"] == "failed"
    assert [unit["id"] for unit in step["units"]] == ["a", "b"]
    assert step["units"][1]["status"] == "failed"
    assert step["detail"] == "1/2" and step["artifacts"] == ["datatest:DT-1"]


def test_first_time_parent_rescheduled_stage_shows_waiting_on_instead_of_being_redone():
    plan = execution_plan.project(None, _graph_run(
        {
            "id": "analysis_definitions",
            "capability": "analysis.definitions_ready",
            "title": "Analysis definitions",
            "status": "queued",
            "units": [],
            "scheduled_because": "not_satisfied",
            "readiness_before": {"state": "missing", "reasons": ["no definitions yet"]},
        },
        {
            "id": "analysis_inputs",
            "capability": "analysis.inputs_ready",
            "title": "Prepare accepted analysis inputs",
            "status": "queued",
            "units": [],
            "scheduled_because": "parent_rescheduled",
            "scheduled_because_refs": ["analysis.definitions_ready"],
            "readiness_before": {"state": "satisfied", "reasons": []},
        },
        status="executing",
    ))

    inputs_step = plan["steps"][1]
    assert "scheduled_because" not in inputs_step
    assert inputs_step["waiting_on"] == ["analysis.definitions_ready"]


def test_parent_rescheduled_stage_stays_marked_when_parent_is_being_rewritten():
    plan = execution_plan.project(None, _graph_run(
        {
            "id": "apm",
            "capability": "planning.apm_ready",
            "title": "Audit planning memorandum",
            "status": "queued",
            "units": [],
            "scheduled_because": "forced",
            "readiness_before": {"state": "satisfied", "reasons": []},
        },
        {
            "id": "rcm",
            "capability": "planning.rcm_ready",
            "title": "Risk and control matrix",
            "status": "queued",
            "units": [],
            "scheduled_because": "parent_rescheduled",
            "scheduled_because_refs": ["planning.apm_ready"],
            "readiness_before": {"state": "satisfied", "reasons": []},
        },
        status="executing",
    ))

    rcm_step = plan["steps"][1]
    assert rcm_step["scheduled_because"] == "parent_rescheduled"
    assert rcm_step["scheduled_because_refs"] == ["planning.apm_ready"]


def test_list_runs_never_drops_active_run_during_concurrent_saves(workspace_with_data):
    import threading

    run = store.new_command_run(
        workspace_with_data, "auto", {"source": "chat", "text": "Analyse tables"}
    )
    store.save_run(workspace_with_data, run)
    errors: list[str] = []
    stop = threading.Event()

    def writer():
        for step in range(40):
            run["activity_revision"] = step + 1
            store.save_run(workspace_with_data, run)
        stop.set()

    thread = threading.Thread(target=writer)
    thread.start()
    reads = 0
    while not stop.is_set() or reads < 20:
        ids = {item["id"] for item in store.list_runs(workspace_with_data)}
        if run["id"] not in ids:
            errors.append(f"missing {run['id']} on read {reads}")
        reads += 1
    thread.join()
    assert not errors
