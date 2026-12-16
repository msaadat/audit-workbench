# Audit Workbench

A local-first audit workbench spanning data analysis, engagement planning,
document evidence, fieldwork, findings, and report drafting. Structured data
is computed on your machine. Configured models receive bounded, unmasked result
previews and attached document context so local models can work with real
engagement values.

## Capabilities

- **Workspaces** — one per engagement. Each workspace is persistent and holds
  its source files, table/join definitions, planning artifacts, evidence,
  findings, report, and durable assistant runs.
- **Incremental audit-folder intake** — select a mixed local folder, compare it
  with prior imports, stage only new/changed files, review editable routing
  proposals, and import supported tables and documents idempotently. Changed
  tables and documents replace their prior content while retaining stable links.
- **RCM-central planning and fieldwork** — capture engagement context through
  an assistant interview, then generate and edit an Audit Planning Memorandum
  and Risk & Control Matrix. Structured planned tests, execution status,
  outcomes, limitations, observations, evidence requests, and working papers
  stay under their RCM row. Markdown templates and local methodology packs are
  configurable per workspace.
- **Data** — load multiple CSV/TSV/Excel files with inferred types and define
  named joins across them (left/inner/full/semi/anti).
- **Profile and Query** — automatic typed profiling plus interactive filters,
  group-by aggregations, split-by cross-tabs, sorting, server pagination,
  group-row drill-down, charts, and Excel exports.
- **Data Tests** — create durable exploratory or RCM-linked analytics,
  validation, and visible Polars definitions. Exploratory tests can be run but
  do not count as audit coverage or support formal findings. Runs preserve
  bounded result and exception artifacts,
  histories, hashes, table fingerprints, and semantic-validity checks. The
  analytics library includes 15 tests: Benford and last-two-digit analysis,
  duplicates, sequence gaps, reproducible sampling, period comparison, round
  numbers, outliers, threshold clustering, weekend postings, date-lag or
  backdating, stratification, completeness, negative/zero scan, and rare
  values. Results can be saved and exported.
- **Documents and evidence** — ingest PDF, TXT/Markdown, DOCX, and common image
  formats; preview extracted pages, explicitly confirm replacements, ask cited
  questions, and navigate immutable typed evidence anchors. AI-activity logs retain provider,
  model, page, source-hash, and artifact provenance without duplicating raw
  content into the ledger.
- **Annual Plan readings** — analyse policies, regulations, minutes and
  background material from Documents. The planning profile separates reported
  developments and forecasts from possible exposures and questions to pursue.
  Each implication links to the source. Refresh an earlier reading and choose
  **Compare** to review its replacement. Accepting a reading leaves risk
  assessments unchanged. Audit engagements retain their audit notes and
  transaction evidence workflow.
- **Document tests and working papers** — perform vouching/tracing, attribute
  testing, document/minutes review, and cited document Q&A. Comparisons remain
  explainable through exact, normalized, fuzzy-similarity, numeric-tolerance,
  and date-tolerance results. Seeded samples freeze key fields, per-item state
  is resumable, and linked RCM rows render evidence-based Markdown/HTML working
  papers covering all planned tests and execution artifacts.
- **Findings and reports** — disposition execution observations, promote a
  supported observation into an editable draft, or add a manual IIA-style
  finding with condition, criteria, cause,
  effect, recommendation, management response, and typed evidence. Generate an
  editable report from live planning-through-finding context, run advisory
  RCM-to-planned-test-to-execution-to-evidence traceability checks, copy
  Markdown/HTML, and reconcile regeneration side by side so auditor edits are
  never silently overwritten. Open material work produces a clearly labelled
  preliminary report rather than an unsupported final conclusion.
- **Natural-language assistant** — ask questions in plain English. A configured
  Groq, OpenRouter, Mistral, or local LM Studio model calls tools that discover
  schemas, run structured queries and analytics, or write visible, editable
  Polars. Tool results include compact, unmasked row previews with explicit
  truncation when a result exceeds the model-context limit.
- **Durable audit-assistant runs** — auto or permission-mode runs can build an
  RCM-centric plan, create and execute linked Data/Document Tests, roll up
  outcomes, pause for observation disposition, generate RCM working papers,
  and draft and quality-check the report. Mandatory output
  and completion stages remain deterministic even if model expansion fails.
  Runs support SSE replay, pause/resume/cancel, steering, editable approvals,
  restart recovery, and user-safe rerun reconciliation.

## Working in chat

Open **Chats** from Overview or the assistant panel to search titles and
messages. Pin a conversation to keep it at the top of the workspace list.
Switching chats preserves the draft and reading position in the current tab.
Reloading the page or signing out clears that temporary state. **Edit and
resend** copies an earlier request into the composer. Sending it adds a turn
and preserves the original.

Use **Context** to preview a document before attaching it. Select a page
reference in an answer to check the quoted passage. A reference marked
**Unverified** has no matching current source. Expand a tool call to inspect
its input preview, timing and result summary.

