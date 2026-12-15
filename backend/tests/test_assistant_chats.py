import json

import pytest

from app import workspace_manifest

from app import assistant_chats, llm, workspaces
from app.agent import routing, store


def configured(monkeypatch):
    monkeypatch.setattr(llm, "status", lambda: {"configured": True, "provider": "fake", "model": "fake"})
    monkeypatch.setattr(llm, "agent_status", lambda: {"configured": True, "provider": "fake", "model": "fake"})


def test_chat_crud_title_and_safe_delete(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    assert chat["title"] == "New chat"
    assert assistant_chats.list_chats(ws)["chats"][0]["id"] == chat["id"]

    renamed = assistant_chats.update_chat(ws, chat["id"], {"title": "Duplicate payment review"})
    assert renamed["title"] == "Duplicate payment review"
    assert renamed["title_source"] == "user"
    with pytest.raises(Exception, match="Invalid chat id"):
        assistant_chats.get_chat(ws, "../workspace.json")

    assistant_chats.delete_chat(ws, chat["id"])
    assert assistant_chats.list_chats(ws)["chats"] == []
    assert workspace_manifest.exists(ws.root)


def test_a_typed_message_is_durable_and_idempotent(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched: list[dict] = []

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.append({"command": dict(command), "context": dict(context or {})})
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id, context=context)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    first = assistant_chats.send_message(ws, chat["id"], {
        "content": "What tables are available?", "intent": "auto", "mode": "auto",
        "request_id": "request-first", "source": "composer",
    })
    duplicate = assistant_chats.send_message(ws, chat["id"], {
        "content": "This must not be used", "intent": "auto", "mode": "auto",
        "request_id": "request-first", "source": "composer",
    })

    assert duplicate["outcome"] == first["outcome"]
    assert len(launched) == 1
    # A turn of the chat's agent: the steering loop, continuing this chat.
    assert launched[0]["command"]["source"] == store.LOOP_COMMAND_SOURCE
    assert launched[0]["command"]["text"] == "What tables are available?"
    assert launched[0]["context"]["chat_conversation"] is True
    restored = assistant_chats.get_chat(ws, chat["id"])
    assert restored["title"] == "What tables are available?"

def test_artifact_sidecar_edit_rerun_and_revision_conflict(workspace_with_data):
    from app import chat_conversation

    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    [artifact_id] = chat_conversation.write_artifacts(ws, chat["id"], "run:20261211-000000-aaaaaa", [{
        "id": "temporary", "tool": "run_python", "title": "Totals", "table": None,
        "kind": "python", "spec": {"code": "result = transactions.head(1)"},
        "viz": {"type": "table"}, "frame": {"columns": [], "dtypes": [], "rows": []},
        "total_rows": 0, "error": None, "code": "result = transactions.head(1)", "stdout": None,
    }])
    artifact = assistant_chats._artifact(ws, chat["id"], artifact_id)
    updated = assistant_chats.update_artifact(
        ws, chat["id"], artifact["id"], {"code": "result = transactions.head(2)"}, artifact["revision"],
    )
    with pytest.raises(assistant_chats.RevisionConflict):
        assistant_chats.update_artifact(ws, chat["id"], artifact["id"], {"title": "Stale"}, artifact["revision"])

    rerun = assistant_chats.rerun_artifact(ws, chat["id"], artifact["id"], updated["revision"])
    with pytest.raises(assistant_chats.RevisionConflict):
        assistant_chats.export_artifact_frame(ws, chat["id"], artifact_id, artifact["revision"])
    exported = assistant_chats.export_artifact_frame(ws, chat["id"], artifact_id, rerun["revision"])
    assert exported.height == 2
    assert rerun["total_rows"] == 2
    assert rerun["revision"] == updated["revision"] + 1

def test_explicit_action_starts_linked_schema_v2_run(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Start data analysis work for this engagement.", "intent": "act", "mode": "permission",
        "request_id": "request-action", "source": "shortcut", "goal_template": "data_analysis",
    })
    assert result["outcome"]["kind"] == "run_started"
    assert launched["chat_id"] == chat["id"]
    assert launched["source_message_id"].startswith("msg_")
    linked = store.load_run(ws, result["outcome"]["run_id"])
    assert linked["chat_id"] == chat["id"]
    assert any(item["type"] == "run" for item in result["chat"]["transcript"])


def test_next_step_action_forwards_declared_outcomes(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    assistant_chats.send_message(ws, chat["id"], {
        "content": "Generate each executable test the RCM rows need.",
        "intent": "act", "mode": "auto", "request_id": "request-next-step",
        "source": "shortcut", "requested_outcomes": ["tests.specified"],
    })

    assert launched["requested_outcomes"] == ["tests.specified"]


def test_planning_action_passes_structured_run_context(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.update(command=command, context=context)
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Update planning from selected policies", "intent": "act", "mode": "auto",
        "request_id": "request-planning-context", "source": "tab_button",
        "goal_template": "planning", "run_context": {"document_ids": ["doc-1", "doc-2"]},
    })

    assert result["outcome"]["kind"] == "run_started"
    assert launched["command"]["goal_template"] == "planning"
    assert launched["context"] == {"document_ids": ["doc-1", "doc-2"]}


def test_finding_draft_tab_button_keeps_selected_observation_scope(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.update(command=command, context=context)
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    assistant_chats.send_message(ws, chat["id"], {
        "content": "Draft a finding from observation OBS-1.",
        "intent": "act", "mode": "auto", "request_id": "request-finding-scope",
        "source": "tab_button", "goal_template": "finding_draft",
        "run_context": {"observation_id": "OBS-1"},
    })

    assert launched["command"]["goal_template"] == "finding_draft"
    assert launched["command"]["target_refs"] == ["observation:OBS-1"]
    assert launched["context"] == {"observation_id": "OBS-1"}


def test_finding_draft_tab_button_scopes_a_redraft_to_the_named_finding(
    workspace_with_data, monkeypatch
):
    """Accepting a consolidation redrafts the lead by naming it.

    ``finding_id`` is a declared scope key for the template, so the Findings
    page's redraft reaches the capability as a ``finding:`` ref rather than
    being refused as an undeclared key and leaving the lead's narrative
    reading as one member's draft.
    """
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.update(command=command, context=context)
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Redraft finding F-1 from its consolidated observations.",
        "intent": "act", "mode": "auto", "request_id": "request-finding-redraft",
        "source": "tab_button", "goal_template": "finding_draft",
        "run_context": {"finding_id": "F-1"},
    })

    assert result["outcome"]["kind"] != "error"
    assert launched["command"]["target_refs"] == ["finding:F-1"]


