# Audit Workbench — Backend Architecture

> High-level reference for the current Audit Workbench backend framework (Python 3.12, FastAPI, Polars, SQLite + filesystem persistence).
> For stage-by-stage capability contracts, exact context budgets, and per-unit mechanics, see [audit-workflow-graph.md](audit-workflow-graph.md).
> For planned and unimplemented capabilities, see [roadmap.md](roadmap.md).

---

## 1. Overview & Design Principles

Audit Workbench is a local-first audit execution and analysis platform. Each engagement is an isolated workspace containing imported tabular data, documents, planning artifacts, criteria (Risk & Control Matrices and Requirement Registers), tests, fieldwork results, findings, working papers, reports, user-defined skills, and ad-hoc working files.

Six invariants govern the entire backend:

1. **Compute locally, send the result.** All tabular computation runs locally in Polars (or a guarded Python/Polars subprocess sandbox). Raw population rows stay on disk because an LLM is the wrong instrument for exact tabular computation and context windows are finite. `allow_table_rows` is structurally forbidden everywhere.
2. **The agent routes; declared pipelines execute.** Natural-language requests are triaged by a read-only coordinator or steered by a budgeted `AgentLoop`, but substantive work runs through declared capability graphs (`WorkflowRunner`) or guarded registered actions (`ActionExecution`).
3. **Strict separation of concerns.** Workflows declare graph edges only; capabilities declare readiness, scope expansion, and context specs; `ContextResolver` builds bounded context; `Worker`s call the single `ModelGateway` and validate outputs without touching a workspace; `Executor`s commit validated proposals with compare-and-swap (CAS) without touching a model.
4. **Everything is a file with provenance and currency.** Every user-facing artifact is addressable via stable typed refs (`file:<id>`, `rcm:<id>`, `requirement:<reg>/<item>`, `document:<id>`, etc.), carries a provenance block (`produced_by`, `derived_from`, `revision`), and derives staleness deterministically from parent hashes.
5. **Coverage honesty.** Any bounded sample, partial document merge, withheld exception slice, or truncated skill run explicitly reports what was left out (`rows_withheld`, `pages_withheld`, `groups_withheld`, `complete`).
6. **People sign off.** Agent-drafted outputs are drafts until a human completes the kind's sign-off act. Sign-off records the content hash at approval so subsequent edits automatically surface as `changed_since`.

---

## 2. Layered Backend Architecture

Every file path in this document is under `backend/app/` unless noted otherwise.

```text
+=============================================================================+
|  1. API, Auth & Middleware  (main.py, auth.py, accounts.py, routes/*.py)    |
|  FastAPI /api routers | Principal isolation | Optimistic revision header    |
|  SSE run event streams | SPA static fallback (frontend/dist)                |
+======================================+======================================+
                                       |
                                       v
+=============================================================================+
|  2. Conversation, Routing & Steering Layer                                  |
|  +------------------------+   +-------------------+   +------------------+  |
|  | Assistant Chats        |-->| Command Router    |-->| Steering         |  |
|  | assistant_chats.py     |   | agent/routing.py  |   | AgentLoop        |  |
|  | assistant.py (ask)     |   | agent/commands.py |   | agent_loop.py    |  |
|  +------------------------+   +---------+---------+   +--------+---------+  |
|                                         |                      |            |
+=========================================+======================+============+
                                          |                      |
                                          v                      v
+=============================================================================+
|  3. Working Folder, File Graph & Audit Object Model                         |
|  +-----------------+ +-----------------+ +---------------+ +--------------+ |
|  | File & Kind     | | File Graph      | | Criteria      | | Sign-Off &   | |
|  | Registry        | | & Currency      | | Interface     | | Skills       | |
|  | artifact_kinds  | | file_types.py   | | criteria.py   | | sign_off.py  | |
|  | engagement_files| | agent/file_graph| | rcm_files.py  | | skills.py    | |
|  | free_files.py   | | artifact_proven.| | requirement_  | | skill_schema | |
|  |                 | | artifact_curr.  | | registers.py  | |              | |
|  +-----------------+ +-----------------+ +---------------+ +--------------+ |
+======================================+======================================+
                                       |
                                       v
+=============================================================================+
|  4. Execution Engines & Bounded Pipeline  (agent/)                          |
|  +-----------------+ +-----------------+ +---------------+ +--------------+ |
|  | WorkflowRunner  | | ActionExecution | | IntakeRunner  | | RunRuntime   | |
|  | (5 DAG graphs)  | | (59 actions,    | | (staged mixed | | (checkpoints,| |
|  | UnitPipeline    | |  CAS + receipt) | |  file intake) | |  budgets,SSE)| |
|  +--------+--------+ +--------+--------+ +-------+-------+ +--------------+ |
|           |                   |                  |                          |
|           v                   |                  v                          |
|  ContextResolver (32 presets) -> ModelGateway -> Workers -> Executors (CAS) |
+======================================+======================================+
                                       |
                                       v
+=============================================================================+
|  5. Local Compute, Document Processing, Search & Transport                  |
|  +-----------------+ +-----------------+ +---------------+ +--------------+ |
|  | Tabular Compute | | Document I/O    | | Hybrid Search | | LLM & Sandbox| |
|  | Polars (loader, | | PyMuPDF4LLM,    | | BM25 + bge-   | | llm.py       | |
|  | profiler,       | | MarkItDown,     | | small vectors | | llm_replay.py| |
|  | explore,        | | outline,        | | (fastembed) + | | sandbox.py / | |
|  | analytics_*)    | | segmentation    | | RRF ranking   | | sandbox_child| |
|  +-----------------+ +-----------------+ +---------------+ +--------------+ |
+======================================+======================================+
                                       |
                                       v
+=============================================================================+
|  6. Persistence & Workspace Storage                                         |
|  Control Plane SQLite (db.py, registry.py)                                  |
|  Per-Workspace: workspace.sqlite | telemetry.db | Filesystem artifacts      |
|  (Documents/, Planning/, Analysis/, Fieldwork/, Reporting/, Files/,         |
|   Skills/, AgentRuns/, AssistantChats/, Checkpoints/)                       |
+=============================================================================+
```

