import ast
import inspect
import json
import re
import threading
from pathlib import Path

import pytest

from app import assistant_settings, documents, llm
from app.agent import (
    action_execution,
    audit_execution,
    doc_tests_execution,
    documents_execution,
    base,
    intake_runner,
    runner,
    store,
)
from app.agent.runtime import (
    Cancelled,
    DefaultModelGateway,
    DefaultRunRuntime,
    LimitExceeded,
    ModelGateway,
    ModelResponseUnusable,
    RunRuntime,
    WorkflowRunner,
    submit_approval_response,
    submit_interaction_response,
)
from app.agent.runtime import reasoning as reasoning_policy
from app.agent.runtime.run_runtime import DEFAULT_MAX_RUNTIME_SECONDS


def _base_runner(workspace_with_data):
    run = store.new_run(workspace_with_data, "auto")
    handle = runner.RunHandle(workspace_with_data.id, run["id"])
    return base.BaseRunner(workspace_with_data, run, handle)


def _active_runner(workspace, runner_type, engine):
    if engine in {store.AGENT_ENGINE, store.WORKFLOW_ENGINE}:
        run = store.new_command_run(
            workspace,
            "auto",
            {"source": "chat", "text": f"exercise {engine}"},
        )
        run["engine"] = engine
    else:
        run = store.new_run(workspace, "auto", kind=engine)
    run["limits"] = {
        "max_model_turns": 1,
        "max_estimated_prompt_tokens": 1_000,
        "max_completion_tokens": 100,
        "max_llm_concurrency": 1,
    }
    store.save_run(workspace, run)
    handle = runner.RunHandle(workspace.id, run["id"])
    return runner_type(workspace, run, handle), handle


ACTIVE_RUNNER_CASES = (
    (action_execution.ActionExecution, store.AGENT_ENGINE),
    (audit_execution.build_audit_workflow_runner, store.WORKFLOW_ENGINE),
    (intake_runner.IntakeRunner, store.INTAKE_ENGINE),
    (doc_tests_execution.build_doc_tests_workflow_runner, store.WORKFLOW_ENGINE),
    (documents_execution.build_documents_workflow_runner, store.WORKFLOW_ENGINE),
)


@pytest.mark.parametrize(
    ("runner_type", "engine"),
    ACTIVE_RUNNER_CASES,
    ids=("action", "audit", "intake", "doc-tests", "document-analysis"),
)
def test_active_runners_share_runtime_budget_and_gateway_contract(
    workspace_with_data,
    monkeypatch,
    runner_type,
    engine,
):
    calls = []

    def fake_chat(messages, **_kwargs):
        calls.append(messages)
        return {
            "content": "ok",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        }

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {
            "configured": True,
            "provider": "phase-three-gate",
            "model": "shared-runtime",
        },
    )
    active, _handle = _active_runner(workspace_with_data, runner_type, engine)
    execution = getattr(active, "execution_adapter", active)
    tag = engine.replace("_", "-")

    assert isinstance(active.runtime, DefaultRunRuntime)
    assert isinstance(execution.model_gateway, DefaultModelGateway)
    assert execution._llm_content(f"[agent:{tag}]\nsystem", "user") == "ok"

    durable = store.load_run(workspace_with_data, active.run["id"])
    assert durable["usage"]["llm_turns"] == 1
    assert durable["usage"]["prompt_tokens"] == 3
    assert durable["usage"]["completion_tokens"] == 1
    assert durable["usage"]["model_calls_by_worker"] == {f"agent:{tag}": 1}

    with pytest.raises(LimitExceeded, match="model turn limit"):
        execution._llm_content(f"[agent:{tag}]\nsystem", "second call")
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("runner_type", "engine"),
    ACTIVE_RUNNER_CASES,
    ids=("action", "audit", "intake", "doc-tests", "document-analysis"),
)
def test_active_runners_share_pause_resume_and_cancel_controls(
    workspace_with_data,
    runner_type,
    engine,
):
    active, handle = _active_runner(workspace_with_data, runner_type, engine)
    execution = getattr(active, "execution_adapter", active)
    handle.pause_requested.set()
    handle.resume.set()

    execution.checkpoint()

    durable = store.load_run(workspace_with_data, active.run["id"])
    assert durable["status"] == "executing"
    assert [
        event["data"]["status"]
        for event in store.read_events(workspace_with_data, active.run["id"])
    ] == ["paused", "executing"]

    handle.cancel.set()
    with pytest.raises(Cancelled):
        execution.checkpoint()