def test_finding_draft_tab_button_scopes_a_batch_to_named_rcm_rows(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.update(command=command, context=context)
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    assistant_chats.send_message(ws, chat["id"], {
        "content": "Draft findings for 2 RCM rows with undrafted exceptions.",
        "intent": "act", "mode": "auto", "request_id": "request-finding-batch",
        "source": "tab_button", "goal_template": "finding_draft",
        "run_context": {"rcm_ids": ["RCM-1", "RCM-2"]},
    })

    assert launched["command"]["target_refs"] == ["rcm:RCM-1", "rcm:RCM-2"]


def _capture_launch(monkeypatch) -> dict:
    launched: dict = {}

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.update(command=command, context=context)
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    return launched


@pytest.mark.parametrize(
    ("action", "mode"),
    [("analyze", "reuse_existing"), ("refresh", "force"), ("revise_vocabulary", "force")],
)
def test_document_analysis_tab_button_carries_its_action_and_documents(
    workspace_with_data, monkeypatch, action, mode
):
    """The Documents tab's buttons once started runs the chat never saw."""

    ws = workspace_with_data
    configured(monkeypatch)
    launched = _capture_launch(monkeypatch)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Analyse invoice.pdf.",
        "intent": "act", "mode": "auto", "request_id": f"request-doc-{action}",
        "source": "tab_button", "command": "analyze_documents",
        "run_context": {
            "document_ids": ["DOC-1"], "action": action,
            "full_visual_document_ids": ["DOC-1"],
        },
    })

    assert result["outcome"]["kind"] != "error"
    assert launched["command"]["target_refs"] == ["document:DOC-1"]
    assert launched["command"]["generation_mode"] == mode
    assert launched["context"]["full_visual_document_ids"] == ["DOC-1"]


def test_document_analysis_tab_button_rejects_an_unknown_action(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    _capture_launch(monkeypatch)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Analyse invoice.pdf.",
        "intent": "act", "mode": "auto", "request_id": "request-doc-bad-action",
        "source": "tab_button", "command": "analyze_documents",
        "run_context": {"document_ids": ["DOC-1"], "action": "rebuild_everything"},
    })

    assert result["outcome"]["kind"] == "error"


def test_report_regenerate_requests_only_the_report(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = _capture_launch(monkeypatch)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Redraft the audit report.",
        "intent": "act", "mode": "auto", "request_id": "request-report-redraft",
        "source": "tab_button", "requested_outcomes": ["report.working_draft"],
        "run_context": {"generation_mode": "force", "requested_only": True},
    })

    assert result["outcome"]["kind"] != "error"
    assert launched["command"]["requested_outcomes"] == ["report.working_draft"]
    assert launched["command"]["generation_mode"] == "force"
    assert launched["context"]["requested_only"] is True


def test_finding_draft_batch_rejects_a_malformed_row_list(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    chat = assistant_chats.create_chat(ws)

    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Draft findings for the rows with undrafted exceptions.",
        "intent": "act", "mode": "auto", "request_id": "request-finding-batch-bad",
        "source": "tab_button", "goal_template": "finding_draft",
        "run_context": {"rcm_ids": "RCM-1"},
    })

    assert result["outcome"]["kind"] == "error"
    assert "rcm_ids" in result["outcome"]["message"]


def test_run_projection_uses_durable_activity_instead_of_coarse_status(workspace_with_data):
    run = store.new_command_run(
        workspace_with_data, "auto",
        {"source": "chat", "text": "prepare planning"},
    )
    run["status"] = "executing"
    run["started"] = store.utcnow()
    run["activity_revision"] = 4
    run["activity"] = {
        "phase": "planning.documents", "label": "Analyzing documents",
        "detail": "Procurement policy.docx", "current": 2, "total": 7,
        "attempt": 1, "task_id": "planning:context", "action_id": None,
        "started_at": store.utcnow(), "updated_at": store.utcnow(),
        "waiting_on": "model", "model_calls_active": 1,
        "model_started_at": store.utcnow(),
    }

    projection = assistant_chats._run_projection(run)

    assert projection["current_activity"] == (
        "Analyzing documents (2/7) — Procurement policy.docx"
    )
    assert projection["activity_revision"] == 4
    assert projection["activity"]["waiting_on"] == "model"
    assert projection["duration_ms"] is not None


def test_slash_command_never_reaches_the_model(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    def fail(*args, **kwargs):
        raise AssertionError("a slash command must not spend a model turn")

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    # No model turn: the message never becomes a turn of the chat's agent.
    monkeypatch.setattr(assistant_chats, "_process_agent_message", fail)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "/generate apm", "intent": "auto", "mode": "auto",
        "request_id": "request-slash-apm", "source": "composer",
    })

    assert result["outcome"]["kind"] == "run_started"
    assert launched["goal_template"] == "apm_only"
    assert result["chat"]["messages"][0]["resolved_intent"] == "act"


def test_run_analyses_command_requests_execution_only(workspace_with_data, monkeypatch):
    """"Run the saved analyses" executes; it does not invite new definitions."""
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    monkeypatch.setattr(
        assistant_chats, "_process_agent_message",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model turn")),
    )
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "/run analyses", "intent": "auto", "mode": "auto",
        "request_id": "request-slash-run-analyses", "source": "composer",
    })

    assert result["outcome"]["kind"] == "run_started"
    assert launched["goal_template"] == "analysis_execution"
    assert routing.template_outcomes("analysis_execution") == ["analysis.executed"]