---

## 3. Request Lifecycle: Chat Coordinator, Routing & Steering Loop

Audit Workbench has **two conversational/steering loops** and **three execution paths**, each with a strict role:

```text
User Input (UI / API)
  |
  +--> [Tab Button / Slash Command / Explicit Outcomes / POST /engagement/current]
  |        |
  |        v
  |    Deterministic Router (agent/routing.py)
  |        |-- Explicit outcomes / goal template / full-audit request --> WorkflowRunner
  |        `-- Folder intake batch -------------------------------------> IntakeRunner
  |
  +--> [Free-Text Chat Message in AssistantChats]
           |
           v
       Coordinator Loop (assistant.py: ask(), MAX_STEPS = 8, read-only)
           |-- Has 14 read tools (tables, profiles, Polars query/python,
           |   document search/read, artifact inspection, progress, runs)
           |-- Plus lent Commander tools: start_command(), take_action()
           |
           +-- Answers directly (read-only Q&A, bounded previews <= 40 rows)
           |
           +-- Calls start_command(template) ------> WorkflowRunner (direct)
           |
           `-- Calls take_action(request) ---------> Steering AgentLoop (source="loop")
                                                         |
                                                         v
                                               +-------------------------------+
                                               | AgentLoop (agent_loop.py)     |
                                               | Durable conversation.json     |
                                               | Budgeted turns & child runs   |
                                               +---------------+---------------+
                                                               |
                        +--------------------------------------+-------------------------------+
                        |                                      |                               |
                        v                                      v                               v
               Read Tools (11)                       Workflow Gate Tools               Action Gate Tools
               - get_audit_progress                  - run_outcomes (plan_only,        - edit_document_text
               - inspect_audit_artifacts               files, narrow_upstream)           (top-level tool)
               - search_documents                    - inspect_run                     - describe_action
               - get_document_records                - rerun_units (max 1 retry)       - run_action (51 actions)
               - search_work_product                 - assess_change                           |
               - read_document                       - ask_auditor / finish                    v
               - get_table_schemas / profile                 |                         ActionExecution
               - run_python (sandbox)                        v                         (target resolve, CAS,
               - list_artifacts / get_artifact       Child WorkflowRunner Run           approval, receipt,
                                                     (same ledger as UI button)         undoable)
```

### Key Characteristics of Each Loop

- **Coordinator Loop (`assistant.py` + `assistant_chats.py`)**
  - Owns conversational state (`AssistantChats/<chat_id>/chat.json`) and projects linked `AgentRuns` records into the chat timeline without duplicating execution state.
  - Read-only by default (`MAX_STEPS = 8`). Interactive Polars queries (`query_table`, `run_analytics`, `run_python`) run locally and return `model_context.project_frame` previews capped at `MODEL_PREVIEW_ROWS = 40` (browser artifacts capped at `ARTIFACT_ROWS = 200`).
  - No separate intent classifier runs ahead of it; the coordinator decides via ordinary tool-calling whether to answer directly or hand off via `start_command` / `take_action`.