def test_active_leaf_runners_share_runtime_without_graph_runner_inheritance():
    leaf_runners = (intake_runner.IntakeRunner,)

    for leaf_runner in leaf_runners:
        assert issubclass(leaf_runner, base.BaseRunner)
        assert not issubclass(leaf_runner, action_execution.ActionExecution)
        assert not issubclass(leaf_runner, WorkflowRunner)
        assert not issubclass(WorkflowRunner, leaf_runner)


def test_default_run_runtime_owns_durable_timing_and_activity(workspace_with_data):
    run = store.new_run(workspace_with_data, "auto")
    timestamps = iter(
        [
            "2026-07-21T10:00:00.000+00:00",
            "2026-07-21T10:00:01.000+00:00",
            "2026-07-21T10:00:02.000+00:00",
            "2026-07-21T10:00:03.000+00:00",
        ]
    )
    runtime = DefaultRunRuntime(
        workspace=workspace_with_data,
        run=run,
        state_lock=threading.RLock(),
        clock=lambda: next(timestamps),
    )

    assert runtime.mark_started() == "2026-07-21T10:00:00.000+00:00"
    assert runtime.mark_started() == "2026-07-21T10:00:00.000+00:00"
    runtime.set_activity("test.phase", "First")
    runtime.set_activity("test.phase", "Second")
    assert runtime.mark_finished() == "2026-07-21T10:00:03.000+00:00"

    durable = store.load_run(workspace_with_data, run["id"])
    assert durable["started"] == "2026-07-21T10:00:00.000+00:00"
    assert durable["finished"] == "2026-07-21T10:00:03.000+00:00"
    assert durable["activity"]["started_at"] == "2026-07-21T10:00:01.000+00:00"
    assert durable["activity"]["updated_at"] == "2026-07-21T10:00:02.000+00:00"
    assert durable["activity_revision"] == 2


def test_default_run_runtime_owns_limits_and_model_budgets(workspace_with_data):
    run = store.new_run(workspace_with_data, "auto")
    runtime = DefaultRunRuntime(
        workspace=workspace_with_data,
        run=run,
        state_lock=threading.RLock(),
    )

    runtime.update_limits(
        {
            "max_model_turns": 2,
            "max_estimated_prompt_tokens": 50,
            "max_completion_tokens": 10,
        }
    )
    runtime.update_limits(
        {
            "max_model_turns": 1,
            "max_estimated_prompt_tokens": 100,
        },
        grow_only=True,
    )
    budget = runtime.reserve_model_turn(
        request_characters=80,
        estimated_input_tokens=20,
        attempt=2,
    )
    assert budget == {
        "max_prompt_tokens": 100,
        "max_completion_tokens": 10,
    }
    assert runtime.record_model_usage(
        worker="agent:contract_test",
        request_characters=80,
        estimated_input_tokens=20,
        prompt_tokens=25,
        completion_tokens=11,
        latency_ms=12.5,
        attempt=2,
        context_metrics={"selected": 1},
        budget=budget,
    ) is True

    durable = store.load_run(workspace_with_data, run["id"])
    assert durable["limits"]["max_model_turns"] == 2
    assert durable["limits"]["max_estimated_prompt_tokens"] == 100
    assert durable["usage"]["llm_turns"] == 1
    assert durable["usage"]["estimated_prompt_tokens"] == 20
    assert durable["usage"]["prompt_tokens"] == 25
    assert durable["usage"]["completion_tokens"] == 11
    assert durable["usage"]["retries"] == 1
    assert durable["usage"]["model_calls_by_worker"] == {
        "agent:contract_test": 1
    }
    assert durable["usage"]["model_call_metrics"][0]["context_metrics"] == {
        "selected": 1
    }