def test_analysis_tab_can_scope_a_run_to_the_tables_on_screen(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None, **kwargs):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Analyse the data in this workspace.", "intent": "act", "mode": "auto",
        "request_id": "request-scoped-analysis", "source": "tab_button",
        "goal_template": "data_analysis",
        "run_context": {"tables": ["transactions"]},
    })

    assert result["outcome"]["kind"] == "run_started"
    # Scope travels as target refs, which is what the analysis capabilities read.
    assert launched["target_refs"] == ["table:transactions"]


def test_generate_rcm_slash_command_starts_rcm_run(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "/generate rcm", "intent": "auto", "mode": "auto",
        "request_id": "request-slash-rcm", "source": "composer",
    })

    assert result["outcome"]["kind"] == "run_started"
    assert launched["goal_template"] == "rcm_only"


def test_status_slash_command_is_deterministic_and_does_not_start_a_run(
    workspace_with_data, monkeypatch,
):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)

    def fail(*args, **kwargs):
        raise AssertionError("/status must not call a model or start a run")

    monkeypatch.setattr(assistant_chats.llm, "chat", fail)
    # No model turn: the message never becomes a turn of the chat's agent.
    monkeypatch.setattr(assistant_chats, "_process_agent_message", fail)
    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fail)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "/status", "intent": "auto", "mode": "auto",
        "request_id": "request-slash-status", "source": "composer",
    })

    assert result["outcome"]["kind"] == "status"
    assert store.list_runs(ws) == []
    reply = result["chat"]["messages"][-1]
    assert reply["kind"] == "text"
    assert reply["resolved_intent"] == "ask"
    assert "## Audit status" in reply["content"]
    assert "Planning" in reply["content"]


def test_unknown_slash_command_asks_for_clarification(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "/nonexistent-command", "intent": "auto", "mode": "auto",
        "request_id": "request-slash-unknown", "source": "composer",
    })

    assert result["outcome"]["kind"] == "clarification_requested"
    reply = result["chat"]["messages"][-1]
    assert reply["kind"] == "clarification"
    assert "Unknown command" in reply["content"]


def test_explicit_command_field_resolves_goal_template(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Prepare document tests for this engagement.", "intent": "auto", "mode": "auto",
        "request_id": "request-command-field", "source": "tab_button",
        "command": "prepare_document_tests",
    })

    assert result["outcome"]["kind"] == "run_started"
    assert launched["goal_template"] == "document_test_preparation"
    assert result["chat"]["messages"][0]["resolved_intent"] == "act"


def test_command_field_rejects_conflicting_goal_template(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    chat = assistant_chats.create_chat(ws)
    with pytest.raises(Exception, match="Use either command or goal_template"):
        assistant_chats.send_message(ws, chat["id"], {
            "content": "Prepare document tests.", "intent": "auto", "mode": "auto",
            "request_id": "request-command-conflict", "source": "tab_button",
            "command": "prepare_document_tests", "goal_template": "document_test_preparation",
        })


def test_unknown_command_field_is_rejected(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    chat = assistant_chats.create_chat(ws)
    with pytest.raises(Exception, match="Unknown command"):
        assistant_chats.send_message(ws, chat["id"], {
            "content": "Do something.", "intent": "auto", "mode": "auto",
            "request_id": "request-command-unknown", "source": "tab_button",
            "command": "not_a_real_command",
        })


def test_exact_command_phrase_starts_a_run_without_a_model_turn(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None):
        launched.update(command)
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    def fail(*args, **kwargs):
        raise AssertionError("an exact command phrase must not spend a model turn")

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    # No model turn: the message never becomes a turn of the chat's agent.
    monkeypatch.setattr(assistant_chats, "_process_agent_message", fail)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Generate the audit report.", "intent": "auto", "mode": "auto",
        "request_id": "request-phrase-report", "source": "composer",
    })

    assert result["outcome"]["kind"] == "run_started"
    assert launched["goal_template"] == "report"
    assert launched["source"] == "goal_template"


def test_text_merely_mentioning_a_command_is_a_turn_not_a_template(workspace_with_data, monkeypatch):
    """The phrase table is whole-message, so a question about an artifact is
    still a question: the chat's agent reads it, no report run starts."""

    ws = workspace_with_data
    configured(monkeypatch)
    launched: list[dict] = []

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.append({"command": dict(command), "context": dict(context or {})})
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id, context=context)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    assistant_chats.send_message(ws, chat["id"], {
        "content": "Tell me about the audit report.", "intent": "auto", "mode": "auto",
        "request_id": "request-phrase-mention", "source": "composer",
    })

    [only] = launched
    assert only["command"]["source"] == store.LOOP_COMMAND_SOURCE
    assert not only["command"].get("goal_template")

def test_an_explicit_ask_is_a_read_only_turn(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched: list[dict] = []

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.append({"command": dict(command), "context": dict(context or {})})
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id, context=context)
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    assistant_chats.send_message(ws, chat["id"], {
        "content": "How many tables are there?", "intent": "ask", "mode": "auto",
        "request_id": "request-explicit-ask", "source": "composer",
    })
    assistant_chats.send_message(ws, chat["id"], {
        "content": "And how many documents?", "intent": "auto", "mode": "auto",
        "request_id": "request-auto", "source": "composer",
    })

    assert launched[0]["context"]["read_only"] is True
    assert "read_only" not in launched[1]["context"]

