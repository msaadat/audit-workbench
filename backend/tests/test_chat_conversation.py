"""One model conversation per chat, continued by every typed message."""

import json

from conftest import FakeAgentLLM, wait_run

from app import assistant_chats, chat_conversation, llm
from app.agent import store


def _finish(summary: str, call_id: str = "call_finish") -> dict:
    return {
        "content": "",
        "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": "finish", "arguments": json.dumps({"summary": summary})},
        }],
    }


# --------------------------------------------------------------------------- #
# The store
# --------------------------------------------------------------------------- #
def test_every_tool_call_gets_a_result_before_it_is_sent_again():
    messages = [
        {"role": "user", "content": "What is here?"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "function": {"name": "list_artifacts"}},
            {"id": "b", "function": {"name": "get_artifact"}},
        ]},
        {"role": "tool", "tool_call_id": "a", "content": "{}"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "f", "function": {"name": "finish"}},
        ]},
    ]

    completed = chat_conversation.complete_tool_calls(messages)

    assert [(m["role"], m.get("tool_call_id")) for m in completed] == [
        ("user", None), ("assistant", None), ("tool", "a"), ("tool", "b"),
        ("assistant", None), ("tool", "f"),
    ]
    assert completed[-1]["content"].startswith("Finished")
    assert completed[3]["content"].startswith("Not run")