**Copy table** and **Export CSV** use the rows in the answer. A partial result
labels those actions as previews. **Recompute and export Excel** runs the
saved calculation on current workspace data, so the workbook can include
more rows and can differ from an earlier answer if the data changed.

## Model context

The workbench is optimized for a locally hosted model:

- Model tools receive schemas, aggregate statistics, and bounded unmasked row
  previews. Entire large populations are never inserted into one prompt.
- Documents attached to assistant questions and planning workflows are included
  automatically within a shared character budget. Citations remain tied to
  immutable source hashes and exact included text.
- No per-engagement consent switch or automatic PII masking is applied. Use
  cloud backends only with synthetic or otherwise appropriate data.
- Deterministic matching and quality checks run locally. Model interpretation
  is presented separately and never replaces stored comparison evidence or
  clears deterministic report-quality failures.

## Current status and roadmap

- See [`docs/architecture.md`](docs/architecture.md) for the consolidated
  backend architecture, [`docs/audit-workflow-graph.md`](docs/audit-workflow-graph.md)
  for stage-by-stage capability contracts, and [`docs/roadmap.md`](docs/roadmap.md)
  for planned capabilities and open architectural items. Legacy Audit Program
  data is retained for rollback and exposed through read-only compatibility APIs
  during the migration window; it is no longer an active planning or UI concept.
- The optional M6 stage covers a read-only traceability matrix, explainable
  risk/coverage heatmap, duplicate control/finding suggestions, reusable local
  procedure templates, and configured editorial/translation actions.

## Configuration

Configuration can live in a local `.env` file at the repository root. Copy
`.env.example` to `.env` and fill in the provider keys you use:

```dotenv
GROQ_API_KEY=your-key
OPENROUTER_API_KEY=your-key
MISTRAL_API_KEY=your-key
OPENCODE_API_KEY=your-key
CEREBRAS_API_KEY=your-key
```

The assistant is optional. Without a configured key, model-assisted actions
show a setup or deterministic-fallback state while local analysis, evidence,
findings, and editing continue to work. Provider/model choices are saved from
Assistant settings. OpenCode Zen defaults to `deepseek-v4-flash-free`, and
Cerebras defaults to `gpt-oss-120b`. LM Studio uses
`http://localhost:1234/v1` and defaults its dummy key to `lm-studio`; set
`LMSTUDIO_BASE_URL` to reach a self-hosted model server on another host (any
provider's endpoint can be overridden with `<PROVIDER>_BASE_URL`). Cloud
requests default to 60 seconds and local LM Studio requests to 300 seconds.
The Documents analysis view also exposes a separate vision profile. Known
models use the built-in capability catalog; custom models must explicitly
declare `vision`. Deployments may override that profile with
`AGENT_VISION_PROVIDER`, `AGENT_VISION_MODEL`, and
`AGENT_VISION_CAPABILITIES=vision`.
Real environment variables override `.env`. The LLM transport and dotenv
loader use only the Python standard library.

## Stack

- **Backend** — Python 3.12, FastAPI, Polars (the only data engine),
  XlsxWriter/fastexcel, pypdf, Pillow, pypdfium2, PyMuPDF4LLM + `pymupdf-layout`
  (structured PDF extraction), and MarkItDown (structured DOCX extraction). The
  structured extractors are installed by default but optional at runtime: set
  `DOCUMENT_EXTRACTOR=legacy`, or uninstall them, to keep `pypdf`/stdlib DOCX
  only.
- **Frontend** — Vue 3, TypeScript, Vite, PrimeVue 4, and Chart.js.
- **Storage** — local JSON artifacts plus workspace source/evidence files under
  `Workspaces/` by default; set `WORKBENCH_DATA` to override the root. SQLite
  holds the control plane (`workbench.db`) and each workspace's telemetry and
  event logs (`telemetry.db`).

## Licences

- **PyMuPDF / PyMuPDF4LLM (`pymupdf`, `pymupdf4llm`, `pymupdf-layout`)** are
  distributed under the **GNU AGPL-3.0** (accepted for internal use only in this
  deployment). They are optional at runtime: uninstalling them or setting
  `DOCUMENT_EXTRACTOR=legacy` falls back cleanly to `pypdf` (BSD) and
  `pypdfium2` (Apache-2.0 / BSD).
- **MarkItDown (`markitdown[docx]`)** is distributed under the **MIT** licence.

## Development

Install backend dependencies:

```bash
uv venv .venv
uv pip install -r backend/requirements-dev.txt
```

Run the API on port 8000:

```bash
uv run --no-project uvicorn app.main:app --app-dir backend --reload
```

Run the frontend dev server on port 5173 (it proxies `/api` to port 8000):

```bash
cd frontend
npm install
npm run dev
```

Run the acceptance gates:

```bash
# 232 backend tests as of 2026-07-14
uv run --no-project pytest

# TypeScript/Vue gate and production bundle
cd frontend
npm run build
```

## Production build

```bash
cd frontend
npm run build
```

The FastAPI app serves `frontend/dist` automatically when it exists. Run the
backend and open <http://127.0.0.1:8000>.