def test_pending_turn_is_recovered_as_failed(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    path = assistant_chats._chat_path(ws, chat["id"])
    record = json.loads(path.read_text(encoding="utf-8"))
    record["messages"].append({"id": "msg_deadbeefcafe", "state": "pending", "content": "Interrupted"})
    path.write_text(json.dumps(record), encoding="utf-8")
    restored = assistant_chats.get_chat(ws, chat["id"])
    assert restored["messages"][0]["state"] == "failed"
    assert "Interrupted before completion" in restored["messages"][0]["error"]


# --------------------------------------------------------------------------- #
# A Redraft button naming one test (step 2)
# --------------------------------------------------------------------------- #
def test_a_redraft_button_carries_the_test_ref_and_the_force(
    workspace_with_data, monkeypatch
):
    """Force travels with the command, not inferred from the sentence on it."""
    ws = workspace_with_data
    configured(monkeypatch)
    launched = {}

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.update(command=command, context=context)
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    assistant_chats.send_message(ws, chat["id"], {
        "content": "Data test DAT-1 does not look right; redraft it.",
        "intent": "act", "mode": "auto", "request_id": "request-redraft",
        "source": "tab_button",
        "requested_outcomes": ["tests.specified"],
        "run_context": {
            "target_refs": ["datatest:DAT-1"],
            "generation_mode": "force",
        },
    })

    assert launched["command"]["target_refs"] == ["datatest:DAT-1"]
    assert launched["command"]["generation_mode"] == "force"


def test_a_requested_outcomes_message_rejects_an_unknown_generation_mode(
    workspace_with_data, monkeypatch
):
    ws = workspace_with_data
    configured(monkeypatch)
    chat = assistant_chats.create_chat(ws)

    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Redraft it.",
        "intent": "act", "mode": "auto", "request_id": "request-bad-mode",
        "source": "tab_button",
        "requested_outcomes": ["tests.specified"],
        "run_context": {"target_refs": ["datatest:DAT-1"], "generation_mode": "wipe"},
    })

    assert result["outcome"]["kind"] == "error"
    assert "generation_mode" in result["outcome"]["message"]


def test_a_requested_outcomes_message_still_refuses_an_undeclared_scope_key(
    workspace_with_data, monkeypatch
):
    """Scope, never a routing override: the allowed set is exactly two keys."""
    ws = workspace_with_data
    configured(monkeypatch)
    chat = assistant_chats.create_chat(ws)

    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Redraft it.",
        "intent": "act", "mode": "auto", "request_id": "request-bad-key",
        "source": "tab_button",
        "requested_outcomes": ["tests.specified"],
        "run_context": {"engine": "action"},
    })

    assert result["outcome"]["kind"] == "error"


# --------------------------------------------------------------------------- #
# The auditor's instruction: what a person typed travels with the run it starts,
# so every stage that declares an instruction source reads it.
# --------------------------------------------------------------------------- #
TYPED_REQUEST = "Analyse the data and test capture timeliness, dealing hours and segregation."


def _from_composer(content=TYPED_REQUEST, source="composer"):
    return {"id": "msg_1", "content": content, "source": source}


@pytest.fixture
def started_runs(monkeypatch):
    calls: list[dict] = []
    configured(monkeypatch)
    monkeypatch.setattr(assistant_chats, "_active_run", lambda workspace, summaries=None: None)

    def start(workspace, mode, command, parent_run_id=None, context=None):
        calls.append({"command": command, "context": dict(context or {})})
        return {"id": "20261107-000000-aaaaaa", "command": {"id": "cmd_1"}}

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", start)
    return calls


@pytest.mark.parametrize("content, source, expected", [
    (TYPED_REQUEST, "composer", TYPED_REQUEST),
    ("/analysis", "composer", ""),
    # A registered command phrase is the command itself, like a button.
    ("Generate the audit report.", "composer", ""),
    ("Run the saved analyses", "tab_button", ""),
    ("Run the saved analyses", "shortcut", ""),
    ("   ", "composer", ""),
])
def test_only_words_a_person_typed_are_an_instruction(content, source, expected):
    assert assistant_chats.auditor_instruction_of(_from_composer(content, source)) == expected


def test_a_typed_request_routed_to_a_template_carries_the_auditors_words(
    workspace_with_data, started_runs,
):
    assistant_chats._launch_command(
        workspace_with_data, "chat_1", _from_composer(), {"messages": []}, "auto",
        goal_template="data_analysis",
    )

    assert started_runs[0]["context"]["instruction"] == TYPED_REQUEST


def test_a_button_label_is_not_an_instruction(workspace_with_data, started_runs):
    assistant_chats._launch_command(
        workspace_with_data, "chat_1", _from_composer("Run the saved analyses", "tab_button"),
        {"messages": []}, "auto", goal_template="analysis_execution",
    )

    assert "instruction" not in started_runs[0]["context"]


def test_an_instruction_the_caller_supplied_is_kept(workspace_with_data, started_runs):
    assistant_chats._launch_command(
        workspace_with_data, "chat_1", _from_composer(), {"messages": []}, "auto",
        goal_template="data_analysis", run_context={"instruction": "Focus on segregation."},
    )

    assert started_runs[0]["context"]["instruction"] == "Focus on segregation."


def test_a_typed_message_is_its_own_instruction(workspace_with_data, started_runs):
    chat = assistant_chats.create_chat(workspace_with_data)
    assistant_chats.send_message(workspace_with_data, chat["id"], {
        "content": TYPED_REQUEST, "intent": "auto", "mode": "auto",
        "request_id": "request-verbatim", "source": "composer",
    })

    # The turn is given the auditor's words verbatim, never a paraphrase.
    assert started_runs[0]["command"]["text"] == TYPED_REQUEST

def test_every_goal_template_accepts_an_instruction_as_run_context(workspace_with_data, monkeypatch):
    seen: dict = {}

    def process(workspace, chat_id, user, record, mode, goal_template, run_kind,
                run_context, requested_outcomes, local_handler):
        seen["run_context"] = run_context
        return {"kind": "run_started"}

    monkeypatch.setattr(assistant_chats, "_process_message", process)
    chat = assistant_chats.create_chat(workspace_with_data)

    assistant_chats.send_message(workspace_with_data, chat["id"], {
        "content": "Draft the APM", "intent": "act", "request_id": "req_instruction_1",
        "goal_template": "apm_only", "run_context": {"instruction": "Focus on settlement."},
    })

    assert seen["run_context"] == {"instruction": "Focus on settlement."}


