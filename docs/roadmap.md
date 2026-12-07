# Audit Workbench — Roadmap & Unimplemented Scope

> Unimplemented framework scope, connectors, capability backlog, and open architectural questions, verified against the current backend as of December 2026.
> For the current implemented architecture, see [architecture.md](architecture.md).

---

## 1. Core Framework Follow-Ups (Unfinished Pieces from Steps 1–7)

The core file model, `criteria` interface, skills (`single`, `script`, `over_notes`, agent drafting), requirement registers (checklists & gap assessments), multiple matrices, unified sign-off queue, and user folders under `Files/` are built. The following items remain open across those layers:

### 1.1 File Graph, UI & Agent Ergonomics
- **"Make current" UI action**: `/engagement/current` and the loop's `files` argument exist, but there is no "Make current" button in the UI yet (engagement record rows still request raw outcomes).
- **Home card phases from the file graph**: `engagement_progress` on the home card does not yet derive its phases from the file graph (`file_types.py`).
- **Resolve graph/produces mismatches**: `file_types.GRAPH_MISFITS` (3 edges: run-durable assertion register, partial ruleset-approval gate, and one ordering-only edge) and `file_types.PRODUCES_MISMATCHES` (15 coarse `Capability.produces` declarations) are recorded by tests but not yet resolved.
- **Scoped memorandum analytics**: The memorandum itself still splices every EDA memo; only drafting a scoped RCM matrix narrows the memos read.
- **Agent folder filing**: The agent currently writes working files only into the default `Files/Working files/` folder; creating folders and filing/moving files into user subfolders remain UI-only actions.
- **Idle stage skipping outside declared criteria**: On undeclared engagements without a matrix, or stages elsewhere with nothing to do, some stages still run and report nothing to do rather than being omitted up front.

### 1.2 Criteria Generalization — Remaining RCM-Shaped Areas
Although findings, observations, roll-up, consolidation, and the report read through `criteria.py`, several subsystems remain RCM-shaped:
- **Test specification & fieldwork over non-matrix criteria**: `tests.specified` and `fieldwork.executed` currently accept `rcm:` refs only. In register-only engagements, tests must still be authored and run manually one at a time (`create_data_test` / `run_data_test`).
- **Duplicate-test grouping**: `data_test_redundancy.py` groups duplicates per RCM row rather than per generic criterion.
- **Coverage & completion tracking**: Coverage and completion gaps are still framed per RCM row.
- **Report matrix table & risk distribution**: The report's `rcm` summary table and risk-distribution check remain matrix-specific.
- **Working papers**: Generated one per RCM row rather than generalized across criteria types.
- **Finding-drafting context**: Still projects RCM-row-shaped fields as its primary template for control tests.

### 1.3 Starter File Sets, Multi-Report & Custom Kinds
- **Starter file sets at engagement creation**: Pre-packaged engagement templates replacing ad-hoc criteria selection on the Registers page:
  - *Controls audit* (memorandum, cycle, RCM, tests, findings, report)
  - *Checklist audit* (branch visit / regulatory inspection: requirement register, answers, findings, report)
  - *Compliance gap assessment* (regulation, policies, coverage register, findings, report)
  - *Data-analytics review* (tables, analyses, EDA memo)
  - *Investigation* (evidence log, timeline, memo)
- **Multiple reports per engagement**: Supporting distinct report files within one engagement (for example, individual branch letters alongside a consolidated report).
- **Auditor-declared artifact kinds**: Artifact kinds remain declared in code (`artifact_kinds.py`) until the `criteria` interface has proven itself across three or more distinct providers.

### 1.4 Skills Follow-Ups
- **Regression checking against `example.json`**: Accepting a skill can save a trial output as `example.json`, but nothing automatically validates or re-runs subsequent skill versions against that example yet.
- **Fair multi-document budget allocation (`single` mode)**: When multiple documents are passed to a `single` skill, the first document can exhaust the full prompt budget and withhold subsequent documents (whereas `over_notes` avoids this by running one unit per document).
- **Multi-user skill publishing & admin review**: Sharing reusable skills beyond a single auditor in multi-user mode requires an admin review/publish workflow (not yet built).
- **`agentic` skill mode**: A multi-turn tool-loop execution mode for skills — deferred until provider tool-loop reliability warrants it.

