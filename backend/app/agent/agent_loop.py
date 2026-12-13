"""The steering loop: one durable, budgeted tool loop per request.

The third engine. Where the workflow scheduler executes a plan that routing
fixed before the run started, this one *decides* — reads the workspace, plans an
outcome set, runs it as a child run, reads what happened, repairs what it can,
asks when it cannot, and says what it did. What it may decide is bounded by the
tools in :mod:`.loop_tools`, which gate every effect; what it may spend is
bounded by four durable budgets and the run deadline.

The loop is a *scheduler*, not a second way to change the workspace. Every
artifact it produces is produced by a child command run of one of the other
engines, through the same materialization, the same unit pipeline, the same
approvals and the same receipts. A child of this loop and the same run started
from a tab button are the same record, byte for byte.

Durability. The conversation the loop is having with the model lives beside the
run as ``conversation.json`` and is rewritten after every turn, so a crash
resumes the request at its next turn rather than restarting it. The durable
record itself stays content-free apart from the loop's own prose.
"""

from __future__ import annotations

import json
import time

from .. import chat_conversation, chat_results, llm, mcp_connectors, web_research
from ..workspaces import Workspace, WorkspaceError, write_json_atomic
from . import loop_tools, narration, prompts, store
from ..assistant_tools import ReadToolSession, loop_tool_schemas
from .base import BaseRunner
from .runtime import Cancelled, LimitExceeded, ModelResponseUnusable

#: One tool result the model is handed, at most this long. A read that returns
#: more than this is one the loop should have narrowed.
MAX_TOOL_RESULT_CHARS = 6_000
#: The whole conversation, at most this long. Past it, older tool results are
#: replaced by their first line: what the loop *did* stays, what it read is
#: summarized. The assistant's own turns are never trimmed — they are the
#: reasoning that has to survive for the next turn to make sense.
MAX_CONVERSATION_CHARS = 60_000
#: How many recent assistant turns keep their tool bodies whole while trimming.
#: Counted in turns, not results: a turn often issues six or more calls, and a
#: count of results cut a page fetched one turn earlier before it was used.
KEPT_TOOL_TURNS = 2
#: Results the loop cannot cheaply read again (each is capped per request), so
#: they are trimmed only after every workspace read that can be repeated.
EXTERNAL_TOOL_NAMES = frozenset({"web_search", "fetch_webpage"})
#: Tool calls an audit plan request with web research may make.
PLAN_RESEARCH_TOOL_CALLS = 100
#: Conversation characters and turns such a request may keep and take.
PLAN_RESEARCH_CONVERSATION_CHARS = 150_000
PLAN_RESEARCH_LOOP_TURNS = 32
#: Trimmed bodies keep this much of what they said.
OMITTED_SUMMARY_CHARS = 200
#: An Ask turn's own tools: it reads and answers, and nothing else.
READ_ONLY_OWN_TOOLS = frozenset({"finish"})
#: Tables and charts one reply may carry.
MAX_SHOWN_RESULTS = 6


class ConversationStore:
    """The loop's conversation, persisted beside its run.

    ``delivered_messages`` travels with it: how many of the run's own user
    messages the loop has already read. Without it a resume cannot tell a
    steering message it has answered from one that arrived while it was down,
    and would either repeat the first or lose the second.
    """

    SCHEMA = 1
    FILENAME = "conversation.json"

    def __init__(self, workspace: Workspace, run_id: str):
        self.workspace = workspace
        self.run_id = str(run_id)

    @property
    def path(self):
        return store.run_dir(self.workspace, self.run_id) / self.FILENAME

    def load(self) -> dict | None:
        path = self.path
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or int(payload.get("schema") or 0) != self.SCHEMA:
            return None
        messages = payload.get("messages")
        if not isinstance(messages, list):
            return None
        return {
            "messages": [item for item in messages if isinstance(item, dict)],
            "delivered_messages": int(payload.get("delivered_messages") or 0),
        }

    def save(self, messages: list[dict], delivered_messages: int = 0) -> None:
        write_json_atomic(
            self.path,
            {
                "schema": self.SCHEMA,
                "messages": messages,
                "delivered_messages": int(delivered_messages),
            },
        )