def test_apm_regenerate_redrafts_a_current_memorandum_and_nothing_upstream(workspace_with_data, monkeypatch):
    """The APM page's Regenerate sent a command that a command run creates as
    reuse_existing, so it found the current memorandum, scheduled nothing and
    reported success. As a forced requested outcome it redrafts that one stage."""
    from app.agent.routing import resolve_route

    ws = workspace_with_data
    ws.update_planning({"context": {"objective": "Assess procurement"}})
    ws.update_planning({"apm_markdown": "# Audit Planning Memorandum\n\n## Engagement\n\nAcme."})
    configured(monkeypatch)
    launched: dict = {}

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        run = store.new_command_run(workspace, mode, command, parent_run_id=parent_run_id, context=context)
        launched["run"] = run
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "Regenerate the audit planning memorandum.",
        "intent": "act", "mode": "auto", "request_id": "request-apm-regenerate",
        "source": "tab_button", "requested_outcomes": ["planning.apm_ready"],
        "run_context": {"generation_mode": "force", "requested_only": True},
    })
    assert result["outcome"]["kind"] != "error"

    run = launched["run"]
    assert resolve_route(workspaces.load_workspace(ws.id), run) == "workflow"
    stages = store.load_run(ws, run["id"])["workflow"]["stages"]
    assert [stage["capability"] for stage in stages] == ["planning.apm_ready"]
    assert stages[0]["scheduled_because"] == "forced"


def test_revise_slash_commands_accept_trailing_instruction(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    launched: list[dict] = []

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.append({"command": dict(command), "context": dict(context or {})})
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    monkeypatch.setattr(
        assistant_chats,
        "_process_agent_message",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("slash command must not call model")),
    )
    chat = assistant_chats.create_chat(ws)

    rcm_res = assistant_chats.send_message(ws, chat["id"], {
        "content": "/revise rcm merge duplicate vendor risks",
        "intent": "auto", "mode": "auto", "request_id": "req-slash-revise-rcm", "source": "composer",
    })
    assert rcm_res["outcome"]["kind"] == "run_started"
    assert launched[0]["command"]["goal_template"] == "rcm_revision"
    assert launched[0]["context"]["instruction"] == "merge duplicate vendor risks"

    apm_res = assistant_chats.send_message(ws, chat["id"], {
        "content": "/revise apm tighten the materiality scope",
        "intent": "auto", "mode": "auto", "request_id": "req-slash-revise-apm", "source": "composer",
    })
    assert apm_res["outcome"]["kind"] == "run_started"
    assert launched[1]["command"]["goal_template"] == "apm_revision"
    assert launched[1]["context"]["instruction"] == "tighten the materiality scope"

    # Commands that do not accept arguments still reject trailing text.
    bad_res = assistant_chats.send_message(ws, chat["id"], {
        "content": "/generate apm extra words",
        "intent": "auto", "mode": "auto", "request_id": "req-slash-bad-args", "source": "composer",
    })
    assert bad_res["outcome"]["kind"] == "clarification_requested"


def test_composer_document_context_forwards_to_document_analysis_and_loop(
    workspace_with_data, monkeypatch
):
    from app import documents as document_service

    ws = workspace_with_data
    doc = document_service.add_document(
        ws, "policy.txt", b"Approval limits require director sign-off above 5000."
    )
    configured(monkeypatch)
    launched: list[dict] = []

    def fake_start(workspace, mode, command, parent_run_id=None, context=None):
        launched.append({"command": dict(command), "context": dict(context or {})})
        run = store.new_command_run(
            workspace, mode, command, parent_run_id=parent_run_id, context=context
        )
        run["status"] = "completed"
        store.save_run(workspace, run)
        return run

    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fake_start)
    chat = assistant_chats.create_chat(ws)
    assistant_chats.update_chat(ws, chat["id"], {"document_ids": [doc["id"]]})

    res = assistant_chats.send_message(ws, chat["id"], {
        "content": "/analyze documents",
        "intent": "auto", "mode": "auto", "request_id": "req-doc-ctx-slash", "source": "composer",
    })
    assert res["outcome"]["kind"] == "run_started"
    assert launched[0]["context"]["document_ids"] == [doc["id"]]
    assert launched[0]["command"]["target_refs"] == [f"document:{doc['id']}"]

    # And a typed message, a turn of the chat's agent, carries them and the view.
    view = {"surface": "tables", "label": "transactions", "ref": "table:transactions"}
    res_loop = assistant_chats.send_message(ws, chat["id"], {
        "content": "Does this policy change our RCM?",
        "intent": "auto", "mode": "auto", "request_id": "req-doc-ctx-loop", "source": "composer",
        "ui_context": view,
    })
    assert res_loop["outcome"]["kind"] == "run_started"
    assert launched[1]["context"]["document_ids"] == [doc["id"]]
    assert launched[1]["context"]["ui_context"]["ref"] == "table:transactions"