### 1.5 Knowledge Packs, Worker Quality & Document Ceilings
- **Populate the knowledge-pack slot**: The `methodology` / `knowledge_pack` context source exists in the architecture but is currently empty. Adding firm methodology, industry risk libraries, and cycle guidance requires no new framework machinery.
- **Deterministic worker quality fixes** (carried from `tool-loop-evaluation.md`, R1–R4):
  - Criteria citation resolver fixes (handling paragraph-level `[cN]` markers cleanly).
  - Per-test validation and partial repair in `tests.generate` (freezing valid tests rather than rewriting the whole batch; moving commit-time limits into the validator).
  - Context improvements for `tests.generate` (compact column-to-table & table-grain index; excluding schemaless evidence types cleanly).
  - Tighter enum/schema constraints on closed vocabularies in provider response contracts.
  - *Deferred trigger (R5)*: A bounded check-before-submit tool loop (`describe_table`, `dry_run_step`, `check_test`) for `tests.generate` only if future models exhibit non-trivial failure rates after R2–R4.
- **Single-voucher windowed reading**: Very long single-voucher line-item invoices that exceed `EVIDENCE_READ_CHARACTERS` / `EVIDENCE_READ_VISUAL_MEDIA` cannot yet be windowed across multiple reads.
- **Steering loop polish**: Eliminating empty `run_python` "noop" turns used as scratchpad thinking, and validating longer autonomous chains across multiple provider models.

---

## 2. Connectors & File I/O

```text
  External Systems                         Audit Workbench Workspace
  +-------------------------+              +-------------------------+
  | ERP (SAP/Oracle/Dynamics| -- Read ---> | Inputs/ (tables & docs) |  (declared source type,
  | SharePoint / OneDrive   |  Connector   | Manifest tracks origin  |   backend network only)
  | GRC Repositories        |              +-------------------------+
  +-------------------------+
                                           +-------------------------+
  +-------------------------+              | Approval Batch Gate     |
  | Ticketing / Issue Track | <-- Write -- | + Outbound Privacy      |  (explicit external
  | Client PBC Email        |  Connector   |   Policy                |   side-effect policy)
  +-------------------------+              +-------------------------+
```

- **Read connectors**: Pull ERP extracts (SAP, Oracle, Dynamics), SharePoint/OneDrive folders, and GRC data directly into the engagement working folder as imported tables or documents under declared source permissions. Network access stays in the backend process, never in the sandbox.
- **Write connectors**: External side effects (posting to ticketing systems, emailing PBC request lists to clients) routed through the approval-batch machinery under an explicit outbound data-privacy policy (distinct from the LLM context boundary).
- **Backend Word (`.docx`) writer**: Word files are read via MarkItDown, but `.docx` export currently exists only in the browser (`frontend/src/ui/documentDocx.ts`). Agent-produced Word deliverables require a backend `.docx` writer.
- **Local audio/video transcription**: Local transcription pipeline converting walkthrough/interview recordings into `transcript` files (raw recordings are never sent directly to a model).

---

## 3. Product Capability Backlog

Independent engagement capabilities grouped by audit phase (most become straightforward skills or file-graph extensions on top of the current framework):

### Before Fieldwork
- **PBC request management**: Draft client request lists from planned procedures (report name, period, required fields), track receipt status, match incoming intake files against open requests, and flag gaps (wrong period, missing columns).
- **Client upload portal**: Restricted upload link allowing clients to submit evidence directly against open PBC requests.
- **IPE & completeness checks**: Reconcile imported extracts to control totals (ledger balances, row counts, period boundaries) prior to testing.
- **Prior-year rollforward**: Seed a new engagement from last year's workspace, highlight policy/data/control changes, and compare results year over year.

### Understanding the Process
- **Walkthrough & interview ingestion**: Convert transcripts (or locally transcribed recordings) into walkthrough memos, process narratives, and identified controls (`interview.md` template already exists).
- **Process mining**: Build on `data_map.py` (which already infers transaction chains, dated steps, and actors) to render process maps with variants, frequencies, and conformance checks against the cycle design.
- **Flowchart generation**: Generate process flowcharts from the cycle design and walkthrough narrative.