def test_default_run_runtime_owns_checkpoint_controls_deadline_and_inbox(
    workspace_with_data,
):
    run = store.new_run(workspace_with_data, "auto")
    handle = runner.RunHandle(workspace_with_data.id, run["id"])
    handle.pause_requested.set()
    handle.resume.set()
    handle.inbox.extend(["first", "second"])
    monotonic_values = iter([100.0, 110.0, 120.0, 121.0])
    timestamps = iter(
        [
            "2026-07-21T11:00:00.000+00:00",
            "2026-07-21T11:00:01.000+00:00",
        ]
    )
    runtime = DefaultRunRuntime(
        workspace=workspace_with_data,
        run=run,
        state_lock=threading.RLock(),
        handle=handle,
        monotonic=lambda: next(monotonic_values),
        max_runtime_seconds=30,
        clock=lambda: next(timestamps),
    )

    runtime.checkpoint()

    durable = store.load_run(workspace_with_data, run["id"])
    assert durable["status"] == "executing"
    assert [message["content"] for message in durable["messages"]] == [
        "first",
        "second",
    ]
    assert handle.inbox == []
    assert runtime.deadline == 140.0
    statuses = [
        event["data"]["status"]
        for event in store.read_events(workspace_with_data, run["id"])
    ]
    assert statuses == ["paused", "executing"]

    handle.command_queue.append({"id": "command-1", "text": "follow up"})
    handle.command_queued.set()
    runtime.drain_inbox(queue_commands=True)
    durable = store.load_run(workspace_with_data, run["id"])
    assert durable["pending_commands"] == [
        {"id": "command-1", "text": "follow up"}
    ]
    assert handle.command_queue == []
    assert not handle.command_queued.is_set()

    handle.cancel.set()
    with pytest.raises(Cancelled):
        runtime.checkpoint()

    expired_run = store.new_run(workspace_with_data, "auto")
    expired_handle = runner.RunHandle(workspace_with_data.id, expired_run["id"])
    expired_times = iter([200.0, 202.0])
    expired_runtime = DefaultRunRuntime(
        workspace=workspace_with_data,
        run=expired_run,
        state_lock=threading.RLock(),
        handle=expired_handle,
        monotonic=lambda: next(expired_times),
        max_runtime_seconds=1,
    )
    with pytest.raises(LimitExceeded, match="run time limit reached"):
        expired_runtime.checkpoint()


def test_default_run_runtime_owns_restart_safe_approval_transitions(
    workspace_with_data,
):
    run = store.new_run(workspace_with_data, "permission")
    handle = runner.RunHandle(workspace_with_data.id, run["id"])
    monotonic_values = iter([100.0, 110.0, 125.0])
    runtime = DefaultRunRuntime(
        workspace=workspace_with_data,
        run=run,
        state_lock=threading.RLock(),
        handle=handle,
        monotonic=lambda: next(monotonic_values),
    )
    task = {"id": "task-1", "status": "running"}
    result = {}

    worker = threading.Thread(
        target=lambda: result.setdefault(
            "accepted",
            runtime.request_approval(
                "proposal",
                task,
                [
                    {
                        "id": "item-1",
                        "title": "Proposal",
                        "rationale": "Contract test",
                        "spec": {"value": 1},
                        "decision": None,
                        "edited_spec": None,
                    }
                ],
            ),
        )
    )
    worker.start()
    for _ in range(100):
        durable = store.load_run(workspace_with_data, run["id"])
        if durable["status"] == "awaiting_approval":
            break
        threading.Event().wait(0.01)
    else:
        raise AssertionError("approval transition did not block")

    approval = durable["approvals"][0]
    submit_approval_response(
        workspace_with_data,
        run["id"],
        approval["id"],
        [{"item_id": "item-1", "action": "approve"}],
        handle=None,
    )
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert result["accepted"][0]["spec"] == {"value": 1}
    assert runtime.deadline == 100.0 + DEFAULT_MAX_RUNTIME_SECONDS + 15.0
    durable = store.load_run(workspace_with_data, run["id"])
    assert durable["status"] == "executing"
    assert durable["approvals"][0]["status"] == "resolved"
    assert durable["approvals"][0]["items"][0]["decision"] == "approved"
    assert task["status"] == "running"