def test_get_chat_can_skip_suggestions_for_lightweight_refreshes(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    from app.agent import capabilities as audit_capabilities

    called = {"workflow_state": 0}
    real_ws = audit_capabilities.workflow_state

    def spy_workflow_state(workspace, scope=None, **kwargs):
        called["workflow_state"] += 1
        return real_ws(workspace, scope, **kwargs)

    monkeypatch.setattr(audit_capabilities, "workflow_state", spy_workflow_state)

    light = assistant_chats.get_chat(ws, chat["id"], include_suggestions=False)
    assert called["workflow_state"] == 0
    assert light["suggestions"] is None
    assert light["guided_workflows"] is None

    full = assistant_chats.get_chat(ws, chat["id"], include_suggestions=True)
    assert called["workflow_state"] == 1
    assert isinstance(full["suggestions"], list)


def test_mention_candidates_include_workspace_tables(workspace_with_data):
    mentions = assistant_chats.mention_candidates(workspace_with_data, query="transactions")
    assert any(item["ref"] == "table:transactions" for item in mentions)

def test_stream_route_runs_the_send_under_the_callers_principal(workspace_with_data, monkeypatch):
    import asyncio
    from app import auth
    from app.routes import assistant_chat_routes

    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    seen_principal: list[str] = []

    def send_message(workspace, chat_id, payload):
        seen_principal.append(auth.current_principal().id)
        return {"outcome": {"kind": "run_started"}, "chat": assistant_chats.get_chat(workspace, chat_id)}

    monkeypatch.setattr(assistant_chats, "send_message", send_message)
    monkeypatch.setattr(assistant_chat_routes.workspaces, "load_workspace", lambda _wid: ws)
    monkeypatch.setenv("AUTH_MODE", "multi_user")

    class _DummyRequest:
        async def is_disconnected(self) -> bool:
            return False

    async def exercise() -> list[str]:
        custom = auth.Principal(user_id="usr_stream_ctx")
        with auth.principal_scope(custom):
            response = await assistant_chat_routes.send_message_stream(
                ws.id, chat["id"], _DummyRequest(),
                {"content": "Hello", "intent": "auto", "mode": "auto", "request_id": "req-stream-1"},
            )
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(exercise())
    assert seen_principal == ["usr_stream_ctx"]
    assert any(str(chunk).startswith("event: done") for chunk in chunks)

def test_mention_candidates_do_not_starve_artifacts_and_store_prunes_waiters(workspace_with_data):
    import asyncio
    from app.agent import store
    from app.agent.runtime import interactions
    from app.routes import agent_routes

    ws = workspace_with_data
    ws.add_rcm({"risk": "Unapproved payments", "control": "Dual sign-off", "assertion": "Authorization"})
    for idx in range(35):
        ws.add_table(f"extra_table_{idx}.csv", b"id\n1\n")

    # Even with 36+ tables and a small limit, artifacts still appear.
    initial = assistant_chats.mention_candidates(ws, query="", limit=20)
    assert any(item["kind"] == "rcm" for item in initial)
    assert any(item["kind"] == "table" for item in initial)

    # Querying specifically for the RCM row finds it.
    queried = assistant_chats.mention_candidates(ws, query="Unapproved", limit=10)
    assert any(item["kind"] == "rcm" for item in queried)

    # list_runs returns deep copies so mutating nested dicts never poisons cache.
    run = store.new_command_run(ws, "auto", {"source": "chat", "text": "Review"})
    first = store.list_runs(ws)
    first[0]["usage"]["llm_turns"] = 9999
    second = store.list_runs(ws)
    assert second[0]["usage"]["llm_turns"] != 9999

    # Offline approval submission marks the run interrupted before appending
    # approval_response_stored, and the live SSE stream closes immediately
    # (well below the 15 s heartbeat) and prunes its waiter registration.
    run["status"] = "awaiting_approval"
    run["approvals"].append({
        "id": "apr_test_1",
        "kind": "rcm",
        "status": "pending",
        "items": [],
    })
    store.save_run(ws, run)

    class _DummyRequest:
        headers: dict = {}

        async def is_disconnected(self) -> bool:
            return False

    async def check_sse_closes_immediately():
        response = await agent_routes.run_events(ws.id, run["id"], _DummyRequest(), cursor=0)
        gen = response.body_iterator

        async def collect():
            frames = []
            async for chunk in gen:
                frames.append(chunk)
            return frames

        task = asyncio.create_task(collect())
        await asyncio.sleep(0.05)
        interactions.submit_approval_response(ws, run["id"], "apr_test_1", [], handle=None)
        frames = await asyncio.wait_for(task, timeout=2.0)
        joined = "".join(frames)
        assert "event: approval_response_stored" in joined
        assert "event: stream_end" in joined
        assert run["id"] not in store._async_event_waiters

    asyncio.run(check_sse_closes_immediately())


@pytest.mark.parametrize("content", ["run all data tests", "Run the data tests.", "/run data tests"])
def test_running_the_data_tests_is_local_and_starts_no_run(workspace_with_data, monkeypatch, content):
    from app import data_tests

    ws = workspace_with_data
    test = data_tests.create(ws, {
        "title": "Duplicate invoices", "objective": "Find duplicate invoice numbers",
        "engine": "analytics", "table_refs": ["transactions"],
        "spec": {"test_id": "duplicates", "params": {"columns": ["invoice_no"]}},
    })
    chat = assistant_chats.create_chat(ws)

    def fail(*args, **kwargs):
        raise AssertionError("running the data tests must not call a model or start a run")

    monkeypatch.setattr(assistant_chats.llm, "chat", fail)
    # No model turn: the message never becomes a turn of the chat's agent.
    monkeypatch.setattr(assistant_chats, "_process_agent_message", fail)
    monkeypatch.setattr(assistant_chats.runner, "start_command_run", fail)
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": content, "intent": "auto", "mode": "auto",
        "request_id": "request-run-data-tests", "source": "composer",
    })

    assert store.list_runs(ws) == []
    assert result["outcome"]["data_tests"] == "ran"
    assert result["outcome"]["completed"] == 1
    reply = result["chat"]["messages"][-1]
    assert reply["resolved_intent"] == "act"
    assert test["id"] in reply["content"]
    stored = next(item for item in ws.reload().data_tests if item["id"] == test["id"])
    assert stored["last_run"]["exception_count"] > 0