- **Deterministic Router (`agent/routing.py` + `agent/commands.py`)**
  - Resolves commands with **zero model calls** and persists exactly one normalized route (`workflow`, `agent`, `clarification`, or `unsupported`) before launching the run thread.
  - Precedence: (1) `source == "loop"` -> `AgentLoop`; (2) explicit registered outcomes -> `WorkflowRunner`; (3) one of 15 registered `GOAL_TEMPLATES` (mapped from 17 slash commands in `commands.py`) -> `WorkflowRunner`; (4) lifecycle-wide completion -> `WorkflowRunner`; (5) free-form text -> `AgentLoop`.

- **Steering `AgentLoop` (`agent/agent_loop.py` + `agent/loop_tools.py`)**
  - A durable, budgeted scheduler (`conversation.json` saved after every turn; bounded at `MAX_CONVERSATION_CHARS = 60_000` by trimming older tool bodies while preserving assistant reasoning).
  - Never mutates the workspace directly. Every workflow outcome runs as a child `WorkflowRunner` command run, and every granular mutation runs through `ActionExecution` (`edit_document_text` as a top-level tool; the remaining 51 offered actions—out of 59 registered, with 7 unoffered—discovered lazily via `describe_action` + `run_action` to keep per-turn schema overhead low).
  - **Enforced loop guards (in code, not prompt):**
    - *Prerequisites cannot be skipped*: `run_outcomes` materializes through the workflow registry.
    - *Targeted runs stay narrow*: naming target refs enables `narrow_upstream`, reusing stale/unrelated upstream as `left_as_is` unless `include_upstream` is explicitly requested.
    - *Destructive guards*: `force` over `workspace:current`, whole-matrix `planning.rcm_revised` with no `rcm:` ref, and removing more than 3 items require explicit auditor confirmation.
    - *Single second chance*: `rerun_units` allows at most one guided retry per failed unit.
    - *Sign-off prohibition*: the loop can read the review queue (`inspect_audit_artifacts` area `review`), but no tool can sign off an artifact.

---

## 4. Workflow Runtime & Unit Execution Pipeline

`WorkflowRunner` (`agent/runtime/workflow_runner.py`) is domain-neutral. It receives a capability registry and execution bindings by composition, materializes a DAG plan (`agent/workflow.py:materialize`), and executes units through `UnitPipeline` (`agent/runtime/unit_pipeline.py`).

### The 12-Step Unit Lifecycle

```text
  Stage Scheduled (readiness != satisfied OR declared invalidate_on producer scheduled)
         |
         v
  Expand Semantic UnitSpecs (e.g., test_generation:RCM-1A2B3C)
  Barrier: all_settled_then_validate (serial) OR all_settled_parallel (fan-out)
         |
         +---[Deterministic Binding]-------------------------------------+
         |   (no model call; local Polars / rollup / report / export)    |
         |                                                               |
         +---[Pipeline Binding (Model-Backed)]                           |
             |                                                           |
             v                                                           |
       1. ContextResolver builds bounded ContextBundle from Preset       |
       2. Persist content-free Context Manifest (before any LLM call)    |
       3. ModelGateway invokes llm.py (or llm_replay.py); retry 1x on    |
          unusable/empty completion                                      |
       4. Worker validates response against strict schema/domain rules   |
          `-- On validation error: bounded repair (up to MAX_REPAIR=2)   |
       5. Persist Proposal Sidecar on disk                               |
       6. Permission / Approval Gate (if required by mode or conflict)   |
       7. Executor commits atomically via CAS (workspace_transactions)   |
       8. Stamp Provenance (artifact_provenance.py) + write Receipt <----+
       9. Emit SSE Run Events + update Telemetry (telemetry.db)
      10. Re-evaluate Stage Readiness & Fold Unit Statuses