def test_default_run_runtime_owns_restart_safe_structured_interactions(
    workspace_with_data,
):
    run = store.new_command_run(
        workspace_with_data,
        "permission",
        {"source": "chat", "text": "wait for structured input"},
    )
    interaction = {
        "id": "interaction-1",
        "type": "clarification",
        "status": "pending",
        "prompt": "Which target?",
    }
    run["interactions"] = [interaction]
    store.save_run(workspace_with_data, run)
    handle = runner.RunHandle(workspace_with_data.id, run["id"])
    monotonic_values = iter([200.0, 210.0, 230.0])
    runtime = DefaultRunRuntime(
        workspace=workspace_with_data,
        run=run,
        state_lock=threading.RLock(),
        handle=handle,
        monotonic=lambda: next(monotonic_values),
    )
    result = {}
    worker = threading.Thread(
        target=lambda: result.setdefault(
            "response", runtime.wait_for_interaction(interaction)
        )
    )
    worker.start()
    for _ in range(100):
        durable = store.load_run(workspace_with_data, run["id"])
        if durable["status"] == "awaiting_input":
            break
        threading.Event().wait(0.01)
    else:
        raise AssertionError("structured interaction did not block")

    submit_interaction_response(
        workspace_with_data,
        run["id"],
        interaction["id"],
        {"text": "Use the report"},
        handle=None,
    )
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert result["response"] == {"text": "Use the report"}
    assert runtime.deadline == 200.0 + DEFAULT_MAX_RUNTIME_SECONDS + 20.0
    runtime.resolve_interaction(interaction, result["response"])
    durable = store.load_run(workspace_with_data, run["id"])
    assert durable["status"] == "executing"
    assert durable["interactions"][0]["status"] == "resolved"
    assert durable["interactions"][0]["response"] == {"text": "Use the report"}


def test_run_runtime_active_status_activity_and_warning_contract(workspace_with_data):
    active = _base_runner(workspace_with_data)

    active.set_status("executing")
    active.set_status("executing")
    active.set_activity(
        "contract.test",
        "Checking runtime contract",
        detail="Safe progress only",
        current=1,
        total=2,
        task_id="task-1",
    )
    active.warn("Contract warning")

    durable = store.load_run(workspace_with_data, active.run["id"])
    assert durable["status"] == "executing"
    assert durable["activity"] == {
        "phase": "contract.test",
        "label": "Checking runtime contract",
        "detail": "Safe progress only",
        "current": 1,
        "total": 2,
        "attempt": None,
        "task_id": "task-1",
        "action_id": None,
        "started_at": durable["activity"]["started_at"],
        "updated_at": durable["activity"]["updated_at"],
        "waiting_on": None,
        "model_calls_active": 0,
        "model_started_at": None,
    }
    assert durable["activity_revision"] == 1
    assert durable["warnings"] == ["Contract warning"]

    events = store.read_events(workspace_with_data, active.run["id"])
    assert [event["type"] for event in events] == [
        "run_status",
        "activity_update",
        "warning",
    ]
    assert events[1]["data"]["revision"] == 1
    assert events[2]["data"] == {"text": "Contract warning"}