def test_running_the_data_tests_waits_for_a_live_run(workspace_with_data, monkeypatch):
    from app import data_tests

    ws = workspace_with_data
    data_tests.create(ws, {
        "title": "Duplicate invoices", "objective": "Find duplicate invoice numbers",
        "engine": "analytics", "table_refs": ["transactions"],
        "spec": {"test_id": "duplicates", "params": {"columns": ["invoice_no"]}},
    })
    chat = assistant_chats.create_chat(ws)
    monkeypatch.setattr(
        assistant_chats, "_active_run",
        lambda *args, **kwargs: {"id": "run-live", "status": "running", "actions": [], "plan": {}},
    )
    monkeypatch.setattr(
        data_tests, "run_all",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not run")),
    )
    result = assistant_chats.send_message(ws, chat["id"], {
        "content": "run all data tests", "intent": "auto", "mode": "auto",
        "request_id": "request-run-data-tests-busy", "source": "composer",
    })

    assert result["outcome"]["data_tests"] == "busy"
    assert "not run" in result["chat"]["messages"][-1]["content"]


# --------------------------------------------------------------------------- #
# Turns
# --------------------------------------------------------------------------- #
def _user_message(message_id: str, ordinal: int, at: str, run_id: str, kind: str = "run_started") -> dict:
    return {
        "id": message_id, "ordinal": ordinal, "role": "user", "kind": "text",
        "content": message_id, "created_at": at, "state": "complete",
        "outcome": {"kind": kind, "run_id": run_id},
    }


def _talking_run(ws, chat_id: str, source: str, said: list[tuple[str, str]]) -> dict:
    run = store.new_command_run(ws, "auto", {"source": "tab_button", "text": source})
    run.update(chat_id=chat_id, source_message_id=source, status="completed")
    run["messages"] = [{"role": "agent", "content": text, "at": at} for at, text in said]
    store.save_run(ws, run)
    return run


