# Assistant Chat — High-Level Architectural Review

> Architectural review of the Audit Workbench assistant chat, narration layer, planning model, and live status-update pipeline — grounded in an empirical audit of 75 chats and 78 linked agent runs across 9 local workspaces.
> For related system docs, see [architecture.md](architecture.md) and [ui-redesign.md](ui-redesign.md).

> [!IMPORTANT]
> **Executive Diagnosis:** The assistant chat feels wonky because it is **not a unified conversation architecture** — it is a **read-time collage** stitching three incompatible execution models (`assistant.ask`, `WorkflowRunner`, and `AgentLoop`), two persistence stores (`chat.json` and `run.json`), two transport mechanisms (POST SSE vs. per-run `EventSource` -> full-chat refetch loops), and **seven overlapping status/narration channels** together by string-sorting timestamps and synthetic floating-point ordinals.
>
> The narrative messages feel weird because the system **confuses ephemeral operational telemetry with durable conversational prose**: internal context manifests, 45-second slow-call heartbeats, present-tense stage transitions, and string-munged capability IDs are permanently fossilized as first-person assistant chat bubbles.
>
> **Target Direction:** **One agent per chat.** Delete the `assistant.ask` coordinator and let a single coding-agent-style loop (today's `AgentLoop`) answer every typed message, with one chat-scoped conversation and a generic `ExecutionPlan` UX. Audit Workbench's durable `AgentRuns` and deterministic capability graph stay underneath as a **silent sub-executor the agent calls as a tool**: it reports structured state, never prose. Only the agent speaks.

---

## 1. Empirical Audit of Existing Workspace Chats

An inspection of all **75 persisted chats** and **78 linked agent runs** across the 9 local workspaces (`fm-audit`, `test`, `procurement`, `procurementazure`, `procurementsol`, `procurementsol_phase1test`, `expenses`, `treasury`, `treasuryfull`) shows the symptoms directly in real user transcripts:

| Metric (across 9 workspaces) | Count | Architectural Signal |
|---|---:|---|
| Total chats / empty chats / 1-user-message chats | 75 / 4 / 28 | Shortcut & button launches create fragmented single-turn chats |
| Linked runs (`workflow` vs `agent`) | 72 vs 6 | Two very different UX profiles inside the same thread |
| Total `run.messages` projected as assistant bubbles | 230 | Majority are **not** real answers — see breakdown below |
| — Ephemeral `"Still … — this is taking longer than usual."` bubbles | **50 (22%)** | Transient wait heartbeats permanently saved as chat messages |
| — Raw `"Reading …"` context-manifest dumps | **47 (20%)** | Internal `ContextManifest` source IDs serialized as chat prose |
| — Ephemeral `"X is done — now working on Y."` handoffs | **34 (15%)** | Present-tense progress lines frozen permanently in history |
| Coordinator replies timestamped *after* run creation | **10 / 10 (100%)** | Causes inverted ordering (`plan_line` / `run.msg` above `"is now running"`) |
| Generic `"Handed off to the agent."` stubs | **6 / 6 (100% of `take_action`)** | Boilerplate filler bubble with zero information value |
| Broken / deleted `run_id` references on chat messages | **48** | Stale references across `expenses` (14), `treasury` (16), `treasuryfull` (18) |

### Concrete Failure Modes Observed in Real Transcripts

1. **Time-travel / out-of-order bubbles (Coordinator vs. Background Run)**
   - In `fm-audit/chat_20261209_121706_a44e42`, the user asked to analyze Pakistan's macro landscape (`12:19:30`). The coordinator called `start_command` (`12:19:41.937`), then took 4 more seconds for a second LLM turn (`12:19:45.852`) to say *"The risk-revision workflow is now running..."*. Meanwhile the run had already emitted `plan_line` (`12:19:41.937`) and `Reading the methodology pack, 73 universes...` (`12:19:42.118`). Sorted by timestamp, the coordinator's *"is now running"* message lands **after** the run already started talking.
   - In `procurementsol/chat_20261126_070830_371394`, the coordinator's *"Finding drafting is now running..."* landed **95 seconds** after `plan_line`.
   - In `fm-audit/chat_20261209_131823_60f9d3`, a cancelled `ChatRunCard` (`13:18:56.847`) sorted **above** `"Handed off to the agent."` (`13:18:56.851`).

2. **Direct self-contradictions in deterministic closing prose**
   - In `fm-audit/chat_20261210_070832_350d98` (Run `20261210-135654-04fc91`), clicking the agent's own suggestion chip `"Review unit-score implications"` launched `risk.revised` without an `instruction`. The stage transitioned `queued -> running -> blocked` in 1ms (`readiness_before.reasons: ["Provide an instruction describing what changed this year."]`) with 0 units. The transcript rendered three mutually contradictory statements back-to-back:
     - Assistant bubble: *"Nothing needed doing — everything this asked for was already in place. Say 'continue' and I'll pick up with revised."*
     - Run card badge: **Done, with things for you**
     - Run card narration: **Risk assessment revision could not start** *(reason dropped!)*
   - In `test/chat_20261204_090326_3a8a71` (Run `20261204-090437-aa7d7c`), grouped blocker aggregation emitted:
     > *"1 item is waiting on your review: — 2 items stopped for the same reason (`outsourcing_arrangements_sop` and `policy_for_outsourcing_arrangements`): only part of `outsourcing_arrangements_sop` reached the summary — some pages were left out."*
     ("1 item" vs "2 items", "(A and B)" vs "only part of A", plus raw snake_case slugs.)

3. **Machine-plumbing "uncanny valley" prose**
   - `fm-audit/20261209-121941-05b2f0`: *"Reading the methodology pack, **73 universes**, and your instruction for Risk assessment revision."* (blind pluralization of preset `source_id="universe"`).
   - `procurement/20261118-043643-3e2729`: *"Reading 101 frame maps, 21 nominations, 40 relationship maps, 6 value domains, and the analytics registry for Assertion register."*
   - `fm-audit/20261209-121941-05b2f0`: *"Done — risk assessment revision. Your instructions were given to: Risk assessment revision."*
   - `procurement/20261118-043643-3e2729` & `treasury`: *"Analysis results **is** done — now working on analysis summary."*, *"Executable test specifications **is** done, with 1 item needing you — now working on fieldwork execution."*
   - `fm-audit/20261210-070848-f6a387`: `loop_trace` renders a 700-character raw internal docstring as a single tool step label (`Checking action details: Save a dated Markdown external-research brief...`).

4. **Transcript flooding vs. total opacity across engines**
   - In `procurementazure/chat_20261120_044805_b3f7ed` (one `"Full audit"` click), a **single** user turn expands into **45+ transcript items**: a 28-stage run-on `plan_line`, **21** assistant bubbles, **12** `AgentMilestoneCard`s, **~10** `AgentContextCard`s, and a `ChatRunCard` carrying **65** narration entries — with the same stage settlement narrated up to **five times** across different surfaces.
   - Conversely, in `fm-audit/chat_20261210_064223_c7b789`, a 5-minute, 60-tool-call `AgentLoop` run emits **0** narration entries, **0** milestones, **0** context cards, and **no plan** — [`PlanSpine.vue`](../frontend/src/components/agent/PlanSpine.vue#L247-L254) displays a static *"Choosing next steps / Selecting the next stage to run."* placeholder for the entire run until a giant markdown block drops at the end.

---

## 2. Root Architectural Causes

### Current Architecture (Fragmented)

```mermaid
flowchart TD
    User["User Message"] --> Route{"assistant_chats._process_message"}

    Route -->|"ask / coordinate"| Ask["Path A: assistant.ask\n(POST SSE: delta, tool_start, tool_end)"]
    Route -->|"slash / shortcut / phrase"| WF["Path B: WorkflowRunner\n(Background thread + Run EventSource)"]
    Ask -->|"start_command (extra LLM turn)"| WF
    Ask -->|"take_action ('Handed off')"| Loop["Path C: AgentLoop\n(Background thread + Run EventSource)"]

    Ask -->|"writes messages[]"| ChatJSON[("chat.json")]
    WF -->|"writes messages[], narration[],\nmilestones[], context_reads[], workflow.stages"| RunJSON[("run.json")]
    Loop -->|"writes messages[], loop_trace[],\nactivity (narration=[], no plan)"| RunJSON

    RunJSON -->|"EventSource (28 event types,\nmissing context_read)"| UseAgent["useAgentRun\n(150ms debounced GET /runs/id)"]
    UseAgent -->|"eventRevision++ &\nworkspaceInvalidated"| Thread["ConsoleThread watchers\n(GET /chats/id on every tick)"]
    ChatJSON --> Projector["assistant_chats.get_chat()\nSynthesizes transcript by sorting\n(created_at, fake ordinal, id)"]
    RunJSON --> Projector
    Projector --> UI["6 transcript card types + AgentThinking\n+ PlanStrip + Header Tag + Expanded Rail"]
```

### Root Cause 1: Three Divergent Execution & Planning Models Behind One Chat

The chat presents itself as a single conversational assistant, but planning, streaming, and progress reporting fracture completely depending on which path handles a turn:

1. **Coordinator ([`assistant.py`](../backend/app/assistant.py#L1769-L1891)):** Read-only tool loop (max 8 steps). Streams tokens and live tool steps directly over `POST /messages/stream` into `liveTurn`, producing one clean bubble with a collapsible step trace. Builds no plan.
   - On `take_action`, it short-circuits with a hardcoded `"Handed off to the agent."` stub ([`assistant.py`](../backend/app/assistant.py#L1875-L1891)).
   - On `start_command`, it does *not* short-circuit — it spends an extra LLM round-trip writing `"X is now running..."`, racing against the already-started background run.
2. **Workflow Engine ([`workflow_runner.py`](../backend/app/agent/runtime/workflow_runner.py), [`routing.py`](../backend/app/agent/routing.py#L943-L953)):** Computes a **deterministic upfront dependency graph** (`run["workflow"]["stages"]`) before execution begins, surfaced in `PlanSpine`/`PlanStrip` and summarized as `plan_line`. Runs asynchronously in a background thread and injects 6 synthetic item types into `run.json`.
3. **Steering Agent Loop ([`agent_loop.py`](../backend/app/agent/agent_loop.py#L323-L385)):** A turn-by-turn ReAct tool loop (24–32 turns, 60–100 tool calls) with **no upfront task plan, no plan-update tool, and no `narration`**.
   - In audit workspaces, [`LOOP_SYSTEM`](../backend/app/agent/prompts.py#L53-L59) asks it to preview child workflows with `run_outcomes(plan_only=True)`, which returns a private tool result to the model — never a user-visible multi-step plan.
   - In `audit_plan` workspaces (`fm-audit`), [`PLAN_LOOP_SYSTEM`](../backend/app/agent/prompts.py#L151-L235) improvises across web research, `save_research_note`, and `add_top_down_driver` with no plan structure at all.
   - Meanwhile [`store.py`](../backend/app/agent/store.py#L280) still initializes a legacy `"plan": {"stages": []}` field that neither `WorkflowRunner` nor `AgentLoop` populates consistently.

### Root Cause 2: Read-Time Transcript Reconstruction via Timestamp/Ordinal Hacks

`chat.json` is not the transcript; it only holds coordinator turns and bare user triggers. Every `GET /assistant/chats/{id}` reconstructs the transcript from scratch by loading every linked `run.json` and interleaving 7 record shapes via `(created_at, float_ordinal, id)` ([`assistant_chats.py`](../backend/app/assistant_chats.py#L2242-L2501)):

- Synthetic float ordinals (`MILESTONE_ORDINAL = 1e12 - 1`, `DERIVED_ORDINAL = 1e12`, `RUN_CARD_ORDINAL = 1e12 + 1`, `ordinal + 0.5`) exist purely to paper over timestamp collisions ([`assistant_chats.py`](../backend/app/assistant_chats.py#L29-L42)).
- `_run_card_anchor` drags the `ChatRunCard` to the latest timestamp across all run arrays ([`assistant_chats.py`](../backend/app/assistant_chats.py#L1889-L1924)), while `_plan_line_entry` pins `plan_line` to `run.created`. Any coordinator message or follow-up interleaves unpredictably between them.
- **Conversation memory is severed across the split store:** `_eligible_history` ([`assistant_chats.py`](../backend/app/assistant_chats.py#L440-L494)) only reads `chat.json` (`record["messages"]`) and walks backward in strict `(user, assistant)` pairs (`index -= 2`). Consequently:
  1. The coordinator **never sees** what `AgentLoop` or `WorkflowRunner` actually wrote in `run.messages` — it only sees `"Handed off to the agent."`
  2. Any shortcut/slash/button turn (which stores a `user` message in `chat.json` with *no* paired `assistant` message) immediately trips `break`, **wiping all prior conversation context** for subsequent turns.

### Root Cause 3: Ephemeral Telemetry Disguised as Conversational Prose (`narration.py`)

`narration.py` attempts to hide machine IDs from auditors by **template-generating first-person chat bubbles from low-level scheduler internals**, producing four structural defects:

1. **Ephemeral states are persisted as permanent chat bubbles:**
   - Slow-call heartbeats (`"Still ... — this is taking longer than usual."`) are written via `narration.say()` into `run.messages` ([`base.py`](../backend/app/agent/base.py#L219-L247)).
   - Stage handoffs (`"{title} is done — now working on {following}."`) are written via `narration.say()` into `run.messages` ([`workflow_runner.py`](../backend/app/agent/runtime/workflow_runner.py#L1240-L1243), [`narration.py`](../backend/app/agent/narration.py#L1071-L1095)).
2. **Inconsistent fallback between structured cards and raw manifest prose:**
   - In `_narrate_context` ([`workflow_runner.py`](../backend/app/agent/runtime/workflow_runner.py#L872-L890)), when a step reads documents/work-products it emits an `AgentContextCard`; when it reads non-document sources (tables, universe units, observations), it falls back to `narration.say(context_note(...))` — dumping internal preset `source_id`s through `_fallback_labels` (`"73 universes"`, `"101 frame maps, 21 nominations"`) straight into a chat bubble.
3. **Brittle string-munging over domain identifiers:**
   - `humanize()` strips everything before the last `.`, turning `"risk.revised"` into `"revised"` (*"pick up with revised"*) ([`narration.py`](../backend/app/agent/narration.py#L196-L220)).
   - `_fallback_labels()` appends `"s"` to unknown preset IDs (`"universe"` -> `"73 universes"`) ([`narration.py`](../backend/app/agent/narration.py#L388-L400)).
   - `stage_handoff()` hardcodes singular `"is done"` on plural stage titles (*"Analysis results is done"*) ([`narration.py`](../backend/app/agent/narration.py#L1090-L1095)).
   - `blockers()` groups multiple units by prepending `"N items stopped..."` onto the first unit's singular message ([`narration.py`](../backend/app/agent/narration.py#L971-L978)).
4. **Stage-level blocks fall through into false success prose:**
   - `blockers(run)` only inspects `stage.units`, ignoring stages where `stage.status == "blocked"` with 0 units ([`narration.py`](../backend/app/agent/narration.py#L940-L950)).
   - `closing_text()` falls through to `"Nothing needed doing — everything this asked for was already in place."` ([`narration.py`](../backend/app/agent/narration.py#L1231-L1232)).
   - `stage_settled()` checks `if not stage.get("started_at"):` before including `readiness_before.reasons` ([`narration.py`](../backend/app/agent/narration.py#L1048)), which is silently skipped because `workflow_runner` sets `started_at` on the 1ms `running` transition before blocking.

### Root Cause 4: Status Fragmentation & Heavy Refetch Cascades on the Frontend

Status for a single run is rendered in **six separate places simultaneously**, each reading a different source of truth:

| Surface | File | What It Shows | Source of Truth |
|---|---|---|---|
| Thread header `<Tag>` | [`ConsoleThread.vue`](../frontend/src/components/agent/ConsoleThread.vue#L66) | Raw `sentenceCase(status)` (e.g. `"Completed with open items"`) | `active_workspace_run` (workspace-wide!) |
| `PlanStrip` (docked) | [`PlanStrip.vue`](../frontend/src/components/agent/PlanStrip.vue#L31-L55) | Stage title, `k/N`, elapsed timer, expandable `PlanSpine` | `chat.runs` + `agent.state.run` |
| `PlanSpine` + `RunContextCard` (expanded rail) | [`AssistantPanel.vue`](../frontend/src/components/agent/AssistantPanel.vue#L161-L187) | Stage list + latest `context_read` | `chat.runs` + `chat.transcript` |
| `AgentThinking` (bottom of thread) | [`ChatTranscript.vue`](../frontend/src/components/agent/ChatTranscript.vue#L289-L296) | `current_activity`, elapsed timer, `liveStream` or `liveProgress` | `chat.transcript` (non-foreign working run) |
| `ChatRunCard` + `AgentNarration` (inline) | [`ChatRunCard.vue`](../frontend/src/components/agent/ChatRunCard.vue#L164-L236) | Humanized `status_label`, `subline`, last 4–6 narration lines, `loop_trace`, `openBlockers` | Projected `run` card in `transcript` |
| `run.messages` + `AgentMilestoneCard` + `AgentContextCard` | [`ChatTranscript.vue`](../frontend/src/components/agent/ChatTranscript.vue#L240-L285) | Prose bubbles, milestone cards, context cards | Projected arrays from `run.json` |

Meanwhile, the live synchronization pipeline amplifies every tick:
- **Double-fetch cascade:** Every SSE event on `EventSource /agent/runs/{id}/events` triggers a debounced `GET /agent/runs/{id}` ([`useAgentRun.ts`](../frontend/src/composables/useAgentRun.ts#L245-L330)), which bumps `eventRevision`, triggering `ConsoleThread`'s watcher ([`ConsoleThread.vue`](../frontend/src/components/agent/ConsoleThread.vue#L168-L183)) to call `GET /assistant/chats/{id}`, which rescans `AgentRuns/` and reloads every linked `run.json`.
- **Mid-run full refreshes:** Every `workspace_changed` / `workspace_revision` event fires `onWorkspaceInvalidated` ([`ConsoleThread.vue`](../frontend/src/components/agent/ConsoleThread.vue#L189-L193)), calling `chats.refresh()` **with suggestions and full `list_chats`**, plus re-fetching `/documents` and `/mentions` — repeatedly *while* a workflow is committing units.
- **Missing event wiring:** `workflow_runner.py` emits `"context_read"` SSE events ([`workflow_runner.py`](../backend/app/agent/runtime/workflow_runner.py#L882)), but `useAgentRun.ts` does not subscribe to `"context_read"` and `ConsoleThread.vue` does not watch `context_reads.length`.

---

## 3. Comparative Analysis: Modern Coding Agents vs. Audit Workbench

Modern coding agents (Claude Code, Codex CLI, Cursor Agent, Antigravity, OpenHands) converged on a clean loop and UI contract. Comparing the two highlights **what to borrow** and **what is genuinely audit-specific and worth keeping**.

| Dimension | Modern Coding Agents | Audit Workbench Today |
|---|---|---|
| **Loop topology** | 1 unified ReAct loop (+ isolated subagents/tools) | 3 paths: `assistant.ask` (coordinator) -> `AgentLoop` -> `WorkflowRunner` |
| **Upfront planning** | Mutable `update_plan` / `TodoWrite` tool (skipped for trivial tasks; optional Plan Mode approval gate) | Deterministic graph for `workflow`; **none** for `AgentLoop` |
| **Status & narration** | In-place mutable UI blocks; tool calls collapse into 1 compact drawer when settled | 7 overlapping surfaces + ephemeral heartbeats/handoffs/manifests persisted as `run.messages` |
| **Transcript model** | Ordered typed blocks inside **one Turn** (`plan -> tools -> approval -> prose`) | Read-time merge of `chat.json` + all `run.json`s sorted by `(created_at, float_ordinal, id)` |
| **Heavy sub-work** | Nested activity row inside the parent turn (subagent runs in isolated context) | Dumps 20–45 top-level chat bubbles/cards directly into the user's thread |
| **Cross-turn memory** | Single continuous thread with tool-output pruning & compaction | Severed: `_eligible_history` ignores `run.messages` and breaks on unpaired `act` turns |
| **Human-in-the-loop** | Inline tool-level approval pauses the active turn | Separate `approval` / `interaction` / `blocker` cards projected at run timestamps |

### What to Borrow from Coding Agents
1. **Treat `WorkflowRunner` as a silent deterministic sub-executor, not a competing chat persona.** Instead of `WorkflowRunner` emitting 20 first-person prose bubbles into the main thread, a workflow run is a structured execution block inside the turn: its stages and units populate the live plan/activity UI, and its blockers and readiness reasons are structured fields the agent reads, not sentences.
2. **Delete the coordinator: one agent loop per chat.** The seam between `assistant.ask` and `AgentLoop` is not hidden but removed. Every typed message is a turn of the same loop with the full toolset (read tools, `run_python`, actions, `run_outcomes`); a question ends after zero or a few reads, and a request for work continues in the same turn. There is no `take_action` handoff, no `"Handed off to the agent."`, no second-LLM `"X is now running..."` bubble, and no `handoff_notes` / `conversation_seed` to carry context across an engine boundary, because there is no boundary.
3. **Adopt the coding agents' live, mutable `update_plan` tool for the agent loop** (starting immediately without an upfront plan-approval gate, skipping ceremony on trivial 1-step turns, and pausing in `Ask first` mode only at relevant mutation/decision gates), with one addition coding agents lack: steps that start runs or actions are bound to their receipts, and the ledger, not the model, decides whether they are done (§5).
4. **Replace-in-place during execution, collapse-on-settle when done** — strictly separating ephemeral operational activity from durable conversational prose.

### What Audit Workbench Must Keep (Domain-Specific Strengths)
1. **Deterministic capability graph (`WorkflowRunner`):** Repeatability, provenance hashing, staleness detection, and guaranteed prerequisite order (APM -> RCM -> Tests -> Findings -> Report) are major advantages over a purely free-form loop. Project this graph deterministically into the generic plan at zero LLM cost.
2. **Durable, resumable background `AgentRuns`:** Multi-minute document OCR/analysis and 28-stage audit runs must survive page reloads, server restarts, and provider outages (`paused` -> `resume`). Keep `AgentRuns` as the durable execution ledger; decouple *execution durability* from *chat narration*.
3. **Context boundaries & ledger-verified truth:** Keep local Polars computation, declared context presets, and `run_account` verification. The closing answer moves from deterministic templates to the agent (see §5), so the ledger becomes the check on it: the agent writes from the run account, and its prose (and any model-updated plan checkboxes) can never claim work committed when nothing did.

---

## 4. Narrative Lifecycle & UX: Mutable Live Surface vs. Append-Only Log

A primary reason modern coding agents feel calm while Audit Workbench feels cluttered is **mutability vs. append-only logging** across the lifetime of a turn.

### How Modern Coding Agents Handle Narrative Lifecycle
1. **In-place replacement during execution:**
   - **Live focus / status line** (*"Reading 4 files…"* -> *"Running tests…"*): overwrites itself in place; when step 2 starts, step 1's status disappears from the foreground.
   - **Plan / checklist:** one checklist mutates (`pending -> in_progress -> done`); it never appends *"Step 1 is done — now working on Step 2."* as separate chat bubbles.
   - **Elapsed time & slow-call indicators:** live on the active item and vanish the instant that step settles.
   - **Provisional reasoning & recovered retries:** pre-tool reasoning folds away once a tool call or final answer lands; transient tool/schema errors that recover on retry are absorbed inside the collapsed activity trace rather than left as top-level warnings.
2. **Automatic "collapse on settle":**
   - When a turn finishes, all operational scaffolding collapses into **one compact, expandable summary bar** (preserving full audit/debug provenance on click).
   - Resolved approvals and answered clarifications also shrink into 1-line decision receipts instead of staying full-sized interactive cards forever.
   - Only **durable, high-signal content** remains expanded in the reading flow: one past/result-tense final answer, deliverable/artifact links, and any *unresolved* blockers.
3. **Zero "tense rot":** Completed transcripts never contain frozen present-progressive sentences (*"Still working…"*, *"Now working on…"*, *"Is now running…"*) contradicting the finished state below them.

### Why Audit Workbench Feels Append-Only Today
- **Every run-to-chat emitter is strictly append-only:** `narration.say()` -> `run["messages"]` ([`narration.py`](../backend/app/agent/narration.py#L75-L88)), `assistant.ask()`'s `"Handed off to the agent."` / `"is now running"` messages ([`assistant.py`](../backend/app/assistant.py#L1875-L1891)), `_plan_line_entry()` ([`assistant_chats.py`](../backend/app/assistant_chats.py#L1980-L1988)), and top-level `context_reads` / `milestones` cards are all appended permanently and never superseded or collapsed.
- **Compensatory duplication:** Because transient components (`AgentThinking`, `PlanStrip`) disappear on settle, backend code compensates by appending permanent prose (`completion_note`, `stage_handoff`, slow-call heartbeats in [`base.py`](../backend/app/agent/base.py#L222-L247)) — prioritizing an operational log in the conversational foreground over readability.

### Target Live -> Paused -> Settled State Transitions

| Turn State | Expanded in Main Reading Flow | Replaced / Collapsed Automatically |
|---|---|---|
| **1. Active (Working)** | One expanded **`TurnActivity`** block:<br>• Single mutable focus line + elapsed timer (slow-wait note replaces `detail` in place)<br>• Single mutable `ExecutionPlan` checklist (steps flip `pending -> running -> done` in place)<br>• Live streaming preview / active tool call | Every stage/tool transition **updates the existing block** — zero ephemeral chat bubbles appended during execution. |
| **2. Paused (`Ask first` / Clarification / Outage)** | `TurnActivity` pauses its spinner; an inline **Decision / Approval card** renders directly underneath. | Once resolved, the card **collapses into a 1-line decision receipt** (e.g., `Approved · 12 score changes`) and `TurnActivity` resumes. |
| **3. Settled (Completed / Partial / Failed)** | 1. **`TurnActivity` auto-collapses** to one compact summary bar (`Completed 6 stages · 2m 14s · 4 sources read`, expandable for full plan, sources read/withheld, recovered repairs, and tool trace).<br>2. **Deliverables / artifact links** (key outcomes).<br>3. **Unresolved blockers / failures** (only if actionable).<br>4. **One clean final prose response** in past/result tense, written by the agent from the verified run account (button and slash-command turns, which run no model, close with the deterministic summary). | All transient status lines, heartbeats, `"now working on..."` handoffs, `"Handed off..."` stubs, raw manifest prose, and recovered retries stay **out of the main reading flow** (with full provenance preserved inside the collapsed `TurnActivity` drawer). |

---

## 5. Target Architecture: Turn-Centric Chat + Generic `ExecutionPlan`

Make the **Conversation Turn** the single unit of the chat, answer every turn with **one agent**, and introduce **one normalized `ExecutionPlan` contract** shared by the agent and the capability graph it calls.

### One Agent per Chat (the coordinator is deleted)

From the user's side there are two things in the thread: the agent's words, and one live activity block per turn.

- **One loop, three entry points.**
  - *Typed message* → a turn of the chat's agent loop (today's `AgentLoop`), with the full toolset. Whether a message is a question or an instruction is the loop's decision, made with the workspace in front of it, as `routing.py` already leaves every sentence to the loop.
  - *Slash command / button* → runs the capability graph directly, with no model turn, and closes with the deterministic summary. It renders in the same turn block, so it looks the same as a typed request.
  - *Reply to an active run* (approval, interaction, steering) → delivered to that run, as today.
- **What is deleted.** The coordinator's tool loop in `assistant.py` as a chat path, `take_action` / `start_command` and their acknowledgments, `handoff_notes`, `conversation_seed`, `_eligible_history`, and the `ask` / `act` / `clarify` resolution in `assistant_chats._process_message` (slash commands, local handlers and active-run replies stay). The read tools survive: they are already the loop's (`assistant_tools.loop_tool_schemas`).
- **One conversation per chat.** The loop's conversation (`conversation.json`, today per run) becomes chat-scoped, compacted as it grows. It holds the user's messages, the agent's answers and its tool results, so memory is continuous by construction. There is nothing to splice from `chat.json` into a coordinator, and no `turn_summary` to project back across an engine boundary. `AgentRuns` stay the durable execution ledger for the work each turn starts.
- **The agent writes the closing answer.** `closing_text()`'s templates no longer speak for typed requests. The agent writes one past-tense answer from `loop_tools.run_account` — what its runs actually committed, which units are open and why, which stages had nothing to do — reconciling against it before it writes, as the loop already does. A claim the account does not support is the failure this guards against; the deterministic close remains only for model-free button and slash-command turns.
- **The question/run guard moves from structure to policy.** A read-only coordinator could not start work by accident; a single loop can. The guard becomes the loop's existing code-level guards (whole-matrix, destructive-action and budget refusals) plus `Ask first` mode as the permission gate.
- **Cost: accepted.** The loop's fixed prompt per model call is about 5.6k tokens (22 tool definitions and `LOOP_SYSTEM`) against about 3.7k for today's chat (16 tools, its system prompt, plus command schemas), estimated at four characters per token. A simple question therefore costs roughly 1.5–2k more input tokens per call, most of it cacheable since it does not change between calls. Most chat questions are not simple and already spend far more than that, so the difference is accepted.

```mermaid
flowchart LR
    UserTurn["1. User Message\n(immutable)"] --> AsstTurn["2. Single Assistant Turn\n(turn_id anchored to user_msg_id)"]
    AsstTurn --> Plan["Unified ExecutionPlan & Activity Block\n(deterministic graph OR agent update_plan;\nlive checklist while running -> collapsed receipt when settled)"]
    AsstTurn --> Attention["Actionable Attention Cards\n(only when human decision needed:\napprovals, questions, blockers)"]
    AsstTurn --> Deliverables["Structured Outcome Summary\n(milestones / artifacts / links)"]
    AsstTurn --> Reply["Final Assistant Prose\n(one coherent answer or closing summary)"]
```

### The Generic `ExecutionPlan` Contract (One Schema, Two Producers)

```text
ExecutionPlan (replaces legacy run["plan"] and unifies workflow.stages + loop_trace)
├── summary: string             # 1-line human goal
├── source: "graph" | "agent"
├── reused_summary?: string     # e.g. "3 prerequisites already up to date" (collapsed, not a 28-item sentence)
└── steps[]:
    ├── id, title
    ├── status                  # pending | running | done | skipped | blocked | failed
    ├── detail?                 # concise live count/note ("12/22 tests", "5 SBP releases fetched")
    ├── reason?                 # explicit cause when blocked/skipped (e.g. readiness_before.reasons)
    ├── started_at?, duration_ms?
    ├── child_run_id?           # nests a child WorkflowRunner's deterministic steps under a loop step
    ├── sources_read?           # structured provenance (documents/work products) collapsed inside the step
    └── artifacts[]?            # resulting refs / links once done
```

- **Producer 1 — `WorkflowRunner` (`source: "graph"`):**
  - Materialized deterministically from the resolved dependency closure before execution starts — **zero extra LLM cost**.
  - Reused/already-current prerequisites collapse into `reused_summary` instead of a 28-stage run-on `plan_line`.
  - Blocked stages (including 0-unit stages blocked on readiness) appear explicitly with `status: "blocked"` and their `readiness_before.reasons`, eliminating the `fm-audit` *"Nothing needed doing"* contradiction.
  - Step statuses are **100% scheduler-owned**.
- **Producer 2 — the chat's agent loop (`source: "agent"`):**
  - **The coding-agent convention, as is.** Codex CLI (`update_plan`), Claude Code (`TodoWrite`), Gemini CLI (`write_todos`) and Cursor's to-dos converged on one small tool: the model writes a list of outcome-level steps (`pending` / `in_progress` / `completed`, one in progress at a time), revises it by sending a replacement list, and skips it for one-step work. It is informational and never blocks; an approval gate before acting is a separate, opt-in mode. The loop gets the same tool. Its schema is a few hundred tokens, and because the loop already executes several tool calls in one turn (`agent_loop.py`), the first plan goes out alongside the first reads at no extra round trip.
  - **Why it is the model's and not derived.** A plan assembled from child runs and actions as they start is a log, not a plan: it cannot show what the agent is about to do, which is the forward view the checklist exists for. So the model owns the steps — their wording, order and revision.
  - **Where Audit Workbench departs: ledger binding.** A coding agent's checkboxes are unverified; the defence is the tool output and diff beneath them, read by a developer. Here a ticked "Draft findings" over a run that committed nothing reads as audit evidence, and the workbench has what coding agents lack — every change the loop can make goes through `run_outcomes`, `run_action` or `create_file` and leaves a receipt. So:
    - *Binding is automatic, by time.* Any child run or action started while a step is `in_progress` attaches to that step (`child_run_id`, `artifacts`), the way coding agents group tool calls under the current step. The model never passes an id.
    - *A bound step's status is the ledger's.* The model may say it is finished with the step; the step shows `done` only if its runs committed. A failed or zero-unit run shows `failed` or `blocked` with its reason, and the child workflow's deterministic stages nest beneath the step.
    - *An unbound step stays the model's.* Reading, researching and answering commit nothing, so ticking one claims nothing about the workspace — the same exposure as in a coding agent. No intermediate "noted" state is needed: every step that could make a false claim about the workspace is bound.
  - **Close-out check.** A loop that tries to finish with steps still `pending` or `in_progress` is told so once, and its closing answer — already written from `run_account` — must account for them.

### Core Guardrails

1. **Start immediately; pause in `Ask first` mode only at relevant gates:** The `ExecutionPlan` is **live and informational**, not an upfront approval barrier — execution begins immediately as the plan renders and updates in place. In `Ask first` (`permission`) mode, the run pauses only at genuinely relevant decision/mutation points (such as committing workspace changes, destructive/broad scope revisions, or genuine ambiguities), rendered inline inside the active turn.
2. **Replace, don't layer:** The turn's `ExecutionPlan` / `TurnActivity` block **replaces** `plan_line`, `"X is done — now working on Y."` handoffs, `"Still … — this is taking longer than usual."` heartbeat bubbles, non-document `Reading …` prose dumps, `AgentNarration` inside `ChatRunCard`, and `PlanSpine`'s static *"Choosing next steps"* placeholder.
3. **No ceremony on trivial turns:** A turn that only reads, or takes a single quick action, skips the plan box and shows its answer with a compact collapsible tool-trace line.
4. **Continuous cross-turn memory:** One chat-scoped conversation (see *One Agent per Chat*), compacted as it grows. Button and slash-command turns append their deterministic outcome to it, so a later typed message sees them.
5. **Reconcile legacy `run["plan"]`:** Evolve/replace [`store.py`](../backend/app/agent/store.py#L280)'s `"plan": {"stages": []}` rather than keeping three parallel plan shapes (`plan.stages`, `workflow.stages`, and `execution_plan.steps`).
6. **Single live-sync model:** Unify the four competing definitions of "active run" (`ConsoleThread`, `ChatTranscript`, `PlanStrip`, `AssistantPanel`), use one status-label map everywhere, subscribe cleanly to incremental SSE updates (`plan_update`, `context_read`, `run_status`), and defer `include_suggestions=true` / `list_chats` / `/documents` refreshes until a run settles or needs attention.

---

## 6. Phased Refactoring Roadmap

> [!NOTE]
> **Progress (2026-12-11).** Phases 1 and 2 are done. Every typed message is a turn of the chat's one agent, continuing one chat-scoped conversation (`app/chat_conversation.py`); an explicit Ask is the same agent offered only its reads and `finish`. The coordinator is deleted: `assistant.ask`, `Commander`, `take_action` / `start_command`, `handoff_notes`, `conversation_seed` on the loop, `_eligible_history`, the legacy `POST /workspaces/{id}/assistant` route, and the temporary `single_agent_chat` switch. What only the coordinator had was ported first: `query_table`, results kept as chat artifacts (`finish(show_results=...)`), and checked document citations (`finish(citations=...)`).

> **Progress (2026-12-11, Phase 3).** `agent/execution_plan.py` projects every run's plan on read (`GET /agent/runs/{id}` serves it as `execution_plan`), never stored. A workflow run's plan is its stages: current prerequisites collapse into `reused` / `reused_summary`, and a stage that expanded no units while readiness said it could not run is `blocked` with that reason. The loop has `update_plan` (the coding-agent checklist: the whole list each time, one step in progress, not offered to an Ask). Child runs and actions bind to the step in progress by time (each step keeps its in-progress windows; actions are stamped `requested_at`); a bound step's status is the ledger's, so a ticked step over a run that committed nothing shows `blocked`, and work started with no step in progress still shows as an unplanned step. `finish` with steps left open is refused once. `get_chat` stamps every transcript item with a `turn_id` (the typed message it answers, a run belonging to the messages that started or steered it, a child to its parent's) and returns `turns`; it sorts by turn first, so a run still talking after the next message no longer interleaves into it. `PlanSpine` draws `execution_plan` for both producers. Not done: `run["plan"]` (the task projection every executor writes through `add_task`) still exists beside it, and the in-turn tie-break ordinals stay until Phase 4 replaces the run card with the turn's activity block.

> **Progress (2026-12-11, Phase 4).** The transcript is drawn by turn (`agent/chatTurns.ts` over `get_chat`'s `turn_id`): the message, one `TurnActivity` block holding the run cards, the plan (`PlanSteps.vue`, shared with `PlanSpine`), context reads, narration and empty milestones — open with a live clock while the turn works, folded to one line ("Done · 2 runs · 3m 44s") once it settles — then pending interactions and approvals in full, resolved ones as one-line receipts, non-empty milestones, and the answer (the turn's last reply, plus any earlier one carrying results or citations). `PlanStrip` is deleted; the header pill stays as the composer's run control. `ConsoleThread` defers `onWorkspaceInvalidated` (full chat, chat list, documents, mentions) until the run settles and coalesces mid-run transcript fetches to one per 400 ms burst. Beyond the plan: replies chart and place results (`finish.show_results` takes `{result_id, title, chart}`, validated by `app/chat_results.py`; the reply places them with the memo's `embed` fence, drawn inline by `ChatAnswer.vue` with the query line or the Python beside the chart), and refs and document file names in prose link to their pages (`agent/refLinks.ts`).

| Phase | Scope | Impact |
|---|---|---|
| **Phase 1 — Silence the Workflow Runner** | Stop `WorkflowRunner` writing prose: no `narration.say()` for heartbeats, stage handoffs, or non-document `context_note` (heartbeats go to the live activity detail instead); turn `blockers()` / `stage_settled()` output into structured fields, fixing 0-unit blocked stages and multi-item grouping on the way; fix `closing_text()`'s fall-through for the button and slash-command turns that keep it; fix `describe_action` step labels. Coordinator-side fixes (`"Handed off to the agent."`, the `start_command` acknowledgment, `_eligible_history`) are **not** made here: Phase 2 deletes that code. | Removes most of the contradictory and machine-plumbing messages with zero schema migration, and is needed in every version of the target. |
| **Phase 2 — One Agent per Chat** | Make the loop's conversation chat-scoped with compaction; route typed messages to the loop with the full toolset; run button and slash-command turns directly on the graph with the deterministic close; have the agent write the closing answer from `run_account`; then delete the coordinator chat path, `take_action` / `start_command`, `handoff_notes`, `conversation_seed`, `_eligible_history`, and the `ask` / `act` / `clarify` resolution. The loop does not stream tokens today, so streaming its deltas over the run's event stream is part of this phase. | One speaker in the thread; continuous memory by construction; the handoff stubs, acknowledgment races and the history patching disappear with the code that produced them. |
| **Phase 3 — Generic `ExecutionPlan` & Turn Projection** | Introduce the unified `execution_plan` schema (replacing legacy `run["plan"]`): deterministic graph projection in `WorkflowRunner`, the agent's `update_plan` tool with child runs and actions bound by time to the step in progress, ledger-owned status for bound steps, and the close-out check. Group each user message + agent trace + linked run(s) + milestones + attention into one `Turn` in `assistant_chats.get_chat()`. | Removes `1e12` ordinal sorting hacks, fixes all out-of-order bubbles, and eliminates `PlanSpine`'s *"Choosing next steps"* dead-end. |
| **Phase 4 — Mutable `TurnActivity`, Collapse-on-Settle & Live Sync** | Replace overlapping `ChatRunCard` + `AgentNarration` + `AgentContextCard` + `AgentThinking` with a single mutable `TurnActivity` component that updates in place while active and **auto-collapses** into an expandable provenance bar when settled (with resolved approvals/interactions collapsing to 1-line receipts); unify header status pill and `PlanStrip`; stop firing full `get_chat` + `list_chats` refetches on every intermediate unit commit. | Delivers a calm, coding-agent-grade chat UX with zero stale append-only clutter while preserving full audit provenance on click. |