def bounded_conversation(messages: list[dict], cap: int = MAX_CONVERSATION_CHARS) -> list[dict]:
    """Trim old tool bodies until the conversation fits its budget.

    Oldest first, and only tool results: an assistant turn is a decision the
    later turns refer back to, and dropping one makes the transcript lie about
    why something ran. A dropped result keeps its first line, which is enough
    for the model to know it already looked and roughly what it saw.
    """

    if len(json.dumps(messages, default=str)) <= cap:
        return messages
    trimmed = [dict(message) for message in messages]
    names: dict[str, str] = {}
    assistant_turns = [
        index for index, message in enumerate(trimmed) if message.get("role") == "assistant"
    ]
    for message in trimmed:
        for call in message.get("tool_calls") or []:
            names[str(call.get("id"))] = str((call.get("function") or {}).get("name") or "")
    kept_from = (
        assistant_turns[-KEPT_TOOL_TURNS] if len(assistant_turns) >= KEPT_TOOL_TURNS else 0
    )
    older = [
        index
        for index, message in enumerate(trimmed)
        if message.get("role") == "tool" and index < kept_from
    ]
    # Repeatable workspace reads go first, oldest first; external research last.
    older.sort(key=lambda index: (names.get(str(trimmed[index].get("tool_call_id"))) in EXTERNAL_TOOL_NAMES, index))
    for index in older:
        content = str(trimmed[index].get("content") or "")
        if content.startswith('{"omitted"'):
            continue
        trimmed[index]["content"] = json.dumps(
            {"omitted": True, "summary": content[:OMITTED_SUMMARY_CHARS]}
        )
        if len(json.dumps(trimmed, default=str)) <= cap:
            break
    return trimmed


def _take(placed: list[tuple[str, str]], result_id: str) -> str | None:
    """The next artifact a result became, consumed so a second fence gets the next."""
    for index, (shown_id, artifact_id) in enumerate(placed):
        if shown_id == result_id:
            del placed[index]
            return artifact_id
    return None


def _trace_result(result: object) -> str:
    """A bounded receipt. No row values, document bodies or connector payloads."""
    if isinstance(result, list):
        return f"{len(result)} items returned"
    if not isinstance(result, dict):
        return "Completed"
    for name in ("result", "summary"):
        frame = result.get(name)
        shape = frame.get("shape") if isinstance(frame, dict) else None
        if isinstance(shape, list) and len(shape) == 2 and all(type(n) is int for n in shape):
            height, width = shape
            return f"{height:,} rows × {width:,} columns" + (" · preview limited" if frame.get("truncated") else "")
    facts = []
    for key in ("total_rows", "row_count", "count", "total", "rows_withheld", "truncated"):
        value = result.get(key)
        if type(value) is int or value is True:
            facts.append(f"{key.replace('_', ' ')}: {value}")
    for key in ("items", "matches", "results", "documents", "tables", "columns", "rows"):
        if isinstance(result.get(key), list):
            count = len(result[key])
            name = ("match" if key == "matches" else key.removesuffix("s")) if count == 1 else key
            facts.append(f"{count} {name} returned")
    if facts:
        return " · ".join(facts[:4])
    return f"Returned {len(result)} fields" if result else "No data returned"