### Testing
- **Statistical sampling**: Deterministic attribute and monetary-unit sampling (MUS) with reproducible seeds, sample-size calculation, evaluation, and population extrapolation.
- **Local anomaly detection**: Unsupervised ML methods (isolation forests, clustering) running locally alongside rule-based Polars analytics.
- **Fraud scenario library**: Reusable packaged scenario tests (ghost vendors, split purchases, round-sum payments), naturally delivered as skills.
- **Photo & physical evidence**: Vision-backed asset verification and physical count evidence, especially for branch-visit checklists.
- **Continuous monitoring**: Scheduled re-execution of tests against new periodic extracts with alerting on newly surfaced exceptions.

### After the Report
- **Issue tracking & remediation**: Management action plans, owners, due dates, follow-up tracking, and retesting with remediation evidence flowing through the document pipeline.
- **Management responses**: Structured management responses attached to findings and carried into the final report.
- **Audit committee deck**: Automated `.pptx` executive presentation summarizing findings, ratings, coverage, and remediation status.

### Working as a Team
- **Multi-stage review & review notes**: Extending the unified single-act sign-off and `/review` queue into full preparer/reviewer sign-off chains, threaded review notes, and cleared states on every file.
- **Assignment & budget tracking**: Assigning tests and review tasks to staff with hours tracked against engagement budgets.
- **Portfolio view**: Aggregating risks, control gaps, and findings across engagements to inform risk-based annual audit planning.
- **Cross-engagement knowledge search**: Searching historical findings, tests, and RCMs across workspaces.

### Platform & AI Layer
- **General evaluation harness**: Generalize `backend/tests/eda_answer_key.py` so every capability has reference workspaces and repeatable scorecards for measuring prompt or model changes.
- **Per-stage model routing**: Route cheaper/faster models to high-volume chunk map calls and stronger models to planning/reductions, with cost and quality tracked per stage.
- **Local & offline model presets**: First-class configuration and testing for local OpenAI-compatible servers (Ollama, vLLM) for engagements with strict zero-egress requirements.
- **PII redaction**: Automated redaction pipeline before sensitive documents reach external model providers.
- **Evidence trace view**: One-click lineage navigation in the UI from a report sentence -> finding -> test/answer -> exception row -> source document page.
- **Proactive change agent**: Automatically trigger `planning.change_assessed` when new inputs arrive and propose targeted updates.
- **Multilingual documents**: Ingest and analyze evidence in any language while producing work products in the firm's reporting language.

### Suggested Top 5 Backlog Priorities
1. **Evaluation harness** — makes every subsequent prompt, workflow, or model change quantitatively measurable.
2. **PBC management with IPE checks** — anchors the start of every engagement and catches bad extracts early.
3. **Statistical sampling** — core practitioner expectation and 100% deterministic local compute.
4. **Multi-stage review & review notes** — builds on the shipped `/review` queue to make agent-drafted work fully defensible under audit standards.
5. **Process mining** — leverages the existing `data_map.py` chain inference and gives immediate visual insight into how the process actually runs.

---

## 4. Open Architectural Questions

Decisions deliberately deferred until real usage clarifies requirements:

1. **Findings spanning multiple criteria sources**: When an engagement holds an RCM and five branch checklists and the same control weakness appears at three branches, should a finding tie to one source's item or span items across multiple files? (Consolidation merges exceptions today; cross-source merging is open.)
2. **One report vs. several reports**: Whether an engagement can issue per-instance reports (e.g., a letter per branch) alongside one consolidated report, and whether those are separate report file kinds with distinct content needs.
3. **File-type contract versioning**: How to handle in-flight files when a kind's contract evolves (e.g., new required column or widened `criteria` interface). Likely direction: pin the contract version on each file and migrate on request, matching frozen document schemas.
4. **Governance of starter file sets & templates in multi-user mode**: Who can edit firm-wide starter sets or templates (any auditor vs. firm admin/owner), and what review flow governs changes.
5. **Offline fieldwork**: Whether branch visits without connectivity require an offline client or whether structured workbook/photo upload afterward suffices.
6. **Cross-firm skill sharing & skill composition**: Packaging/sharing skills across teams or firms, and whether one skill should be able to invoke or depend on another skill.