def test_model_gateway_contract_wraps_active_budget_and_provenance_behavior(
    workspace_with_data, monkeypatch
):
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append((messages, kwargs))
        return {
            "content": "SENSITIVE_PROVIDER_RESPONSE",
            "usage": {"prompt_tokens": 17, "completion_tokens": 5},
        }

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "contract-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)
    active.run["limits"] = {
        "max_model_turns": 1,
        "max_estimated_prompt_tokens": 1_000,
        "max_completion_tokens": 100,
        "max_llm_concurrency": 1,
    }
    active.save()
    gateway = active.model_gateway
    system = "[agent:contract_test]\nSENSITIVE_SYSTEM_PROMPT"
    user = "SENSITIVE_USER_PAYLOAD"

    assert isinstance(gateway, ModelGateway)
    assert gateway.complete(system, user, attempt=2) == "SENSITIVE_PROVIDER_RESPONSE"
    assert len(calls) == 1
    sent_messages, sent_kwargs = calls[0]
    assert sent_messages == [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    # A text turn requests streaming so the run can report progress; the profile
    # is the only other thing the gateway sends. Sampling is not among them: the
    # gateway holds no policy of its own, on a repair attempt or any other.
    assert sent_kwargs["profile"] == "agent"
    assert callable(sent_kwargs["on_delta"])
    assert set(sent_kwargs) == {"profile", "on_delta"}

    usage = store.load_run(workspace_with_data, active.run["id"])["usage"]
    assert usage["llm_turns"] == 1
    assert usage["prompt_tokens"] == 17
    assert usage["completion_tokens"] == 5
    assert usage["retries"] == 1
    assert usage["model_calls_by_worker"] == {"agent:contract_test": 1}
    assert usage["model_usage_by_worker"]["agent:contract_test"]["retries"] == 1
    assert usage["model_call_metrics"][0]["retry_number"] == 2

    activity = documents.activities(workspace_with_data)["items"][-1]
    serialized = json.dumps(activity)
    assert activity["prompt_version"]
    assert activity["response_hash"]
    assert "SENSITIVE_SYSTEM_PROMPT" not in serialized
    assert "SENSITIVE_USER_PAYLOAD" not in serialized
    assert "SENSITIVE_PROVIDER_RESPONSE" not in serialized
    assert activity["stage"] == "agent:contract_test"
    assert activity["retry_number"] == 2


def test_model_gateway_streams_text_turns_without_persisting_them(
    workspace_with_data, monkeypatch
):
    """A text turn reports progress live and leaves no trace in the record.

    A generation turn against a local model can run for a minute. Streaming is
    what turns that from a frozen label into visible progress — but the streamed
    text is unreviewed model output, so it travels on the event feed only. The
    durable record stays content-free apart from what a capability commits.
    """
    def fake_chat(messages, **kwargs):
        on_delta = kwargs.get("on_delta")
        assert on_delta is not None, "a text turn should request streaming"
        for piece in ("Condition: ", "the approval matrix ", "was not applied."):
            on_delta(piece)
        return {"content": "Condition: the approval matrix was not applied."}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "stream-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)
    active.run["limits"] = {
        "max_model_turns": 2,
        "max_estimated_prompt_tokens": 10_000,
        "max_completion_tokens": 1_000,
    }
    active.save()

    answer = active.model_gateway.complete("[agent:finding]\nDraft it", "payload")
    assert answer == "Condition: the approval matrix was not applied."

    events = store.read_events(workspace_with_data, active.run["id"])
    streamed = [event for event in events if event["type"] == "model_stream"]
    assert streamed, "the run should publish the text as it arrives"
    assert "".join(event["data"]["text"] for event in streamed) == answer
    assert streamed[0]["data"]["stage"] == "agent:finding"
    assert streamed[0]["data"]["label"] == "Drafting an evidence-linked finding"

    # The durable record never carries it.
    persisted = json.dumps(store.load_run(workspace_with_data, active.run["id"]))
    assert "approval matrix" not in persisted


def test_model_gateway_does_not_stream_tool_capable_turns(
    workspace_with_data, monkeypatch
):
    """A partial tool call is not something a reader can be shown."""
    seen = {}

    def fake_chat(messages, **kwargs):
        seen.update(kwargs)
        # What a tool-capable turn actually returns: no prose, one call. An
        # empty message with no calls is a dead completion, and the gateway
        # now says so rather than handing it on.
        return {
            "content": "",
            "tool_calls": [
                {"function": {"name": "route", "arguments": "{}"}},
            ],
        }

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "stream-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)
    active.run["limits"] = {"max_model_turns": 2, "max_estimated_prompt_tokens": 10_000}
    active.save()

    active.model_gateway.complete(
        "[agent:workflow_router]\nRoute it",
        "",
        tools=[{"type": "function", "function": {"name": "route"}}],
        conversation=[{"role": "user", "content": "do the audit"}],
        return_message=True,
    )
    assert "on_delta" not in seen
    events = store.read_events(workspace_with_data, active.run["id"])
    assert not [event for event in events if event["type"] == "model_stream"]


def test_model_gateway_streams_a_conversational_tool_turn_when_asked(
    workspace_with_data, monkeypatch
):
    """The loop's turns are the agent talking; its prose streams, its calls don't."""
    seen = {}

    def fake_chat(messages, **kwargs):
        seen.update(kwargs)
        for piece in ("Reading the matrix ", "before I revise it."):
            kwargs["on_delta"](piece)
        return {
            "content": "Reading the matrix before I revise it.",
            "tool_calls": [{"function": {"name": "inspect", "arguments": "{}"}}],
        }

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "stream-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)
    active.run["limits"] = {"max_model_turns": 2, "max_estimated_prompt_tokens": 10_000}
    active.save()

    message = active._llm_message(
        "[agent:loop]\nSteer it",
        [{"role": "user", "content": "shorten the matrix"}],
        [{"type": "function", "function": {"name": "inspect"}}],
        stream_text=True,
    )

    assert seen.get("stream_tools") is True
    assert message["tool_calls"]
    events = store.read_events(workspace_with_data, active.run["id"])
    streamed = [event for event in events if event["type"] == "model_stream"]
    assert "".join(event["data"]["text"] for event in streamed) == (
        "Reading the matrix before I revise it."
    )
    assert streamed[0]["data"]["label"] == "Working out what to do next"
    persisted = json.dumps(store.load_run(workspace_with_data, active.run["id"]))
    assert "before I revise it" not in persisted


# --------------------------------------------------------------------------- #
# Completions that carry nothing
# --------------------------------------------------------------------------- #


def _no_output_gateway(workspace_with_data, monkeypatch, message):
    """A run whose provider returns exactly ``message``, however empty."""
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return message

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "empty-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)
    active.run["limits"] = {
        "max_model_turns": 4,
        "max_estimated_prompt_tokens": 100_000,
        "max_completion_tokens": 200_000,
    }
    active.save()
    return active, calls


def test_a_reasoning_runaway_is_reported_as_no_output_not_as_bad_json(
    workspace_with_data, monkeypatch
):
    """The failure that cost one RCM run both of its attempts and $0.09.

    The provider spent the whole completion budget thinking and returned an
    empty string. Handed on, that reaches the worker as unparseable JSON — so
    the run blamed the model's formatting for a matrix it never wrote, and the
    repair turn quoted a parse error back at a model with nothing to correct.
    """
    active, _ = _no_output_gateway(
        workspace_with_data,
        monkeypatch,
        {
            "content": "",
            "finish_reason": "length",
            "usage": {
                "prompt_tokens": 17_535,
                "completion_tokens": 65_536,
                "completion_tokens_details": {"reasoning_tokens": 65_090},
            },
        },
    )

    with pytest.raises(ModelResponseUnusable) as raised:
        active.model_gateway.complete("[agent:rcm]\nDraft it", "payload")

    detail = str(raised.value)
    assert "returned no output" in detail
    # Says where the answer went, in the provider's own numbers.
    assert "65,090" in detail and "65,536" in detail
    assert "reasoning" in detail
    assert "JSON" not in detail


def test_an_empty_completion_that_stopped_normally_says_so(
    workspace_with_data, monkeypatch
):
    """Nothing to say and cut off mid-thought are different faults."""
    active, _ = _no_output_gateway(
        workspace_with_data, monkeypatch, {"content": "", "finish_reason": "stop"}
    )

    with pytest.raises(ModelResponseUnusable, match="'stop'"):
        active.model_gateway.complete("[agent:rcm]\nDraft it", "payload")


def test_a_turn_that_answers_in_tool_calls_carries_no_prose_and_is_not_rejected(
    workspace_with_data, monkeypatch
):
    """The one empty ``content`` that means the model did its job."""
    active, _ = _no_output_gateway(
        workspace_with_data,
        monkeypatch,
        {
            "content": "",
            "finish_reason": "tool_calls",
            "tool_calls": [{"function": {"name": "route", "arguments": "{}"}}],
        },
    )

    message = active.model_gateway.complete(
        "[agent:workflow_router]\nRoute it",
        "",
        tools=[{"type": "function", "function": {"name": "route"}}],
        return_message=True,
    )

    assert message["tool_calls"][0]["function"]["name"] == "route"


def test_a_part_generated_answer_the_provider_calls_an_error_is_unusable(
    workspace_with_data, monkeypatch
):
    """``error`` is the provider disowning the turn, text or no text.

    Text arriving under it is the wreckage of an answer, not an answer: a
    worker handed it would have to guess the part that never came. Retried on
    the empty-completion rule, because the request was accepted either way.
    """
    active, calls = _no_output_gateway(
        workspace_with_data,
        monkeypatch,
        {
            "content": '{"rows": [{"id": "R-1"',
            "finish_reason": "error",
            "usage": {"completion_tokens": 1_200},
        },
    )

    with pytest.raises(ModelResponseUnusable) as raised:
        active.model_gateway.complete("[agent:rcm]\nDraft it", "payload")

    assert len(calls) == 2, "asked once more, on the same rule as an empty one"
    detail = str(raised.value)
    assert "'error'" in detail
    # Not "returned no output": it returned some, which is the whole problem.
    assert "no output" not in detail


def test_a_dead_completion_is_metered_before_it_is_raised(
    workspace_with_data, monkeypatch
):
    """A runaway is real spend on a real turn whether or not it answered.

    Raising before the ledger sees it would let a model burn a full output
    budget for free, and the budget that exists to stop exactly that would
    never count the turn it needs to stop.
    """
    active, _ = _no_output_gateway(
        workspace_with_data,
        monkeypatch,
        {
            "content": "",
            "finish_reason": "length",
            "usage": {"prompt_tokens": 100, "completion_tokens": 65_536},
        },
    )

    with pytest.raises(ModelResponseUnusable):
        active.model_gateway.complete("[agent:rcm]\nDraft it", "payload")

    usage = store.load_run(workspace_with_data, active.run["id"])["usage"]
    # Both tries: the retry is a provider turn like any other and is charged
    # like one, which is the only thing that keeps a run's spend adding up.
    assert usage["completion_tokens"] == 131_072
    assert usage["llm_turns"] == 2


def test_an_empty_completion_is_asked_once_more_before_the_unit_fails(
    workspace_with_data, monkeypatch
):
    """Run ``f7eb12``: 216 s, finish reason ``error``, nothing to repair.

    The retry that mattered was the operator's, and it paid for a whole fresh
    attempt of a unit that had already been bound, resolved and prompted. How
    long a model reasons varies between identical calls, so the cheapest thing
    that could have worked was asking the same question again.
    """
    calls = []
    replies = [
        {"content": "", "finish_reason": "error", "usage": {"completion_tokens": 13_305}},
        {"content": "the matrix", "usage": {"prompt_tokens": 9, "completion_tokens": 4}},
    ]

    def fake_chat(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return replies[len(calls) - 1]

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "empty-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)
    active.run["limits"] = {
        "max_model_turns": 4,
        "max_estimated_prompt_tokens": 100_000,
        "max_completion_tokens": 200_000,
    }
    active.save()

    assert (
        active.model_gateway.complete("[agent:rcm]\nDraft it", "payload", attempt=2)
        == "the matrix"
    )

    assert len(calls) == 2
    assert calls[0]["messages"] == calls[1]["messages"], "the same ask, not a repair"

    activities = documents.activities(workspace_with_data)["items"]
    dead, retried = activities[-2], activities[-1]
    assert "retry_reason" not in dead
    assert retried["retry_reason"] == "unusable"
    # The worker attempted once. The provider is what tried twice, and saying
    # otherwise would read as a repair the worker never asked for.
    assert dead["retry_number"] == retried["retry_number"] == 2

    usage = store.load_run(workspace_with_data, active.run["id"])["usage"]
    assert usage["llm_turns"] == 2


def test_the_retry_stops_after_one_more_try(workspace_with_data, monkeypatch):
    """Two tries is the whole bet. A third pays again for an unchanged ask."""
    active, calls = _no_output_gateway(
        workspace_with_data,
        monkeypatch,
        {"content": "", "finish_reason": "length", "usage": {"completion_tokens": 100}},
    )

    with pytest.raises(ModelResponseUnusable):
        active.model_gateway.complete("[agent:rcm]\nDraft it", "payload")

    assert len(calls) == 2


def test_a_limit_or_transport_failure_is_not_retried_here(
    workspace_with_data, monkeypatch
):
    """Only an absent answer is worth asking for twice.

    ``LLMError`` arrives having already exhausted the transport's own attempts,
    and asking again at this level would multiply them.
    """
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(kwargs)
        raise llm.LLMError("provider refused")

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "empty-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)

    with pytest.raises(llm.LLMError):
        active.model_gateway.complete("[agent:rcm]\nDraft it", "payload")

    assert len(calls) == 1


def test_a_worker_kind_with_its_own_reasoning_budget_sends_it(
    workspace_with_data, monkeypatch
):
    """Attribute classification is a lookup, and is budgeted like one.

    Call ``c810f13`` spent 56,944 of its 65,853 completion tokens reasoning
    about a turn that was, in part, choosing values from a closed list.
    """
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(kwargs)
        return {"content": "{}", "usage": {"completion_tokens": 1}}

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "empty-test", "model": "model"},
    )
    active = _base_runner(workspace_with_data)

    active.model_gateway.complete(
        "[agent:rcm]\nClassify",
        "payload",
        {"context_metrics": {"worker_kind": "rcm_attributes"}},
    )
    active.model_gateway.complete(
        "[agent:apm]\nDraft",
        "payload",
        {"context_metrics": {"worker_kind": "apm"}},
    )

    assert calls[0]["reasoning"] == "low"
    assert llm._reasoning_parameters("low") == {"reasoning": {"max_tokens": 2048}}
    # The gateway applies the budget and does not decide it: which kinds get
    # what is domain policy, and lives beside the prompts rather than here.
    assert reasoning_policy.budget_for("rcm_attributes") == "low"
    # Absent from the table is not a budget of zero: the memorandum turn is
    # judgement end to end and keeps whatever the operator configured.
    assert "reasoning" not in calls[1]


def test_no_output_does_not_spend_the_worker_repair_allowance(
    workspace_with_data, monkeypatch
):
    """A response that does not exist is not a response a repair can correct.

    The repair loop turns on ``WorkerResponseValidationError``. This is not one,
    so the worker stops on the first dead turn instead of paying for a second
    that has no more information than the first.
    """
    from app.agent.workers import WORKERS

    active, calls = _no_output_gateway(
        workspace_with_data,
        monkeypatch,
        {"content": "", "finish_reason": "length", "usage": {"completion_tokens": 100}},
    )
    definition = WORKERS.get("planning.apm")
    assert definition.repair_policy.max_repair_attempts >= 1, "a repair is on offer"

    from test_agent_planning_worker import _request

    with pytest.raises(ModelResponseUnusable):
        WORKERS.execute(_request(), active.model_gateway)

    # Two provider tries, both of them the same ask. The gateway's own retry
    # is not a repair: a repair would carry a corrected prompt quoting the
    # response it is fixing, and there is no response here to quote.
    assert len(calls) == 2
    assert calls[0]["messages"] == calls[1]["messages"]
