"""One model conversation per chat, kept beside the chat's transcript.

Every typed message is a turn of the steering loop, and each turn continues
this conversation instead of starting from a seed: what the agent read, called
and answered in earlier turns is what it remembers. The transcript
(``chat.json``) stays what the auditor sees; this is what the model sees.

``AssistantChats/<chat_id>/conversation.json`` holds the model messages and the
ids of the runs whose outcome has been written into it. The loop saves it when
a turn closes; the chat layer prepares it before a turn starts — seeding it
from an older chat's earlier turns the first time, and catching up on runs
a button or slash command finished since the last turn.

Bounded twice. Every request the loop sends trims old tool bodies to fit
(``agent_loop.bounded_conversation``). What is *stored* is bounded here, by
dropping the oldest whole requests — a user message and everything that
answered it — so the file cannot grow without end. A request is dropped only
whole: half of one would leave a tool call without its result.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .workspaces import Workspace, WorkspaceError, write_json_atomic

CHATS_DIRNAME = "AssistantChats"
FILENAME = "conversation.json"
SCHEMA = 1
_CHAT_ID_RE = re.compile(r"chat_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}\Z")

#: The stored conversation, at most this long. Past it the oldest requests go.
MAX_STORED_CHARS = 240_000
#: The most recent requests always kept, whatever their size.
KEPT_REQUESTS = 3
#: What a tool call that never got its result is told, by tool.
_UNANSWERED = {
    "finish": "Finished: the summary was given to the auditor.",
    "ask_auditor": "The request ended before the auditor answered.",
}
_UNANSWERED_DEFAULT = "Not run: the request ended before this call was carried out."


def path(workspace: Workspace, chat_id: str) -> Path:
    if not _CHAT_ID_RE.fullmatch(str(chat_id or "")):
        raise WorkspaceError("Invalid chat id.")
    return workspace.root / CHATS_DIRNAME / str(chat_id) / FILENAME


def _read(workspace: Workspace, chat_id: str) -> dict:
    target = path(workspace, chat_id)
    if not target.is_file():
        return {"messages": [], "recorded_runs": []}
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"messages": [], "recorded_runs": []}
    if not isinstance(payload, dict) or int(payload.get("schema") or 0) != SCHEMA:
        return {"messages": [], "recorded_runs": []}
    return {
        "messages": [item for item in payload.get("messages") or [] if isinstance(item, dict)],
        "recorded_runs": [str(item) for item in payload.get("recorded_runs") or []],
    }


def _write(workspace: Workspace, chat_id: str, messages: list[dict], recorded_runs: list[str]) -> None:
    target = path(workspace, chat_id)
    if not target.parent.is_dir():
        # The chat itself makes the folder; a conversation for a chat that does
        # not exist is a caller's mistake, not something to create.
        raise WorkspaceError("Chat not found.")
    write_json_atomic(
        target,
        {
            "schema": SCHEMA,
            "messages": compact(messages),
            # Bounded like the messages: only recent runs can still be unseen.
            "recorded_runs": list(dict.fromkeys(recorded_runs))[-200:],
        },
    )


def exists(workspace: Workspace, chat_id: str) -> bool:
    return path(workspace, chat_id).is_file()


def load(workspace: Workspace, chat_id: str) -> list[dict]:
    """The conversation so far, ready to send: every tool call answered."""
    return complete_tool_calls(_read(workspace, chat_id)["messages"])


def save(workspace: Workspace, chat_id: str, messages: list[dict]) -> None:
    """Replace the conversation with ``messages``, as a closing turn left it."""
    current = _read(workspace, chat_id)
    _write(workspace, chat_id, complete_tool_calls(messages), current["recorded_runs"])


def seed(workspace: Workspace, chat_id: str, turns: list[dict]) -> None:
    """Start an empty conversation from a chat's earlier text turns.

    A chat that predates the one-agent chat has the old coordinator's answers in its
    transcript and no conversation; without this, its first loop turn would
    forget everything said before the setting was switched on.
    """
    if exists(workspace, chat_id):
        return
    messages = [
        {"role": str(item.get("role")), "content": str(item.get("content") or "")}
        for item in turns
        if item.get("role") in ("user", "assistant") and str(item.get("content") or "").strip()
    ]
    _write(workspace, chat_id, messages, [])


def record_outcomes(workspace: Workspace, chat_id: str, outcomes: list[dict]) -> int:
    """Write the outcome of runs the agent did not carry out itself.

    ``outcomes`` are ``{"run_id", "request", "answer"}``, oldest first — a
    button or slash command that ran a workflow between two typed messages. Each
    is written once, as the request and the closing turn the auditor saw, so a
    later "why did that stop?" has something to refer to. Returns how many
    were new.
    """
    current = _read(workspace, chat_id)
    seen = set(current["recorded_runs"])
    messages = list(current["messages"])
    recorded = list(current["recorded_runs"])
    added = 0
    for item in outcomes:
        run_id = str(item.get("run_id") or "")
        answer = str(item.get("answer") or "").strip()
        if not run_id or run_id in seen or not answer:
            continue
        request = str(item.get("request") or "").strip() or "(a workflow started from a button)"
        messages.append({"role": "user", "content": f"[The auditor ran this from a button or command: {request}]"})
        messages.append({"role": "assistant", "content": answer})
        recorded.append(run_id)
        seen.add(run_id)
        added += 1
    if added:
        _write(workspace, chat_id, messages, recorded)
    return added


def mark_recorded(workspace: Workspace, chat_id: str, run_ids: list[str]) -> None:
    """Note runs whose outcome is already in the conversation (the loop's own)."""
    current = _read(workspace, chat_id)
    _write(workspace, chat_id, current["messages"], [*current["recorded_runs"], *run_ids])


def write_artifacts(
    workspace: Workspace, chat_id: str, message_id: str, values: list[dict]
) -> list[str]:
    """Keep tables and charts in the chat, as rerunnable artifacts.

    One writer for both producers: the chat's own replies and a turn of the
    chat's agent, which names the results it shows (``finish``'s
    ``show_results``). ``message_id`` is the reply they hang off.
    """
    folder = path(workspace, chat_id).parent
    if not folder.is_dir():
        raise WorkspaceError("Chat not found.")
    ids = []
    for value in values:
        artifact_id = f"art_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        write_json_atomic(folder / "artifacts" / f"{artifact_id}.json", {
            **value, "id": artifact_id, "chat_id": chat_id, "message_id": message_id,
            "created_at": now, "updated_at": now, "revision": 1,
            "last_run_at": now, "last_error": value.get("error"),
        })
        ids.append(artifact_id)
    return ids