class AgentLoop(BaseRunner):
    """One request, carried out by a model steering gated capabilities."""

    @property
    def _conversation_cap(self) -> int:
        """The conversation this request may send a turn, in characters."""
        limits = self.run.get("limits") or {}
        return int(limits.get("max_conversation_chars") or MAX_CONVERSATION_CHARS)

    def __init__(self, workspace: Workspace, run: dict, handle, **kwargs):
        super().__init__(workspace, run, handle, **kwargs)
        ws_kind = str(getattr(workspace, "kind", "audit") or "audit")
        self._ws_kind = ws_kind
        self._system_prompt = (
            prompts.PLAN_LOOP_SYSTEM if ws_kind == "audit_plan" else prompts.LOOP_SYSTEM
        )
        self.conversation_store = ConversationStore(workspace, run["id"])
        self.conversation: list[dict] = []
        chat = self._chat_scoped
        self.reads = ReadToolSession(workspace, chat_id=run.get("chat_id"), chat=chat)
        self.tools = loop_tools.LoopTools(self)
        read_schemas = loop_tool_schemas(workspace_kind=ws_kind, chat=chat)
        own = loop_tools.tool_schemas(workspace_kind=ws_kind)
        if self._read_only:
            # An Ask: the auditor was promised the workspace will not change, so
            # the turn is handed reads and ``finish``, and nothing that acts.
            # A connector tool reaches outside the workspace and may change
            # what it reaches, so only one that declares itself read-only
            # (``readOnlyHint``) is a read here.
            read_schemas = [
                schema
                for schema in read_schemas
                if not mcp_connectors.owns(schema["function"]["name"])
                or mcp_connectors.read_only(schema["function"]["name"])
            ]
            self._tool_schemas = [
                *read_schemas,
                *[schema for schema in own if schema["function"]["name"] in READ_ONLY_OWN_TOOLS],
            ]
        else:
            self._tool_schemas = [
                *read_schemas,
                *own,
                *loop_tools.action_tools(workspace_kind=ws_kind),
            ]
        self._offered = {str(schema["function"]["name"]) for schema in self._tool_schemas}
        # Tables and charts this turn computed, by the ``result_id`` the model
        # was given; ``finish`` names the ones the auditor should see.
        self._results: dict[str, dict] = {}
        self._read_names = {
            str(schema["function"]["name"]) for schema in read_schemas
        }
        # Exploratory compute (run_python) is active work (e.g., refining a
        # Polars check before editing a Data Test) rather than a passive
        # workspace read, so it does not trip the read-only nudge; the loop's
        # turn and tool-call budgets still cap it.
        self._read_only_turn_names = (
            self._read_names - {"run_python", "web_search", "fetch_webpage"}
            - {name for name in self._read_names if mcp_connectors.owns(name)}
        ) | {"describe_action"}
        self._finish: dict | None = None
        # Consecutive turns whose every tool call was a read. Reading is the
        # cheapest thing a model can always do next, and a request no outcome
        # can carry out gives it no reason to stop; see ``_note_read_only_turn``.
        self._read_only_turns = 0
        # How often each exact read (tool and arguments) was made since the
        # last thing that could change what it returns. Volume is not the sign
        # of a stuck loop — a question may need twenty different reads — but
        # the same read again and again is.
        self._read_repeats: dict[str, int] = {}
        self._repeat_nudged = False
        # Built on first use: an action tool call is the only thing that needs
        # it, and most requests never make one.
        self._action_execution = None
        # The count of user messages already delivered into the conversation.
        # Steering arrives as run messages through the runtime's inbox drain,
        # and the loop reads forward from here at the top of every turn.
        self._delivered_messages = 0

    # -- lifecycle ---------------------------------------------------------- #
    def execute(self) -> None:
        try:
            self.mark_started()
            self._install_prompt_budget()
            self.set_status("executing")
            self._resume_children()
            self._load_conversation()
            self._loop()
        except Cancelled:
            self.run["cancellation"] = {
                "requested_at": self.utcnow(),
                "reason": (getattr(self.handle, "cancel_context", {}) or {}).get("reason"),
            }
            self._close("cancelled")
        except LimitExceeded as error:
            self.warn(str(error))
            self._close("completed_with_open_items", note=self._stopped_note(error))
        except (llm.LLMError, ModelResponseUnusable) as error:
            # An empty completion after the gateway's own retry is the provider
            # stopping the request, like any other provider error. It used to
            # fall through to "failed" with a note saying nothing was finished,
            # after the child runs had committed the work the auditor asked for.
            self.warn(str(error))
            self._close("completed_with_open_items", note=self._stopped_note(error))
        except Exception as error:  # a fault, not an outcome
            self.run["error"] = str(error)
            # Still say what committed: a fault in the loop does not undo the
            # work its child runs already wrote.
            self._close("failed", note=self._stopped_note(error))

    def _install_prompt_budget(self) -> None:
        """Size the prompt-token cap from what one loop turn actually sends.

        The runtime's default is ten thousand tokens a model turn, which is right
        for a single-shot worker and about half what a loop turn costs: the
        system prompt, every tool definition, and a conversation allowed to grow
        to ``MAX_CONVERSATION_CHARS`` go out on every turn. Measured on a live
        request, that default ended the loop at turn fourteen of twenty-four,
        having spent its budget before it could act. So the cap here is the turn
        allowance times the largest request a turn can make.

        Written once and kept on the record, like every loop budget, so a resumed
        request is bounded by what it started with. A cap a caller already set is
        left alone.
        """

        limits = self.run.setdefault("limits", {})
        if limits.get("max_estimated_prompt_tokens"):
            return
        # An audit plan request that researches spends twenty or more calls on
        # searching and fetching before it plans anything; at the default sixty
        # FM Audit's agent ran out before it wrote the driver it had verified.
        if self._ws_kind == "audit_plan" and web_research.is_enabled():
            default = store.LOOP_LIMITS["max_tool_calls"]
            if int(limits.get("max_tool_calls") or default) == default:
                limits["max_tool_calls"] = PLAN_RESEARCH_TOOL_CALLS
            # Fetched statements are long: at the default cap a policy
            # statement read three turns earlier was cut to its first line, and
            # the agent fetched the same eight pages thirty-two times.
            limits.setdefault("max_conversation_chars", PLAN_RESEARCH_CONVERSATION_CHARS)
            turns_default = store.LOOP_LIMITS.get("max_loop_turns", 24)
            if int(limits.get("max_loop_turns") or turns_default) == turns_default:
                limits["max_loop_turns"] = PLAN_RESEARCH_LOOP_TURNS
            model_default = store.LOOP_LIMITS["max_model_turns"]
            if int(limits.get("max_model_turns") or model_default) == model_default:
                limits["max_model_turns"] = PLAN_RESEARCH_LOOP_TURNS + 4
        turn_characters = (
            len(self._system_prompt)
            + len(json.dumps(self._tool_schemas, default=str, ensure_ascii=False))
            # The conversation is trimmed back to its cap before each turn, but
            # the newest tool result is never trimmed and can sit on top of it.
            + self._conversation_cap
            + MAX_TOOL_RESULT_CHARS
        )
        turns = int(
            limits.get("max_model_turns") or store.LOOP_LIMITS["max_model_turns"]
        )
        # Four characters a token, the gateway's own estimate.
        limits["max_estimated_prompt_tokens"] = turns * (turn_characters // 4)
        self.save()

    def _stopped_note(self, error: Exception | None = None, *, opening: str = "") -> str:
        """What a request a limit or the provider stopped says it left behind.

        The bare error read as though something had been half done. Whether
        anything changed is the first thing the auditor needs, and the record
        already knows: the child runs it started and the actions it took — and
        the actions it tried that never ran, which is what the next turn reading
        this later needs in order not to claim the work was never asked for.
        """

        lines = [opening or f"I stopped before finishing: {error}."]
        account = self._committed_account()
        if account:
            self.run["committed_account"] = account["items"]
            lines.append(account["text"])
        acted = sorted(
            {
                str(action.get("type"))
                for action in self.run.get("actions") or []
                if action.get("status") == "succeeded"
            }
        )
        if acted:
            lines.append("Actions that ran: " + ", ".join(acted) + ".")
        unrun = [
            action for action in self.run.get("actions") or []
            if action.get("status") != "succeeded"
        ]
        if unrun:
            lines.append(
                "Actions that did not run: "
                + "; ".join(
                    f"{action.get('type')} ({action.get('status')}"
                    + (f": {str(action['error'])[:160]}" if action.get("error") else "")
                    + ")"
                    for action in unrun[-6:]
                )
                + "."
            )
        if not self.run.get("children") and not acted:
            lines.append("Nothing was changed.")
        lines.append("Tell me what to do next and I'll carry on.")
        return "\n\n".join(lines)

    def _loop(self) -> None:
        turns = 0
        maximum = int((self.run.get("limits") or {}).get("max_loop_turns") or 24)
        while True:
            self.checkpoint()
            self._deliver_steering()
            if turns >= maximum:
                self._close(
                    "completed_with_open_items",
                    note=self._stopped_note(
                        opening=(
                            f"I stopped after {turns} steps, which is as far as "
                            "one request goes."
                        ),
                    ),
                )
                return
            turns += 1
            self._refresh_workspace()
            self.set_activity(
                "loop.turn",
                "Working out what to do next",
                current=turns,
                total=maximum,
                task_id="loop",
            )
            message = self._llm_message(
                self._system_prompt,
                bounded_conversation(self.conversation, self._conversation_cap),
                self._tool_schemas,
                # Every loop turn is a first attempt at a *different* turn. The
                # gateway reads ``attempt`` as a retry counter — it charges
                # ``usage["retries"]`` and labels the activity strip with it —
                # so passing the turn number here reported a ten-turn request
                # as nine retries of one call.
                attempt=1,
                # The loop is the agent talking: its prose before a call, and
                # its answer, are worth reading as they are written.
                stream_text=True,
                # Most turns say nothing and call a tool; the answer itself is
                # ``finish``'s summary, so that is what streams.
                stream_argument=("finish", "summary"),
            )
            calls = [
                call
                for call in (message.get("tool_calls") or [])
                if isinstance(call, dict)
            ]
            self._append(
                {
                    "role": "assistant",
                    "content": str(message.get("content") or ""),
                    **({"tool_calls": calls} if calls else {}),
                }
            )
            if not calls:
                # A turn with nothing to call is an answer. It ends the request
                # the same way ``finish`` does, so a model that forgets the tool
                # still leaves a run that said something and stopped.
                self._close("completed", note=str(message.get("content") or ""))
                return
            for call in calls:
                self._dispatch(call)
                if self._finish is not None:
                    self._close_with_finish()
                    return
            if self._note_read_only_turn(calls):
                return

    def _note_read_only_turn(self, calls: list[dict]) -> bool:
        """Make a loop that only reads decide. True when the request is over.

        Observed live: asked for something no registered outcome can do, the
        loop read for eleven turns and thirty-four tool calls without starting
        anything. Reading always looks like progress and never commits, so
        nothing in the request itself ever ends it — the turn budget does,
        expensively, having learned nothing since turn four.

        One nudge at the limit, and one stop at twice it. Not prompt-only,
        because "you have read enough" is a fact about the run rather than
        advice about the work.

        A chat turn is not counted. Most typed messages are questions, and for
        a question reading *is* the work: asked for a gap assessment's most
        significant gaps, a turn paging through 55 of them was told to decide
        after 22. It is bounded the way a coding agent is — by its turn,
        tool-call and token budgets — and nudged only when it makes the same
        read a third time with nothing changed in between, which is what
        being stuck actually looks like.
        """

        names = {
            str((call.get("function") or {}).get("name") or "")
            for call in calls
            if isinstance(call.get("function"), dict)
        }
        # Writing the checklist neither reads nor acts.
        names.discard("update_plan")
        if not names:
            return False
        if not names <= self._read_only_turn_names:
            self._read_only_turns = 0
            return False
        if self._chat_scoped:
            if not self._repeat_nudged and max(self._read_repeats.values(), default=0) >= 3:
                self._repeat_nudged = True
                self._append(
                    {
                        "role": "user",
                        "content": (
                            "You have made the same read three times and nothing "
                            "changed in between, so it will not show you anything "
                            "new. Decide now. If the request is a question, answer "
                            "it with finish from what you have read — say what you "
                            "found, and name anything you could not see. Otherwise "
                            "act, ask the auditor, or say plainly what you cannot do."
                        ),
                    }
                )
            return False
        self._read_only_turns += 1
        limit = int((self.run.get("limits") or {}).get("max_read_turns") or 4)
        if self._read_only_turns == limit:
            self._append(
                {
                    "role": "user",
                    "content": (
                        f"You have taken {self._read_only_turns} turns that only "
                        "read. Decide now. If the request is a question, answer "
                        "it with finish from what you have read — say what you "
                        "found, and name anything you could not see. Otherwise "
                        "plan and run an outcome, run an action you looked up, "
                        "ask the auditor a question, or finish and say plainly "
                        "what you cannot do and why. Do not read again first."
                    ),
                }
            )
            return False
        if self._read_only_turns >= limit * 2:
            self._close(
                "completed_with_open_items",
                note=(
                    "I read the workspace at length without finding work I could "
                    f"carry out — {self._read_only_turns} turns of reading and "
                    "nothing to run. Nothing was changed. Tell me which artifact "
                    "you want changed, or ask me what I found."
                ),
            )
            return True
        return False

    # -- conversation ------------------------------------------------------- #
    def _load_conversation(self) -> None:
        existing = self.conversation_store.load()
        if existing and existing["messages"]:
            self.conversation = existing["messages"]
            # Anything the auditor said while the loop was down is unread, and
            # is delivered by the next turn's ordinary steering drain.
            self._delivered_messages = existing["delivered_messages"]
            self._deliver_resume_note()
            return
        # A chat turn continues the chat's own conversation: every earlier turn
        # as the model had it, tool calls and results included. A request from
        # anywhere else starts fresh.
        self.conversation = (
            chat_conversation.load(self.ws, str(self.run["chat_id"]))
            if self._chat_scoped else []
        )
        request = str((self.run.get("command") or {}).get("text") or "").strip()
        attached_docs = [
            str(value).strip()
            for value in ((self.run.get("context") or {}).get("document_ids") or [])
            if str(value).strip()
        ]
        ui_ctx = (self.run.get("context") or {}).get("ui_context")
        notes: list[str] = []
        if attached_docs:
            notes.append(f"Attached document IDs: {', '.join(attached_docs)}")
        if isinstance(ui_ctx, dict):
            parts = [
                str(ui_ctx.get(k) or "").strip()
                for k in ("label", "ref", "title")
                if str(ui_ctx.get(k) or "").strip()
            ]
            if parts:
                notes.append(f"Currently viewing in UI: {' · '.join(parts)}")
        if self._read_only:
            notes.append(
                "Asked as a question: answer it from what you can read. Nothing "
                "can be changed in this request; if it needs work done, say what "
                "you would do."
            )
        if request and notes:
            request = f"{request}\n\n" + "\n".join(notes)
        if request:
            self.conversation.append({"role": "user", "content": request})
        if not self.conversation:
            raise WorkspaceError("A steering loop needs a request to carry out.")
        self._delivered_messages = sum(
            1 for item in self.run.get("messages") or [] if item.get("role") == "user"
        )
        self._persist()

    @property
    def _read_only(self) -> bool:
        """An explicit Ask: the turn may read and answer, and nothing else."""
        return bool((self.run.get("context") or {}).get("read_only"))

    @property
    def _chat_scoped(self) -> bool:
        """Whether this request continues its chat's conversation."""
        return bool(
            (self.run.get("context") or {}).get("chat_conversation")
            and self.run.get("chat_id")
        )

    def _save_chat_conversation(self, closing: str) -> None:
        """Leave the chat's conversation as this turn ended it.

        The closing turn is what the auditor read, so it is the answer the
        next turn remembers. Never allowed to fail the close: a conversation
        not saved costs the next turn its memory, not this turn its result.
        """
        if not self._chat_scoped:
            return
        chat_id = str(self.run["chat_id"])
        try:
            messages = list(self.conversation)
            last = messages[-1] if messages else {}
            # A turn that answered in prose instead of calling ``finish`` is
            # already the last message; saying it twice teaches the model to.
            answered_in_prose = (
                last.get("role") == "assistant"
                and not last.get("tool_calls")
                and str(last.get("content") or "").strip() == closing.strip()
            )
            if closing and not answered_in_prose:
                messages.append({"role": "assistant", "content": closing})
            chat_conversation.save(self.ws, chat_id, messages)
            chat_conversation.mark_recorded(
                self.ws, chat_id, [str(self.run["id"]), *[str(item) for item in self.run.get("children") or []]]
            )
        except Exception as error:  # pragma: no cover - defensive
            self.warn(f"The chat's conversation was not saved: {error}")

    def _append(self, message: dict) -> None:
        self.conversation.append(message)
        self._persist()

    def _persist(self) -> None:
        self.conversation_store.save(self.conversation, self._delivered_messages)

    def _deliver_steering(self) -> None:
        """Hand the loop whatever the auditor said since its last turn."""

        user_messages = [
            item for item in self.run.get("messages") or [] if item.get("role") == "user"
        ]
        fresh = user_messages[self._delivered_messages :]
        if not fresh:
            return
        self._delivered_messages = len(user_messages)
        for message in fresh:
            content = str(message.get("content") or "").strip()
            if content:
                self._append(
                    {
                        "role": "user",
                        "content": f"The auditor added, while you were working: {content}",
                    }
                )
        self._persist()

    def _mark_messages_delivered(self) -> None:
        self._delivered_messages = sum(
            1 for item in self.run.get("messages") or [] if item.get("role") == "user"
        )
        self._persist()

    def _deliver_resume_note(self) -> None:
        self._append(
            {
                "role": "user",
                "content": (
                    "This request was interrupted and has resumed. Check what "
                    "the runs you already started ended as before starting more."
                ),
            }
        )

    # -- tool dispatch ------------------------------------------------------ #
    def _dispatch(self, call: dict) -> None:
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = str(function.get("name") or "")
        args = _tool_arguments(function.get("arguments"))
        spent = int((self.run.get("usage") or {}).get("tool_calls") or 0)
        allowed = int((self.run.get("limits") or {}).get("max_tool_calls") or 0)
        if allowed and spent >= allowed:
            self._append_tool_result(
                call,
                {
                    "error": (
                        "The tool-call limit for this request is spent. Call "
                        "finish and say what is left."
                    )
                },
            )
            return
        self.run.setdefault("usage", {})["tool_calls"] = spent + 1
        self.save()
        label = loop_tools.describe_tool_call(name, args)
        self.set_activity(
            "loop.tool",
            label,
            task_id="loop",
        )
        started = time.monotonic()
        ok = True
        error_text = None
        try:
            result = self._run_tool(name, args)
        except (Cancelled, LimitExceeded):
            raise
        except Exception as error:
            # Every other failure is an observation the loop is meant to read.
            # A tool that cannot answer does not end the request; a loop that
            # cannot make progress will say so through ``finish``.
            result = {"error": str(error)}
            ok = False
            error_text = str(error)[:240]
        duration_ms = round((time.monotonic() - started) * 1000, 1)
        safe_args = {
            str(k): (
                str(v)[:100]
                if isinstance(v, (str, int, float, bool)) or v is None
                else f"{len(v)} items" if isinstance(v, list)
                else f"{len(v)} fields" if isinstance(v, dict)
                else str(v)[:60]
            )
            for k, v in list(args.items())[:6]
        }
        trace = self.run.setdefault("loop_trace", [])
        trace.append({
            "tool": name,
            "label": label,
            "args": safe_args,
            "summary": _trace_result(result) if ok else "Failed",
            "ok": ok,
            "duration_ms": duration_ms,
            "error": error_text,
        })
        if len(trace) > 60:
            del trace[: len(trace) - 60]
        self.save()
        self._append_tool_result(call, result)

    def _run_tool(self, name: str, args: dict) -> dict:
        if self._read_only and name not in self._offered:
            # An Ask naming an action it was never given is refused here, not
            # by a prompt. (Elsewhere the loop also answers to retired aliases,
            # such as ``plan_outcomes``, that it is no longer offered.)
            raise loop_tools.ToolError(
                f"'{name}' is not available: this is a read-only question."
            )
        if name == "update_plan":
            # The checklist changes nothing a read returns.
            return self._dispatch_tool(name, args)
        if name not in self._read_only_turn_names:
            # Anything that is not a plain read may change what a read returns.
            self._read_repeats.clear()
            return self._dispatch_tool(name, args)
        key = name + json.dumps(args, sort_keys=True, default=str)
        self._read_repeats[key] = self._read_repeats.get(key, 0) + 1
        result = self._dispatch_tool(name, args)
        if self._read_repeats[key] > 1 and isinstance(result, dict):
            # Run again, not refused: an old result may have been trimmed out
            # of the conversation, and reads are kept repeatable for that.
            result = {
                "repeated": (
                    "You made exactly this read earlier in this request and "
                    "nothing has changed since, so this is what it returned "
                    "then. Read something else, page on, or answer."
                ),
                **result,
            }
        return result

    def _dispatch_tool(self, name: str, args: dict) -> dict:
        if name in self._read_names:
            content, artifact = self.reads.dispatch_result(name, args)
            if artifact is None:
                return content
            result_id = str(artifact["id"])
            self._results[result_id] = artifact
            # First, so a wide result cut to the tool-result cap keeps it.
            return {"result_id": result_id, **content}
        return loop_tools.dispatch(self.tools, name, args)

    def _append_tool_result(self, call: dict, result: object) -> None:
        self._append(
            {
                "role": "tool",
                "tool_call_id": str(call.get("id") or f"loop-tool-{len(self.conversation)}"),
                "content": loop_tools.json_result(result, MAX_TOOL_RESULT_CHARS),
            }
        )

    # -- what the tools call back into -------------------------------------- #
    def child_run(self, command: dict, context: dict | None = None) -> dict:
        """Run one child command run in process and return its finished record."""

        from . import runner

        self.checkpoint()
        self._refresh_workspace()
        # The auditor's own words reach every child the loop starts, unless the
        # loop gave this child a more specific instruction of its own. The
        # loop's brief is a paraphrase; the request it paraphrases is on the
        # loop's context, and a child that saw only the paraphrase lost what it
        # did not repeat.
        inherited = str((self.run.get("context") or {}).get("instruction") or "").strip()
        if inherited and not str((context or {}).get("instruction") or "").strip():
            context = {**(context or {}), "instruction": inherited}
        started = time.monotonic()
        try:
            child = runner.run_child_run(self.ws, self.run, command, context)
        finally:
            # The loop's deadline is about the loop. A child carries its own,
            # and waiting for it is not the loop deliberating — charging that
            # time twice would end a request for taking as long as the work it
            # asked for took.
            self.runtime.deadline = self.runtime.deadline + (time.monotonic() - started)
        # ``run_child_run`` appended the child id to the in-memory record; reload
        # the parent's own view of what it now owns before the next turn reads
        # it.
        self.run["children"] = list(
            dict.fromkeys([*(self.run.get("children") or []), child["id"]])
        )
        self.save()
        self.emit("child_run", {"run_id": child["id"], "status": child.get("status")})
        return child

    def _refresh_workspace(self) -> None:
        """Read the workspace as it is now, not as it was when the request began.

        Child runs and actions commit through their own transactions, so the
        loop's copy goes stale the moment one lands. Everything the loop reads,
        routes or resolves goes through this copy: a second request for the
        same revision was materialized against the matrix as it stood before
        the first had run, and asked again a question already answered.
        """

        current = self.ws.reload()
        if current.revision == self.ws.revision:
            return
        self.ws = current
        self.reads = ReadToolSession(
            current, chat_id=self.run.get("chat_id"), chat=self._chat_scoped
        )
        if self._action_execution is not None:
            self._action_execution.ws = current

    def ask_auditor(self, question: str, options: list[str]) -> str:
        """Put one question to the auditor and wait for the answer."""

        if not options:
            answer = self.wait_for_input(question)
            # The answer is on the record as a user message, and the tool result
            # already carries it. Delivering it again at the next turn as
            # unsolicited steering would ask the model to read it twice.
            self._mark_messages_delivered()
            return answer
        interaction = {
            "id": loop_tools.new_interaction_id(),
            "action_id": "agent:loop",
            "type": "clarification",
            "prompt": question,
            "options": [{"id": str(index), "label": label} for index, label in enumerate(options)],
            "payload": {"original_command": (self.run.get("command") or {}).get("text")},
            "policy_reason": "The answer changes what the agent does next.",
            "status": "pending",
            "response": None,
            "actor": None,
            "created_at": self.utcnow(),
            "resolved_at": None,
        }
        self.run.setdefault("interactions", []).append(interaction)
        self.save()
        self.emit("checkpoint_request", {"interaction": interaction})
        response = self.runtime.wait_for_interaction(interaction)
        choice = str(response.get("choice") or response.get("option_id") or "").strip()
        text = str(response.get("text") or "").strip()
        if choice and not text:
            matched = next(
                (
                    str(opt.get("label") or "").strip()
                    for opt in interaction["options"]
                    if str(opt.get("id") or "") == choice
                    or str(opt.get("label") or "") == choice
                ),
                "",
            )
            answer = matched or choice
        else:
            answer = text or choice
        if not answer:
            raise WorkspaceError("A clarification response is required.")
        # Settled on the record, as every other wait settles its interaction:
        # left pending, a finished run kept showing a question already answered.
        self.resolve_interaction(
            interaction, response, event_data={"action_id": interaction["action_id"]}
        )
        self._mark_messages_delivered()
        return answer

    def action_execution(self):
        """The action executor bound to this run, created once.

        It shares the loop's runtime and state lock, so an approval it raises
        is an interaction on the loop's own record and both write the durable
        run under one lock.
        """

        from .action_execution import ActionExecution

        if self._action_execution is None:
            self._action_execution = ActionExecution(
                self.ws, self.run, self.handle, runtime=self.runtime,
                ask_on_unresolved_target=False,
            )
        return self._action_execution

    def request_finish(
        self, summary: str, suggestions: list[dict], *,
        citations: list[dict] | None = None, show_results: list[dict] | None = None,
    ) -> None:
        self._finish = {
            "summary": summary, "suggestions": list(suggestions),
            "citations": list(citations or []), "show_results": list(show_results or []),
        }

    # -- resume and close --------------------------------------------------- #
    def _resume_children(self) -> None:
        """Finish a child left non-terminal by a crash, before deciding more."""

        from . import runner

        for run_id in list(self.run.get("children") or []):
            try:
                child = store.load_run(self.ws, run_id)
            except WorkspaceError:
                continue
            if child.get("status") in store.TERMINAL_STATUSES:
                continue
            self.checkpoint()
            runner.run_child_run_resume(self.ws, self.run, child)

    def _close_with_finish(self) -> None:
        finish = self._finish or {}
        suggestions = list(finish.get("suggestions") or [])
        if suggestions:
            self.run["suggestions"] = suggestions
        summary = str(finish.get("summary") or "").strip()
        attachments = self._reply_attachments(finish)
        placed = list(attachments.pop("placed", []))
        # Each fence names the artifact its result became; one this reply
        # could not keep (or a turn outside a chat) is dropped, not printed.
        summary = chat_results.rewrite_embeds(
            summary, lambda result_id: _take(placed, result_id)
        )
        account = self._committed_account()
        if account:
            # The model's prose, then the ledger's own account of what the runs
            # committed. The first live run's summary claimed a redraft that a
            # zero-unit stage had not performed; a reader could not tell,
            # because nothing beside the prose said otherwise. Now something
            # does, and it is not written by the thing being checked.
            self.run["committed_account"] = account["items"]
            summary = f"{summary}\n\n{account['text']}" if summary else account["text"]
        self._close(self._terminal_status(), note=summary, attachments=attachments)

    def _reply_attachments(self, finish: dict) -> dict:
        """The tables, charts and citations a chat turn's reply carries.

        Only a chat turn has them: its results are kept as chat artifacts the
        auditor can rerun, and a citation stands only where its excerpt is on
        the page it names (``documents.chat_citations``). Never allowed to fail
        the close — the reply matters more than what hangs off it.
        """
        if not self._chat_scoped:
            return {}
        out: dict = {}
        try:
            from .. import documents

            entries = [
                entry if isinstance(entry, dict) else {"result_id": str(entry)}
                for entry in finish.get("show_results") or []
            ]
            entries = [entry for entry in entries if entry["result_id"] in self._results]
            entries = entries[:MAX_SHOWN_RESULTS]
            chosen = [
                {
                    **self._results[entry["result_id"]],
                    **({"title": entry["title"]} if entry.get("title") else {}),
                    **({"viz": entry["chart"]} if entry.get("chart") else {}),
                }
                for entry in entries
            ]
            if chosen:
                ids = chat_conversation.write_artifacts(
                    self.ws, str(self.run["chat_id"]), f"run:{self.run['id']}", chosen,
                )
                out["artifact_ids"] = ids
                out["placed"] = [
                    (entry["result_id"], artifact_id) for entry, artifact_id in zip(entries, ids, strict=True)
                ]
            citations = documents.chat_citations(self.ws, finish.get("citations") or [])
            if citations:
                out["citations"] = citations
        except Exception as error:  # pragma: no cover - defensive
            self.warn(f"The reply's tables or citations were not kept: {error}")
        return out

    def _committed_account(self) -> dict | None:
        """What this request's runs actually committed, read from their records."""

        accounts = []
        for run_id in self.run.get("children") or []:
            try:
                accounts.append(loop_tools.run_account(store.load_run(self.ws, run_id)))
            except WorkspaceError:
                continue
        lines = loop_tools.account_sentences(accounts)
        if not lines:
            return None
        return {
            "items": accounts,
            "text": "What the runs actually did:\n" + "\n".join(f"- {line}" for line in lines),
        }

    def _terminal_status(self) -> str:
        """What this request amounted to, read from the runs it started."""

        statuses = []
        for run_id in self.run.get("children") or []:
            try:
                statuses.append(str(store.load_run(self.ws, run_id).get("status") or ""))
            except WorkspaceError:
                continue
        if any(status in {"failed", "completed_with_failures"} for status in statuses):
            return "completed_with_failures"
        if any(status in store.PARTIAL_STATUSES for status in statuses):
            return "completed_with_open_items"
        if any(status == "cancelled" for status in statuses):
            return "cancelled"
        return "completed"

    def _close(self, status: str, *, note: str = "", attachments: dict | None = None) -> None:
        """Say the closing turn, then publish the terminal status."""

        if self.run.get("status") in store.TERMINAL_STATUSES:
            return
        text = str(note or "").strip() or narration.closing_text(self.run, status)
        message = narration.say(self.run, self.emit, text)
        if message is not None and attachments:
            message.update(attachments)
        self._save_chat_conversation(text)
        self.run["summary_markdown"] = self.run.get("summary_markdown") or text
        command = self.run.get("command")
        if isinstance(command, dict):
            command["status"] = status
        self.mark_finished()
        self.set_status(status)
        self._persist()


def _tool_arguments(raw: object) -> dict:
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(args) if isinstance(args, dict) else {}


__all__ = ["AgentLoop", "ConversationStore", "bounded_conversation"]
