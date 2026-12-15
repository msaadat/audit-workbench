"""Durable workspace-scoped assistant conversations.

Chats own conversational state and local Q&A artifacts.  AgentRuns remains the
authoritative execution ledger; chat reads only project linked run records.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

from . import assistant, chat_conversation, debug_store, doc_tests, engagement_progress, llm, llm_replay, planning_delta, sign_off
from .agent import commands, execution_plan, narration, routing, runner, store
from .agent import workflow as agent_workflow
from .workspaces import Workspace, WorkspaceError, write_json_atomic

CHATS_DIRNAME = chat_conversation.CHATS_DIRNAME
CHAT_SCHEMA_VERSION = 1
# Non-blocking LLM title generation for newly started chats. Disabled in
# isolated unit tests (just like stage_status.ENABLED) so tests never make
# unintended background provider calls.
LLM_TITLING_ENABLED = True
_LLM_TITLE_PROMPT = (
    "Write a concise, descriptive title (3 to 6 words) for an internal audit chat "
    "that opens with the user's message below. Use plain sentence case. "
    "Return ONLY the title text — no quotes, no markdown, no prefix, and no trailing period."
)
_LLM_TITLE_INPUT_CHARS = 800
# A pending message younger than this is assumed to still be processing (the
# in-process marker cannot be seen from other workers); older ones are
# recovered as failed.
PENDING_RECOVERY_GRACE_SECONDS = 15 * 60
# Lines runs no longer say, still on the records of runs that said them: the
# slow-call heartbeat, the stage handoff, and the context note built from preset
# source ids. Each was present tense about a moment that has passed, so a
# finished transcript read "Still …" and "now working on …" above its own
# result. The run record keeps them; only the transcript leaves them out.
_SUPERSEDED_PROGRESS_LINES = (
    re.compile(r"Still .+ — this is taking longer than usual\.", re.S),
    re.compile(r"[^\n]+ is done(?:, with [^\n]+ needing you)? — now working on [^\n]+\."),
    re.compile(
        r"Reading [^\n]+ for [^\n]+\."
        r"(?: (?:Also|Holding back|Leaving out) [^\n]+\.| [^\n]+ (?:was|were) not available\.)*"
    ),
)


def _superseded_progress_line(content: object) -> bool:
    text = str(content or "").strip()
    return any(pattern.fullmatch(text) for pattern in _SUPERSEDED_PROGRESS_LINES)


CHAT_ID_RE = re.compile(r"chat_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}\Z")
MESSAGE_ID_RE = re.compile(r"msg_[0-9a-f]{12}\Z")
ARTIFACT_ID_RE = re.compile(r"art_[0-9a-f]{12}\Z")
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{8,160}\Z")
RUN_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}\Z")
INTENTS = {"auto", "ask", "act"}
SOURCES = {"composer", "shortcut", "tab_button", "folder_intake"}
# Scope keys a requested-outcomes message (no goal template) may carry — the
# chat-side equivalent of the `target_refs` the direct run-creation endpoint
# accepts, so a caller can name specific rows without a registered template.
# The scope keys a requested-outcomes message may narrow itself with. Each is a
# narrowing, never a routing override: `target_refs` says which artifacts,
# `generation_mode` says whether an artifact already in place counts as done —
# the question a "Redraft this test" button answers — and `instruction` says
# what the auditor wants different about the result.
OUTCOME_RUN_CONTEXT_KEYS = frozenset(
    {"target_refs", "generation_mode", "instruction", "review_each_stage", "requested_only"}
)

#: What a Documents-tab analysis request may ask, mapped to whether it redoes
#: work already done. ``refresh`` re-reads under the current vocabulary and
#: ``revise_vocabulary`` rebuilds it; both are forced, ``analyze`` is not.
DOCUMENT_ANALYSIS_ACTIONS = {
    "analyze": "reuse_existing",
    "refresh": "force",
    "revise_vocabulary": "force",
}

_file_locks: dict[str, threading.RLock] = {}
_file_locks_guard = threading.Lock()
_processing_locks: dict[str, threading.Lock] = {}
_processing_locks_guard = threading.Lock()
_processing_paths: set[str] = set()


class RevisionConflict(WorkspaceError):
    """An optimistic artifact edit used an old revision."""


def utcnow() -> str:
    # Millisecond precision keeps transcript ordering stable: chat messages,
    # run projections, and run events are interleaved by timestamp string.
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _belongs_to(record: dict, workspace) -> bool:
    """Whether a stored chat names the workspace it was found under.

    A chat written before workspaces gained a globally unique ``uid`` recorded
    the directory slug instead, so the slug is accepted alongside the uid.
    Without this every pre-existing chat would become unreadable the moment
    ``Workspace.id`` started carrying the uid.

    The check is close to redundant either way — the file lives at
    ``<ws.root>/AssistantChats/<chat_id>/chat.json``, so path containment
    already establishes which workspace owns it — but it is cheap and it
    catches a mis-copied folder.
    """
    stored = str(record.get("workspace_id") or "")
    accepted = {workspace.uid, workspace.dir_name}
    if getattr(workspace, "legacy_slug", ""):
        accepted.add(workspace.legacy_slug)
    return stored in accepted


def _lock(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _file_locks_guard:
        return _file_locks.setdefault(key, threading.RLock())


def _processing_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _processing_locks_guard:
        return _processing_locks.setdefault(key, threading.Lock())


def _validate(value: str, pattern: re.Pattern[str], label: str) -> str:
    value = str(value or "")
    if not pattern.fullmatch(value):
        raise WorkspaceError(f"Invalid {label}.")
    return value


def chats_dir(workspace: Workspace) -> Path:
    return workspace.root / CHATS_DIRNAME


def chat_dir(workspace: Workspace, chat_id: str) -> Path:
    _validate(chat_id, CHAT_ID_RE, "chat id")
    return chats_dir(workspace) / chat_id


def _chat_path(workspace: Workspace, chat_id: str) -> Path:
    return chat_dir(workspace, chat_id) / "chat.json"


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def create_chat(workspace: Workspace) -> dict:
    now = datetime.now(timezone.utc)
    chat_id = f"chat_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    record = {
        "schema_version": CHAT_SCHEMA_VERSION,
        "id": chat_id,
        "workspace_id": workspace.id,
        "title": "New chat",
        "title_source": "auto",
        "created_at": utcnow(),
        "updated_at": utcnow(),
        "next_ordinal": 1,
        "composer_context": {"document_ids": []},
        "messages": [],
    }
    write_json_atomic(_chat_path(workspace, chat_id), record)
    return get_chat(workspace, chat_id)


def _read(workspace: Workspace, chat_id: str, *, recover: bool = True) -> dict:
    path = _chat_path(workspace, chat_id)
    if not path.is_file():
        raise WorkspaceError(f"Assistant chat '{chat_id}' not found.")
    with _lock(path):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise WorkspaceError(f"Assistant chat '{chat_id}' is unreadable.") from error
        if record.get("id") != chat_id or not _belongs_to(record, workspace):
            raise WorkspaceError("Assistant chat identity does not match its workspace.")
        record.setdefault("composer_context", {"document_ids": []})
        record.setdefault("messages", [])
        record.setdefault("next_ordinal", len(record["messages"]) + 1)
        key = str(path.resolve())
        if recover and key not in _processing_paths:
            pending = [
                item for item in record["messages"]
                if item.get("state") == "pending" and _pending_expired(item)
            ]
            if pending:
                for item in pending:
                    item["state"] = "failed"
                    item["error"] = "Interrupted before completion. Retry this request to continue."
                record["updated_at"] = utcnow()
                write_json_atomic(path, record)
        return record


def _pending_expired(message: dict) -> bool:
    """True when a pending message is old enough to be a genuine orphan.

    The in-process ``_processing_paths`` marker is invisible to other worker
    processes, so a fresh pending message read elsewhere must not be failed
    while its LLM round-trip may still be running. Unparseable or missing
    timestamps are treated as expired so real orphans are always recovered.
    """
    raw = str(message.get("created_at") or "")
    try:
        created = datetime.fromisoformat(raw)
    except ValueError:
        return True
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - created).total_seconds()
    return age > PENDING_RECOVERY_GRACE_SECONDS


def _summary(record: dict, runs: dict[str, list[dict]] | None = None) -> dict:
    """One chat, as a row in a list of chats.

    The list is read to choose between conversations, so it carries what
    distinguishes them: how the last run of each ended, and how many of its
    runs failed. Both are on the run records already; the summary simply did
    not report them, so every row looked alike whatever had happened in it.
    """
    chat_runs = (runs or {}).get(str(record.get("id")), [])
    failed = sum(
        1 for item in chat_runs
        if item.get("status") in {"failed", "completed_with_failures"}
    )
    return {key: record.get(key) for key in (
        "id", "workspace_id", "title", "title_source", "created_at", "updated_at"
    )} | {
        "pinned": bool(record.get("pinned")),
        "message_count": len(record.get("messages") or []),
        "last_run_status": str(chat_runs[0].get("status")) if chat_runs else None,
        "failed_run_count": failed,
        "run_count": len(chat_runs),
    }


def _runs_by_chat(workspace: Workspace) -> dict[str, list[dict]]:
    """Every run this workspace holds, newest first, grouped by the chat that
    started it. Read once for the whole page rather than once per row."""
    grouped: dict[str, list[dict]] = {}
    for summary in store.list_runs(workspace):
        chat_id = str(summary.get("chat_id") or "")
        if not chat_id:
            continue
        grouped.setdefault(chat_id, []).append(summary)
    return grouped


def _chat_match(workspace: Workspace, record: dict, runs: list[dict], query: str) -> str | None:
    """Search visible messages (including replies stored on runs), never tool payloads."""
    if query in str(record.get("title", "")).casefold():
        return ""

    def messages():
        yield from record.get("messages") or []
        for summary in runs:
            try:
                run = store.load_run(workspace, summary["id"])
            except WorkspaceError:
                continue
            yield from run.get("messages") or []

    for message in messages():
        content = " ".join(str(message.get("content") or "").split())
        index = content.casefold().find(query)
        if index >= 0:
            start = max(0, index - 36)
            return ("…" if start else "") + content[start:start + 130] + ("…" if len(content) > start + 130 else "")
    return None


def list_chats(workspace: Workspace, *, limit: int = 50, cursor: int = 0, query: str = "") -> dict:
    limit = min(max(int(limit), 1), 100)
    cursor = max(int(cursor), 0)
    root = chats_dir(workspace)
    records: list[dict] = []
    if root.exists():
        for folder in root.iterdir():
            if not CHAT_ID_RE.fullmatch(folder.name):
                continue
            try:
                records.append(_read(workspace, folder.name))
            except WorkspaceError:
                continue
    runs = _runs_by_chat(workspace)
    records.sort(key=lambda item: (
        bool(item.get("pinned")), str(item.get("updated_at") or ""), item["id"],
    ), reverse=True)
    query = " ".join(query.casefold().split())
    excerpts = {}
    if query:
        for record in records:
            chat_id = record["id"]
            match = _chat_match(workspace, record, runs.get(chat_id, []), query)
            if match is not None:
                excerpts[chat_id] = match
        records = [record for record in records if record["id"] in excerpts]
    page = records[cursor:cursor + limit]
    next_cursor = cursor + limit if cursor + limit < len(records) else None
    chats = [_summary(item, runs) for item in page]
    for chat in chats:
        if excerpt := excerpts.get(chat["id"]):
            chat["match"] = excerpt
    return {"chats": chats, "next_cursor": next_cursor}


def _clean_title(content: str) -> str:
    value = " ".join("".join(ch for ch in " ".join(str(content).split()) if ch >= " " and ch != "\x7f").split())
    if len(value) <= 60:
        return value or "New chat"
    return value[:59].rstrip() + "…"


def _auto_title(workspace: Workspace, content: str, command_id: str | None) -> str:
    """The name a chat gives itself from its opening message.

    A message the auditor typed is their own words and makes the best title. A
    message a shortcut generated is not: the phrasing is the app's, so nine
    chats started from the same button all read
    "Run all 28 Document Tests and preserve the results." and the list stopped
    distinguishing anything. Those take the command's own short label, made
    unique against the chats already in the workspace.
    """
    command = commands.COMMANDS.get(str(command_id or "")) if command_id else None
    if command is None:
        # Leave short questions intact. Give the subject of long prompts the
        # available space instead of spending it on a salutation or a preamble.
        first = next((line.strip() for line in content.splitlines() if line.strip()), "")
        if len(first) >= 24 or first.startswith("#"):
            content = first.lstrip("# ").strip() or content
        if len(content) > 60:
            content = re.sub(r"^(?:(?:hi|hello)[,!.]?\s+)?(?:(?:can|could|would) you |please )+", "", content, flags=re.I)
            content = content[:1].upper() + content[1:]
        return _clean_title(content)
    taken = {str(item.get("title") or "") for item in list_chats(workspace, limit=200)["chats"]}
    if command.label not in taken:
        return command.label
    ordinal = 2
    while f"{command.label} ({ordinal})" in taken:
        ordinal += 1
    return f"{command.label} ({ordinal})"


def _clean_llm_title(raw: object) -> str | None:
    """Normalize a model-generated chat title, or return None if unusable."""
    text = str(raw or "").strip()
    if not text:
        return None
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        return None
    line = re.sub(r"^(?:title\s*:\s*|[-*#>\s]+)", "", line, flags=re.I).strip()
    line = line.strip("\"'`“”‘’").strip()
    line = line.rstrip(".:;").strip()
    if len(line) < 2:
        return None
    cleaned = _clean_title(line)
    return None if not cleaned or cleaned.lower() == "new chat" else cleaned


def _generate_llm_title(workspace: Workspace, content: str) -> str | None:
    if not LLM_TITLING_ENABLED or llm_replay.enabled():
        return None
    try:
        if not llm.status().get("configured"):
            return None
    except Exception:
        return None
    snippet = str(content or "").strip()[:_LLM_TITLE_INPUT_CHARS]
    if not snippet:
        return None
    with debug_store.trace_context(
        workspace_id=workspace.id,
        workspace_root=str(workspace.root),
        stage="chat:title",
    ):
        reply = llm.chat(
            [
                {"role": "system", "content": _LLM_TITLE_PROMPT},
                {"role": "user", "content": snippet},
            ],
            temperature=0.2,
            profile="assistant",
            reasoning="off",
        )
    return _clean_llm_title(reply.get("content"))


def _apply_llm_title(workspace: Workspace, chat_id: str, title: str) -> bool:
    path = _chat_path(workspace, chat_id)
    with _lock(path):
        if not path.is_file():
            return False
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        # Never overwrite a title the user explicitly renamed.
        if record.get("title_source") != "auto":
            return False
        record["title"] = title
        record["title_source"] = "llm"
        record["updated_at"] = utcnow()
        write_json_atomic(path, record)
        return True


def _schedule_llm_title(
    workspace: Workspace,
    chat_id: str,
    content: str,
    command_id: str | None,
) -> threading.Thread | None:
    """Name a chat via a fast background LLM call without blocking message send."""
    if not LLM_TITLING_ENABLED or llm_replay.enabled():
        return None
    # Registered shortcut commands already carry short, curated labels.
    if command_id and str(command_id) in commands.COMMANDS:
        return None
    try:
        if not llm.status().get("configured"):
            return None
    except Exception:
        return None

    def _run() -> None:
        try:
            title = _generate_llm_title(workspace, content)
            if title:
                _apply_llm_title(workspace, chat_id, title)
        except Exception:
            pass

    thread = threading.Thread(
        target=_run,
        name=f"chat-title-{chat_id[-6:]}",
        daemon=True,
    )
    thread.start()
    return thread


def update_chat(workspace: Workspace, chat_id: str, changes: dict) -> dict:
    allowed = {"title", "document_ids", "pinned"}
    if set(changes) - allowed:
        raise WorkspaceError("Unknown assistant chat field.")
    path = _chat_path(workspace, chat_id)
    with _lock(path):
        record = _read(workspace, chat_id, recover=False)
        if "pinned" in changes:
            if not isinstance(changes["pinned"], bool):
                raise WorkspaceError("Pinned must be a boolean.")
            record["pinned"] = changes["pinned"]
        if "title" in changes:
            title = _clean_title(changes["title"])
            if not str(changes["title"] or "").strip():
                raise WorkspaceError("Chat title is required.")
            record["title"] = title
            record["title_source"] = "user"
        if "document_ids" in changes:
            values = changes["document_ids"]
            if not isinstance(values, list):
                raise WorkspaceError("document_ids must be an array.")
            known = {str(item.get("id")) for item in workspace.documents}
            normalized = list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))
            missing = [value for value in normalized if value not in known]
            if missing:
                raise WorkspaceError(f"Document '{missing[0]}' not found.")
            record["composer_context"] = {"document_ids": normalized}
        record["updated_at"] = utcnow()
        write_json_atomic(path, record)
    return get_chat(workspace, chat_id)


def delete_chat(workspace: Workspace, chat_id: str) -> None:
    target = chat_dir(workspace, chat_id).resolve()
    root = chats_dir(workspace).resolve()
    if not target.is_relative_to(root) or target.parent != root:
        raise WorkspaceError("Unsafe assistant chat path.")
    if not (target / "chat.json").is_file():
        raise WorkspaceError(f"Assistant chat '{chat_id}' not found.")
    # Runs outlive the chat directory that launched them. A non-terminal one
    # left behind becomes the workspace's "active run" indefinitely and
    # reappears at the bottom of every new chat with no conversation to return
    # to, so deleting the conversation stops the work it started.
    for summary in store.list_runs(workspace):
        if summary.get("chat_id") != chat_id:
            continue
        if summary.get("status") in store.TERMINAL_STATUSES:
            continue
        try:
            runner.cancel_run(
                workspace, str(summary["id"]),
                reason="The chat that started this run was deleted.",
                source="chat_delete",
            )
        except WorkspaceError:
            continue
    shutil.rmtree(target)
    # Drop the per-path locks so long-lived processes don't accumulate one
    # entry per deleted chat.
    key = str((target / "chat.json"))
    with _file_locks_guard:
        _file_locks.pop(key, None)
    with _processing_locks_guard:
        _processing_locks.pop(key, None)


def capabilities(*, workspace_kind: str = "audit") -> dict:
    assistant_status = llm.status()
    agent_status = llm.agent_status()
    return {
        "ask": bool(assistant_status.get("configured")),
        "act": bool(agent_status.get("configured")),
        "assistant": assistant_status,
        "agent": agent_status,
        "commands": commands.list_for_ui(workspace_kind=workspace_kind),
    }


def _document_snapshot(workspace: Workspace, document_ids: list[str], *, manifest=None) -> dict:
    by_id = {str(item.get("id")): item for item in workspace.documents}
    return {
        "document_ids": list(document_ids),
        "sources": [
            {"document_id": value, "sha1": by_id[value].get("sha1")}
            for value in document_ids if value in by_id
        ],
        "manifest": list(manifest or []),
    }


def _append_within_budget(text: str, suffix: str, limit: int) -> str:
    """Keep ``suffix`` intact when bounding ``text + suffix`` to ``limit`` chars."""
    if not suffix:
        return text[:limit]
    max_suffix = max(1, limit // 2)
    clipped_suffix = suffix[:max_suffix]
    body_limit = max(0, limit - len(clipped_suffix))
    if len(text) <= body_limit:
        return text + clipped_suffix
    if body_limit <= 1:
        return clipped_suffix[:limit]
    return text[: body_limit - 1].rstrip() + "…" + clipped_suffix


def _artifact_history_note(workspace: Workspace, chat_id: str, message: dict) -> str:
    """Compact summary of chat artifacts attached to a prior assistant turn."""
    artifact_ids = list(message.get("artifact_ids") or [])
    if not artifact_ids:
        return ""
    notes: list[str] = []
    for artifact_id in artifact_ids[:3]:
        try:
            artifact = _artifact(workspace, chat_id, str(artifact_id))
        except WorkspaceError:
            continue
        title = str(artifact.get("title") or artifact.get("tool") or artifact_id).strip()
        kind = str(artifact.get("kind") or artifact.get("tool") or "").strip()
        table = str(artifact.get("table") or "").strip()
        rows = artifact.get("total_rows")
        parts = [f"{title} ({kind})" if kind else title]
        if table:
            parts.append(f"table={table}")
        if isinstance(rows, int):
            parts.append(f"{rows} rows")
        code = str(artifact.get("code") or (artifact.get("spec") or {}).get("code") or "").strip()
        if code:
            compact_code = " ".join(code.split())[:220]
            parts.append(f"code: {compact_code}")
        notes.append("; ".join(parts))
    if not notes:
        return ""
    return "\n[Artifacts produced: " + " | ".join(notes) + "]"


def _sanitize_ui_context(raw: object) -> dict | None:
    if not isinstance(raw, Mapping):
        return None
    cleaned = {}
    for key in ("surface", "label", "ref", "title"):
        value = str(raw.get(key) or "").strip()
        if value:
            cleaned[key] = value[:160]
    return cleaned or None


def _plan_mention_candidates(workspace: Workspace, needle: str, limit: int) -> list[dict]:
    """@-mention targets for an Annual Audit Plan workspace."""
    from .audit_plan import store as plan_store

    items: list[dict] = []
    seen: set[str] = set()

    def add(ref: str, kind: str, label: str, detail: str = "") -> None:
        if not ref or ref in seen or len(items) >= limit:
            return
        if needle and needle not in f"{ref} {kind} {label} {detail}".casefold():
            return
        seen.add(ref)
        items.append({"ref": ref, "kind": kind, "label": label[:90], "detail": detail[:90]})

    for doc in workspace.documents:
        doc_id = str(doc.get("id") or "")
        title = str(doc.get("title") or doc.get("source_filename") or doc_id)
        add(f"document:{doc_id}", "document", title, "Document")

    years = plan_store.list_years(workspace)
    if years:
        try:
            assessment = plan_store.get_assessment(workspace, years[0])
        except WorkspaceError:
            assessment = None
        if assessment is not None:
            for unit in assessment.get("units") or []:
                uid = str(unit.get("id") or "")
                bg = str(unit.get("business_group") or "")
                rating = str(unit.get("final_rating") or "Unscored")
                detail = f"{bg} · {rating}" if bg else rating
                add(f"unit:{uid}", "unit", str(unit.get("name") or uid), detail)
            for driver in assessment.get("drivers") or []:
                did = str(driver.get("id") or "")
                add(f"driver:{did}", "driver", str(driver.get("area") or did), "Top-down driver")
            for line in assessment.get("plan_lines") or []:
                lid = str(line.get("id") or "")
                add(
                    f"plan_line:{lid}",
                    "plan_line",
                    str(line.get("title") or lid),
                    f"Plan ({assessment.get('year')})",
                )

    return items[:limit]


def mention_candidates(workspace: Workspace, query: str = "", limit: int = 30) -> list[dict]:
    """Compact @-mention targets across workspace artifacts and tables."""
    needle = str(query or "").strip().casefold()
    limit = max(1, min(int(limit or 30), 80))
    if getattr(workspace, "kind", "audit") == "audit_plan":
        return _plan_mention_candidates(workspace, needle, limit)

    from .agent import artifact_index

    seen: set[str] = set()
    pinned: list[dict] = []
    tables: list[dict] = []
    artifacts: list[dict] = []

    def add(bucket: list[dict], ref: str, kind: str, label: str, detail: str = "") -> None:
        if not ref or ref in seen:
            return
        if needle and needle not in f"{ref} {kind} {label} {detail}".casefold():
            return
        seen.add(ref)
        bucket.append({"ref": ref, "kind": kind, "label": label[:90], "detail": detail[:90]})

    if str((workspace.planning or {}).get("apm_markdown") or "").strip():
        add(pinned, "planning:apm", "planning", "Audit Planning Memorandum", "APM")
    if str((workspace.report or {}).get("markdown") or "").strip():
        add(pinned, "report:working", "report", "Draft Audit Report", "Report")
    for table_name in workspace.table_names():
        add(tables, f"table:{table_name}", "table", table_name, "Table")
    index = artifact_index.compact(artifact_index.build(workspace))
    kind_labels = {
        "rcm": "RCM row",
        "datatest": "Data test",
        "doctest": "Document test",
        "finding": "Finding",
        "observation": "Observation",
        "document": "Document",
        "analysis": "Analysis",
        "ruleset": "Validation rules",
    }
    for entry in index.get("artifacts") or []:
        kind = str(entry.get("kind") or "")
        if kind not in kind_labels:
            continue
        ref = str(entry.get("ref") or "")
        title = str(entry.get("title") or entry.get("id") or ref)
        add(artifacts, ref, kind, title, kind_labels[kind])
        if len(artifacts) >= limit:
            break

    # Reserve room for artifacts so a workspace with many tables never hides
    # RCM rows, tests, findings, or documents from the mention picker.
    remaining = max(0, limit - len(pinned))
    if artifacts and len(tables) + len(artifacts) > remaining:
        table_cap = min(len(tables), max(1, remaining // 3))
        artifact_take = artifacts[: max(0, remaining - table_cap)]
        table_take = tables[: max(0, remaining - len(artifact_take))]
        return (pinned + table_take + artifact_take)[:limit]
    return (pinned + tables + artifacts)[:limit]


def _write_artifacts(workspace: Workspace, chat_id: str, message_id: str, values: list[dict]) -> list[str]:
    return chat_conversation.write_artifacts(workspace, chat_id, message_id, values)


def _artifact(workspace: Workspace, chat_id: str, artifact_id: str) -> dict:
    _validate(artifact_id, ARTIFACT_ID_RE, "artifact id")
    path = chat_dir(workspace, chat_id) / "artifacts" / f"{artifact_id}.json"
    if not path.is_file():
        raise WorkspaceError(f"Assistant artifact '{artifact_id}' not found.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise WorkspaceError(f"Assistant artifact '{artifact_id}' is unreadable.") from error
    if value.get("chat_id") != chat_id:
        raise WorkspaceError("Assistant artifact does not belong to this chat.")
    return value


def update_artifact(workspace: Workspace, chat_id: str, artifact_id: str, changes: dict, revision: int) -> dict:
    allowed = {"code", "title", "viz"}
    if set(changes) - allowed:
        raise WorkspaceError("Only code, title, and visualization settings are editable.")
    path = chat_dir(workspace, chat_id) / "artifacts" / f"{_validate(artifact_id, ARTIFACT_ID_RE, 'artifact id')}.json"
    with _lock(path):
        value = _artifact(workspace, chat_id, artifact_id)
        try:
            expected_revision = int(revision)
        except (TypeError, ValueError) as error:
            raise WorkspaceError("Artifact revision is required.") from error
        if expected_revision != int(value.get("revision") or 0):
            raise RevisionConflict("This artifact changed after it was opened. Reload and try again.")
        for key, item in changes.items():
            value[key] = item
        if "code" in changes:
            value["spec"] = {**dict(value.get("spec") or {}), "code": str(changes["code"] or "")}
        value["revision"] = int(value.get("revision") or 0) + 1
        value["updated_at"] = utcnow()
        write_json_atomic(path, value)
    _touch(workspace, chat_id)
    return value


def export_artifact_frame(workspace: Workspace, chat_id: str, artifact_id: str, revision: int):
    """Recompute the saved spec against current data, without the chat preview cap."""
    from . import analysis_payloads, explore

    artifact = _artifact(workspace, chat_id, artifact_id)
    if revision != artifact.get("revision"):
        raise RevisionConflict("The result changed. Refresh the chat before exporting.")
    if artifact["kind"] == "query":
        frame = workspace.get_frame(artifact["table"])
        return explore.run_query_full(frame, artifact["spec"])[0]
    if artifact["kind"] in {"python", "analytics"}:
        return analysis_payloads.analysis_export_frame(workspace, artifact)
    raise WorkspaceError("This chat result cannot be exported.")


def rerun_artifact(workspace: Workspace, chat_id: str, artifact_id: str, revision: int) -> dict:
    path = chat_dir(workspace, chat_id) / "artifacts" / f"{_validate(artifact_id, ARTIFACT_ID_RE, 'artifact id')}.json"
    with _lock(path):
        value = _artifact(workspace, chat_id, artifact_id)
        try:
            expected_revision = int(revision)
        except (TypeError, ValueError) as error:
            raise WorkspaceError("Artifact revision is required.") from error
        if expected_revision != int(value.get("revision") or 0):
            raise RevisionConflict("This artifact changed after it was opened. Reload and try again.")
        if value.get("kind") != "python" or "code" not in value:
            raise WorkspaceError("Only editable Python artifacts can be rerun.")
        try:
            result = assistant.run_python_snippet(workspace, str(value.get("code") or ""))
            value.update(result)
            value["last_error"] = None
            value["error"] = None
        except Exception as error:
            value["last_error"] = str(error)
            value["error"] = str(error)
            value["revision"] = int(value.get("revision") or 0) + 1
            value["updated_at"] = value["last_run_at"] = utcnow()
            write_json_atomic(path, value)
            _touch(workspace, chat_id)
            raise
        value["revision"] = int(value.get("revision") or 0) + 1
        value["updated_at"] = value["last_run_at"] = utcnow()
        value["spec"] = {**dict(value.get("spec") or {}), "code": value["code"]}
        write_json_atomic(path, value)
    _touch(workspace, chat_id)
    return value


def _touch(workspace: Workspace, chat_id: str) -> None:
    path = _chat_path(workspace, chat_id)
    with _lock(path):
        record = _read(workspace, chat_id, recover=False)
        record["updated_at"] = utcnow()
        write_json_atomic(path, record)


def _orphaned_run(workspace: Workspace, summary: dict) -> bool:
    """True when the chat that started this run no longer exists.

    An orphan has nowhere to be answered and nothing to resume it, so it must
    not count as the workspace's active run: steering would queue commands onto
    a record that will never execute them, and the messages would vanish.

    A run with no ``chat_id`` at all (started from a tab button) is not
    orphaned — it never had a conversation to lose.
    """
    owner = str(summary.get("chat_id") or "")
    if not owner:
        return False
    try:
        return not (chat_dir(workspace, owner) / "chat.json").is_file()
    except WorkspaceError:
        # A malformed chat id can never name a chat that exists.
        return True


#: How far a queued command is followed from run to run. A queue is handed on
#: one run at a time, so this only bounds a pathological chain.
_QUEUE_FOLLOW_HOPS = 8


def _queued_command_fate(
    workspace: Workspace, run: dict, command_id: str
) -> tuple[str, dict]:
    """Where a queued command went: ``launched``, ``not_run`` or ``queued``.

    A command queued behind run A may start when A ends, or be handed on with
    the rest of A's queue to the run that started instead. Reading only A, the
    card called every such command "Didn't run" — including the one that did.
    Returns the fate and the run the command now sits on (or started from).
    """

    for _hop in range(_QUEUE_FOLLOW_HOPS):
        if not command_id:
            return "queued", run
        if command_id in (run.get("launched_commands") or {}):
            return "launched", run
        if any(item.get("id") == command_id for item in run.get("unrun_commands") or []):
            return "not_run", run
        forwarded = (run.get("forwarded_commands") or {}).get(command_id)
        if not forwarded:
            return "queued", run
        try:
            run = store.load_run(workspace, forwarded)
        except WorkspaceError:
            return "queued", run
    return "queued", run


def _queued_command_text(run: dict, command_id: str) -> str:
    """The words a queued command was sent with, for "Send again"."""

    for field in ("pending_commands", "unrun_commands"):
        for command in run.get(field) or []:
            if command.get("id") == command_id:
                return str(command.get("text") or "").strip()
    return ""


def _active_run(workspace: Workspace, summaries: list[dict] | None = None) -> dict | None:
    active = set(store.ACTIVE_STATUSES) | set(store.RESUMABLE_STATUSES)
    if summaries is None:
        summaries = store.list_runs(workspace)
    matches = [
        item for item in summaries
        if item.get("status") in active and not _orphaned_run(workspace, item)
    ]
    if not matches:
        return None
    return store.load_run(workspace, matches[0]["id"])


# Intent is no longer guessed ahead of the work. A message resolves to a
# command deterministically (a slash command, a caller-supplied command id, or
# an exact registered phrase), or it goes to the assistant tool loop, which
# decides for itself — by ordinary tool-calling — whether to answer the message
# or hand it to the command runner. See :func:`_commander`.


def _append_assistant(record: dict, *, kind: str, content: str, resolved: str, reply_to: str, error=None, **extra) -> dict:
    message = {
        "id": _new_id("msg"), "ordinal": record["next_ordinal"],
        "role": "assistant", "kind": kind, "content": content,
        "created_at": utcnow(), "request_id": None, "state": "complete" if not error else "failed",
        "requested_intent": None, "resolved_intent": resolved, "reply_to_id": reply_to,
        "document_context": extra.pop("document_context", None), "artifact_ids": extra.pop("artifact_ids", []),
        "outcome": extra.pop("outcome", None), "error": error, **extra,
    }
    record["next_ordinal"] += 1
    record["messages"].append(message)
    return message


def _finalize(workspace: Workspace, chat_id: str, user_id: str, updater) -> None:
    path = _chat_path(workspace, chat_id)
    with _lock(path):
        record = _read(workspace, chat_id, recover=False)
        user = next(item for item in record["messages"] if item["id"] == user_id)
        updater(record, user)
        record["updated_at"] = utcnow()
        write_json_atomic(path, record)


def send_message(
    workspace: Workspace,
    chat_id: str,
    payload: dict,
) -> dict:
    content = str(payload.get("content") or "").strip()
    if not content:
        raise WorkspaceError("Write a message first.")
    requested = str(payload.get("intent") or "auto")
    if requested not in INTENTS:
        raise WorkspaceError("Message intent must be auto, ask, or act.")
    source = str(payload.get("source") or "composer")
    if source not in SOURCES:
        raise WorkspaceError("Unknown assistant message source.")
    mode = str(payload.get("mode") or "auto")
    if mode not in store.MODES:
        raise WorkspaceError("Message mode must be auto or permission.")
    request_id = _validate(str(payload.get("request_id") or ""), REQUEST_ID_RE, "request id")
    goal_template = str(payload.get("goal_template") or "").strip() or None
    command_id = str(payload.get("command") or "").strip() or None
    local_handler = None
    if command_id:
        matched_command = commands.COMMANDS.get(command_id)
        if matched_command is None:
            raise WorkspaceError(f"Unknown command '{command_id}'.")
        if goal_template:
            raise WorkspaceError("Use either command or goal_template, not both.")
        local_handler = matched_command.local_handler
        if local_handler:
            goal_template = None
        else:
            if requested not in {"auto", "act"}:
                raise WorkspaceError("command requires act or auto intent.")
            goal_template = matched_command.goal_template
            requested = "act"
    if goal_template and (requested != "act" or goal_template not in routing.GOAL_TEMPLATES):
        raise WorkspaceError("goal_template requires act intent and a registered template.")
    raw_outcomes = payload.get("requested_outcomes") or []
    if not isinstance(raw_outcomes, list) or any(
        not isinstance(value, str) or not value.strip() for value in raw_outcomes
    ):
        raise WorkspaceError("requested_outcomes must be a list of outcome ids.")
    requested_outcomes = [value.strip() for value in raw_outcomes]
    if requested_outcomes:
        if requested != "act":
            raise WorkspaceError("requested_outcomes requires act intent.")
        if goal_template:
            raise WorkspaceError("Use either requested_outcomes or a goal_template, not both.")
        # A structured suggestion must name registered outcomes from one
        # workflow before a durable command is created.
        routing.validate_requested_outcomes(requested_outcomes)

    path = _chat_path(workspace, chat_id)
    process_lock = _processing_lock(path)
    with process_lock:
        key = str(path.resolve())
        _processing_paths.add(key)
        try:
            with _lock(path):
                record = _read(workspace, chat_id, recover=False)
                # Idempotency: replay the newest attempt for this request id,
                # but let an explicitly failed attempt be retried.
                existing = next(
                    (item for item in reversed(record["messages"]) if item.get("request_id") == request_id),
                    None,
                )
                if existing and existing.get("state") != "failed":
                    return {"outcome": existing.get("outcome"), "chat": get_chat(workspace, chat_id)}
                doc_ids = list(record.get("composer_context", {}).get("document_ids") or [])
                snapshot = _document_snapshot(workspace, doc_ids)
                user_id = _new_id("msg")
                user = {
                    "id": user_id, "ordinal": record["next_ordinal"], "role": "user", "kind": "text",
                    "content": content, "created_at": utcnow(), "request_id": request_id, "state": "pending",
                    "requested_intent": requested, "resolved_intent": None, "reply_to_id": None,
                    "document_context": snapshot, "artifact_ids": [], "outcome": None, "error": None,
                    "source": source,
                }
                record["next_ordinal"] += 1
                record["messages"].append(user)
                auto_titled = (
                    record.get("title_source") != "user"
                    and not any(item.get("role") == "user" for item in record["messages"][:-1])
                )
                if auto_titled:
                    record["title"] = _auto_title(workspace, content, command_id)
                record["updated_at"] = utcnow()
                write_json_atomic(path, record)
            if auto_titled:
                _schedule_llm_title(workspace, chat_id, content, command_id)

            run_kind = str(payload.get("run_kind") or "").strip() or None
            run_context = payload.get("run_context") or {}
            if not isinstance(run_context, dict):
                raise WorkspaceError("Run context must be an object.")
            if run_kind and (source != "folder_intake" or requested != "act" or run_kind != "intake" or not isinstance(run_context, dict)):
                raise WorkspaceError("Specialized run context is only accepted for folder intake actions.")
            if run_context and not run_kind:
                # Run context is scope, never a routing override: a template
                # accepts only the scope keys routing declares for it. A
                # requested-outcomes message has no template, so it may only
                # narrow scope through `target_refs` — the same mechanism the
                # direct run-creation endpoint accepts.
                allowed = (
                    # Every template accepts an instruction: it is scope, the
                    # auditor saying what they want, never a routing override.
                    routing.TEMPLATE_RUN_CONTEXT_KEYS.get(goal_template, frozenset())
                    | {"instruction"}
                    if goal_template
                    else (OUTCOME_RUN_CONTEXT_KEYS if requested_outcomes else None)
                )
                if requested != "act" or allowed is None or not set(run_context) <= allowed:
                    raise WorkspaceError(
                        "Command run context is only accepted for a registered "
                        "goal template's declared scope keys."
                    )
                if not goal_template and "target_refs" in run_context:
                    raw_refs = run_context.get("target_refs")
                    if not isinstance(raw_refs, list) or any(
                        not isinstance(value, str) or not value.strip() for value in raw_refs
                    ):
                        raise WorkspaceError("target_refs must be a list of non-empty strings.")
                if "generation_mode" in run_context and (
                    run_context.get("generation_mode") not in store.GENERATION_MODES
                ):
                    raise WorkspaceError(
                        "generation_mode must be 'reuse_existing' or 'force'."
                    )
                if "instruction" in run_context and not isinstance(
                    run_context.get("instruction"), str
                ):
                    raise WorkspaceError("instruction must be a string.")
                if "requested_only" in run_context and not isinstance(
                    run_context.get("requested_only"), bool
                ):
                    raise WorkspaceError("requested_only must be a boolean.")
                if "action" in run_context and (
                    run_context.get("action") not in DOCUMENT_ANALYSIS_ACTIONS
                ):
                    raise WorkspaceError(
                        "Document analysis action must be analyze, refresh, or "
                        "revise_vocabulary."
                    )
                if "rcm_ids" in run_context:
                    raw_ids = run_context.get("rcm_ids")
                    if not isinstance(raw_ids, list) or any(
                        not isinstance(value, str) or not value.strip() for value in raw_ids
                    ):
                        raise WorkspaceError("rcm_ids must be a list of non-empty strings.")
            ui_context = _sanitize_ui_context(payload.get("ui_context"))
            extra_kwargs = {}
            if ui_context is not None:
                extra_kwargs["ui_context"] = ui_context
            outcome = _process_message(
                workspace, chat_id, user, record, mode, goal_template, run_kind,
                run_context, requested_outcomes, local_handler,
                **extra_kwargs,
            )
            return {"outcome": outcome, "chat": get_chat(workspace, chat_id)}
        except Exception as error:
            try:
                outcome = {"kind": "error", "message": str(error)}
                def fail(record, user):
                    user["state"] = "failed"
                    user["error"] = str(error)
                    user["outcome"] = outcome
                    _append_assistant(record, kind="error", content=str(error), resolved=user.get("resolved_intent") or "clarify", reply_to=user["id"], error=str(error), outcome=outcome)
                if 'user_id' in locals():
                    _finalize(workspace, chat_id, user_id, fail)
                    return {"outcome": outcome, "chat": get_chat(workspace, chat_id)}
            except Exception:
                pass
            raise
        finally:
            _processing_paths.discard(key)


class CommandLaunchError(WorkspaceError):
    """A command could not be started. The message is safe to show a user."""

    def __init__(self, message: str, *, run_id: str | None = None):
        super().__init__(message)
        self.run_id = run_id


def auditor_instruction_of(user: Mapping, *, workspace_kind: str = "audit") -> str:
    """The auditor's message as an instruction, or empty when it is not one.

    Typed in the composer and not a bare slash command. Slash commands that
    accept arguments (such as ``/revise rcm ...``) contribute their trailing
    argument text as the instruction. Everything else that reaches a launcher
    is a label for the command it starts.
    """

    if str(user.get("source") or "composer") != "composer":
        return ""
    text = str(user.get("content") or "").strip()
    if not text:
        return ""
    if text.startswith("/"):
        _, argument = commands.parse_slash(text, workspace_kind=workspace_kind)
        return argument
    # A message that is, whole, one of a command's registered phrases
    # ("Generate the audit report.") is the command, like a button: it asks
    # for nothing the command does not already do.
    if commands.match_phrase(text, workspace_kind=workspace_kind) is not None:
        return ""
    return text


def _launch_command(
    workspace: Workspace, chat_id: str, user: dict, record: dict, mode: str,
    *, goal_template: str | None = None, run_context: dict | None = None,
    requested_outcomes: list[str] | None = None, text: str | None = None,
    source: str | None = None,
) -> dict:
    """Start or queue one command run, and report where it landed.

    Shared by the deterministic entry points (slash commands, tab buttons,
    exact phrases) and by a typed message's turn of the chat's agent, so run
    policy — the agent-model requirement, the single-live-run rule, queueing
    behind an active run — is written once and cannot drift between them.
    Refusals are raised as :class:`CommandLaunchError`, which the caller turns
    into a clarification message.
    """

    request = str(text if text is not None else user["content"]).strip()
    # Action routing never bypasses the command runner.
    if not llm.agent_status().get("configured"):
        raise llm.LLMError("The action agent model is not configured.")
    active = _active_run(workspace)
    # The only non-command run is folder intake, which owns the workspace
    # until its staged batch is applied.
    if active and not store.is_command_run(active):
        raise CommandLaunchError(
            "A folder import is running. Wait for it to finish, or pause or "
            "cancel it before starting another action.",
            run_id=active["id"],
        )

    refs = []
    # "Rerun that" means the artifact above it, and an isolated action has no
    # way to find out which one. A turn of the chat's agent is not held to
    # this: it has the conversation "that" refers back to, read tools, and a
    # question to resolve what remains.
    if (
        source != store.LOOP_COMMAND_SOURCE
        and not goal_template
        and not requested_outcomes
        and re.search(r"\b(that|it|this)\b", request, re.I)
    ):
        preceding = next((item for item in reversed(record.get("messages") or []) if item.get("role") == "assistant"), None)
        ids = list((preceding or {}).get("artifact_ids") or [])
        if len(ids) != 1:
            raise CommandLaunchError(
                "Which result do you mean? Name the artifact or use its action button."
            )
        artifact = _artifact(workspace, chat_id, ids[0])
        refs = [{"kind": "assistant_artifact", "id": artifact["id"], "title": artifact.get("title")}]

    planning_context = dict(run_context or {})
    # What the auditor asked for, in their own words, carried as the run's
    # instruction so every stage that declares one reads it. Only a message a
    # person typed: a button or shortcut label ("Run the saved analyses") and a
    # bare slash command ask for the command, nothing more. Verbatim, never
    # a paraphrase, for the reason force permission is read from the message:
    # a paraphrase drops exactly the specific asks this exists to carry. A freeform "test capture
    # timeliness, dealing hours and segregation" routed to `data_analysis`
    # once reached the register as nothing at all (B6).
    ws_kind = getattr(workspace, "kind", "audit")
    instruction = auditor_instruction_of(user, workspace_kind=ws_kind)
    if instruction and not str(planning_context.get("instruction") or "").strip():
        planning_context["instruction"] = instruction
    target_refs: list[str] = []
    if goal_template == "finding_draft":
        observation_id = str(planning_context.get("observation_id") or "").strip()
        finding_id = str(planning_context.get("finding_id") or "").strip()
        rcm_id = str(planning_context.get("rcm_id") or "").strip()
        if observation_id:
            target_refs = [f"observation:{observation_id}"]
        elif finding_id:
            # Naming a finding is the instruction to redraft it — the path a
            # consolidated lead takes to have its narrative rewritten from
            # every member observation.
            target_refs = [f"finding:{finding_id}"]
        elif rcm_id:
            target_refs = [f"rcm:{rcm_id}"]
        else:
            # A batch drafts the rows a caller names, one ref each; the
            # capability's eligible-observation selector narrows to them.
            target_refs = [
                f"rcm:{identifier}"
                for value in (planning_context.get("rcm_ids") or [])
                if (identifier := str(value or "").strip())
            ]
    elif goal_template in {"data_analysis", "table_relationships", "analysis_execution"}:
        # The analysis capabilities resolve their scope from target refs, so the
        # tables and procedures a caller names travel as refs rather than as a
        # second scope channel the scheduler would have to reconcile.
        target_refs = [
            f"table:{name}"
            for name in (planning_context.get("tables") or [])
            if str(name or "").strip()
        ] + [
            f"analysis:{identifier}"
            for name in (planning_context.get("analysis_ids") or [])
            if (identifier := str(name or "").strip())
        ]
    elif goal_template == "document_analysis":
        # Inherit composer-attached documents when a composer message asks for
        # document analysis without an explicit tab-button document list.
        if not planning_context.get("document_ids") and str(user.get("source") or "composer") == "composer":
            composer_docs = list((user.get("document_context") or {}).get("document_ids") or [])
            if composer_docs:
                planning_context["document_ids"] = composer_docs
        # The Documents tab names the documents it is showing; they travel as
        # refs, the same narrowing every document capability already reads.
        target_refs = [
            f"document:{identifier}"
            for value in (planning_context.get("document_ids") or [])
            if (identifier := str(value or "").strip())
        ]
    elif not goal_template and requested_outcomes:
        # A requested-outcomes message has no template to derive scope from,
        # so a caller names it directly the same way the direct run-creation
        # endpoint does.
        target_refs = [
            str(item).strip()
            for item in (planning_context.get("target_refs") or [])
            if str(item or "").strip()
        ]
    if goal_template == "document_analysis" and planning_context.get("action"):
        # Whether to redo work follows from the action the button named, not
        # from the words of the message that carried it.
        generation_mode = DOCUMENT_ANALYSIS_ACTIONS[str(planning_context["action"])]
    elif not goal_template and requested_outcomes:
        generation_mode = (
            str(planning_context.get("generation_mode") or "").strip() or None
        )
    else:
        generation_mode = None
    command = {
        "source": source or (
            "goal_template" if goal_template
            else ("tab_button" if user.get("source") != "composer" else "chat")
        ),
        "text": request, "goal_template": goal_template,
        "chat_id": chat_id, "source_message_id": user["id"], "context_refs": refs,
        "target_refs": target_refs,
        "requested_outcomes": list(requested_outcomes or []),
        **({"generation_mode": generation_mode} if generation_mode else {}),
    }
    if goal_template in {"planning", "risk_revision"} and not planning_context.get("document_ids"):
        composer_docs = list(
            (user.get("document_context") or {}).get("document_ids") or []
        )
        if composer_docs or goal_template == "planning":
            planning_context["document_ids"] = composer_docs
    if active:
        response = runner.steer(
            workspace, active["id"], request, chat_id=chat_id,
            source_message_id=user["id"], context_refs=refs, target_refs=target_refs,
            run_context=planning_context, goal_template=goal_template,
            requested_outcomes=requested_outcomes,
            generation_mode=generation_mode,
        )
        # A live steering loop takes the message as a course correction rather
        # than a queued command, and says so: "queued behind" would describe
        # the opposite of what happened.
        if response.get("handled") == "steering":
            target_run_id = str((response.get("run") or {}).get("id") or active["id"])
            return {"kind": "steering_delivered", "run_id": target_run_id}
        return _queued_outcome(workspace, active["id"], response, user)

    parent_id = None
    for item in reversed(record.get("messages") or []):
        candidate = (item.get("outcome") or {}).get("run_id")
        if candidate:
            if not RUN_ID_RE.fullmatch(str(candidate)):
                break
            try:
                linked = store.load_run(workspace, candidate)
                if linked.get("chat_id") == chat_id and linked.get("status") in store.TERMINAL_STATUSES:
                    parent_id = candidate
            except WorkspaceError:
                pass
            break
    try:
        if planning_context:
            run = runner.start_command_run(
                workspace, mode, command, parent_run_id=parent_id,
                context=planning_context,
            )
        else:
            run = runner.start_command_run(
                workspace, mode, command, parent_run_id=parent_id,
            )
        return {"kind": "run_started", "run_id": run["id"], "command_id": run["command"]["id"]}
    except runner.AgentBusyError:
        raced = _active_run(workspace)
        if not raced or not store.is_command_run(raced):
            raise
        response = runner.steer(
            workspace, raced["id"], request, chat_id=chat_id,
            source_message_id=user["id"], context_refs=refs, target_refs=target_refs,
            run_context=planning_context, goal_template=goal_template,
            requested_outcomes=requested_outcomes,
            generation_mode=generation_mode,
        )
        return _queued_outcome(workspace, raced["id"], response, user)


def _queued_outcome(workspace: Workspace, run_id: str, response: dict, user: dict) -> dict:
    """A request that waits behind another run, stated so it cannot be misread.

    With only a kind and a position, a reply told the auditor the work was
    "now underway" while it sat behind a paused run that would never finish on
    its own. The note says what is true, and the status of the run being
    waited on says why.
    """

    waiting_on = store.load_run(workspace, run_id)
    queued = response.get("command") or next(
        (
            item for item in reversed(waiting_on.get("pending_commands") or [])
            if item.get("source_message_id") == user["id"]
        ),
        None,
    ) or {}
    status = str(waiting_on.get("status") or "")
    position = int(response.get("position") or 1)
    if status == "paused":
        note = (
            "Not started. This request is queued behind a run that is paused; "
            "it starts only after that run finishes. Tell the auditor it is "
            "queued, not underway, and that they can resume or stop the paused "
            "run to let it start."
        )
    else:
        note = (
            "Not started. This request is queued and starts when the current "
            f"run finishes (position {position}). Tell the auditor it is queued, "
            "not underway."
        )
    return {
        "kind": "command_queued", "run_id": run_id, "command_id": queued.get("id"),
        "position": position, "waiting_on_status": status, "note": note,
    }


#: How much of an older chat a new conversation is seeded with: a chat begun
#: before the one-agent chat has answers in its transcript and no conversation.
SEED_TURNS = 6
SEED_TURN_CHARS = 1_200


def _conversation_seed(
    record: dict,
    user: dict,
    *,
    workspace: Workspace | None = None,
    chat_id: str | None = None,
) -> list[dict]:
    """A chat's earlier text turns, bounded, to start its conversation from.

    Only for a chat whose transcript predates its conversation
    (``chat_conversation.seed``): what was said before, so "redraft it" still
    means what the turn before said. Text turns only (plus compact artifact
    references for turns that produced query/Python artifacts), and the current
    message is left out: it is the turn being started.
    """

    seed: list[dict] = []
    for message in (record.get("messages") or [])[-(SEED_TURNS * 2) :]:
        if message.get("id") == user.get("id") or message.get("kind") != "text":
            continue
        role = str(message.get("role") or "")
        content = str(message.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        suffix = ""
        if role == "assistant" and workspace is not None and chat_id:
            suffix = _artifact_history_note(workspace, chat_id, message)
        seed.append({"role": role, "content": _append_within_budget(content, suffix, SEED_TURN_CHARS)})
    return seed[-SEED_TURNS:]


def _process_message(
    workspace: Workspace, chat_id: str, user: dict, record: dict, mode: str,
    goal_template: str | None, run_kind: str | None = None, run_context: dict | None = None,
    requested_outcomes: list[str] | None = None, local_handler: str | None = None,
    *, ui_context: dict | None = None,
) -> dict:
    ws_kind = getattr(workspace, "kind", "audit")
    slash_command = None
    slash_argument = ""
    if commands.is_slash(user["content"]):
        slash_command, slash_argument = commands.parse_slash(
            user["content"], workspace_kind=ws_kind
        )
        if slash_command and slash_command.local_handler:
            local_handler = slash_command.local_handler

    # Local slash commands have precedence over active-run interactions: a
    # status check should report the engagement rather than answer a pending
    # agent question or spend a model turn.
    if local_handler == "status":
        return _process_status_message(workspace, chat_id, user)

    active = _active_run(workspace)
    # Free-text interactions have precedence over all routing.
    if active and active.get("interview", {}).get("pending_question"):
        runner.steer(workspace, active["id"], user["content"])
        outcome = {"kind": "interaction_answered", "run_id": active["id"]}
        def done(rec, stored):
            stored.update(state="complete", resolved_intent="interaction_response", outcome=outcome)
        _finalize(workspace, chat_id, user["id"], done)
        return outcome
    if active and store.is_command_run(active):
        interaction = next((item for item in active.get("interactions") or [] if item.get("status") == "pending" and item.get("type") == "clarification"), None)
        if interaction:
            runner.resolve_interaction(workspace, active["id"], interaction["id"], {"text": user["content"]})
            outcome = {"kind": "interaction_answered", "run_id": active["id"], "interaction_id": interaction["id"]}
            def done(rec, stored): stored.update(state="complete", resolved_intent="interaction_response", outcome=outcome)
            _finalize(workspace, chat_id, user["id"], done)
            return outcome

    if (
        local_handler is None
        and user["requested_intent"] == "auto"
        and not commands.is_slash(user["content"])
    ):
        phrase_command = commands.match_phrase(user["content"], workspace_kind=ws_kind)
        if phrase_command is not None and phrase_command.local_handler:
            local_handler = phrase_command.local_handler
    if local_handler == "run_data_tests":
        return _process_run_data_tests_message(workspace, chat_id, user, active)

    resolved = requested = user["requested_intent"]
    if requested == "auto" and commands.is_slash(user["content"]):
        # An explicit slash command is resolved outright, the same as a caller
        # passing `command` directly — it never reaches the model.
        matched_command = slash_command
        matched_argument = slash_argument
        if matched_command is None:
            matched_command, matched_argument = commands.parse_slash(
                user["content"], workspace_kind=ws_kind
            )
        if matched_command is None:
            text = f"Unknown command. Available: {commands.help_text(workspace_kind=ws_kind)}"
            outcome = {"kind": "clarification_requested"}
            def done(rec, stored):
                stored.update(state="complete", resolved_intent="clarify", outcome=outcome)
                _append_assistant(rec, kind="clarification", content=text, resolved="clarify", reply_to=stored["id"], outcome=outcome)
            _finalize(workspace, chat_id, user["id"], done)
            return outcome
        resolved = "act"
        goal_template = matched_command.goal_template
        if matched_argument:
            run_context = {**(run_context or {}), "instruction": matched_argument}
    elif requested == "auto":
        # A message that *is* a registered command phrase resolves without a
        # model turn. Anything else is a turn of the chat's agent, which
        # decides whether to answer or to start work.
        phrase_match = commands.match_phrase(user["content"], workspace_kind=ws_kind)
        resolved = "act" if phrase_match else "coordinate"
        if phrase_match:
            goal_template = phrase_match.goal_template

    if resolved in {"ask", "coordinate"}:
        # One agent per chat: a typed message is a turn of it, which answers or
        # acts as the message needs. An explicit Ask is the same turn with
        # reads only — it promises the workspace will not change.
        return _process_agent_message(
            workspace, chat_id, user, record, mode,
            ui_context=ui_context, read_only=resolved == "ask",
        )

    if run_kind == "intake":
        if active:
            text = "Another workspace run is active. Finish or cancel it before starting folder intake."
            outcome = {"kind": "clarification_requested", "run_id": active["id"]}
            def done(rec, stored):
                stored.update(state="complete", resolved_intent="clarify", outcome=outcome)
                _append_assistant(rec, kind="clarification", content=text, resolved="clarify", reply_to=stored["id"], outcome=outcome)
            _finalize(workspace, chat_id, user["id"], done)
            return outcome
        run = runner.start_run(
            workspace, mode, run_context or {}, kind="intake",
            chat_id=chat_id, source_message_id=user["id"],
        )
        outcome = {"kind": "run_started", "run_id": run["id"], "command_id": None}
        def done(rec, stored): stored.update(state="complete", resolved_intent="act", outcome=outcome)
        _finalize(workspace, chat_id, user["id"], done)
        return outcome

    try:
        outcome = _launch_command(
            workspace, chat_id, user, record, mode, goal_template=goal_template,
            run_context=run_context, requested_outcomes=requested_outcomes,
        )
    except CommandLaunchError as error:
        text = str(error)
        outcome = {"kind": "clarification_requested"}
        if error.run_id:
            outcome["run_id"] = error.run_id
        def done(rec, stored):
            stored.update(state="complete", resolved_intent="clarify", outcome=outcome)
            _append_assistant(rec, kind="clarification", content=text, resolved="clarify", reply_to=stored["id"], outcome=outcome)
        _finalize(workspace, chat_id, user["id"], done)
        return outcome
    def done(rec, stored): stored.update(state="complete", resolved_intent="act", outcome=outcome)
    _finalize(workspace, chat_id, user["id"], done)
    return outcome


def _process_agent_message(
    workspace: Workspace, chat_id: str, user: dict, record: dict, mode: str,
    *, ui_context: dict | None = None, read_only: bool = False,
) -> dict:
    """Carry a typed message as a turn of the chat's agent.

    The loop is started with the auditor's words verbatim and continues the
    chat's own conversation
    (``chat_conversation``), which is prepared here first: seeded from an
    older chat's turns the first time, and caught up on any run a button or
    slash command finished since the last turn.
    """
    prepare_agent_conversation(workspace, chat_id, record, user)
    attached_docs = list((user.get("document_context") or {}).get("document_ids") or [])
    context = {
        "chat_conversation": True,
        **({"read_only": True} if read_only else {}),
        **({"document_ids": attached_docs} if attached_docs else {}),
        **({"ui_context": ui_context} if ui_context else {}),
        # Whether the whole workspace may be regenerated is read from what the
        # auditor wrote, and never decided by the loop itself.
        **(
            {"force_confirmed": True}
            if agent_workflow.command_generation_mode({"text": user.get("content")}) == "force"
            else {}
        ),
    }
    try:
        outcome = _launch_command(
            workspace, chat_id, user, record, mode,
            text=str(user.get("content") or ""),
            source=store.LOOP_COMMAND_SOURCE,
            run_context=context,
        )
    except CommandLaunchError as error:
        text = str(error)
        outcome = {"kind": "clarification_requested"}
        if error.run_id:
            outcome["run_id"] = error.run_id

        def refused(rec, stored):
            stored.update(state="complete", resolved_intent="clarify", outcome=outcome)
            _append_assistant(rec, kind="clarification", content=text, resolved="clarify", reply_to=stored["id"], outcome=outcome)

        _finalize(workspace, chat_id, user["id"], refused)
        return outcome

    def done(rec, stored):
        stored.update(state="complete", resolved_intent="act", outcome=outcome)

    _finalize(workspace, chat_id, user["id"], done)
    return outcome


def prepare_agent_conversation(
    workspace: Workspace, chat_id: str, record: dict, user: dict
) -> None:
    """Bring the chat's conversation up to date before the agent's next turn."""
    if not chat_conversation.exists(workspace, chat_id):
        chat_conversation.seed(
            workspace, chat_id,
            _conversation_seed(record, user, workspace=workspace, chat_id=chat_id),
        )
    outcomes = []
    for summary in reversed(store.list_runs(workspace)):  # oldest first
        if (
            summary.get("chat_id") != chat_id
            or summary.get("engine") == "agent"
            or summary.get("status") not in store.TERMINAL_STATUSES
        ):
            continue
        try:
            run = store.load_run(workspace, str(summary["id"]))
        except WorkspaceError:
            continue
        # A loop's child is part of the loop's own turn, already in the
        # conversation as the tool results that started and read it.
        if (run.get("command") or {}).get("parent_command_id"):
            continue
        answer = next(
            (
                str(item.get("content") or "")
                for item in reversed(run.get("messages") or [])
                if item.get("role") == "agent" and str(item.get("content") or "").strip()
            ),
            "",
        )
        outcomes.append({
            "run_id": run["id"],
            "request": str((run.get("command") or {}).get("text") or ""),
            "answer": answer,
        })
    if outcomes:
        chat_conversation.record_outcomes(workspace, chat_id, outcomes)


def _status_label(value: str) -> str:
    return str(value or "unknown").replace("_", " ").capitalize()


def _plan_status_text(workspace: Workspace) -> str:
    """Render a concise deterministic Annual Audit Plan status reply."""
    from .audit_plan import engagements as plan_engagements
    from .audit_plan import methodology as meth_mod
    from .audit_plan import store as plan_store

    meth = meth_mod.load_methodology(workspace)
    years = plan_store.list_years(workspace)
    lines = ["## Audit plan status", ""]
    if meth is None:
        lines.append("**Stage:** Methodology not configured yet.")
        lines.append("")
        lines.append(
            "Configure the risk methodology (factor groups, factors, weights, bands, and coverage cycles) to begin."
        )
    else:
        factors = meth.get("factors") or []
        group_desc = ", ".join(
            f"{g.get('name') or g.get('id')} ({sum(1 for f in factors if f.get('group') == g.get('id'))})"
            for g in meth.get("groups") or []
        )
        lines.append(
            f"**Methodology:** v{meth.get('version', 1)} · {group_desc or 'no factor groups'}"
        )
        if not years:
            lines.append("**Assessments:** No assessment years created yet.")
        else:
            latest_year = years[0]
            try:
                assess = plan_store.get_assessment(workspace, latest_year)
            except WorkspaceError as error:
                assess = None
                lines.append(f"**Latest year:** {latest_year} could not be read ({error}).")
            if assess is not None:
                summary = assess.get("summary") or {}
                units = assess.get("units") or []
                in_scope = [u for u in units if u.get("in_scope", True)]
                scored = [u for u in in_scope if u.get("final_rating")]
                counts = summary.get("rating_counts") or {}
                labels = {str(r.get("id")): str(r.get("label") or r.get("id")) for r in meth.get("ratings") or []}
                rating_str = ", ".join(
                    f"{labels.get(str(rid), rid)} {n}" for rid, n in counts.items() if n
                ) or "none rated"
                state_label = "approved and locked" if assess.get("locked") else "open"
                lines.append(
                    f"**Latest year:** {latest_year} ({state_label}) — "
                    f"{len(in_scope)} in-scope unit(s), {len(scored)} rated ({rating_str}); "
                    f"{summary.get('due_units', 0)} due; "
                    f"{len(assess.get('drivers') or [])} top-down driver(s)"
                )
                try:
                    headline = plan_engagements.get_dashboard(workspace, latest_year).get("headline") or {}
                except WorkspaceError:
                    headline = None
                if headline is not None:
                    in_progress = sum(int(headline.get(k) or 0) for k in ("planning", "fieldwork", "reporting"))
                    lines.append(
                        f"**Plan execution ({latest_year}):** {headline.get('planned_lines', 0)} planned "
                        f"engagement(s) — {headline.get('completed_total', 0)} completed, "
                        f"{in_progress} in progress, {headline.get('not_started', 0)} not started, "
                        f"{headline.get('deferred', 0)} deferred"
                    )
            if len(years) > 1:
                lines.append(f"**All years:** {', '.join(str(y) for y in years)}")
    if workspace.documents:
        lines.append(f"**Documents:** {len(workspace.documents)} uploaded")
    active = _active_run(workspace)
    if active:
        lines.extend(["", f"**Current run:** {_current_activity(active)}."])
    return "\n".join(lines)


def _audit_status_text(workspace: Workspace) -> str:
    """Render the deterministic engagement projection as a concise chat reply."""
    if getattr(workspace, "kind", "audit") == "audit_plan":
        return _plan_status_text(workspace)
    phases = engagement_progress.engagement_status_payload(workspace).get("phases") or []
    states = {str(phase.get("state") or "") for phase in phases}
    if "attention" in states:
        overall = "Needs attention"
    elif phases and all(bool(phase.get("complete")) for phase in phases):
        overall = "Complete"
    elif "in_progress" in states or "complete" in states:
        overall = "In progress"
    else:
        overall = "Not started"

    lines = ["## Audit status", "", f"**Overall:** {overall}", ""]
    for phase in phases:
        line = (
            f"- **{phase.get('label') or phase.get('id')}:** "
            f"{_status_label(phase.get('state'))}"
        )
        summary = str(phase.get("summary") or "").strip()
        if summary:
            line += f" — {summary}"
        lines.append(line)
        for issue in (phase.get("issues") or [])[:2]:
            lines.append(f"  - Attention: {issue}")

    active = _active_run(workspace)
    if active:
        lines.extend(["", f"**Current run:** {_current_activity(active)}."])
    return "\n".join(lines)


def _process_status_message(workspace: Workspace, chat_id: str, user: dict) -> dict:
    content = _audit_status_text(workspace)
    outcome = {"kind": "status"}

    def done(rec, stored):
        answer = _append_assistant(
            rec, kind="text", content=content, resolved="ask",
            reply_to=stored["id"], outcome=outcome,
        )
        outcome["message_id"] = answer["id"]
        stored.update(state="complete", resolved_intent="ask", outcome=outcome)

    _finalize(workspace, chat_id, user["id"], done)
    return outcome


def _run_data_tests_text(workspace: Workspace, active: dict | None) -> tuple[str, dict]:
    """Run every Data Test the way the Data Tests page's Run all does.

    Refused while a run is live: the run may be committing to the same tests,
    and the one-live-run rule exists so a workspace has one writer at a time.
    """

    from . import data_tests

    if active is not None:
        return (
            f"A run is in progress ({_current_activity(active)}), so the data "
            "tests were not run. Run them again once it finishes.",
            {"kind": "status", "data_tests": "busy", "run_id": active["id"]},
        )
    titles = {str(item["id"]): str(item.get("title") or "") for item in workspace.data_tests}
    if not titles:
        return "There are no data tests in this workspace to run.", {
            "kind": "status", "data_tests": "none",
        }
    batch = data_tests.run_all(workspace)
    completed = batch.get("completed") or []
    failed = batch.get("failed") or []
    with_exceptions = [
        item for item in completed if int(item.get("exception_count") or 0) > 0
    ]
    lines = [
        "## Data tests run",
        "",
        f"Ran {batch.get('total', len(titles))} data tests locally: "
        f"{len(completed)} completed, {len(with_exceptions)} of them with "
        f"exceptions, and {len(failed)} could not run.",
    ]
    if with_exceptions:
        lines.extend(["", "**Exceptions found**"])
        lines.extend(
            f"- {item['data_test_id']} — {titles.get(item['data_test_id']) or 'Untitled'}: "
            f"{item['exception_count']} exception(s)"
            for item in with_exceptions
        )
    if failed:
        lines.extend(["", "**Could not run**"])
        lines.extend(
            f"- {item['data_test_id']} — {titles.get(item['data_test_id']) or 'Untitled'}: "
            f"{item.get('error') or 'unknown error'}"
            for item in failed
        )
    return "\n".join(lines), {
        "kind": "status",
        "data_tests": "ran",
        "total": batch.get("total", len(titles)),
        "completed": len(completed),
        "with_exceptions": len(with_exceptions),
        "failed": len(failed),
    }


def _process_run_data_tests_message(
    workspace: Workspace, chat_id: str, user: dict, active: dict | None,
) -> dict:
    content, outcome = _run_data_tests_text(workspace, active)

    def done(rec, stored):
        answer = _append_assistant(
            rec, kind="text", content=content, resolved="act",
            reply_to=stored["id"], outcome=outcome,
        )
        outcome["message_id"] = answer["id"]
        stored.update(state="complete", resolved_intent="act", outcome=outcome)

    _finalize(workspace, chat_id, user["id"], done)
    return outcome


def _current_activity(run: dict) -> str:
    status = str(run.get("status") or "")
    if status in {*store.TERMINAL_STATUSES, *store.RESUMABLE_STATUSES}:
        return status.replace("_", " ")
    activity = run.get("activity") or {}
    label = str(activity.get("label") or "").strip()
    if label:
        current, total = activity.get("current"), activity.get("total")
        if isinstance(current, int) and isinstance(total, int) and total > 0:
            label = f"{label} ({current}/{total})"
        detail = str(activity.get("detail") or "").strip()
        return f"{label} — {detail}" if detail else label
    for action in run.get("actions") or []:
        if action.get("status") == "running":
            return str(action.get("type") or "executing action").replace("_", " ")
    for stage in (run.get("plan") or {}).get("stages") or []:
        for task in stage.get("tasks") or []:
            if task.get("status") in {"running", "awaiting_approval"}:
                return str(task.get("detail") or task.get("title") or "executing")
    return str(run.get("status") or "").replace("_", " ")


def _summary_line(run: dict) -> str:
    """One line of plain language about where the run got to.

    The domain summary markdown is an audit work product whose first line is a
    heading ("# Document analysis"), which says nothing on a card. The agent's
    own closing turn is the sentence a reader wants, so it is preferred and the
    markdown heading is never used as a summary.
    """
    for message in reversed(run.get("messages") or []):
        if message.get("role") == "agent":
            first = str(message.get("content") or "").strip().splitlines()
            if first and first[0].strip():
                return first[0].strip()
    for entry in reversed(run.get("narration") or []):
        if str(entry.get("text") or "").strip():
            return str(entry["text"]).strip()
    if run.get("error"):
        return str(run["error"])
    if run.get("warnings"):
        return str(run["warnings"][-1])
    # Runs recorded before narration existed still deserve a sentence; the
    # closing text is a pure projection, so it can be derived on read.
    if str(run.get("status") or "") in store.TERMINAL_STATUSES:
        derived = narration.closing_text(run).splitlines()
        if derived:
            return derived[0]
    return ""


# Terminal statuses are the run's verdict; a raw identifier ("completed with
# open items") makes the reader translate it. These do not replace `status`,
# which stays the machine value every client already keys on.
_STATUS_LABELS = {
    "queued": "Queued",
    "interpreting": "Working out the plan",
    "executing": "Working",
    "verifying": "Checking the result",
    "awaiting_approval": "Waiting for your approval",
    "awaiting_input": "Waiting for your answer",
    "paused": "Paused",
    "interrupted": "Interrupted",
    "completed": "Done",
    "completed_with_open_items": "Done, with things for you",
    "completed_with_issues": "Done, with issues",
    "completed_with_failures": "Done, with parts unfinished",
    "failed": "Couldn't finish",
    "cancelled": "Stopped",
}


def _assign_turns(transcript: list[dict], linked_runs: dict[str, dict]) -> list[dict]:
    """Stamp each transcript item with the turn it answers; return the turns.

    A turn is one message the auditor typed and everything it brought about:
    the reply, the runs it started, what those runs said and asked. Item
    timestamps alone could not say that: a run still talking when the next
    message arrived interleaved its output into the next turn. Ownership is
    read from the records — a run belongs to the messages that started or
    steered it (a child to its parent's), a reply to the message it answers —
    and time decides only between the messages that fed one run, so a
    steering message's consequences sit under the steering message.
    """

    starters = sorted(
        (
            item for item in transcript
            if item.get("type") == "message" and not item.get("derived") and item.get("role") == "user"
        ),
        key=lambda item: (float(item.get("ordinal") or 0), str(item.get("created_at") or "")),
    )
    position = {item["id"]: index for index, item in enumerate(starters)}
    created = {item["id"]: str(item.get("created_at") or "") for item in starters}
    fed: dict[str, list[str]] = {}
    for item in starters:
        outcome = item.get("outcome") or {}
        # A queued command waits on the run ahead; it does not steer it.
        if outcome.get("run_id") and outcome.get("kind") != "command_queued":
            fed.setdefault(str(outcome["run_id"]), []).append(item["id"])
    for run in linked_runs.values():
        source = str(run.get("source_message_id") or "")
        if source in position and source not in fed.get(run["id"], []):
            fed.setdefault(run["id"], []).append(source)

    def run_turns(run_id: str) -> list[str]:
        seen: set[str] = set()
        while run_id and run_id not in seen:
            seen.add(run_id)
            if fed.get(run_id):
                return sorted(fed[run_id], key=position.__getitem__)
            run_id = str((linked_runs.get(run_id) or {}).get("parent_run_id") or "")
        return []

    def at_or_before(candidates: list[str], at: str) -> str | None:
        chosen = None
        for candidate in candidates:
            if created[candidate] <= at:
                chosen = candidate
        return chosen or (candidates[0] if candidates else None)

    every = [item["id"] for item in starters]
    members: dict[str, list[dict]] = {turn: [] for turn in every}
    for item in transcript:
        at = str(item.get("created_at") or "")
        if item.get("id") in position:
            turn = item["id"]
        elif ":command:" in str(item.get("id") or "") and item.get("source_message_id") in position:
            turn = item["source_message_id"]
        elif item.get("run_id"):
            turn = at_or_before(run_turns(str(item["run_id"])), at) or at_or_before(every, at)
        elif item.get("reply_to_id") in position:
            turn = item["reply_to_id"]
        else:
            turn = at_or_before(every, at)
        item["turn_id"] = turn
        if turn is not None:
            members[turn].append(item)
    return [
        {
            "id": turn,
            "message_id": turn,
            "run_ids": list(dict.fromkeys(
                str(item["run_id"]) for item in members[turn] if item.get("run_id")
            )),
        }
        for turn in every
    ]


def _run_card_anchor(run: dict, fallback_created_at: object) -> str:
    """Where a run's card sorts: after everything it has said or asked, so far.

    The card is a receipt of where the run currently stands, not a bulletin
    posted at launch. A run that keeps talking — a context note, a repair, its
    eventual close — must not leave that receipt stranded next to the message
    that started it while the conversation visibly continues below. The
    anchor is also what places a steered run in its latest turn
    (``_assign_turns`` picks the last feeding message at or before it), so the
    live activity block sits under the message the auditor sent last.
    """
    latest = str(fallback_created_at or "")
    for message in run.get("messages") or []:
        candidate = str(message.get("at") or "")
        if candidate > latest:
            latest = candidate
    for milestone in run.get("milestones") or []:
        candidate = str(milestone.get("created_at") or "")
        if candidate > latest:
            latest = candidate
    for interaction in run.get("interactions") or []:
        candidate = str(interaction.get("created_at") or "")
        if candidate > latest:
            latest = candidate
    for approval in run.get("approvals") or []:
        candidate = str(approval.get("created") or "")
        if candidate > latest:
            latest = candidate
    # A context read is something the run said, in cards rather than in a
    # sentence. Leaving it out of the chase stranded the receipt mid-run: reads
    # written before the last message sorted above the card and reads written
    # after it sorted below, so the card appeared wedged between them.
    for read in run.get("context_reads") or []:
        candidate = str(read.get("at") or "")
        if candidate > latest:
            latest = candidate
    return latest


def _coalesced_context_reads(reads: list) -> list[dict]:
    """One card per stage, not one per unit.

    A capability that fans out reads its documents a unit at a time, so a
    sixteen-document analysis emitted sixteen cards each saying "Reading 1
    document". The reading is per stage from the auditor's side: consecutive
    reads for the same stage merge into the set of documents that stage saw,
    anchored where its reading began.

    The prose sentence belongs to a single read, so a merged group drops it
    rather than presenting one unit's sentence as the group's; the card
    describes itself from its own contents in that case.
    """
    groups: list[dict] = []
    for read in reads:
        if not isinstance(read, Mapping):
            continue
        entry = dict(read)
        current = groups[-1] if groups else None
        if current is None or current["stage_title"] != entry.get("stage_title"):
            groups.append({**entry, "merged": 1})
            continue
        for field in ("documents", "withheld"):
            seen = {
                str(item.get("document_id"))
                for item in current.get(field) or []
            }
            current[field] = list(current.get(field) or []) + [
                item
                for item in entry.get(field) or []
                if str(item.get("document_id")) not in seen
            ]
        for field in ("supporting", "unavailable"):
            current[field] = list(
                dict.fromkeys(list(current.get(field) or []) + list(entry.get(field) or []))
            )
        current["merged"] += 1
        current["sentence"] = ""
    for group in groups:
        group.pop("merged", None)
    return groups


def _run_start_anchor(run: dict, fallback_created_at: object) -> str:
    """Where a run's opening line sorts: when the run began, not where its
    receipt lands. ``plan_line`` reads as the agent speaking before it did
    anything, so it must not share ``_run_card_anchor``'s late timestamp —
    doing so once dragged the opening line down past every milestone and
    narration line the run went on to produce.
    """
    return str(run.get("created") or fallback_created_at or "")


def _plan_line_entry(run_id: str, plan_line: str, run: dict, fallback_created_at: object) -> dict:
    return {
        "id": f"run:{run_id}:plan_line", "type": "message", "derived": True,
        "role": "assistant", "kind": "text", "content": plan_line,
        "created_at": _run_start_anchor(run, fallback_created_at), "state": "complete",
        "requested_intent": None, "resolved_intent": None,
        "reply_to_id": None, "artifact_ids": [], "outcome": None, "error": None,
        "run_id": run_id,
    }


#: A finished loop's own offers come first, then deterministic readiness. The
#: loop just did the work and knows what it left; readiness knows what the
#: engagement needs next. Both, in that order, and no more than this many.
MAX_CHAT_SUGGESTIONS = 3


def _loop_suggestions(run: dict) -> list[dict]:
    """The closing turn's offers, projected as chat suggestions."""

    projected = []
    for item in run.get("suggestions") or []:
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        outcomes = [str(value) for value in item.get("requested_outcomes") or []]
        message = str(item.get("message") or "").strip()
        projected.append({
            # Not a readiness suggestion: it came from the run that just
            # finished, not from what the workspace is missing.
            "capability": "",
            "requested_outcomes": outcomes,
            "target_refs": [str(value) for value in item.get("target_refs") or []],
            "label": label,
            "command": message or label,
            "message": message,
            "reason": "Suggested by the agent when it finished",
            "source": "agent",
        })
    return projected


def _review_suggestion(runs: list[dict]) -> list[dict]:
    """One offer to review the newest run that ended badly and was never read.

    A run that failed or stopped with open items is the auditor's problem to
    decide about, and today the only way to ask what happened is to type it.
    The offer disappears once a loop has inspected that run.
    """

    for run in runs:
        if run.get("status") not in store.TERMINAL_STATUSES:
            continue
        if run.get("status") == "completed" or run.get("engine") == store.AGENT_ENGINE:
            return []
        if run.get("reviewed_by_run_id"):
            return []
        return [{
            "capability": "",
            "requested_outcomes": [],
            "target_refs": [],
            "label": "Review this run with the agent",
            "command": f"Review run {run['id']}",
            "message": f"Review run {run['id']}",
            "reason": "It did not finish cleanly",
            "source": "agent",
        }]
    return []


def _assessment_suggestion(workspace: Workspace) -> list[dict]:
    """Offer to assess a document the current plan was never measured against.

    Deliberately an offer rather than a watch. The framework does not decide
    that an artifact has gone stale — it cannot, without assessing currency on
    its own, which is the one judgment it is not allowed to make. What it can
    see is narrower and honest: a document arrived after the memorandum was
    written, and nobody has yet asked what it changes.
    """

    try:
        apm_updated = str((workspace.planning or {}).get("updated") or "")
        newer = [
            item
            for item in workspace.documents
            if str(item.get("created") or item.get("updated") or "") >= apm_updated
        ]
        if not apm_updated or not newer:
            return []
        latest = planning_delta.latest(workspace)
        covered = set((latest or {}).get("document_ids") or [])
        pending = [item for item in newer if str(item.get("id")) not in covered]
        if not pending:
            return []
    except Exception:
        return []
    subject = pending[0]
    name = str(subject.get("title") or subject.get("source") or subject.get("id"))
    return [{
        "capability": "",
        "requested_outcomes": [],
        "target_refs": [f"document:{subject.get('id')}"],
        "label": f"Assess what {name} changes",
        "command": f"Assess what {name} changes for the APM and RCM",
        "message": f"Assess what {name} changes for the APM and RCM",
        "reason": "It arrived after the memorandum was written",
        "source": "agent",
    }]


def _plan_chat_suggestions(
    workspace: Workspace, linked_runs: dict[str, dict]
) -> list[dict]:
    from .audit_plan import methodology as meth_mod
    from .audit_plan import store as plan_store

    newest = sorted(
        linked_runs.values(), key=lambda item: str(item.get("created") or ""), reverse=True
    )
    latest_loop = next(
        (
            run for run in newest
            if run.get("engine") == store.AGENT_ENGINE
            and run.get("status") in store.TERMINAL_STATUSES
        ),
        None,
    )
    suggestions = _loop_suggestions(latest_loop or {})
    suggestions.extend(_review_suggestion(newest))
    seen = {item["label"] for item in suggestions}

    def offer(label: str, message: str, reason: str) -> None:
        if label in seen or len(suggestions) >= MAX_CHAT_SUGGESTIONS:
            return
        seen.add(label)
        suggestions.append({
            "capability": "",
            "requested_outcomes": [],
            "target_refs": [],
            "label": label,
            "command": message,
            "message": message,
            "reason": reason,
            "source": "plan",
        })

    meth = meth_mod.load_methodology(workspace)
    years = plan_store.list_years(workspace)
    if meth is None:
        offer(
            "Set up risk methodology",
            "Help me configure the risk assessment methodology for this annual audit plan.",
            "No methodology is configured yet",
        )
    elif not years:
        offer(
            "Create assessment year",
            "Create a new assessment year and help me build the audit universe.",
            "Methodology is ready; no assessment year exists yet",
        )
    else:
        yr = years[0]
        try:
            assess = plan_store.get_assessment(workspace, yr)
        except WorkspaceError:
            assess = None
        if assess is not None:
            units = assess.get("units") or []
            in_scope = [u for u in units if u.get("in_scope", True)]
            unscored = [u for u in in_scope if not u.get("final_rating")]
            if not in_scope:
                offer(
                    "Add universe units",
                    f"Help me add auditable units to the {yr} risk assessment.",
                    f"No units in {yr} yet",
                )
            elif unscored:
                offer(
                    f"Score {len(unscored)} unscored unit(s)",
                    f"Review the {len(unscored)} unscored unit(s) in {yr} and help me score them.",
                    f"{len(unscored)} unit(s) still need risk scores",
                )
            if workspace.documents and in_scope and not assess.get("locked"):
                offer(
                    "Revise risk scores from documents",
                    f"/revise risk Review the uploaded documents and propose risk updates for {yr}.",
                    f"{len(workspace.documents)} document(s) available for risk revision",
                )
            if in_scope:
                offer(
                    f"Summarize {yr} audit plan",
                    f"Summarize the {yr} risk assessment, due engagements, and execution status.",
                    "Quick overview of coverage and plan progress",
                )

    return suggestions[:MAX_CHAT_SUGGESTIONS]


def _chat_suggestions(
    workspace: Workspace,
    workflow_state: dict | None,
    linked_runs: dict[str, dict],
    record: dict | None = None,
) -> list[dict]:
    """What to do next, under the chat's last answer: at most three cards.

    In the order a person should take them. What they owe comes first — the
    review queue's acts, which are concrete and cannot go stale, since a
    signed-off record leaves the queue. Then what the agent offered when it
    last finished, but only while that is still the newest turn: an offer
    from three messages ago reads as the agent's current advice. Then what
    the engagement is actually missing. A fixed menu of workflows offered the
    same buttons whatever had been done, and kept "Full audit" on offer for an
    audit already finished and only waiting on its review.
    """

    if getattr(workspace, "kind", "audit") == "audit_plan":
        return _plan_chat_suggestions(workspace, linked_runs)
    newest = sorted(
        linked_runs.values(), key=lambda item: str(item.get("created") or ""), reverse=True
    )
    last_typed = max(
        (
            str(item.get("created_at") or "")
            for item in (record or {}).get("messages") or []
            if item.get("role") == "user"
        ),
        default="",
    )
    latest_loop = next(
        (
            run for run in newest
            if run.get("engine") == store.AGENT_ENGINE
            and run.get("status") in store.TERMINAL_STATUSES
        ),
        None,
    )
    current_loop = latest_loop if latest_loop and str(latest_loop.get("created") or "") >= last_typed else None
    suggestions = _owed_suggestions(workspace)
    suggestions.extend(_loop_suggestions(current_loop or {}))
    suggestions.extend(_review_suggestion(newest))
    suggestions.extend(_assessment_suggestion(workspace))
    seen = {item["label"] for item in suggestions}
    for item in narration.next_steps(workspace, workflow_state):
        if item["label"] in seen:
            continue
        suggestions.append(item)
        seen.add(item["label"])
    return suggestions[:MAX_CHAT_SUGGESTIONS]


#: The review queue's acts as the thing a person does, and what it is done to.
_OWED_ACTS: dict[str, tuple[str, str, str]] = {
    "finding": ("Confirm", "finding", "findings"),
    "rcm_matrix": ("Review", "matrix", "matrices"),
    "cycle_ruleset": ("Approve", "cycle ruleset", "cycle rulesets"),
    "file": ("Sign off", "file", "files"),
    "skill": ("Accept", "skill", "skills"),
}
MAX_OWED_SUGGESTIONS = 2


def _owed_suggestions(workspace: Workspace) -> list[dict]:
    """The review queue, one card per act: what a person still owes a sign-off.

    Opens the review page rather than asking the agent: no action signs off,
    so the only useful thing the card can do is take the auditor there.
    """

    try:
        queue = sign_off.queue(workspace)
    except Exception:
        # A suggestion strip must never be the reason a chat fails to load.
        return []
    cards: list[dict] = []
    for group in queue.get("groups") or []:
        verb, one, many = _OWED_ACTS.get(str(group.get("kind")), ("Review", "item", "items"))
        count = int(group.get("count") or 0)
        items = list(group.get("items") or [])
        if not count or not items:
            continue
        moved = sum(1 for item in items if item.get("state") == "changed_since")
        titles = [str(item.get("title") or item.get("id")) for item in items[:2]]
        named = "; ".join(titles) + (f" and {count - len(titles)} more" if count > len(titles) else "")
        cards.append({
            "capability": "",
            "requested_outcomes": [],
            "target_refs": [],
            "label": f"{verb} {count} {one if count == 1 else many}",
            "command": "",
            "reason": (f"{moved} changed since signed off · " if moved else "") + named,
            "source": "review",
            "destination": "review",
        })
        if len(cards) >= MAX_OWED_SUGGESTIONS:
            break
    return cards


#: Statuses a chat agent's turn can end in and still read as a plain reply.
_REPLY_STATUSES = frozenset({"completed", "completed_with_open_items"})


def _visible_trace(run: dict) -> list[dict]:
    """The loop's tool calls as the chat shows them: ``finish`` is the reply."""
    return [
        dict(item) for item in run.get("loop_trace") or []
        if str(item.get("tool") or "") != "finish"
    ][-30:]


def _conversational_turn(run: dict) -> tuple[bool, bool]:
    """Whether ``run`` is a turn of the chat's agent, and whether it acted.

    A turn that only read and answered is a reply, not a job: it has no
    stages, no children and no actions, and a run card around it says only
    "Done". A turn that started a child run or took an action did work, and
    keeps its card from the moment it did.
    """
    conversational = bool(
        (run.get("context") or {}).get("chat_conversation")
        and run.get("engine") == store.AGENT_ENGINE
    )
    acted = bool(run.get("children") or run.get("actions"))
    return conversational, acted


def _run_projection(run: dict) -> dict:
    summary = store.run_summary(run)
    open_items = narration.blockers(run)
    status = str(run.get("status") or "")
    conversational, acted = _conversational_turn(run)
    summary.update({
        "type": "run", "derived": True, "run_id": run["id"],
        "id": f"run:{run['id']}", "created_at": run.get("created"),
        "title": (run.get("command") or {}).get("text") or (run.get("goal") or {}).get("objective") or run.get("kind", "Agent run"),
        "current_activity": _current_activity(run),
        # A unit that stopped needing a person is attention even when it never
        # became a typed interaction — that gap is why blocked work used to end
        # a run silently.
        "pending_attention": bool(
            any(item.get("status") == "pending" for item in run.get("approvals") or [])
            or any(item.get("status") == "pending" for item in run.get("interactions") or [])
            # Waiting on evidence is not a question for the auditor here: it is
            # answered on the Document Tests page by supplying the evidence, and
            # flagging it made every fieldwork run read "Needs you".
            or any(item["severity"] not in {"review", "evidence"} for item in open_items)
        ),
        "status_label": _STATUS_LABELS.get(status, status.replace("_", " ")),
        "plan_line": (run.get("workflow") or {}).get("workflow_explanation") or "",
        # The tail is what a live card shows; the whole log stays on the record.
        "narration": list(run.get("narration") or [])[-12:],
        "blockers": open_items,
        "summary_line": _summary_line(run),
        # A steering loop's own runs. The transcript nests their cards under
        # the loop's, so the auditor reads one request rather than a pile of
        # unexplained runs that appeared at the same time.
        "children": list(run.get("children") or []),
        # The folded turn line's "3 stages": the plan itself is fetched only
        # when the turn's block is opened.
        "plan_steps": execution_plan.step_count(run),
        "suggestions": list(run.get("suggestions") or []),
        "tool_trace": _visible_trace(run),
        "conversational": conversational,
        "acted": acted,
    })
    # Drawn as its closing message alone. Anything still owed — a question,
    # an approval, a blocker — or a multi-step plan the agent wrote keeps the
    # turn's activity block so the checklist and attention items stay visible.
    summary["reply_only"] = bool(
        conversational and not acted and not summary["plan_steps"]
        and status in _REPLY_STATUSES
        and not summary["pending_attention"]
    )
    return summary


def get_chat(workspace: Workspace, chat_id: str, *, include_suggestions: bool = True) -> dict:
    record = _read(workspace, chat_id)
    # Missing documents remain in immutable message snapshots but are removed
    # from the active composer context and explicitly reported.
    known = {str(item.get("id")) for item in workspace.documents}
    attached = list(record.get("composer_context", {}).get("document_ids") or [])
    active_missing = [value for value in attached if value not in known]
    referenced_ids = {
        value for item in record.get("messages") or []
        for value in (item.get("document_context") or {}).get("document_ids") or []
    }
    missing = sorted({*active_missing, *(value for value in referenced_ids if value not in known)})
    if active_missing:
        record["composer_context"]["document_ids"] = [value for value in attached if value in known]
        record["updated_at"] = utcnow()
        write_json_atomic(_chat_path(workspace, chat_id), record)

    artifact_ids = {value for item in record.get("messages") or [] for value in item.get("artifact_ids") or []}
    artifacts = {}
    artifact_errors = []
    for artifact_id in artifact_ids:
        try:
            artifacts[artifact_id] = _artifact(workspace, chat_id, artifact_id)
        except WorkspaceError as error:
            artifact_errors.append({"id": artifact_id, "error": str(error)})

    run_summaries = store.list_runs(workspace)
    linked = []
    linked_runs: dict[str, dict] = {}
    for summary in run_summaries:
        if summary.get("chat_id") == chat_id:
            try:
                run = store.load_run(workspace, summary["id"])
            except WorkspaceError:
                continue
            linked_runs[run["id"]] = run
            linked.append(_run_projection(run))
    # A chat agent's reply keeps its tables and charts in the same store.
    for run in linked_runs.values():
        for message in run.get("messages") or []:
            for artifact_id in message.get("artifact_ids") or []:
                if artifact_id in artifacts:
                    continue
                try:
                    artifacts[artifact_id] = _artifact(workspace, chat_id, artifact_id)
                except WorkspaceError as error:
                    artifact_errors.append({"id": artifact_id, "error": str(error)})
    by_run = {item["run_id"]: item for item in linked}
    # A command queued behind a busy run is relaunched as its own child run when
    # the parent finishes, and that child carries the queueing message's id. It
    # is how a queued command is told apart from one that was never drained.
    by_source_message = {}
    for projection in linked:
        source = str(projection.get("source_message_id") or "")
        if source:
            by_source_message.setdefault(source, projection)
    # Tracks which runs already got their opening line placed, so a run
    # touched by more than one placement path below doesn't repeat it.
    plan_line_seen: set[str] = set()
    transcript = [dict(item, type="message", derived=False) for item in record.get("messages") or []]
    documents_by_id = {str(item.get("id")): item for item in workspace.documents}
    for item in record.get("messages") or []:
        outcome = item.get("outcome") or {}
        run_id = outcome.get("run_id")
        if run_id and not RUN_ID_RE.fullmatch(str(run_id)):
            continue
        # A queued command is projected as the command, always — never as the
        # run it is waiting on. Testing `run_id in by_run` first appended a
        # second, identical copy of that run's card (sharing its id) whenever
        # the run belonged to this same chat, which is the ordinary case for a
        # follow-up message steering a live run.
        launched = by_source_message.get(str(item.get("id") or ""))
        if run_id and outcome.get("kind") == "command_queued" and launched is not None:
            # The queue drained: this command became its own run. Show that run
            # in the message's place rather than a card still saying "queued".
            launched_id = launched["run_id"]
            launched_run = linked_runs.get(launched_id) or {}
            transcript.append(dict(
                launched,
                created_at=_run_card_anchor(launched_run, item.get("created_at")),
                source_message_id=item["id"],
            ))
            if launched.get("plan_line") and launched_id not in plan_line_seen:
                plan_line_seen.add(launched_id)
                transcript.append(_plan_line_entry(
                    launched_id, launched["plan_line"], launched_run, item.get("created_at"),
                ))
        elif run_id and outcome.get("kind") == "command_queued":
            try:
                parent_run = linked_runs.get(run_id) or store.load_run(workspace, run_id)
                fate, parent_run = _queued_command_fate(
                    workspace, parent_run, str(outcome.get("command_id") or "")
                )
                if fate == "launched":
                    # It ran: the queue handed it on when the run ahead ended.
                    # Its own run card is placed with the unplaced links below.
                    continue
                parent = _run_projection(parent_run)
                position = (item.get("outcome") or {}).get("position") or 1
                # A command only leaves the queue when its parent finishes
                # cleanly. A parent that died, was stopped, or whose chat was
                # deleted will never drain it, and reporting that as "queued"
                # waits forever.
                stranded = (
                    fate == "not_run"
                    or parent_run.get("status") in store.TERMINAL_STATUSES
                    or _orphaned_run(workspace, parent)
                )
                # The card sits directly beneath the message that produced it,
                # so titling it with that same text printed the request twice.
                # It identifies the run being waited on instead.
                command_id = str(outcome.get("command_id") or "")
                waiting_on_status = str(parent_run.get("status") or "")
                paused = not stranded and waiting_on_status == "paused"
                parent.update({
                    "id": f"run:{run_id}:command:{(item.get('outcome') or {}).get('command_id')}",
                    # What the card is: a request waiting on another run, not
                    # that run. Without it the card inherited the run's own
                    # status, so it drew a spinner, a live border and a second
                    # set of Pause/Stop buttons for the run ahead — and looked,
                    # in every way, like the request was already running.
                    "queued_command": {
                        "command_id": command_id,
                        "state": "not_run" if stranded else "queued",
                        "position": position,
                        "waiting_on_run_id": parent_run.get("id"),
                        "waiting_on_status": waiting_on_status,
                        "resend_text": _queued_command_text(parent_run, command_id),
                    },
                    "status": "cancelled" if stranded else "queued",
                    "status_label": "Didn't run" if stranded else "Queued",
                    "current_activity": (
                        "the run it was waiting for ended first — send it again"
                        if stranded
                        # A paused run never finishes on its own, so "waiting
                        # for it to finish" promised a start that would not
                        # come. Say what will start it.
                        else f"waiting behind “{parent['title']}”, which is paused — resume it to start this"
                        if paused
                        else f"waiting for “{parent['title']}” to finish"
                        if position <= 1
                        else f"number {position} in the queue behind “{parent['title']}”"
                    ),
                    "title": "Queued for the agent",
                    "plan_line": "", "narration": [], "blockers": [],
                    "summary_line": "", "pending_attention": False,
                    # This card is the command, not the run it is waiting on:
                    # inheriting the parent's counters and clock would report
                    # the parent's progress as though it were the command's.
                    "task_counts": {"total": 0, "completed": 0, "failed": 0, "blocked": 0},
                    "started": None, "finished": None, "duration_ms": None,
                    "activity": None, "next_outcomes": [], "error": None,
                    "created_at": item.get("created_at"),
                    "source_message_id": item["id"],
                })
                transcript.append(parent)
            except WorkspaceError:
                pass
        elif run_id and run_id in by_run:
            anchor = _run_card_anchor(linked_runs.get(run_id) or {}, item.get("created_at"))
            card = dict(by_run[run_id], created_at=anchor, source_message_id=item["id"])
            transcript.append(card)
            if card.get("plan_line") and run_id not in plan_line_seen:
                plan_line_seen.add(run_id)
                transcript.append(_plan_line_entry(
                    run_id, card["plan_line"], linked_runs.get(run_id) or {}, item.get("created_at"),
                ))
    # Child runs can appear after a queued parent ends; include unplaced links.
    # A queued-command card carries its parent's ``run_id`` but is not that
    # run's card, so it must not satisfy the placement check.
    placed = {
        item.get("run_id") for item in transcript
        if item.get("type") == "run" and ":command:" not in str(item.get("id") or "")
    }
    for item in linked:
        run_id = item["run_id"]
        if run_id in placed:
            continue
        transcript.append(dict(
            item,
            created_at=_run_card_anchor(linked_runs.get(run_id) or {}, item.get("created_at")),
        ))
        if item.get("plan_line") and run_id not in plan_line_seen:
            plan_line_seen.add(run_id)
            transcript.append(_plan_line_entry(
                run_id, item["plan_line"], linked_runs.get(run_id) or {}, item.get("created_at"),
            ))
    # Run-owned conversational messages and typed attention items are response
    # projections.  They retain stable derived IDs and are never written back
    # through chat APIs.
    # Steered chat messages are echoed into run message logs without a source
    # id, so they are hidden by content — but only chat messages that actually
    # fed a run are compared, so unrelated identical text stays visible.
    steered_user_text = {
        str(item.get("content") or "") for item in record.get("messages") or []
        if item.get("role") == "user" and (
            (item.get("outcome") or {}).get("run_id")
            or item.get("resolved_intent") == "interaction_response"
        )
    }
    for projection in linked:
        run = linked_runs.get(projection["run_id"])
        if run is None:
            continue
        # A reply's steps travel on the reply.
        last_agent_index = max(
            (index for index, message in enumerate(run.get("messages") or [])
             if message.get("role") == "agent"),
            default=None,
        )
        reply_index = last_agent_index if projection.get("reply_only") else None
        is_agent_run = run.get("engine") == store.AGENT_ENGINE
        for index, message in enumerate(run.get("messages") or []):
            if message.get("role") == "user" and str(message.get("content") or "") in steered_user_text:
                continue
            # Never swallow the final closing answer of an agent loop turn.
            if (
                message.get("role") == "agent"
                and not (is_agent_run and index == last_agent_index)
                and _superseded_progress_line(message.get("content"))
            ):
                continue
            transcript.append({
                "id": f"run:{run['id']}:message:{index}", "type": "message", "derived": True,
                "role": "assistant" if message.get("role") == "agent" else "user",
                "kind": "text", "content": str(message.get("content") or ""),
                "created_at": message.get("at") or run.get("created"), "state": "complete",
                "requested_intent": None, "resolved_intent": "interaction_response",
                "reply_to_id": None, "artifact_ids": list(message.get("artifact_ids") or []),
                "outcome": None, "error": None,
                "run_id": run["id"],
                **({"citations": list(message["citations"])} if message.get("citations") else {}),
                **({"tool_trace": projection["tool_trace"]} if index == reply_index and projection["tool_trace"] else {}),
            })
        for index, item in enumerate(_coalesced_context_reads(run.get("context_reads") or [])):
            transcript.append({
                "id": f"run:{run['id']}:context:{index}",
                "type": "context",
                "derived": True,
                "run_id": run["id"],
                "created_at": item.get("at") or run.get("created"),
                "context": dict(item),
            })
        for item in run.get("milestones") or []:
            transcript.append({
                "id": f"run:{run['id']}:milestone:{item.get('id')}",
                "type": "milestone",
                "derived": True,
                "run_id": run["id"],
                "created_at": item.get("created_at") or run.get("created"),
                "milestone": dict(item),
            })
        for interaction in run.get("interactions") or []:
            transcript.append({
                "id": f"run:{run['id']}:interaction:{interaction['id']}", "type": "interaction",
                "derived": True, "run_id": run["id"], "created_at": interaction.get("created_at") or run.get("created"),
                "interaction": interaction,
            })
        for approval in run.get("approvals") or []:
            transcript.append({
                "id": f"run:{run['id']}:approval:{approval['id']}", "type": "approval",
                "derived": True, "run_id": run["id"], "created_at": approval.get("created") or run.get("created"),
                "approval": approval,
            })
    turns = _assign_turns(transcript, linked_runs)
    turn_position = {turn["id"]: index for index, turn in enumerate(turns)}
    # Turn first, so a run's later output never lands inside a later turn
    # because its clock happened to pass that turn's message. Within a turn:
    # the message that opened it, then time, the chat's own messages before
    # what runs derived at the same instant. Nothing finer is needed: the
    # client draws a turn by kind (its activity block, decisions, milestones,
    # answer), not as one timeline, so which of two derived items sharing a
    # millisecond comes first no longer decides where anything is drawn.
    for item in transcript:
        for citation in item.get("citations") or []:
            document = documents_by_id.get(str(citation.get("source_id") or ""))
            citation["available"] = bool(
                document and (
                    not citation.get("source_sha1")
                    or citation.get("source_sha1") == document.get("sha1")
                )
            )
    transcript.sort(key=lambda item: (
        turn_position.get(item.get("turn_id"), -1),
        0 if item.get("id") == item.get("turn_id") else 1,
        str(item.get("created_at") or ""),
        1 if item.get("derived") else 0,
        float(item.get("ordinal") or 0),
        str(item.get("id") or ""),
    ))

    workflow_state = None
    suggestions: list[dict] | None = None
    guided_workflows: list[dict] | None = None
    ws_kind = getattr(workspace, "kind", "audit")
    if include_suggestions:
        if ws_kind == "audit_plan":
            suggestions = _plan_chat_suggestions(workspace, linked_runs)
            guided_workflows = []
        else:
            # The record's stored readiness sweep covers every outcome the
            # suggestions read (``narration.readiness_outcomes``), so a chat
            # render reads it rather than sweeping all four registries itself:
            # 0.5-1.3 seconds a request, and the open fetched it three times.
            # Never served out of date: the first reader after a change sweeps
            # and stores, and the rest read the store.
            try:
                from . import engagement_record

                workflow_state = engagement_record.stage_readiness(workspace, serve_stale=False)
            except Exception:
                # Recommendation UI must not make an otherwise durable chat unreadable.
                workflow_state = None
            suggestions = _chat_suggestions(workspace, workflow_state, linked_runs, record)
            # Starters for an empty chat. Once a conversation is under way the
            # composer's commands and the agent cover them, and the cards
            # above say what is actually next.
            guided_workflows = (
                [] if record.get("messages") else narration.guided_workflows(workflow_state)
            )

    result = dict(record)
    result.update({
        "transcript": transcript, "artifacts": artifacts, "artifact_errors": artifact_errors,
        "runs": linked, "turns": turns, "missing_document_ids": missing,
        "capabilities": capabilities(workspace_kind=ws_kind),
        "suggestions": suggestions,
        "guided_workflows": guided_workflows,
    })
    active_statuses = set(store.ACTIVE_STATUSES) | set(store.RESUMABLE_STATUSES)
    active_summary = next(
        (
            item for item in run_summaries
            if item.get("status") in active_statuses and not _orphaned_run(workspace, item)
        ),
        None,
    )
    active = None
    if active_summary is not None:
        active = linked_runs.get(active_summary["id"])
        if active is None:
            try:
                active = store.load_run(workspace, active_summary["id"])
            except WorkspaceError:
                active = None
    result["active_workspace_run"] = _run_projection(active) if active else None
    return result