def complete_tool_calls(messages: list[dict]) -> list[dict]:
    """Give every tool call a result, so the conversation can be sent again.

    A turn that ended on a call — ``finish``, a limit reached mid-turn, a
    cancellation — leaves calls with no result, and a provider refuses a
    conversation that does. Each missing result is filled with what happened.
    """
    out: list[dict] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        out.append(message)
        index += 1
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if not calls:
            continue
        answered: set[str] = set()
        while index < len(messages) and messages[index].get("role") == "tool":
            answered.add(str(messages[index].get("tool_call_id") or ""))
            out.append(messages[index])
            index += 1
        for call in calls:
            call_id = str((call or {}).get("id") or "")
            if call_id and call_id not in answered:
                name = str(((call or {}).get("function") or {}).get("name") or "")
                out.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": _UNANSWERED.get(name, _UNANSWERED_DEFAULT),
                })
    return out


def compact(messages: list[dict]) -> list[dict]:
    """Drop the oldest whole requests until the conversation fits its store."""
    if len(json.dumps(messages, default=str)) <= MAX_STORED_CHARS:
        return messages
    starts = [index for index, item in enumerate(messages) if item.get("role") == "user"]
    if not starts or starts[0] != 0:
        starts = [0, *starts]
    kept = messages
    for position in range(1, max(len(starts) - KEPT_REQUESTS + 1, 1)):
        kept = messages[starts[position]:]
        if len(json.dumps(kept, default=str)) <= MAX_STORED_CHARS:
            break
    return kept


__all__ = [
    "CHATS_DIRNAME",
    "complete_tool_calls",
    "compact",
    "exists",
    "load",
    "mark_recorded",
    "record_outcomes",
    "save",
    "seed",
    "write_artifacts",
]