def test_the_store_drops_the_oldest_whole_requests(monkeypatch):
    monkeypatch.setattr(chat_conversation, "MAX_STORED_CHARS", 2_000)
    messages = []
    for number in range(8):
        messages += [
            {"role": "user", "content": f"request {number}"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": f"c{number}", "function": {"name": "read"}}]},
            {"role": "tool", "tool_call_id": f"c{number}", "content": "x" * 300},
            {"role": "assistant", "content": f"answer {number}"},
        ]

    kept = chat_conversation.compact(messages)

    assert kept[0] == {"role": "user", "content": kept[0]["content"]}
    assert kept[0]["content"].startswith("request ")
    assert kept[-1]["content"] == "answer 7"
    assert len(json.dumps(kept)) <= 2_000
    # Never half a request: every call still has its result.
    assert chat_conversation.complete_tool_calls(kept) == kept


def test_a_button_run_is_written_into_the_conversation_once(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    chat_conversation.seed(ws, chat["id"], [])
    outcome = {"run_id": "20261211-000000-aaaaaa", "request": "/rcm", "answer": "Drafted 12 rows."}

    assert chat_conversation.record_outcomes(ws, chat["id"], [outcome]) == 1
    assert chat_conversation.record_outcomes(ws, chat["id"], [outcome]) == 0
    assert chat_conversation.load(ws, chat["id"])[-1] == {
        "role": "assistant", "content": "Drafted 12 rows.",
    }


# --------------------------------------------------------------------------- #
# The chat, with one agent
# --------------------------------------------------------------------------- #
def _send(ws, chat_id, content, request_id):
    return assistant_chats.send_message(
        ws, chat_id,
        {"content": content, "intent": "auto", "mode": "auto",
         "request_id": request_id, "source": "composer"},
    )


def test_a_typed_message_is_a_turn_of_the_chat_agent_that_remembers(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    monkeypatch.setenv("ASSISTANT_SINGLE_AGENT", "on")
    seen: list[list[dict]] = []
    answers = iter(["The engagement holds two tables.", "You asked what it holds; two tables."])

    def loop_turn(_user):
        return _finish(next(answers))

    fake = FakeAgentLLM({"agent:loop": loop_turn})

    def chat_llm(messages, **kwargs):
        system = str(messages[0].get("content") or "")
        assert system.startswith("[agent:"), "the coordinator must not be called"
        if system.startswith("[agent:loop]"):
            seen.append(messages)
        return fake(messages, **kwargs)

    monkeypatch.setattr(llm, "chat", chat_llm)
    monkeypatch.setattr(llm, "status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    monkeypatch.setattr(llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    chat = assistant_chats.create_chat(ws)

    first = _send(ws, chat["id"], "What does this engagement hold?", "request-one")["outcome"]
    run = wait_run(ws, first["run_id"])
    assert run["engine"] == store.AGENT_ENGINE
    assert run["command"]["text"] == "What does this engagement hold?"
    assert run["context"]["chat_conversation"] is True
    assert "conversation_seed" not in run["context"]

    second = _send(ws, chat["id"], "What did I just ask you?", "request-two")["outcome"]
    wait_run(ws, second["run_id"])

    # The second turn was sent the first, as the model had it.
    sent = seen[-1]
    said = [m.get("content") for m in sent if m.get("role") in ("user", "assistant")]
    assert "What does this engagement hold?" in said
    assert any("The engagement holds two tables." in str(text) for text in said)
    assert said[-1] == "What did I just ask you?"
    # And the finish call it ended on was answered before being sent again.
    assert chat_conversation.complete_tool_calls(sent[1:]) == sent[1:]


def test_an_explicit_ask_still_goes_to_the_read_only_coordinator(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    monkeypatch.setenv("ASSISTANT_SINGLE_AGENT", "on")
    calls = []

    def coordinator(messages, **kwargs):
        calls.append(messages)
        return {"content": "Two tables.", "finish_reason": "stop"}

    monkeypatch.setattr(llm, "chat", coordinator)
    monkeypatch.setattr(llm, "status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    chat = assistant_chats.create_chat(ws)

    result = assistant_chats.send_message(
        ws, chat["id"],
        {"content": "What does this hold?", "intent": "ask", "mode": "auto",
         "request_id": "request-ask", "source": "composer"},
    )

    assert result["outcome"]["kind"] == "answer"
    assert calls and not str(calls[0][0]["content"]).startswith("[agent:loop]")
    assert not chat_conversation.exists(ws, chat["id"])


def test_one_agent_chat_is_the_default_and_can_be_turned_off(monkeypatch):
    from app import assistant_settings

    monkeypatch.delenv("ASSISTANT_SINGLE_AGENT", raising=False)
    monkeypatch.setattr(assistant_settings, "_stored_document", lambda: {})
    assert assistant_settings.load_single_agent_chat() is True
    monkeypatch.setattr(assistant_settings, "_stored_document", lambda: {"single_agent_chat": False})
    assert assistant_settings.load_single_agent_chat() is False
    # The environment wins over what is stored.
    monkeypatch.setenv("ASSISTANT_SINGLE_AGENT", "on")
    assert assistant_settings.load_single_agent_chat() is True


def test_an_answer_in_prose_is_stored_once(monkeypatch, workspace_with_data):
    """A turn with no tool call is the answer; the close must not repeat it."""
    ws = workspace_with_data
    monkeypatch.setenv("ASSISTANT_SINGLE_AGENT", "on")
    fake = FakeAgentLLM({"agent:loop": {"content": "Two tables, nothing open."}})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(llm, "status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    monkeypatch.setattr(llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    chat = assistant_chats.create_chat(ws)

    outcome = _send(ws, chat["id"], "Anything open?", "request-prose")["outcome"]
    wait_run(ws, outcome["run_id"])

    stored = chat_conversation.load(ws, chat["id"])
    assert [m["role"] for m in stored] == ["user", "assistant"]
    assert stored[-1]["content"] == "Two tables, nothing open."


def _read_then_finish(summary):
    turns = iter([
        {"content": "", "tool_calls": [{
            "id": "call_read", "type": "function",
            "function": {"name": "list_artifacts", "arguments": "{}"},
        }]},
        _finish(summary),
    ])
    return lambda _user: next(turns)


def test_a_turn_that_only_read_is_drawn_as_its_reply(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    monkeypatch.setenv("ASSISTANT_SINGLE_AGENT", "on")
    fake = FakeAgentLLM({"agent:loop": _read_then_finish("Two tables are loaded.")})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(llm, "status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    monkeypatch.setattr(llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    chat = assistant_chats.create_chat(ws)

    outcome = _send(ws, chat["id"], "What is loaded?", "request-reply")["outcome"]
    wait_run(ws, outcome["run_id"])
    transcript = assistant_chats.get_chat(ws, chat["id"])["transcript"]

    card = next(item for item in transcript if item.get("type") == "run")
    assert card["conversational"] is True and card["acted"] is False
    assert card["reply_only"] is True
    reply = next(
        item for item in transcript
        if item.get("type") == "message" and item.get("run_id") == outcome["run_id"]
        and item["role"] == "assistant"
    )
    assert reply["content"] == "Two tables are loaded."
    # Its steps travel on it, and the finish call is the reply, not a step.
    assert [step["tool"] for step in reply["tool_trace"]] == ["list_artifacts"]


def test_a_turn_that_acted_keeps_its_card():
    run = {
        "id": "20261211-000000-aaaaaa", "engine": store.AGENT_ENGINE, "status": "completed",
        "context": {"chat_conversation": True}, "children": ["20261211-000001-bbbbbb"],
    }
    assert assistant_chats._conversational_turn(run) == (True, True)
    run.update(children=[], actions=[{"type": "edit_document_text", "status": "succeeded"}])
    assert assistant_chats._conversational_turn(run) == (True, True)
    run.update(actions=[], context={})
    assert assistant_chats._conversational_turn(run) == (False, False)