def test_a_run_still_talking_after_the_next_message_stays_in_its_turn(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    first = _talking_run(ws, chat["id"], "msg_first", [
        ("2026-12-11T10:00:01", "Working on the first."),
        # Said after the second message arrived: still the first turn's.
        ("2026-12-11T10:00:09", "The first is done."),
    ])
    second = _talking_run(ws, chat["id"], "msg_second", [("2026-12-11T10:00:06", "The second is done.")])
    path = assistant_chats._chat_path(ws, chat["id"])
    record = json.loads(path.read_text(encoding="utf-8"))
    record["messages"] = [
        _user_message("msg_first", 1, "2026-12-11T10:00:00", first["id"]),
        _user_message("msg_second", 2, "2026-12-11T10:00:05", second["id"]),
    ]
    record["next_ordinal"] = 3
    path.write_text(json.dumps(record), encoding="utf-8")

    view = assistant_chats.get_chat(ws, chat["id"], include_suggestions=False)
    said = [
        (item["turn_id"], item["content"])
        for item in view["transcript"]
        if item["type"] == "message"
    ]

    assert said == [
        ("msg_first", "msg_first"),
        ("msg_first", "Working on the first."),
        ("msg_first", "The first is done."),
        ("msg_second", "msg_second"),
        ("msg_second", "The second is done."),
    ]
    assert [(turn["id"], turn["run_ids"]) for turn in view["turns"]] == [
        ("msg_first", [first["id"]]),
        ("msg_second", [second["id"]]),
    ]
    # Each run's card closes its own turn.
    cards = [item for item in view["transcript"] if item["type"] == "run"]
    assert [card["turn_id"] for card in cards] == ["msg_first", "msg_second"]


def test_what_a_run_says_after_a_steering_message_sits_under_it(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    run = _talking_run(ws, chat["id"], "msg_start", [
        ("2026-12-11T10:00:01", "Starting."),
        ("2026-12-11T10:00:07", "Narrowed to the payables rows."),
    ])
    path = assistant_chats._chat_path(ws, chat["id"])
    record = json.loads(path.read_text(encoding="utf-8"))
    record["messages"] = [
        _user_message("msg_start", 1, "2026-12-11T10:00:00", run["id"]),
        _user_message("msg_steer", 2, "2026-12-11T10:00:05", run["id"], kind="steered"),
    ]
    record["next_ordinal"] = 3
    path.write_text(json.dumps(record), encoding="utf-8")

    view = assistant_chats.get_chat(ws, chat["id"], include_suggestions=False)
    turn_of = {item["content"]: item["turn_id"] for item in view["transcript"] if item["type"] == "message"}

    assert turn_of["Starting."] == "msg_start"
    assert turn_of["Narrowed to the payables rows."] == "msg_steer"


def _suggestion_stubs(monkeypatch, *, queue, steps):
    from app import sign_off
    from app.agent import narration

    monkeypatch.setattr(sign_off, "queue", lambda workspace: queue)
    monkeypatch.setattr(narration, "next_steps", lambda workspace, state=None: steps)


def test_what_a_person_owes_comes_first_and_opens_the_review_page(workspace_with_data, monkeypatch):
    _suggestion_stubs(
        monkeypatch,
        queue={"count": 3, "groups": [
            {"kind": "finding", "count": 2, "items": [
                {"title": "Split requisitions", "state": "changed_since"},
                {"title": "Self-approval", "state": "open"},
            ]},
            {"kind": "file", "count": 1, "items": [{"title": "Notes", "state": "open"}]},
        ]},
        steps=[
            {"label": "Run document tests", "reason": "4 unchecked", "capability": "doc_tests.executed",
             "requested_outcomes": ["doc_tests.executed"], "command": "run_document_tests"},
            {"label": "Draft findings", "reason": "", "capability": "findings.drafted",
             "requested_outcomes": ["findings.drafted"], "command": "draft_findings"},
        ],
    )

    cards = assistant_chats._chat_suggestions(workspace_with_data, {}, {}, {"messages": []})

    assert [card["label"] for card in cards] == ["Confirm 2 findings", "Sign off 1 file", "Run document tests"]
    assert cards[0]["destination"] == "review" and cards[0]["source"] == "review"
    assert cards[0]["reason"] == "1 changed since signed off · Split requisitions; Self-approval"


def test_the_agents_offers_last_only_until_the_next_message(workspace_with_data, monkeypatch):
    _suggestion_stubs(monkeypatch, queue={"count": 0, "groups": []}, steps=[])
    loop = {
        "id": "20261211-000000-aaaaaa", "engine": store.AGENT_ENGINE, "status": "completed",
        "created": "2026-12-11T10:00:00+00:00",
        "suggestions": [{"label": "Draft the matrix next", "requested_outcomes": ["planning.rcm_ready"]}],
    }
    asked_before = {"messages": [{"role": "user", "created_at": "2026-12-11T09:59:59+00:00"}]}
    asked_since = {"messages": [{"role": "user", "created_at": "2026-12-11T10:05:00+00:00"}]}

    offered = assistant_chats._chat_suggestions(workspace_with_data, {}, {loop["id"]: loop}, asked_before)
    later = assistant_chats._chat_suggestions(workspace_with_data, {}, {loop["id"]: loop}, asked_since)

    assert [card["label"] for card in offered] == ["Draft the matrix next"]
    assert later == []


def test_workflow_shortcuts_are_starters_and_skip_work_awaiting_review(workspace_with_data, monkeypatch):
    from app.agent import narration

    done = {"state": "satisfied"}
    state = {
        "analysis.summarized": done, "findings.drafted": done, "working_papers.generated": done,
        "report.working_draft": done, "audit.verified": {"state": "review_required"},
        "planning.apm_ready": done, "planning.rcm_ready": done, "tests.specified": done,
        "doc_tests.executed": {"state": "blocked"},
    }
    assert [item["label"] for item in narration.guided_workflows(state)] == ["Document tests"]

    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    record = assistant_chats._read(ws, chat["id"])
    record["messages"].append({
        "id": "msg_typed", "ordinal": 1, "role": "user", "kind": "text", "content": "hi",
        "created_at": "2026-12-11T10:00:00+00:00", "state": "complete",
    })
    from app.workspaces import write_json_atomic
    write_json_atomic(assistant_chats._chat_path(ws, chat["id"]), record)

    assert assistant_chats.get_chat(ws, chat["id"])["guided_workflows"] == []


def test_search_chat_messages_and_pin_before_pagination(workspace_with_data):
    ws = workspace_with_data
    first = assistant_chats.create_chat(ws)
    second = assistant_chats.create_chat(ws)
    assistant_chats.update_chat(ws, first["id"], {"pinned": True})
    assistant_chats.update_chat(ws, second["id"], {"title": "Payments"})
    page = assistant_chats.list_chats(ws, limit=1)
    assert page["chats"][0]["id"] == first["id"]
    assert page["chats"][0]["pinned"]
    assert page["next_cursor"] == 1
    with pytest.raises(workspaces.WorkspaceError, match="boolean"):
        assistant_chats.update_chat(ws, second["id"], {"pinned": "false"})
    assert assistant_chats.list_chats(ws, query="payMENT")["chats"][0]["id"] == second["id"]
    run = store.new_command_run(ws, "auto", {"text": "test", "chat_id": first["id"]})
    run["messages"] = [{"role": "agent", "content": "Three unpaid invoices."}]
    run["status"] = "completed"
    store.save_run(ws, run)
    matches = assistant_chats.list_chats(ws, query="UNPAID   invoices")["chats"]
    assert [row["id"] for row in matches] == [first["id"]]
    assert matches[0]["match"] == "Three unpaid invoices."


def test_trace_summary_omits_result_values():
    from app.agent.agent_loop import _trace_result

    assert _trace_result({"rows": [["private"]], "total_rows": 42, "truncated": True}) == (
        "total rows: 42 · truncated: True · 1 row returned"
    )
    assert "private" not in _trace_result({"private": "private"})

def test_chat_export_recomputes_beyond_saved_preview(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    [aid] = assistant_chats._write_artifacts(ws, chat["id"], "msg-results", [{
        "kind": "query", "title": "Customers", "table": "customers", "spec": {"page_size": 1},
        "frame": {"columns": ["id"], "rows": [["C1"]]},
    }])
    revision = assistant_chats._artifact(ws, chat["id"], aid)["revision"]
    full = assistant_chats.export_artifact_frame(ws, chat["id"], aid, revision)
    assert full.height == 3


def test_llm_title_names_new_chat_and_preserves_user_renames(workspace_with_data, monkeypatch):
    ws = workspace_with_data
    configured(monkeypatch)
    monkeypatch.setattr(assistant_chats, "LLM_TITLING_ENABLED", True)

    assert assistant_chats._clean_llm_title('Title: "Duplicate invoice check."') == "Duplicate invoice check"
    assert assistant_chats._clean_llm_title("New chat") is None

    calls: list[dict] = []

    def fake_chat(messages, **kwargs):
        calls.append({"messages": messages, "kwargs": kwargs})
        return {"content": '"Vendor approval matrix review."'}

    monkeypatch.setattr(llm, "chat", fake_chat)

    chat = assistant_chats.create_chat(ws)
    thread = assistant_chats._schedule_llm_title(
        ws, chat["id"], "Please check whether vendor approvals follow the delegation matrix.", None
    )
    assert thread is not None
    thread.join(timeout=5)

    updated = assistant_chats.get_chat(ws, chat["id"])
    assert updated["title"] == "Vendor approval matrix review"
    assert updated["title_source"] == "llm"
    assert calls[0]["kwargs"].get("reasoning") == "off"

    # A user-renamed chat must never be overwritten by an LLM title.
    renamed = assistant_chats.update_chat(ws, chat["id"], {"title": "My custom title"})
    assert renamed["title_source"] == "user"
    assert assistant_chats._apply_llm_title(ws, chat["id"], "Should not win") is False
    assert assistant_chats.get_chat(ws, chat["id"])["title"] == "My custom title"

    # Curated slash-command shortcuts skip LLM titling.
    from app.agent import commands as agent_commands
    first_cmd = next(iter(agent_commands.COMMANDS))
    assert assistant_chats._schedule_llm_title(ws, chat["id"], "Run command", first_cmd) is None