```

### Durability, Invalidation & Boundaries

- **Explicit invalidation (`BASIS_PRODUCERS`)**: `depends_on` orders and blocks; it never triggers rework on its own. Under `reuse_existing`, a satisfied capability reruns only if its own readiness returns `stale` (via `artifact_currency` comparing stamped `derived_from` parent hashes) or if a producer of a key in its `invalidate_on` is scheduled in the same run. Sources (`sources`, `tables`, `evidence`) map to no producer, so importing a new file never silently overwrites planning work.
- **RunRuntime (`agent/runtime/run_runtime.py`)**: Provides crash recovery, checkpoints, budgets (calls, tokens, turns, deadlines), pause/cancel/resume, queued steering commands, approval interactions, and SSE replay.
- **Architectural boundary tests (`tests/test_agent_final_boundaries.py`)**:
  - `workflows/*.py` import only graph primitives.
  - `capabilities/*.py` never schedule, call models, or persist.
  - `workers/*.py` never import `Workspace`, transactions, or run stores.
  - `executors/*.py` never import workers or `ModelGateway`.
  - `agent/runtime/` imports zero audit-domain modules.
  - `agent/runtime/model_gateway.py` is the **single** `llm.chat` call site in `app/agent/`.
- **Protocol Runner (`agent/intake_runner.py`)**: `IntakeRunner` is the sole retained protocol runner, managing staged mixed file-folder intake (classifying spreadsheets vs. documents and applying batches into the workspace). `ActionRunner` has been retired.

---

## 5. Context Boundary & Privacy Model

Every model-backed capability declares a named preset in `agent/context/presets.py` (**32 registered presets**). `ContextResolver` (`agent/context/resolver.py`) enforces `ContextPrivacy` (`agent/context/model.py`), where every `allow_*` permission defaults to **deny**:

```text
                         WORKSPACE DATA ON DISK
                                   |
        +--------------------------+--------------------------+
        |                                                     |
        v                                                     v
  [Worker Capabilities: 32 Presets]                 [Interactive Scratch Compute]
  ContextResolver + ContextPrivacy                  assistant.py / ReadToolSession
        |                                                     |
        |-- allow_table_rows: ALWAYS DENIED                   |-- Runs locally in Polars
        |   (rejected structurally at spec,                   |   or sandbox_child.py
        |    selection, and bundle layers)                    |-- Returns bounded preview:
        |                                                     |   MODEL_PREVIEW_ROWS = 40
        |-- 4 Narrow Row Doors (1 preset each, capped):       |   (reports truncated=true)
        |   1. allow_small_table_rows      (planning.rcm)     `-- Durable handoff_notes
        |   2. allow_analysis_exception_rows (analysis.summary)   strip raw rows arrays
        |   3. allow_datatest_exception_rows (reporting.finding_draft)
        |   4. allow_reference_table_rows  (analysis.reading; <= cap & <= 10% largest table)
        |
        |-- 1 Key-Only Door:
        |   * allow_datatest_exception_keys (reporting.finding_consolidation)
        |     entity_key values + local overlap counts only; no full rows
        |
        |-- Derived Channels:
        |   * allow_value_domains (under table metadata; bounded by row count,
        |     repetition, and max label length so free text never leaks)
        |   * allow_analysis_aggregates (analysis.summary; small groups masked
        |     with groups_withheld)
        |
        `-- Content-Free Manifest persisted BEFORE provider call
            (records sources, hashes, budgets, selections, omissions, truncations)
```

---

## 6. Defined Workflows & Capabilities

The backend defines **5 declared workflow graphs**. `documents_workflow_v1` (11 of 14 capabilities) and `analysis_workflow_v1` (8 of 9 capabilities) are declared once and composed into the master `audit_workflow_v3` graph.

| Workflow ID | Capabilities | Purpose |
|---|---:|---|
| `audit_workflow_v3` | **37** | Full end-to-end audit lifecycle (sources -> documents -> EDA -> planning -> tests -> fieldwork -> roll-up -> findings -> working papers -> report -> verify). |
| `documents_workflow_v1` | **15** | Standalone document pipeline (11 audit-composed stages + auditor `documents.analysis_reviewed` + on-request `documents.requirements_registered`, `documents.requirements_mapped` & `documents.checklist_scoped`). |
| `analysis_workflow_v1` | **9** | Standalone EDA pipeline (8 audit-composed stages + `analysis.inputs_ready` alignment validation). |
| `doc_tests_workflow_v2` | **3** | Standalone Document Test execution (`definitions_ready` -> `executed` -> auditor `dispositioned`). |
| `skills_workflow_v1` | **1** | Auditor-authored skill execution (`skills.ran` in `single`, `script`, or `over_notes` mode). |

### Master Audit Lifecycle (`audit_workflow_v3` — 37 Capabilities)

```text
                              sources.imported (auditor-owned)
                                     |
        +----------------------------+----------------------------+
        |                            |                            |
        v                            |                            v
  [DOCUMENT PIPELINE (11)]           |                     [EDA PIPELINE (8)]
  documents.text_ready               |                     data.relationships_inferred
    -> pages_transcribed             |                       |--> data.join_utility_ready
         |--> outline_ready ------+  |                       |      -> data.joins_ready
         |--> categorized         |  |                       |           -> analysis.register_ready
                |                 |  |                       |                -> analysis.definitions_ready
       +--------+--------+        |  |                       |                     |
       v                 v        |  |                       `--> analysis.profiled|
   [Evidence]         [Prose]     |  |                                     |       |
   segmented          analysis_   |  |                                     v       v
     -> types_         chunks <---+  |                                analysis.executed
        classified     -> groups_    |                                     |
     -> evidence_read     merged     |                                     v
     -> schemas_       -> analysis_  |                                analysis.summarized
        stamped           generated  |                                (EDA memos -> APM splice)
           |                 |       |
           |                 v       v
           |           planning.context_ready
           |                 |
           |                 v
           |           planning.apm_ready   <---- (standalone: planning.apm_revised)
           |             |          |
           +-------------+---+      |
                             v      |
                       planning.cycle_ready  (steps + rules in induced schema vocabulary)
                             |      |
                             v      v
                       planning.rcm_ready   <---- (standalone: planning.rcm_revised)
                         |       |          <---- (on-request: planning.change_assessed)
                         |       |
                         |       v
                         |  tests.cycle_ruleset_approved  (auditor gate in permission mode;
                         |       |                         partial edge into tests.specified)
                         v       v
                       tests.specified  (Data Tests + Document Q&A/Population + Cycle Vouching)
                             |
                             v
                       tests.promoted_from_analysis
                             |
                             v
                       fieldwork.executed  (deterministic Polars/vouching + model Q&A)
                             |
                             v
                       results.rolled_up   (RCM rows + register answers + design/control gaps)
                      /      |          \
                     v       v           v
      findings.consolidated  working_    |
         (partial edge)      papers.     |
               |             generated   |
               v                |        |
      findings.drafted ---------+--------+----> report.working_draft (+ planning.apm_ready)
                                |                      |
                                +----------+-----------+
                                           v
                                     audit.verified
```

---

### 6.1 Document Analysis Pipeline (`documents_workflow_v1`)

Annual Plan and Audit use the same document workflow. In an `audit_plan` workspace the Documents tab and assistant request only `documents.analysis_generated` and its prerequisites. This produces section notes and cited readings. The run reports any transaction evidence skipped after categorization. In an `audit` workspace the command also requests the evidence branch. `agent.capabilities.available_outcomes` limits which goals the assistant can offer and the router can start. Risk revisions remain a separate Plan request.

After extraction, optional vision transcription, and opening-page categorization, documents split deterministically into a **Prose branch** (policies, SOPs, regulations, minutes) and an **Evidence branch** (vouchers, invoices, statements, confirmations):

```text
  PDF / DOCX / Text Input
         |
         v
  documents.text_ready        PyMuPDF4LLM (PDF Markdown/layout/picture_share) + MarkItDown (DOCX)
         |                    Preserves raw plain-text hash for stability
         v
  documents.pages_transcribed Configured vision model OCR for textless scans & prose visual-layout
         |                    pages (picture_share >= 0.25) under per-run vision budget;
         |                    transcripts stored once at intake (auditor_confirmed: false)
         +------------------------------------------+
         |                                          |
         v                                          v
  documents.outline_ready                     documents.categorized (page-1 role)
  (0 LLM calls: headings, spans,                    |
   embedded-doc restarts)             +-------------+-------------+
         |                            |                           |
         v                            v                           v
  [PROSE BRANCH]                                            [EVIDENCE BRANCH]
  documents.analysis_chunks_ready                           documents.segmented
  - Section-packed units (by unit_text_sha)                 - Splits multi-voucher PDF packs
  - Durable typed section notes                               (deterministic + 1-call fallback)
    (requirements, roles, terms, exceptions,                - Creates child sub-documents
     cross_references, governance)                                |
  - Global per-unit citation IDs                                  v
         |                                                  documents.types_classified
         +---> Hybrid Search Index                          - Closed global evidence catalog
         |     (BM25 + offline bge-small-en-v1.5                  |
         |      via fastembed + RRF over spans & notes)           v
         |                                                  documents.evidence_read
         +---> On-Request Register Capabilities             - Whole-document structured reading
         |     * documents.requirements_registered            against accumulating type master
         |       (native checklist from notes; 0 LLM)       - Field-level citations & coverage
         |     * documents.requirements_mapped                    |
         |       (per-requirement regulatory gap                  v
         |        verdicts against target policies)         documents.schemas_stamped
         |     * documents.checklist_scoped
         |       (per-instance review scope column on the
         |        register, batches of 20 requirements)
         |                                                  - Freezes one schema per doc type
         v                                                  - Guards single-doc/cross-type spikes
  documents.analysis_groups_merged (Level-1 outline merge)    in held_fields for auditor review
         |
         v
  documents.analysis_generated (Level-2 final merge)
  - Excerpts stripped from merge prompts, re-attached at commit
  - Contiguous fixed budget + lineage-derived coverage + concise planning abstract
  - Optional auditor sign-off: documents.analysis_reviewed
```

---

### 6.2 Exploratory Data Analysis (`analysis_workflow_v1`)

EDA separates deterministic measurement from model judgment so the model spends its budget interpreting data character and exceptions rather than rediscovering counts:

```text
  Imported Tables (CSV / TSV / Excel -> Polars)
         |
         v
  data.relationships_inferred      Local key/cardinality/overlap diagnosis (joins.py, data_map.py)
         |
         +-----------------------------+------------------------------+
         |                             |                              |
         v                             v                              v
  [Optional Durable Joins]       analysis.profiled              analysis.register_ready
  data.join_utility_ready        (0 LLM calls;                  (1 reading turn over digests
    -> data.joins_ready           analytics_profile.py)          + reference tables <= 10% pop;
         |                        Breakdowns, value bands,       floor is deterministic probes
         |                        step durations, role matrix,   so reading turn is non-fatal)
         |                        chain recon, authority grid         |
         |                             |                              v
         |                             |                        analysis.definitions_ready
         |                             |                        (batched Polars/analytics specs
         |                             |                         for authored assertions)
         |                             |                              |
         |                             +--------------+---------------+
         |                                            |
         |                                            v
         |                                     (analysis.inputs_ready — standalone graph)
         |                                            |
         |                                            v
         |                                     analysis.executed
         |                                     Local Polars execution; bounded results +
         |                                     exception rows + summary aggregates
         |                                     stored in Analyses/.results/<id>.json
         |                                            |
         |                                            v
         |                                     analysis.summarized
         |                                     Multi-scope EDA memo (Files/Analysis/<id>.md)
         |                                     using allow_analysis_aggregates +
         |                                     allow_analysis_exception_rows;
         `-----------------------------------> Spliced into APM "Data analytics performed"
                                               (apm_analytics.py)
```

---

### 6.3 Planning: Context, APM, Cycle Design & RCM

Planning builds the engagement's control framework in staged, hash-guarded artifacts:

```text
  Sources + Generated Doc Analyses + (optional) EDA Memos
         |
         v
  planning.context_ready     Structured planning scope, entity, period, risk themes
         |
         v
  planning.apm_ready         Audit Planning Memorandum (Markdown, spliced EDA section)
         |                   (Targeted revisions via planning.apm_revised)
         +-----------------------------------------+
         |                                         |
         v                                         |
  planning.cycle_ready                             |
  (+ sources, types_classified, schemas_stamped)   |
  - Single model turn designs transaction cycle    |
    steps, document roles, AND field-level         |
    linking/comparison rules in induced schema     |
    vocabulary -> proposes cycle ruleset           |
         |                                         |
         v                                         v
  planning.rcm_ready  (+ categorized, types_classified)
  - 3-call staged generation per matrix:
      Call 1: Risks (against cycle step vocabulary & APM themes)
      Call 2: Controls (grounded in policy/SOP text; citation resolver)
      Call 3: Control attributes (assertion, type, evidence_kind)
  - Supports multiple matrices (rcm.default + native rcm.<MTX-id>),
    each with its own cycle, rulesets, retirements, and table/doc scope
  - Targeted revisions: planning.rcm_revised (row/matrix scoped)
  - Impact analysis on new inputs: planning.change_assessed
```

---

### 6.4 Test Generation, Promotion & Fieldwork

A test is a single durable record linked to a criterion (`rcm_id` or `criterion_ref`):

```text
  planning.rcm_ready + planning.cycle_ready
         |
         v
  tests.cycle_ruleset_approved
  - Permission mode: auditor gate (no unit expanded; partial edge lets non-cycle tests proceed)
  - Auto mode: approves proposed ruleset so cycle vouching becomes generatable
         |
         v
  tests.specified (1 unit per RCM row; single turn writes executable specs)
  - Data Tests: Polars step pipelines over imported tables/joins (data_tests.py)
  - Document Q&A / Population Tests: targeted doc questions OR typed record-population
    tests resolved dynamically per document type & schema field (document_population.py)
  - Cycle Vouching Tests: cross-document/table checks bound to approved cycle ruleset
  (Note: satisfied with nothing to do when declared criteria_sources excludes matrices)
         |
         v
  tests.promoted_from_analysis   Places eligible exploratory EDA procedures into Data Tests
         |
         v
  fieldwork.executed             Mixed-binding stage (also reachable standalone via
                                 doc_tests_workflow_v2 for Document Tests):
  - Data Tests ----------------> Deterministic local Polars execution (sandbox)
  - Cycle Vouching ------------> Deterministic field comparisons + model check where needed
  - Document Q&A / Population -> Deterministic checks + fieldwork.document_qa worker
                                 (reads structured readings first; falls back to pages;
                                  states full vs. sample coverage)
```

---

### 6.5 Roll-Up, Consolidation, Findings, Working Papers & Report

Results flow through a unified criteria spine supporting **controls audits (RCM)**, **checklists (Requirement Registers)**, and **regulatory gap assessments**:

```text
  fieldwork.executed  +  Requirement Register Answers / Gap Verdicts  +  No-Control Rows
         |
         v
  results.rolled_up (deterministic; criteria.py + rcm_execution.py + control_gaps.py)
  - Collapses intra-row duplicate data tests (data_test_redundancy.py)
  - Evaluates each criterion to shared state: met | partly_met | not_met | n/a | no_conclusion
  - Raises Observations from:
      1. Data/Document/Cycle test exceptions
      2. Checklist answers (not met / partly met -> answer:<reg>/<item>/<col>)
      3. Standing gap-assessment verdicts (classification: design_gap)
      4. "No control identified" RCM rows (classification: control_gap, folding row tests)
         |
         +------------------------------+-------------------------------+
         |                              |                               |
         v                              v                               |
  findings.consolidated         working_papers.generated                |
  (pre-drafting, key-only door;  (deterministic per-row WPs)            |
   auto accepts same-condition          |                               |
   groups; shared-cause groups          |                               |
   wait for auditor; partial edge)      |                               |
         |                              |                               |
         v                              |                               |
  findings.drafted                      |                               |
  - One draft per lead/uncovered obs    |                               |
  - Typed spine + free-Markdown         |                               |
    narrative validated against the     |                               |
    workspace's finding.md template     |                               |
  - Uses allow_datatest_exception_rows  |                               |
  - Enforces prose naming (no raw file  |                               |
    extensions, honest design vs op)    |                               |
         |                              |                               |
         +------------------------------+-------------------------------+
                                        |
                                        v
                              report.working_draft (+ planning.apm_ready)
                              - Executive opening, scope/limitations, criteria coverage
                                (tested controls, no-control gaps, answered requirements,
                                 design-only assessments), findings copied verbatim, conclusion
                                        |
                                        v
                              audit.verified (deterministic completeness & support checks)
```

---

### 6.6 Skills Execution & Authoring (`skills_workflow_v1`)

Auditor-defined skills (`skills.py`, `skill_schema.py`) extend the platform without developer code while keeping identical context boundaries, manifests, receipts, and replay:

```text
  Skill Folder: Skills/<name>/  (workspace scope shadows reusable scope)
  |- SKILL.md       (front matter: inputs, mode, note_fields, output_kind + instructions)
  |- schema.json    (JSON Schema subset validated by skill_schema.py)
  |- script.py      (for script mode)
  |- example.json   (optional accepted trial output)
  `- .versions/     (immutable content-hash snapshot on every save)

  Execution (skills_workflow_v1 -> capability: skills.ran):
  |-- mode: single     -> 1 bounded model turn over declared inputs (tracks page coverage)
  |-- mode: script     -> Local sandboxed Polars over tables['<name>'] (capped at 10,000 rows)
  `-- mode: over_notes -> 1 unit per document over selected section-note fields (80k budget,
                          resolved page/passage citations; never reads raw pages)
             |
             v
  Output filed as Native Free File (Files/Working files/*.json) with coverage & provenance

  Agent-Assisted Authoring (S6):
  Agent calls draft_skill (workspace-only draft; refuses overwriting accepted skills)
    -> Agent trials on sample via skills.ran
    -> Human reviews/edits on Files page & accepts (6th sign-off act; optionally saves example.json)
```

---

## 7. Working Folder, File Graph, Criteria & Sign-Off

The engagement model sits on four coordinated abstractions:

```text
+-----------------------------------------------------------------------------+
| 1. Working Folder (artifact_kinds.py, engagement_files.py, free_files.py)   |
|    26 declared artifact kinds | 4 file modes:                               |
|    * native    : row in workspace.sqlite `files` + real file under Files/   |
|                  (free files, EDA memos, requirement registers, extra RCMs) |
|    * projected : legacy/record stores exposed as files (rcm.default, apm)   |
|    * member    : sub-artifacts inside a file (cycle ruleset, consolidation) |
|    * internal  : machinery not exposed as files (schemas, templates, packs) |
|                                                                             |
|    7 Top-Level Folders (GET /files/tree):                                   |
|    Inputs | Planning | Analysis | Fieldwork | Reporting | Files* | Skills   |
|    (*User-owned subfolders under Files/: create, rename, move, upload;      |
|      moves stay outside material hash so sign-off & downstream never stale) |
+-------------------------------------+---------------------------------------+
                                      |
                                      v
+-----------------------------------------------------------------------------+
| 2. File Graph vs. Capability Graph (file_types.py, agent/file_graph.py)     |
|    * 23 FileTypes declare content `needs`, `provides` roles (`criteria`,    |
|      `procedure`), and `produced_by` / `revised_by` capabilities.           |
|    * "Make file X current" (POST /engagement/current or loop `files` arg):  |
|      resolves writers via file_graph.py; leaves unstamped (imported/manual) |
|      files untouched while refreshing stamped derived artifacts.            |
+-------------------------------------+---------------------------------------+
                                      |
                                      v
+-----------------------------------------------------------------------------+
| 3. Unified Criteria Abstraction (criteria.py)                               |
|    Providers: RCM matrices (`rcm:<id>`) & Requirement Registers             |
|    (`requirement:<reg>/<item>` — checklists & regulatory gap assessments).  |
|    `criteria_sources` on manifest declares which criteria files feed        |
|    roll-up, findings, and the report (allowing checklist-only or gap-only   |
|    engagements with zero RCM stages scheduled).                             |
+-------------------------------------+---------------------------------------+
                                      |
                                      v
+-----------------------------------------------------------------------------+
| 4. Provenance, Currency & Unified Sign-Off                                  |
|    * Provenance (artifact_provenance.py): stamped on every executor commit  |
|      and deterministic computation (`acting` context var: run unit or user).|
|    * Currency (artifact_currency.py): current | stale | unstamped |         |
|      unverifiable by comparing stamped `derived_from` hashes (LIVE_REFS     |
|      like APM never stale downstream automatically).                        |
|    * Sign-Off (sign_off.py, GET /sign-off/queue -> /review):                |
|      6 distinct acts read in one shape (`open`, `signed`, `changed_since`,  |
|      `unverified`, `not_applicable`), each hashing content at approval:     |
|      1. rcm -> reviewed              4. document_analysis -> reviewed       |
|      2. finding -> confirmed         5. file -> signed_off                  |
|      3. cycle_ruleset -> approved    6. skill -> accepted                   |
+-----------------------------------------------------------------------------+
```

---

## 8. Storage, Security & Platform Infrastructure

### On-Disk Persistence Topology

```text
<DATA_ROOT>/
|- workbench.db                          (db.py / WORKBENCH_DB: accounts, sessions, uid -> workspace registry)
`- Users/<owner>/Workspaces/<dir>/       (registry.py is the sole path-joining authority)
   |- workspace.sqlite                   (workspace_manifest.py, DELETE journal mode:
   |                                      identity, optimistic revision, settings, criteria_sources,
   |                                      file_folders, tables, joins, native `files` table; outside the
   |                                      manifest, `derived_state` + `derived_generation`: the stored
   |                                      readiness sweep (stage_status.py) and the index card's phase
   |                                      states (engagement_progress.py), checked against the status
   |                                      generation every writer advances; and projection_cache.py's
   |                                      entries, checked against the workspace signature)
   |- telemetry.db                       (telemetry_db.py: llm_calls, debug_events, run_events, AI activity)
   |- Data/                              (imported CSV/TSV/Excel tables)
   |- Documents/                         (raw files + .extracted/, .outline/, .segments/, .analysis/sections/)
   |- Planning/                          (APM, cycle, rulesets, RCM row JSONs)
   |- Analysis/ & Analyses/.results/     (saved analyses, bounded aggregates, exception sidecars)
   |- Fieldwork/                         (Data Tests, Document Tests, runs, working papers)
   |- Reporting/                         (observations, consolidations, findings, report draft)
   |- Files/                             (real human-readable native files:
   |   |- Working files/*.md              agent/user Markdown working files
   |   |- Working files/*.json            JSON uploads and generated results with provenance
   |   |- Analysis/*.md                   multi-scope EDA memos
   |   `- <user subfolders>/              auditor-created folders)
   |- Skills/<name>/                     (workspace skills + .versions/)
   |- AgentRuns/<run_id>/                (run.json, conversation.json, contexts/*.json, proposals/, receipts/)
   |- AssistantChats/<chat_id>/chat.json (durable chat transcripts + local Q&A artifacts)
   `- Checkpoints/                       (snapshots capturing workspace.sqlite state + artifacts)
```

### Security, Sandbox & Provider Transport

- **Multi-user isolation (`auth.py`, `accounts.py`, `registry.py`)**: Admin-provisioned scrypt accounts and request-scoped `Principal` middleware enforce workspace ownership boundaries; `registry.py` is the only module permitted to join paths under the data root.
- **Guarded Python/Polars Sandbox (`sandbox.py`, `sandbox_child.py`)**: Model- and auditor-authored Polars code (for interactive `run_python`, Data Tests, EDA definitions, and `script` skills) runs in an isolated subprocess with no network access, no `.env` access, no workspace tree access, and a restricted AST/builtins allowlist.
- **LLM Transport & Deterministic Replay (`llm.py`, `llm_replay.py`)**: Stdlib OpenAI-compatible HTTP client supporting both `/chat/completions` and wire-level `/responses` translation (`LLM_TOOLS_API=responses`). Setting `LLM_REPLAY=on` serves recorded responses from `telemetry.db` without opening a network connection, enabling repeatable offline verification and debugging.
