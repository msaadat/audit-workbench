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


def _configure(monkeypatch, fake):
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(llm, "status", lambda: {"configured": True, "backend": "fake", "model": "fake"})
    monkeypatch.setattr(llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"})


def _tool(name: str, args: dict, call_id: str) -> dict:
    return {"content": "", "tool_calls": [{
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }]}


def _turns(*turns):
    queue = iter(turns)
    return lambda _user: next(queue)


def test_an_explicit_ask_is_a_read_only_turn_of_the_same_agent(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    offered: list[set[str]] = []
    results: list[str] = []
    fake = FakeAgentLLM({"agent:loop": _turns(
        _tool("run_outcomes", {"outcomes": ["planning.apm_ready"]}, "call_act"),
        _finish("Two tables; nothing was changed."),
    )})

    def chat_llm(messages, tools=None, **kwargs):
        if str(messages[0].get("content") or "").startswith("[agent:loop]"):
            offered.append({item["function"]["name"] for item in tools or []})
            results.extend(str(m.get("content")) for m in messages if m.get("role") == "tool")
        return fake(messages, tools=tools, **kwargs)

    _configure(monkeypatch, chat_llm)
    chat = assistant_chats.create_chat(ws)
    outcome = assistant_chats.send_message(
        ws, chat["id"],
        {"content": "What does this hold?", "intent": "ask", "mode": "auto",
         "request_id": "request-ask", "source": "composer"},
    )["outcome"]
    run = wait_run(ws, outcome["run_id"])

    assert run["engine"] == store.AGENT_ENGINE
    assert run["context"]["read_only"] is True
    # Offered reads and finish, nothing that changes the workspace.
    assert "finish" in offered[0] and "list_artifacts" in offered[0]
    assert not offered[0] & {"run_outcomes", "run_action", "create_file", "ask_auditor"}
    # A write the model names anyway is refused, and nothing starts.
    assert any("read-only question" in text for text in results)
    assert not run.get("children")
    # It is the chat's one conversation all the same.
    assert chat_conversation.load(ws, chat["id"])[0]["content"].startswith("What does this hold?")


def test_a_table_the_turn_computed_is_shown_on_its_reply(monkeypatch, workspace_with_data):
    import re

    from app.agent import agent_loop

    ws = workspace_with_data
    # A wide result is cut to the tool-result cap; its id must survive the cut.
    monkeypatch.setattr(agent_loop, "MAX_TOOL_RESULT_CHARS", 300)
    tool_results: list[str] = []
    state = {}

    def loop_turn(messages):
        if not state:
            state["asked"] = True
            return _tool("query_table", {"table": "transactions", "limit": 3}, "call_q")
        content = next(m["content"] for m in messages if m.get("role") == "tool")
        found = re.search(r'"result_id": "([^"]+)"', content)
        result = {"result_id": found.group(1) if found else None}
        tool_results.append(result.get("result_id"))
        return {"content": "", "tool_calls": [{
            "id": "call_finish", "type": "function",
            "function": {"name": "finish", "arguments": json.dumps({
                "summary": "Here are three transactions.",
                "show_results": [result.get("result_id")],
            })},
        }]}

    fake = FakeAgentLLM({})

    def chat_llm(messages, **kwargs):
        if str(messages[0].get("content") or "").startswith("[agent:loop]"):
            return loop_turn(messages)
        return fake(messages, **kwargs)

    _configure(monkeypatch, chat_llm)
    chat = assistant_chats.create_chat(ws)
    outcome = assistant_chats.send_message(
        ws, chat["id"],
        {"content": "Show me a few transactions.", "intent": "auto", "mode": "auto",
         "request_id": "request-table", "source": "composer"},
    )["outcome"]
    wait_run(ws, outcome["run_id"])

    assert tool_results and tool_results[0]
    restored = assistant_chats.get_chat(ws, chat["id"])
    reply = next(
        item for item in restored["transcript"]
        if item.get("type") == "message" and item.get("run_id") == outcome["run_id"]
        and item["role"] == "assistant"
    )
    [artifact_id] = reply["artifact_ids"]
    artifact = restored["artifacts"][artifact_id]
    assert artifact["tool"] == "query_table"
    assert artifact["total_rows"] >= 3


def test_a_citation_stands_only_where_its_excerpt_is_on_the_page(monkeypatch, workspace_with_data):
    from app import documents

    ws = workspace_with_data
    doc = documents.add_document(ws, "policy.txt", b"The finance director approves invoices before payment.")
    fake = FakeAgentLLM({"agent:loop": _turns({"content": "", "tool_calls": [{
        "id": "call_finish", "type": "function",
        "function": {"name": "finish", "arguments": json.dumps({
            "summary": "The finance director approves invoices [c2].",
            "citations": [
                {"document_id": doc["id"], "page": 1, "excerpt": "Text not on this page."},
                {"document_id": doc["id"], "page": 1,
                 "excerpt": "The finance director approves invoices before payment."},
                {"document_id": doc["id"], "page": 1, "excerpt": "The board approves all payments."},
            ],
        })},
    }]})})
    _configure(monkeypatch, fake)
    chat = assistant_chats.create_chat(ws)
    outcome = assistant_chats.send_message(
        ws, chat["id"],
        {"content": "Who approves invoices?", "intent": "auto", "mode": "auto",
         "request_id": "request-cite", "source": "composer"},
    )["outcome"]
    wait_run(ws, outcome["run_id"])

    reply = next(
        item for item in assistant_chats.get_chat(ws, chat["id"])["transcript"]
        if item.get("type") == "message" and item.get("run_id") == outcome["run_id"]
        and item["role"] == "assistant"
    )
    [citation] = reply["citations"]
    assert citation["source_id"] == doc["id"]
    assert "finance director" in citation["excerpt"]
    assert citation["chat_marker"] == "c2"
    assert citation["available"] is True


def test_an_answer_in_prose_is_stored_once(monkeypatch, workspace_with_data):
    """A turn with no tool call is the answer; the close must not repeat it."""
    ws = workspace_with_data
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


def test_a_planned_turn_is_not_reply_only():
    run = {
        "id": "20261211-000000-pppppp", "workspace_id": "ws-1", "mode": "auto",
        "created": "2026-12-11T00:00:00+00:00",
        "engine": store.AGENT_ENGINE, "status": "completed",
        "context": {"chat_conversation": True},
        "agent_plan": {"steps": [{"id": "step-1", "title": "Research macro", "status": "completed", "windows": []}]},
    }
    projection = assistant_chats._run_projection(run)
    assert projection["plan_steps"] == {"source": "agent", "count": 1}
    assert projection["reply_only"] is False


def test_superseded_progress_filter_keeps_real_reading_answers():
    assert assistant_chats._superseded_progress_line(
        "Reading the methodology pack, 73 universes, and your instruction for Risk assessment revision."
    ) is True
    assert assistant_chats._superseded_progress_line(
        "Reading 1 document for Requirement mapping. Also 4 retrieval candidates."
    ) is True
    assert assistant_chats._superseded_progress_line(
        "Reading the outsourcing policy confirms Board approval is required."
    ) is False


# --------------------------------------------------------------------------- #
# Reading, the way a coding agent reads
# --------------------------------------------------------------------------- #
def test_a_chat_turn_may_read_past_the_read_turn_limit(monkeypatch, workspace_with_data):
    """A question is answered by reading: paging a 55-gap register was told to
    decide after 22. A chat turn is bounded by its budgets, not a read count."""

    ws = workspace_with_data
    reads = [_tool("list_artifacts", {"limit": n}, f"call_{n}") for n in range(1, 8)]
    fake = FakeAgentLLM({"agent:loop": _turns(*reads, _finish("Seven pages read."))})
    _configure(monkeypatch, fake)
    chat = assistant_chats.create_chat(ws)

    outcome = _send(ws, chat["id"], "List everything, page by page.", "request-pages")["outcome"]
    run = wait_run(ws, outcome["run_id"])

    assert run["status"] == "completed"
    stored = chat_conversation.load(ws, chat["id"])
    assert stored[-1]["content"] == "Seven pages read."
    assert not any(
        "Decide now" in str(m.get("content")) for m in stored if m["role"] == "user"
    )


def test_the_same_read_again_is_marked_and_a_third_time_nudged(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    same = [_tool("list_artifacts", {"limit": 3}, f"call_{n}") for n in range(3)]
    fake = FakeAgentLLM({"agent:loop": _turns(*same, _finish("Nothing new there."))})
    _configure(monkeypatch, fake)
    chat = assistant_chats.create_chat(ws)

    outcome = _send(ws, chat["id"], "What is listed?", "request-repeat")["outcome"]
    wait_run(ws, outcome["run_id"])

    stored = chat_conversation.load(ws, chat["id"])
    results = [m["content"] for m in stored if m["role"] == "tool"]
    assert '"repeated"' not in results[0]
    assert results[1].startswith('{"repeated"') and results[2].startswith('{"repeated"')
    nudges = [
        m for m in stored
        if m["role"] == "user" and "same read three times" in str(m.get("content"))
    ]
    assert len(nudges) == 1


# --------------------------------------------------------------------------- #
# Charts, and results placed in the reply
# --------------------------------------------------------------------------- #
def _charting_turn(monkeypatch, ws, finish_args):
    """A turn that groups transactions by customer, then finishes as told."""
    import re

    seen: dict = {"tool_results": []}

    def loop_turn(messages):
        results = [m["content"] for m in messages if m.get("role") == "tool"]
        seen["tool_results"] = results
        if not results:
            return _tool("query_table", {
                "table": "transactions", "group_by": ["cust_id"],
                "aggregates": [{"column": "amount", "func": "sum"}, {"column": "invoice_no", "func": "count"}],
            }, "call_q")
        result_id = re.search(r'"result_id": "([^"]+)"', results[0]).group(1)
        seen["result_id"] = result_id
        args = finish_args(result_id, len(results))
        return _tool("finish", args, f"call_finish_{len(results)}")

    fake = FakeAgentLLM({})

    def chat_llm(messages, **kwargs):
        if str(messages[0].get("content") or "").startswith("[agent:loop]"):
            return loop_turn(messages)
        return fake(messages, **kwargs)

    _configure(monkeypatch, chat_llm)
    chat = assistant_chats.create_chat(ws)
    outcome = assistant_chats.send_message(ws, chat["id"], {
        "content": "Chart value and count by customer.", "intent": "auto", "mode": "auto",
        "request_id": "request-chart", "source": "composer",
    })["outcome"]
    wait_run(ws, outcome["run_id"])
    restored = assistant_chats.get_chat(ws, chat["id"])
    reply = next(
        item for item in restored["transcript"]
        if item.get("type") == "message" and item.get("run_id") == outcome["run_id"]
        and item["role"] == "assistant"
    )
    return seen, restored, reply


def test_a_result_is_charted_twice_and_placed_where_the_reply_says(monkeypatch, workspace_with_data):
    def finish(result_id, _attempt):
        return {
            "summary": (
                "C2 has the most value.\n\n```embed\nresult: " + result_id + "\n```\n\n"
                "And the most invoices.\n\n```embed\nresult: " + result_id + "\n```"
            ),
            "show_results": [
                {"result_id": result_id, "title": "Value by customer",
                 "chart": {"type": "hbar", "x": "cust_id", "y": ["amount_sum"]}},
                {"result_id": result_id, "title": "Invoices by customer",
                 "chart": {"type": "hbar", "x": "cust_id", "y": ["row_count"]}},
            ],
        }

    _, restored, reply = _charting_turn(monkeypatch, workspace_with_data, finish)

    first, second = reply["artifact_ids"]
    assert restored["artifacts"][first]["viz"] == {"type": "hbar", "x": "cust_id", "y": ["amount_sum"]}
    assert restored["artifacts"][second]["title"] == "Invoices by customer"
    # Each fence now names the artifact it became, in order.
    assert f"```embed\nartifact: {first}\n```" in reply["content"]
    assert f"```embed\nartifact: {second}\n```" in reply["content"]
    assert reply["content"].index(first) < reply["content"].index("most invoices") < reply["content"].index(second)
    assert "result:" not in reply["content"]


def test_a_chart_naming_a_column_the_result_lacks_is_refused_with_its_columns(
    monkeypatch, workspace_with_data
):
    def finish(result_id, attempt):
        column = "value" if attempt == 1 else "amount_sum"
        return {"summary": "Value by customer.", "show_results": [
            {"result_id": result_id, "chart": {"type": "hbar", "x": "cust_id", "y": [column]}},
        ]}

    seen, restored, reply = _charting_turn(monkeypatch, workspace_with_data, finish)

    refusal = seen["tool_results"][1]
    assert "'value' is not a column" in refusal and "amount_sum" in refusal
    [artifact_id] = reply["artifact_ids"]
    assert restored["artifacts"][artifact_id]["viz"]["y"] == ["amount_sum"]


def test_an_embedded_result_is_shown_even_when_not_listed(monkeypatch, workspace_with_data):
    def finish(result_id, _attempt):
        return {"summary": "Totals:\n\n```embed\nresult: " + result_id + "\ncaption: by customer\n```"}

    _, restored, reply = _charting_turn(monkeypatch, workspace_with_data, finish)

    [artifact_id] = reply["artifact_ids"]
    assert f"```embed\nartifact: {artifact_id}\ncaption: by customer\n```" in reply["content"]
