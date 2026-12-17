# AGENTS.md

## 1. System Overview

**Purpose:** Audit Workbench is a local-first audit analysis and execution app.
The unit of work is a workspace per engagement. Auditors import CSV/TSV/Excel
data, create derived joins, query and aggregate with Polars, run canned audit
analytics, stage mixed file-folder intake, manage planning artifacts, execute
data and document tests, promote observations into findings, and draft reports.
Workspace state and generated artifacts live under `Workspaces/<id>/`.

**Tech stack:** Python 3.12, FastAPI, Polars only for tabular compute, and
XlsxWriter/fastexcel for Excel I/O. The frontend is Vue 3 + TypeScript + Vite +
PrimeVue 4. There is no Tailwind, pandas, or DuckDB in the core path.

**Context boundary:** Computation runs on the user's machine and row-level table
data stays there — not as a confidentiality measure, but because a model is the
wrong instrument for computing over rows and the context window is finite.
Polars answers "which invoices were paid twice" exactly, cheaply, and the same
way on every run; a model handed 997 rows answers it approximately, expensively,
and differently next time — and what would actually fit in the window is a
truncated sample that reads like a population. The default is therefore to
compute locally and send the result. `allow_table_rows` is denied everywhere and
the resolver rejects the `table_rows` representation structurally.

Four declared permissions admit rows where the individual row *is* the answer
rather than an input to one. Each is declared by exactly one preset and carries
its own cap:

1. `allow_small_table_rows` — a whole table, only below the adapter's row-count
   ceiling, for `planning.rcm`. A four-row delegation matrix's aggregates cannot
   say what its one exceptional row contains.
2. `allow_analysis_exception_rows` — the rows a saved analysis *flagged as
   exceptions*, capped per procedure, for the EDA-summary capability.
3. `allow_datatest_exception_rows` — the rows a durable Data Test flagged,
   capped by row count and serialized size (`FINDING_EXCEPTION_ROW_LIMIT`), for
   finding drafting. This is what lets a finding name the invoice that failed
   instead of only counting it.
4. `allow_reference_table_rows` — a whole *reference* table (at most
   `MAX_REFERENCE_TABLE_ROWS` rows and a tenth of the largest table in scope:
   a policy list, a limit matrix) for `analysis.reading`, so that a threshold
   living in a cell — a 4,000 daily meal cap, a 60-day deadline — can be
   tested against. Narrower than the first door on purpose: on a small
   engagement every population is under fifty rows, and only the relative
   rule keeps forty claims out of it.

They are separate permissions so that widening one never silently widens
another, and each projection reports what it left out — `rows_withheld`,
`rows_supplied` beside `exception_count` — so a truncated set is never drafted
as a complete population. That reporting, not the cap alone, is the property
worth having: a bounded sample presented as the whole is worse than no sample.

Beside the four row-level doors sits one key-level door,
`allow_datatest_exception_keys`, for the one capability that must compare
exceptions against each other: `findings.consolidated`, which runs before any
finding is drafted so that a group is written once. It admits the values of a
run's `entity_key` column and nothing else, capped per observation
(`CONSOLIDATION_KEY_LIMIT`, reporting `ids_withheld`); the overlaps between
observations are computed locally and supplied as counts and shared ids. A pass
that sees every exception at once must not see rows, only keys, which is why it
is not a reuse of the finding-draft door.

A fourth channel is row-*derived* rather than row-level and rides under
`allow_table_metadata`: a column's complete value set, supplied so a generated
predicate names a real value instead of guessing one. Three bounds decide when a
value set is a domain rather than the rows restated — `MIN_CATEGORY_ROWS`,
`MIN_CATEGORY_REPETITION`, and `MAX_CATEGORY_LABEL_CHARACTERS`, the last added
after free text written from a few templates was found to repeat often enough to
pass the first two. See `docs/audit-workflow-graph.md`.

A fifth is a procedure's *result* rather than its input, under its own
`allow_analysis_aggregates`, granted to the EDA memo alone: the summary frame a
saved analysis computed (a breakdown, a duration profile, a role matrix),
capped at `MAX_AGGREGATE_ROWS`. A group built from fewer than
`MIN_AGGREGATE_GROUP_ROWS` rows states those rows' figures, so it keeps its
label and count and loses its figures, reported as `groups_withheld`; a result
with no count column is an aggregate only when it is that much smaller than its
population. It is stored in the result's evidence sidecar under the same
`result_sha1`, so it goes stale exactly when the conclusion does.

The choke points are the assistant context builders and the bounded agent
context bundles. The machinery is named `ContextPrivacy` in code, which predates
this framing. Interactive scratch compute (`query_table` and `run_python` in
`AgentLoop`'s `ReadToolSession`) runs outside the worker `ContextPrivacy`
bundles: computation still runs locally in Polars or the guarded sandbox and
returns bounded `model_context.project_frame` previews (capped at
`MODEL_PREVIEW_ROWS = 40`, reporting `truncated`). The one boundary here that *is* a
security boundary is the multi-user sandbox under **Sandboxed execution** below,
which runs auditor- and model-authored Python with no network and no access to
the dotenv file or the workspace tree.

**Current product shape:** The original data-workbench surfaces still exist
(`Data`, `Query`, saved analyses), but the shipped product is
now centered on an RCM-driven audit workflow: planning context and APM, the
*cycle design* read out of the memorandum, RCM rows written against that cycle's
step names, the cycle ruleset that contracts a row's transaction-cycle evidence
against induced document schemas, the Document and Data Tests that cover the
rows, execution rollups, working-paper generation, findings, and report
drafting. Alongside it a document pipeline categorizes each document, types the
evidence, reads every evidence document against its type's accumulating master,
and freezes one schema per type — that induced field vocabulary is what a cycle
ruleset is written in. A test is one durable
record with one source: an RCM row links to its tests through ``test_refs`` and
holds no test description of its own. A finding is a typed spine — severity,
provenance, and its RCM/test/execution/evidence references — carrying one
free-Markdown ``narrative`` whose sections are the ``##`` headings of the
workspace's ``finding`` template. Completeness is checked against those
headings, so a firm changes what a finding must say by editing the template, not
the code, and the narrative is written as final report prose and copied into the
report unchanged.

## 2. Architecture

```text
backend/app/
|- main.py                     - app factory; mounts all /api routers; serves
|                                frontend/dist with SPA history fallback; adds
|                                the principal scope and optimistic workspace
|                                revision middleware
|- db.py                       - SQLite control plane: connections, pragmas,
|                                user_version migrations. Identity and indexes
|                                only; audit content stays on the filesystem
|- telemetry_db.py             - per-workspace SQLite for telemetry and event
|                                logs (debug calls/events, state, AI activity,
|                                run events) plus the one-time legacy import
|- accounts.py                 - admin-provisioned user records, scrypt
|                                passwords, the local single-user account
|- auth.py                     - Principal, AUTH_MODE, request-scoped principal
|- registry.py                 - the Users/<owner>/Workspaces/<dir> layout and
|                                the uid -> location registry; the only module
|                                that joins a path under the data root
|- workspaces.py               - Workspace model, persistence, revisioned save
|                                semantics, the open_workspace resolver, CRUD
|                                helpers, audit entities
|- workspace_manifest.py       - the workspace database (``workspace.sqlite``):
|                                the manifest — identity, the revision,
|                                settings, tables and joins — behind the one
|                                accessor every reader and writer goes
|                                through; migrated from ``workspace.json`` on
|                                open, which is kept as
|                                ``workspace.legacy.json``. DELETE journal
|                                mode, so a commit moves the file the
|                                projection cache signs. Checkpoints capture it
|                                as the JSON ``workspace.json`` held. Also the
|                                ``files`` table: one row per native file,
|                                replaced in the same transaction as the
|                                revision, the content kept as a real file.
|                                Derived state (the stage sweep, the card's
|                                phase states) sits in ``derived_state`` beside
|                                it: never part of a revision, the export or
|                                the projection cache's signature, which signs
|                                the database by its manifest content
|- workspace_transactions.py   - compare-and-swap mutation helper used by the
|                                workflow engine for conflict-aware commits
|- artifact_kinds.py           - the kind registry: one declaration per ref
|                                kind (storage, bundle or single file, viewer,
|                                model view) and the runtime paths. The index
|                                and the material projection refuse a kind it
|                                does not declare, and test_artifact_kinds
|                                fails on a workspace folder nothing claims
|- file_types.py               - the file graph, declared (framework 4b): per
|                                file kind the roles it provides (criteria,
|                                procedure), its content needs, and the
|                                capabilities that produce and revise it.
|                                Read by agent/file_graph (a named file's
|                                writers) and by the record's phases;
|                                test_file_types holds it to the registries
|                                and audit_workflow_v3, and GRAPH_MISFITS
|                                records the edges that do not follow from it
|- artifact_provenance.py      - the provenance block: ``stamp`` (an
|                                executor's commit: run, capability, unit,
|                                worker and its hash, proposal hash, and the
|                                parents it was guarded on), ``computed``
|                                for a deterministic computation (the run
|                                unit the scheduler marks with ``acting``,
|                                else the person), the person and run edit
|                                stamps, ``parents_of``, and the one read
|                                shape carried on index entries. Not
|                                app/provenance.py, which reads back a unit's
|                                manifest, proposal and receipt
|- engagement_files.py         - the engagement's files (framework 4a): every
|                                kind declares how it joins
|                                (artifact_kinds.FILE_MODES: native, projected,
|                                member or internal); projected files —
|                                ``rcm.default`` (cycle, rulesets and rows;
|                                ``rcm.<MTX-id>`` for each further matrix),
|                                ``planning.apm``, ``document.<id>`` — are
|                                derived from the artifact index's entries and
|                                listed there as ``file`` entries beside the
|                                native free files, so ``file:<id>`` reaches any
|                                file; a projected file's hash and currency are
|                                its members'. ``tree`` is the folder view
|                                (1g): each file in the folder its kind
|                                declares (``FileMode.folder``, one of
|                                ``artifact_kinds.FOLDERS``), with its viewer
|                                and sign-off state
|- sign_off.py                 - sign-off read in one shape (framework 1e):
|                                six acts kept apart — a matrix reviewed as
|                                a whole (``rcm_matrix:<id>``, recorded on
|                                each row, so a row added or edited reopens
|                                it), a finding confirmed for reporting, a
|                                ruleset approved, an analysis reviewed
|                                (optional: never queued, and an unreviewed
|                                one leaves its document's file not
|                                applicable), a free file signed off, a
|                                skill accepted — each with its
|                                own write path,
|                                which records the content hash at the act,
|                                so ``changed_since`` is read, not tracked; a
|                                file of records is counted (``partly``). One
|                                route signs and withdraws; no action does.
|                                ``queue`` lists what a person still owes
|                                across the acts, a moved record first
|- artifact_currency.py        - current / stale / unstamped / unverifiable
|                                for any artifact, by recomputing its stamped
|                                parents; capability readiness uses the same
|                                comparison. LIVE_REFS (the memorandum) never
|                                holds anything stale
|- loader.py                   - typed CSV/TSV/Excel loading and frame cache
|- profiler.py                 - dataset and per-column profiling
|- explore.py                  - declarative query engine and frame payloads
|- analytics.py                - canned analytics registry and result metadata
|- analytics_profile.py        - the profile's descriptive and screening tests
|                                (breakdowns, step durations, skipped steps,
|                                role matrix and overlap, chain reconciliation,
|                                ratio within a group, identifier series,
|                                authority grid), merged into the one registry
|- validation.py               - durable table validation rules and run support
|- analysis_payloads.py        - recompute a saved analysis's spec into a
|                                render-ready payload; a broken spec degrades
|                                to an error card
|- projection_cache.py         - read-only projections (record, status,
|                                planning, artifact index, file tree, sign-off
|                                queue, ...) keyed by a signature over every
|                                file under the workspace; single-flight, held
|                                in memory and stored in the workspace database
|                                (`derived_state` row `projection:<name>`) when
|                                the value survives JSON unchanged, so a
|                                restart reads them back. `clear()` forgets both
|- engagement_progress.py      - phase state at two prices: the console's
|                                item-level derivation, and the index card's
|                                screen over stored fields that settles amber,
|                                escalates anything else to the derivation
|                                beside it. With `status_store` the answer is
|                                kept in the workspace database beside the
|                                stage sweep, against the same generation, so
|                                it outlives a restart; without, memoized in
|                                process per revision
|- stage_status.py             - the record's stage states stored in the
|                                workspace database (`derived_state`) for
|                                workspaces carrying `status_store`, checked
|                                against a status generation every writer
|                                advances — sidecar-only commits leave the
|                                revision alone, so the revision is not the
|                                key. It also covers the outcomes the chat's
|                                suggestions read (`narration.
|                                readiness_outcomes`), which the chat takes
|                                from the store, never stale
|                                (`stage_readiness(serve_stale=False)`);
|                                `SWEEP_VERSION` names the row. The same
|                                readiness sweep,
|                                marked out of date by every writer (request
|                                middleware, save, run commit/end, indexer) and
|                                redrawn by a background refresher. New
|                                workspaces get the flag at creation; older ones
|                                on first open, without a revision bump
|- analysis_results.py         - the saved-analysis execution contract: run it,
|                                bound it, record it, classify it
|- analysis_memos.py           - the EDA memos, several per engagement: each a
|                                native file over a scope of tables
|                                (``current`` covers every table), its id
|                                derived from that scope; which analyses a
|                                memo covers, and whether it is current
|- analysis_memo.py            - the EDA memo's embed grammar: parsing and
|                                flattening, shared by the worker that writes
|                                the memo and the context adapter that hands it
|                                to planning (neither may import the other)
|- apm_analytics.py            - the memorandum's Data analytics performed
|                                section taken from the memos (one subsection
|                                each when several): splice, state against the
|                                current memos, and the digest a model reads in
|                                its place
|- assistant.py                - the read tools (handlers on ``_Session``):
|                                what the steering loop and the chat's turns
|                                look with; nothing here starts work
|- chat_conversation.py        - one model conversation per chat
|                                (``AssistantChats/<chat>/conversation.json``),
|                                compacted by whole requests, continued by every
|                                typed message; a chat turn's kept artifacts
|- assistant_chats.py          - durable workspace-scoped chats, artifacts,
|                                ask/act routing, chat-run projections
|- assistant_settings.py       - provider/model settings validation
|- llm.py                      - OpenAI-compatible stdlib transport for both
|                                assistant and agent profiles; with
|                                `LLM_TOOLS_API=responses` a request carrying
|                                tools goes to /responses, rewritten at the
|                                wire so every caller stays chat-shaped
|- llm_replay.py               - `LLM_REPLAY=on`: answer every call from the
|                                workspace's recorded calls (exact request,
|                                else same step and refs), serving only the
|                                answer a run kept; never opens a connection
|- mcp_connectors.py           - MVP connector to MCP servers (tools only; stdio
|                                and streamable-HTTP, stdlib). Servers are
|                                admin-owned entries in settings.json
|                                (``mcp_servers``, ``${ENV}`` refs for secrets);
|                                their tools are offered to the loop as
|                                ``mcp__<server>__<tool>`` through
|                                ``assistant_tools`` and results are bounded in
|                                ``_shape_result``, the one place for any
|                                policy on what reaches the model. An Ask is
|                                offered only tools annotated
|                                ``readOnlyHint``; no ContextPrivacy yet.
|                                At most ``MAX_TOTAL_TOOLS`` offered, and a
|                                listing failure never reaches the loop. Env
|                                refs name only ``MCP_*`` variables; a stdio
|                                child gets a minimal env, not the server's,
|                                and on a multi-user server the API cannot
|                                add or change a stdio entry. A file a
|                                result carries (a link, an embedded file, a
|                                document's text) is kept for a while and
|                                shown to the model only as its address;
|                                ``save_to_documents`` saves it, a link
|                                downloaded with the server's headers from
|                                the server's own host only (no redirect
|                                elsewhere)
|- sandbox.py                  - guarded local Python/Polars execution
|- intake.py                   - staged mixed file/document intake
|- documents.py                - document inventory, versions, extraction,
|                                metadata, and activity logs
|- document_context.py         - bounded document context packaging, and
|                                the structured-record representation the
|                                chat and the steering loop read readings
|                                through
|- document_search.py          - retrieval helpers over extracted docs and
|                                durable section notes (hybrid BM25 + vectors,
|                                reciprocal rank fusion)
|- document_outline.py         - deterministic document outlines (headings,
|                                sections, embedded documents, bookmark
|                                cross-check) persisted under Documents/.outline/
|- document_segmentation.py    - multi-voucher evidence pack segmentation
|                                (deterministic title/ID/bookmark boundary
|                                detection + single-call model fallback,
|                                sub-documents under Documents/.segments/)
|- document_analysis.py        - document-analysis jobs, durable typed section
|                                notes (Documents/.analysis/<id>/sections/),
|                                and conflict model
|- document_requirements.py    - a regulation's requirements extracted from
|                                its section notes, per-target retrieval for
|                                the gap assessment, and the target-documents
|                                digest its cells are judged against; the
|                                verdicts live in requirement registers
|- doc_tests.py                - durable document test definitions and runs
|- document_population.py      - a document step's typed record population: the
|                                type and schema fields it is written against,
|                                the resolution of that type against the corpus
|                                on every run, the record as the unit of
|                                assessment, and the coverage a partial run
|                                must state
|- cycle_vouching.py           - domain-neutral cycle-test contracts,
|                                registry-reference validation, and shared
|                                execution/disposition state accessors
|- cycle_registry/             - immutable registry core, common evidence
|  |- models.py / registry.py    definitions, expanded pack hashes, and
|  `- packs/                     namespaced business-cycle packs
|- data_tests.py               - durable exploratory or RCM-linked data tests
|- methodology.py              - methodology pack storage and retrieval
|- skills.py                   - auditor-authored skills: SKILL.md (front matter
|                                and instructions), schema.json, script.py,
|                                example.json; validation, a content-hash
|                                version frozen under .versions/ on every save,
|                                workspace or reusable scope (a workspace skill
|                                shadows a reusable one). Modes: ``single``,
|                                ``script``, and ``over_notes``, which names
|                                section-note fields (``note_fields``) and is
|                                run once per document over its notes. A skill
|                                the agent writes (``draft_skill``, S6) is a
|                                ``draft`` until a person accepts it: their
|                                save accepts the version saved, and
|                                ``accept`` can keep one of its outputs as
|                                example.json. The agent drafts only in the
|                                workspace and never over an accepted skill
|- skill_schema.py             - the JSON Schema subset a skill's output schema
|                                may use; pure, so the worker can validate
|- free_files.py               - free files (file model 1f, minimal): where
|                                skill outputs land, JSON answers or capped
|                                result tables, each a row in the workspace
|                                database's ``files`` table and a content file
|                                under ``Files/Skill outputs/``; a skill
|                                output carries ``coverage`` (pages held,
|                                supplied and withheld per document) and
|                                ``complete``, so part of a document never
|                                reads as the whole. A Markdown file (6c) is
|                                what the agent (``create_file``,
|                                ``revise_file``) or a person writes, a real
|                                ``.md`` under ``Files/Working files/``; every
|                                free file is a draft until a person signs it
|                                off, the state derived from the signed hash.
|                                Folders under Files are the person's: a
|                                record's ``folder`` places it (none: its
|                                default folder), the ones made are kept on
|                                the manifest (``file_folders``), and a move
|                                is outside the material hash, so it stales
|                                nothing and leaves the sign-off standing.
|                                Create, rename, remove an empty folder, move,
|                                write a Markdown file, upload Markdown, text
|                                or JSON
|- requirement_registers.py    - requirement registers (framework 4d): a
|                                native file per register, requirements on
|                                the left, the auditor's result and text
|                                columns on the right (a checklist is one
|                                filled by hand); cells, the answer (worst
|                                answered cell), and workbook import/export.
|                                Each item is a criterion,
|                                ``requirement:<register>/<item>``. Also the
|                                gap assessment: a register made from a
|                                regulation, the coverage column the model
|                                fills (an auditor's cell never owed or
|                                overwritten), the old requirement mappings
|                                folded in on hydration, and the matrix's
|                                ``planning_summary``. A checklist from a
|                                document is the same register with a
|                                Response column (``checklist_from_document``),
|                                made by ``documents.requirements_registered``
|                                asked for one document with nothing to assess
|                                it against; no model call (a register named
|                                for a checklist gets the same column,
|                                ``make_checklist``). A checklist and a gap
|                                assessment are one register and a second
|                                column: the gap's coverage, or the checklist's
|                                *review scope* (``SCOPE_KIND``,
|                                ``documents.checklist_scoped``) — per
|                                instance (the note the question, the detail
|                                what to inspect) or entity-wide (the note
|                                why), filled in batches of
|                                ``SCOPE_BATCH_SIZE`` under the auditor's
|                                instruction. A scope value stands for no
|                                state, and the scope column is outside
|                                ``material``: it is how the register is read,
|                                so scoping stales nothing
|- rcm_files.py                - several risk and control matrices (framework
|                                4f): the default needs no record (a row with
|                                no ``file_id`` is in it); another is a native
|                                file whose rows carry its id. Create, rename,
|                                delete once empty, move rows, import a
|                                workbook into one. A matrix is drafted or
|                                kept by hand: the default and any created
|                                ``drafted`` get their own ``cycle.<id>`` and
|                                ``rcm.<id>`` units (the default's ids stay
|                                ``cycle`` and ``rcm``), with the title and
|                                description as the focus, and a draft reads
|                                and revises only its own matrix's rows
|                                (``drafted_rows(ws, matrix)``); an undrafted
|                                one is never drafted, and a request naming
|                                only its rows drafts nothing (not the
|                                default in its place). Each has its own cycle
|                                (``cycle``, ref ``cycle_ref``): the default's
|                                is ``planning["cycle"]``, another's is in its
|                                record — drafted with roles, or steps only,
|                                written by hand or taken from an imported
|                                workbook's processes. Rulesets are per matrix
|                                too: ``cycle_rulesets`` records a non-default
|                                ``matrix``, approval supersedes within it,
|                                ``effective(ws, matrix)`` defaults to the
|                                default's, and a row's tests, linking and the
|                                approval gate read the row's own matrix. A
|                                matrix records its scope (``scope``: tables,
|                                documents, memos; memos follow the tables
|                                where none is named), and drafting it, and
|                                writing its rows' tests, read only those, the
|                                memorandum's analytics and the schema basis
|                                included; a drafted cycle is stale once the
|                                scope moves. Revision is per matrix too:
|                                ``planning.rcm_revised`` is one unit per
|                                drafted matrix it touches, decides over that
|                                matrix's rows only and keeps its retirements
|                                its own; a change assessment reads every
|                                drafted matrix and routes each change to one
|- evidence.py                 - typed evidence anchors and provenance helpers
|- control_gaps.py             - a matrix row whose risk has no control: the
|                                control's own text says so ("No control
|                                identified" and a few exact aliases; blank
|                                is unknown, not absent), the
|                                ``control_gap:<row id>`` reference a finding
|                                stands on, and the material it is hashed
|                                over (risk, rating, the objective a control
|                                would have to meet). No field: one beside the
|                                text would have moved every row's hash
|- criteria.py                 - the criteria interface (framework 4c): items
|                                with a typed ref (``rcm:<id>``), criterion,
|                                linked procedures and a result in a shared
|                                vocabulary (met / partly_met / not_met / ...),
|                                from registered providers — the RCM and
|                                the requirement registers.
|                                Findings, the report and consolidation read
|                                criteria through it. A finding's
|                                ``criteria_refs`` and an observation's
|                                ``criterion_ref`` stand beside ``rcm_refs`` /
|                                ``rcm_id``, which stay authoritative for rows;
|                                the API always serves the typed refs
|                                (``project_finding``), ``GET /criteria`` lists
|                                the items, and the Findings page writes only
|                                ``criteria_refs``. The roll-up runs per
|                                criterion: ``combine`` (worst procedure
|                                wins) is shared, and each provider names
|                                and stores its result (``conclude`` /
|                                ``store``; the RCM's evidence ceiling).
|                                Tests link by ``rcm_id`` or, for another
|                                kind, ``criterion_ref``. ``sources`` names
|                                the criteria files the report draws on: the
|                                engagement's declaration
|                                (``criteria_sources`` on the manifest, set
|                                from the registers page), else every file
|                                holding items, else the matrix
|- findings.py                 - evidence-linked findings CRUD, promotion, and
|                                template-derived narrative completeness. A
|                                finding citing only answers
|                                (``answer:<register>/<item>/<column>``)
|                                needs no test: the answer is its procedure's
|                                result and its evidence; nor does one citing
|                                a risk with no control (``control_gap:``),
|                                which stays supported while the row still
|                                shows none
|- report.py                   - draft report generation, reconciliation, QA
|- rcm_execution.py            - coverage, the per-criterion roll-up,
|                                observations, completion, and RCM
|                                working-paper assembly. A roll-up not scoped
|                                to rows also raises an observation from each
|                                register answer that is not met or partly
|                                met (``sync_answer_observations``), resolved
|                                when the answer changes, and a design gap
|                                from each gap-assessment verdict of not
|                                found or partly covered while it stands (the
|                                auditor's, or the model's against today's
|                                targets); the report counts those as
|                                assessed for design, never as answered.
|                                Every roll-up raises a ``control_gap``
|                                observation for a row with no control
|                                (concluded ``no_control``, never effective
|                                whatever its tests found), folds the row's
|                                test exceptions into it through
|                                ``covered_by`` so one finding says the risk
|                                had no control and occurred, and resolves it
|                                once the row names a control; the report
|                                counts those rows apart from controls
|- working_papers.py           - legacy working-paper compatibility layer
|- templates_store.py          - editable markdown template persistence and the
|                                shared `##`-section parsing those templates
|                                define (headings, bodies, scaffold)
|- markdown_sections.py        - pure section structure of a written work
|                                product: sections, bodies, splicing, and the
|                                heading-set invariant every partial edit keeps
|- markdown_artifacts.py       - search, numbered read windows, and exact-passage
|                                edits of the memorandum, finding narratives and
|                                the report, each against the sha1 it read
|- planning_revision.py        - requested revisions' records, keyed by the
|                                request and stamped with the scope hash the
|                                commit left; the change-assessment brief
|- debug_store.py              - telemetry writes for calls/events/state, into
|                                the workspace telemetry database
|- debug_service.py            - debug read models, timing, causal analysis
|- checkpoints.py              - artifact-surface restore points: a
|                                content-addressed capture before each workflow
|                                step, and the exact restore the Debug console
|                                rolls a completed step back with
|- model_context.py            - shared model-context helpers
|- embedding.py                - search embeddings: bge-small-en-v1.5 through
|                                fastembed from a local folder (never
|                                downloaded at runtime), else a hashing
|                                fallback; each backend sets its weight in
|                                document_search's rank fusion
|- field_names.py              - shared field name normalization helpers
|- routes/
|  |- workspace_routes.py      - workspace/table/join CRUD
|  |- analysis_routes.py       - table preview/profile/query/analytics/export
|  |- analyses_routes.py       - saved analyses CRUD, execution, and export
|  |- validation_routes.py     - validation rules and runs
|  |- assistant_routes.py      - legacy ask/run-python assistant endpoints
|  |- assistant_chat_routes.py - durable unified assistant chat API
|  |- agent_routes.py          - durable run CRUD, SSE, approvals,
|  |                             interactions, continue/retry, action coverage
|  |- intake_routes.py         - folder intake manifests and apply flow
|  |- planning_routes.py       - planning, templates, RCM (and its matrices,
|  |                             ``/rcm/files``), observations, and working
|  |                             papers
|  |- document_routes.py       - document CRUD, extraction, QA, and activity
|  |- doc_test_routes.py       - document test CRUD and execution
|  |- report_routes.py         - findings/report endpoints and reconciliation
|  |- register_routes.py       - requirement registers: CRUD, items, columns,
|  |                             cells, workbook import and export, and
|  |                             starting a gap assessment or a checklist from
|  |                             a document
|  |- skill_routes.py          - skills CRUD and run, acceptance
|  |                             (``/skills/<name>/accept``), the free
|  |                             files, and the folder view's tree
|  |                             (``/files/tree``)
|  |- sign_off_routes.py       - ``/sign-off``: read, sign and withdraw any
|  |                             signable record through its kind's own act;
|  |                             ``/sign-off/queue`` for the review page
|  `- debug_routes.py          - workspace debug console APIs and live stream
`- agent/
|- runtime/                 - RunRuntime contract and active durable-run
|                             implementation, restart-safe auditor response,
|                             shared ModelGateway, unit pipeline, and the
|                             domain-neutral workflow scheduler
   |- context/                 - normalized context declarations, content-free
   |                             manifest identity/persistence, local bundle
   |                             models, and validated preset/selector registries
   |- workers/                 - immutable model-worker contracts, registry,
   |                             bounded validation/repair, and the registered
   |                             planning/fieldwork/reporting/analysis/document/
   |                             intake workers (analysis owns both the
   |                             definition worker and the EDA summary worker)
   |- executors/               - deterministic mutation/reconciliation
   |                             contracts, registry, receipts, and the
   |                             registered domain executors
   |- workflows/               - authoritative workflow definitions; audit.py
   |                             owns the audit dependency graph, analysis.py
   |                             the exploratory data-analysis graph,
   |                             documents.py the document-analysis graph, and
   |                             doc_tests.py the standalone document-test graph,
   |                             each with its workflow id and hash-identified
   |                             metadata
   |- capabilities/            - grouped capability composition
   |                             (sources/documents/analysis/planning/tests/
   |                             fieldwork/reporting for audit, analysis for
   |                             data analysis, documents for document
   |                             analysis, doc_tests for document tests) with
   |                             startup validation against the authoritative
   |                             graphs
   |- file_graph.py            - make a file current (framework 4e): file
   |                             ids to the outcomes that write them, and the
   |                             run context (``current_files``) under which
   |                             materialize leaves an unstamped (imported or
   |                             hand-made) file as it stands and does not walk
   |                             through it; ``excluded_outcomes`` keeps the
   |                             producers of undeclared criteria kinds out.
   |                             The loop's ``run_outcomes`` (and its
   |                             ``plan_only`` preview) takes ``files``;
   |                             ``/engagement/current``
   |                             previews and starts one
   |- routing.py               - the only classifier: pure deterministic
   |                             precedence over four cases, no model turn, and
   |                             route/engine persistence
   |- store.py                 - durable run records in AgentRuns/; the run's
   |                             event stream lives in telemetry_db
   |- base.py                  - the shared run-projection base: plan/tasks,
   |                             artifacts, approval batches, proposal items,
   |                             and model-call provenance, over an injected
   |                             RunRuntime and ModelGateway
   |- runner.py                - process layer only: record creation, the
   |                             one-live-run rule, thread launch, the
   |                             active-handle registry, recovery, and
   |                             pause/resume/cancel/retry/continue
   |- action_execution.py      - one registered action: resolve, gate, commit
   |- workflow.py              - generic capability graph primitives
   |- workflow_dispatch.py     - selects a workflow composition from the run's
   |                             persisted workflow definition id
   |- audit_execution.py       - audit-side composition: one execution binding
   |                             per capability plus audit projections
   |- analysis_execution.py    - analysis-side composition: relationship,
   |                             join, definition, and execution bindings
   |- documents_execution.py   - document-side composition: extraction, chunk,
   |                             reduction, and review bindings, shared with the
   |                             audit composition
   |- doc_tests_execution.py   - the one Document Test unit binder plus the
   |                             standalone document-test composition, both
   |                             shared with the audit composition
   |- skills_execution.py      - the skill-run composition: a ``single`` unit
   |                             through the pipeline (``skills.single``
   |                             worker, ``skills.single`` preset,
   |                             ``skills.output`` executor), a ``script``
   |                             unit through the sandbox and
   |                             ``commit_local``, and an ``over_notes`` run as
   |                             one ``skill_notes`` unit and file per document
   |                             (``skills.over_notes`` worker and preset): its
   |                             section notes filtered to the skill's fields,
   |                             citations as ``s<n>.c<m>`` resolved on the
   |                             file, coverage in sections and pages. Documents are read in page
   |                             order and stop at the budget; the worker is
   |                             told which pages it did not get, its citations
   |                             must name supplied pages, and the run warns
   |                             (``context/skill_coverage.py``)
   |- context_bundles.py       - bounded command-router context bundle
   |- actions.py               - registered action catalog and executors
   |- ledger.py                - domain-neutral action graph validation
   |- artifact_index.py        - artifact selectors and canonical resolution;
   |                             the index kept (projection_cache: in memory,
   |                             and in the workspace database so a restart
   |                             reads it back) while no file under the workspace or the
   |                             auditor's reusable skills changes, and never
   |                             served for an instance with unsaved changes
   |- joins.py                 - deterministic join inference/diagnostics
   |- suggest.py               - deterministic validation rule suggestions
   |- data_map.py              - the data map: facts, masters, children, the
   |                             chain, dated steps and who did them, column
   |                             typing; and the profile definitions written
   |                             from it. No model turn
   |- prompts.py               - the loop's system prompt and the few shared
   |                             bounded prompts, keyed by [agent:<stage>]
   |                             tags; every capability prompt lives with its
   |                             registered worker
   `- intake_runner.py         - retained single-unit folder-intake protocol
                                 runner (RunRuntime, registered worker, declared
                                 context, proposal-only pipeline unit)

frontend/src/
|- api.ts                      - fetch wrapper, uploads, downloads, error model
|- types.ts                    - frontend mirror of backend payloads
|- views/
|  |- HomeView.vue             - workspace index: search, sort, grid or list
|  |                             (`components/home/`), create, edit details,
|  |                             duplicate, and a trash (delete moves there;
|  |                             restore or delete forever). Each card
|  |                             carries `WorkspaceProgress.vue`: four
|  |                             states (data, planning, fieldwork,
|  |                             report) in the console rail's colours,
|  |                             taken from the backend, never recomputed
|  |- WorkspaceView.vue        - engagement shell: header, surface switcher
|  |                             (Record / Assistant / Workbench), assistant
|  |                             drawer, import
|  |- AuditFileView.vue        - the section host under /<section>: which
|  |                             component answers for which work product. Its
|  |                             rail is gone — the record is the index, the
|  |                             chain is reached from the record's bar, and
|  |                             this provides `pageBackKey` so every page
|  |                             below draws a crumb back to the record
|  |- WorkbenchView.vue        - documents/tables/query/analysis under
|  |                             /bench/<section>; rail gone, same crumb as the
|  |                             audit file. Tables and Query mount on first
|  |                             visit and then stay mounted: both hold
|  |                             in-memory state
|  |- AdminView.vue            - administration (`/admin`, administrators
|  |                             only, reached from the header menu on a
|  |                             multi-user server): users (add, reset
|  |                             password, role, disable), invitations, model
|  |                             usage by account, and the account activity
|  |                             log, all over `/api/admin/*`
|  `- DebugView.vue            - local telemetry console
|- composables/
|  |- useAgentRun.ts           - shared run store, SSE connection, live refresh
|  |- useAssistantChat.ts      - durable chat state and send/retry/artifacts
|  |- useWorkspaceNavigation.ts - destination-keyed routing; owns which
|  |                             surface each destination lives on
|  |- useFileDrop.ts           - global drag/drop import helpers
|  `- documentStatus.ts        - document/test status helpers
`- components/
   |- DataTab.vue              - data upload/list/remove
   |- QueryTab.vue             - interactive query builder
   |- AnalysisTab.vue          - analysis triage rail, filters, and editors
   |- PlanningTab.vue          - planning context, APM, RCM, linked tests
   |- DocumentsTab.vue         - document inventory and review
   |- DocTestsTab.vue          - document test worklists and execution
   |- DataTestsTab.vue         - data test authoring/history/results
   |- FindingsTab.vue          - finding editing and support checks
   |- ReportTab.vue            - report draft, preview, sources, quality
   |- ImportDialog.vue         - one-action import: choosing or dropping files
   |                             is the import; zip archives are unpacked in
   |                             the browser an entry at a time
   |                             (`composables/archives.ts`), never by the
   |                             server
   |- PostImportPlanningOffer.vue - shortcut from intake into planning
   |- MarkdownEditor.vue / MarkdownView.vue - safe markdown editing/rendering
   |- CodeEditor.vue           - local code editing surface
   |- EvidenceAnchorDialog.vue - provenance source picker
   |- ReportReconcileDialog.vue - prevents silent report overwrites
   |- ChartView.vue / FrameTable.vue / PinDialog.vue / JoinDialog.vue
   |- planning/RcmGrid.vue     - RCM grid
   |- planning/RcmMatrices.vue - the matrix switcher, drawn once there is a
   |                             second; create (written by the agent, or
   |                             imported / by hand) and what it covers, edit
   |                             details, import, delete, and edit a
   |                             non-default matrix's stages. The cycle page
   |                             (`CycleTab.vue`) switches between matrices
   |                             that have a cycle
   |- files/*                  - the folder view (framework 1g, ``/files``):
   |                             every file in its kind's folder, a bundle as
   |                             one item, a pack holding its vouchers; a file
   |                             opens on its kind's page, and what no page
   |                             shows (a working file, a skill output, a
   |                             file's records) in the generic viewer here;
   |                             a skill is read, edited and accepted here
   |                             (``SkillPanel.vue``). Under Files a person
   |                             makes, renames and removes folders, writes
   |                             and uploads files into them, and moves a
   |                             file by its Folder select or by dragging it
   |                             onto a folder; Inputs offers the import
   |- review/*                 - the review queue (``/review``): what a
   |                             person still owes a sign-off, by act, each
   |                             opening on its page and signed by its own act
   |- registers/*              - requirement registers (under planning for
   |                             now): the rail, the grid of requirements and
   |                             answer columns, gap assessments started and
   |                             brought up to date from the page
   |- ui/UiStatusLanes.vue     - the status bar every fieldwork surface sits
   |                             under: three lanes saying what has run, what
   |                             it concludes, and what is written up, each
   |                             carrying the action it still owes. Purely
   |                             presentational — one `*Status.ts` module per
   |                             page derives the lanes and owns the filter
   |                             predicates its counts stand for
   |                             (planning/rcmStatus, findings/findingsStatus,
   |                             data-tests/dataTestStatus,
   |                             doc-tests/docTestStatus)
   |- validation/*             - validation authoring and run results
   |- analysis/*               - analysis list, recorded-outcome banner,
   |                             classification vocabulary, and the three
   |                             editors (library, saved python, new python)
   |- agent/*                  - persistent right-side assistant drawer:
   |                             chats, transcript, composer, approvals,
   |                             interactions, artifacts, run cards/history
   |- agent/EngagementState.vue - the console rail's Progress column: the same
   |                             vocabulary as the lanes above, one 17rem
   |                             column instead of a grid. Finished phases
   |                             collapse to their totals and reopen on click;
   |                             the phase in flight leads with the RCM bar's
   |                             fraction and the action scoped to its gap.
   |                             `agent/engagementStatus.ts` derives it, and
   |                             its disclosures qualify the backend's phase
   |                             ticks rather than moving them
   `- debug/JsonTree.vue       - debug JSON inspector
```

## 3. Runtime Model

### Tenancy

- `AUTH_MODE` is `single_user` (default) or `multi_user`. Single-user resolves
  every request to one local account and shows no login.
- `workspaces.open_workspace(actor, ref)` is the **only** path from a workspace
  reference to a filesystem root. It validates the reference, resolves it
  through the registry, checks access, and asserts path containment. The
  architecture tests in `test_tenancy.py` fail the build if another module
  joins a path under the data root.
- Identity is separate from location: `uid` is globally unique and appears in
  URLs, `dir_name` is the per-owner slug that names the directory, and `name`
  is display text. `legacy_slug` keeps pre-migration links resolving.
- Background work never needs a principal. Agent runs execute on daemon threads
  that no request context reaches, so internal reloads use `Workspace.reload()`
  — holding a `Workspace` is itself proof the resolver authorized that root.
- Deleting a workspace from the UI moves it to the trash: the registry row
  gets `deleted_at` (every resolver filters on it, so it cannot be opened) and
  the manifest gets `trashed_at`, so a rebuilt registry keeps it trashed.
  `/api/workspace-trash` lists, restores and purges; only a purge (or
  `DELETE /api/workspaces/{id}?permanent=true`) removes the folder. A
  duplicate (`POST /api/workspaces/{id}/duplicate`) copies the folder under a
  new uid without `AgentRuns`, `AssistantChats`, telemetry, checkpoints or
  staged imports. Names are unique per owner among live workspaces, without
  case; a folder name a trashed workspace holds is never reused.
- `registry.reconcile()` rebuilds the registry from disk and stamps identity
  into any manifest missing it. It is both disaster recovery and the migration
  step for workspaces moved into a home by hand.

### Authentication

- Sessions are rows in the control plane, not signed tokens, so sign-out and
  account suspension genuinely revoke rather than advise. Only the token hash
  is stored.
- The cookie is `HttpOnly`, `SameSite=Lax`, and `Secure` when the request
  arrived over HTTPS. Cookies rather than a bearer header is forced: the
  frontend streams agent and debug events over `EventSource`, which cannot set
  request headers.
- CSRF has two locks: `SameSite=Lax` withholds the cookie from cross-site
  POSTs, and `main.py` refuses any state-changing request whose `Origin` names
  a different site.
- In `multi_user` the API is closed by default — the middleware refuses every
  `/api/**` request without a principal, except `/api/auth/*`. A route cannot
  accidentally be public by forgetting a check.
- Accounts are admin-provisioned. There is no self-service registration route;
  `backend/manage.py` creates the first administrator, or the environment
  names one (`WORKBENCH_ADMIN_EMAIL` / `WORKBENCH_ADMIN_PASSWORD`, applied on
  the first request in multi-user mode, authoritative for that account and
  promoting the anonymous `local` account in place when it can), and
  `/api/admin/*` creates the rest or issues invitations.

### Sandboxed execution

- `sandbox.run` is the single choke point for auditor- and model-authored
  Python: data tests, agent analyses, and `/run-python` all
  reach the interpreter through it.
- Single-user executes in-process, which is the original guard-rail and the
  original threat model — the snippet runs under the account that owns the data.
- Multi-user executes in a short-lived bubblewrap child: `--unshare-all` (no
  network), `--clearenv`, and a mount namespace containing only the interpreter,
  Polars, the `app` package under a synthetic root, and one exchange directory.
  The dotenv file, the `Workspaces` tree, and `workbench.db` are not mounted.
- Frames cross as Arrow files in the exchange directory, narrowed by
  `referenced_frames` to what the snippet actually names. Dynamic `tables`
  access forfeits the narrowing rather than risking a `KeyError`.
- `RLIMIT_AS` / `RLIMIT_CPU` / `RLIMIT_FSIZE` are applied inside the child, not
  through `preexec_fn`, which is unsafe in a process running agent threads.
- Without bubblewrap a shared Linux server refuses to run Python. A bare
  subprocess is not a boundary: it shares the server's UID and can read the
  dotenv the parent's environment was scrubbed of.
- Windows has no bubblewrap, so a shared Windows server allows the `subprocess`
  mode by default (`WORKBENCH_ALLOW_INPROCESS_PYTHON=0` restores the refusal).
  The child is the base interpreter, not the venv launcher, so a timeout stops
  the snippet itself; it gets an allow-listed Windows environment (Polars will
  not load without `PROCESSOR_ARCHITECTURE`), and `sandbox_child` places itself
  in a job object capping memory, CPU time, and active processes at one. The
  same filesystem caveat applies.

### Workspace and persistence

- Every workspace is persisted on disk under
  `<data root>/Users/<owner_id>/Workspaces/<dir_name>/`.
- Audit artifacts are files; telemetry and event logs are rows. Findings, RCM
  rows, tests, and the rest stay independently replaceable JSON sidecars, which
  is what keeps them atomic, revisioned, and readable without the app. The debug
  console's traces, the AI activity feed, and run event streams live in that
  folder's `telemetry.db`, because they are written once and then read filtered,
  paged, and pruned. Losing that database costs history, not evidence.
- `Workspace` hydrates artifacts lazily: naming `ws.findings` reads the Findings
  sidecars, and an artifact never named is never parsed. The parsed form is
  cached against the manifest revision, so repeated loads at the same revision
  reuse it. A save diffs only what was hydrated.
- Workspace writes are revisioned. `main.py` exposes `ETag` /
  `X-Workspace-Revision`, and mutating requests may supply `If-Match` to get
  strict optimistic concurrency. The revision and the rest of the manifest live
  in `workspace.sqlite` (`app/workspace_manifest.py`), the one accessor; a test
  fails if any other module names the manifest's files. `telemetry.db` stays a
  separate database: losing it costs history, losing the manifest costs the
  engagement.
- The workflow engine uses `workspace_transactions.mutate(...)` plus parent hash
  checks to detect conflicts when committing generated artifacts.

### Assistant surfaces

- **One agent per chat.** Every typed message is a turn of the steering loop
  (`AgentLoop`), sent as a `loop` command with `chat_conversation` in its
  context, and every turn continues the chat's one conversation
  (`chat_conversation.py`): the earlier turns as the model had them, tool calls
  and results included. There is no coordinator in front of it and nothing is
  handed over: a question ends after a few reads and `finish`; a request for
  work continues in the same turn. An explicit **Ask** is the same agent with
  `read_only` in its context: offered the reads and `finish` only, and a write
  it names anyway is refused. Slash commands, tab buttons and exact phrases
  still start their workflow directly with no model turn; their outcomes are
  written into the conversation once (`record_outcomes`), so the next typed
  turn knows what they did.
- `assistant_chats.py` is the durable chat: messages, runs projected back into
  the transcript, and the artifacts a turn kept. A turn that only read is drawn
  as its reply (`reply_only`), its steps on the reply; a turn that acted keeps
  its run card. The loop's answer streams over the run's event stream
  (`model_stream`).
- The read tools are registered once in `assistant.READ_TOOLS` and offered to
  the loop through `assistant_tools`, including bounded read-only local compute
  (`run_python`) run with `isolate_python=True` (subprocess timeout isolation
  even in single-user mode, so a runaway snippet cannot wedge the workspace
  worker thread). A chat turn is also offered `query_table`, and its tables and
  charts are kept with a `result_id`: `finish(show_results=...)` writes the ones
  it names as chat artifacts the auditor can edit and rerun — each with an
  optional title and chart (`chat_results.chart_spec`: the memo's exhibit
  forms, validated against the result's columns, so one result may be charted
  twice) — and the reply places them with the memo's fence (```` ```embed ````
  `result: <id>`), rewritten on commit to `artifact: <id>`; a fenced result is
  shown even when not listed, and an unresolved fence is dropped. The chat
  draws each where it stands (`agent/ChatAnswer.vue`), with its query or code,
  and links the refs and document file names its prose names
  (`agent/refLinks.ts`, `MarkdownView`'s `linkRefs`). `finish(citations=...)` keeps a citation only where its excerpt is on the
  page it names (`documents.chat_citations`). `run_analytics` remains a
  registered compute action through `run_action`.
- `list_artifacts` and `get_artifact` reach every audit artifact the index
  holds — including data tests, document tests and their question items,
  observations, suggested finding consolidations and validation rulesets, none
  of which an `inspect_audit_artifacts` area covers. Area `review` is the one
  aggregate read of sign-off: the review page's queue (`sign_off.queue`) by
  act, whole counts and at most `REVIEW_ITEMS_PER_ACT` items each, so the
  agent can say what awaits a person without signing anything. A suggested consolidation
  is decided by the `accept_consolidation` / `dismiss_consolidation` actions,
  the same decisions the Findings page makes. Both surfaces have them, in two
  variants of one handler: `ActionToolSession(include_operations=False)` for
  the chat, which answers questions and hands work over as a brief, and the
  full payload for the loop, which spends that action vocabulary.
  `assistant_tools.ARTIFACT_READ_TOOL_NAMES` names the ownership rather than
  leaving it to dispatch order, since both registries now define the two names.
- A listing is capped, and the index appends kinds in a fixed order, so an
  unfiltered list in a real workspace never reaches the tail kinds.
  `kind_counts` totals every kind before the cap for exactly that reason: a
  truncated page must read as a narrowing instruction, not as an empty kind.
  `statuses` narrows by the start of an artifact's status (a finding is
  `draft`, `confirmed`, `consolidated lead` or `absorbed into …`). Only the
  consolidation suggestions made against today's exceptions are listed, so a
  listing with none says why in `consolidation_status` when an outgrown set is
  on file — naming `findings.consolidated` only when at least two exceptions
  are left to group, and otherwise saying drafted findings are merged by hand.
- An action the steering loop runs whose target does not resolve fails back to
  the loop with what was looked for (`ActionExecution(ask_on_unresolved_target=False)`)
  rather than opening a target question to the auditor from inside the tool
  call; the loop chose the target, so it chooses again or asks in its own words.
- A document is reachable two ways, and they answer different questions.
  `get_document_records` reads what the pipeline already extracted against the
  type's frozen schema — stated field values, each carrying the page and
  excerpt its extractor cited — and is the first reach for a question about
  what a document *states*. `search_documents` returns prose excerpts and is
  for what the schema does not cover. A reading stamped with a schema that has
  since moved is never reinterpreted under today's vocabulary: it is absent,
  and its document is named in `unread_documents`, next to the
  `missing_fields` a record does not state.
- Chat messages can start new runs or queue commands onto the active run.
- "What's next" under a chat's last answer is at most three cards
  (`assistant_chats._chat_suggestions`), in the order a person should take
  them: what they owe a sign-off (`sign_off.queue`, one card per act, opening
  the review page — no request can sign off), the agent's own offers from its
  last finished turn while no message has been typed since, then what
  readiness says is missing. The workflow shortcuts (Full audit, Planning, …)
  are starters for an empty chat only, and a stage waiting on review
  (`review_required`) counts as done for them.
- Assistant artifacts are revisioned and rerunnable; editable Python artifacts
  are re-executed locally through the sandbox.

### Engines

One durable run store, two scheduling engines, and one retained protocol
runner. `store.RUN_ENGINES` is `{workflow, agent, intake}`; a record whose
engine is absent or outside that set fails closed. The action engine has been
retired — `ActionRunner`, the `action` engine value and the `action` route are
gone, and isolated mutations are registered actions the steering loop calls
through its own tools.

```text
BaseRunner                  shared run projections (plan/tasks, artifacts,
|                           approvals, proposal items, model provenance)
|- IntakeRunner             one staged import batch (retained protocol runner)
|- AgentLoop                the steering loop: model turns over gated tools
|- ActionExecution          one registered action, driven by the loop; not an
|                           engine, and the workflow adapters inherit it
|- AuditWorkflowExecution   audit execution bindings and projections
|- AnalysisWorkflowExecution analysis execution bindings and projections
|- DocumentWorkflowExecution document execution bindings and projections
`- DocTestWorkflowExecution document-test execution bindings and projections

WorkflowRunner             domain-neutral capability graph scheduler; composed
                           with RunRuntime and validated executions, inherits
                           nothing
```

- `AgentLoop` (`agent/agent_loop.py`) is the steering loop, and the engine a
  request reaches when it is typed into a chat (each typed message is a turn
  of it, continuing the chat's conversation) or otherwise routed as a sentence. It
  reads the workspace, plans an outcome set, runs it as an ordinary *child*
  command run through `runner.run_child_run` on its own thread, reads what
  happened, reruns a failed unit once with an instruction, asks the auditor when
  the answer changes what it would do, and finishes with a summary. It commits
  nothing itself: every artifact is committed by a child run's unit pipeline,
  and every effect it can have is a tool in `agent/loop_tools.py` whose guards —
  the child-run budget, the whole-workspace force refusal, the one-rerun-per-unit
  cap, the question cap — are code, not prompt. Its conversation with the model
  is persisted beside the run as `conversation.json`, so a crash resumes the
  request at its next turn.
- **A run's plan is one shape**, `execution_plan` (`agent/execution_plan.py`),
  projected on read and served by `GET /agent/runs/{id}`, never stored. A
  workflow run's plan is its stages, scheduler-owned, with current
  prerequisites collapsed into `reused` and a stage that could not run shown
  `blocked` with its readiness reason. The loop keeps its own checklist with
  `update_plan`, as coding agents do (the whole list each time, one step in
  progress; not offered to an Ask); the child runs and actions it starts bind
  to the step in progress by time, and a bound step's status is the ledger's:
  `done` only if its work committed. Work started with no step in progress is
  shown as an unplanned step, and `finish` with steps left open is refused
  once. The chat groups its transcript into **turns**: `get_chat` stamps every
  item with the `turn_id` of the typed message it answers (a run belongs to
  the messages that started or steered it, a child to its parent's) and sorts
  by turn first. The frontend draws a turn as the message, one activity block
  (`agent/TurnActivity.vue`: run cards, plan, context reads, narration — open
  while it works, one line once it settles), decisions still owed in full and
  decided ones as one-line receipts, non-empty milestones, and the answer
  (`agent/chatTurns.ts`). The docked plan strip is gone; while a run works,
  workspace invalidations wait for it to settle and transcript refreshes are
  coalesced. `run["plan"]`, the task projection executors write through
  `add_task`, still exists beside it.
- A loop's closing message is the model's summary followed by
  `loop_tools.run_account`'s reading of what its runs actually committed —
  which capabilities settled units, what those units produced, and which stages
  ran with nothing to do. The account is also returned by `run_outcomes` and
  `inspect_run`, so the loop reconciles against it before it writes; a stage
  that expands no units reports success and changes nothing, which is the one
  shape a model reliably narrates as work done.
- In permission mode, a run whose context carries `review_each_stage` is asked
  before each stage runs (`audit_execution.stage_review`): continue, skip, or
  stop. An auto run never waits there.
- `planning.change_assessed` answers "does this new evidence change the plan?"
  without changing it. It declares no dependencies — reading the memorandum and
  the matrix is not depending on the capabilities that write them, and doing so
  regenerated both before answering — and requires their existence through
  readiness instead. Its answer is keyed by the basis it was made against (the
  documents' analyses, the memorandum, the matrix hashes) in
  `Planning/.delta/<basis>.json`, so the same question is answered from disk and
  a changed artifact re-asks. The framework still assesses currency nowhere: this
  is a requested outcome, off every template.
- **Revising an existing artifact is a capability, not the loop's prose.**
  `planning.rcm_revised` and `planning.apm_revised` take the auditor's words as
  their instruction (or a change assessment by `from_assessment`), and one worker
  sees the whole artifact in scope. A matrix revision returns exactly one
  decision per row — keep, revise, merge into a survivor, retire — plus any
  additions (a merge from another process must revise its survivor, or the
  absorbed row's place in the cycle is lost); a memorandum revision returns
  replacement bodies for named sections and the commit refuses any change to
  the heading set. Both are filed in
  `Planning/.revisions/` by the request they answer. Neither declares an edge: a
  matrix revision refuses a stale matrix rather than redrafting it first. Every
  row removal is recorded in `Planning/.retired_rcm.json`, and
  `planning.rcm_ready` will not add a retired risk back; only a person lifts a
  retirement. For a small, exact change the loop has `search_work_product`,
  `read_document` and the `edit_document_text` action (one passage, against the
  sha1 it read); `edit_apm`, which replaced the whole memorandum with text the
  loop wrote, is no longer offered to it. The chat reaches the revisions
  directly through the `revise_rcm` / `revise_apm` commands (goal templates
  `rcm_revision` / `apm_revision`), whose message is the instruction;
  `generate_rcm` / `generate_apm` only draft, or redraft what is out of date,
  and leave a current artifact alone — described as able to "revise", the
  old chat coordinator once chose one for "shorten the matrix", which then did nothing
  and reported success. Details in
  [docs/audit-workflow-graph.md](docs/audit-workflow-graph.md).
- The loop reloads the workspace at the top of every turn and before every child
  run. Child runs and actions commit through their own transactions, and a loop
  that kept its first copy routed a second request against the artifact as it
  stood before the first had changed it.
- What can be done to an artifact is derived, not written twice.
  `agent/operations.py` joins the action catalog's `target_kinds` to the
  capability registry's `produces` / `accepts_refs` / `redoes_named`, and
  `get_artifact` and `list_artifacts` carry the result. `redoes_named` is the
  distinction that matters: four outcomes accept a `doctest:` ref and exactly
  one of them redrafts a test that already looks usable. Registering an action
  or a capability publishes it; there is no second list to keep in step.
- The refs the loop is offered are derived too: `run_outcomes` describes
  `target_refs` from every registered capability's `accepts_refs`
  (`loop_tools.accepted_ref_forms`). The loop's tool schemas repeat no
  registry as an enum — outcomes, actions and suggestions are named in prose,
  and a wrong name is answered with the nearest right ones (`_not_available`)
  — which halved the eight loop tools' definitions. Previewing is
  `run_outcomes` with `plan_only` (the retired `plan_outcomes` name still
  dispatches to it), and `inspect_run` with no id reads the request's latest
  run, so the loop has no `get_latest_run`. A loop run that names targets
  stays with the work about them (`narrow_upstream` on the scope): a
  capability it did not request runs only if it accepts one of the named ref
  kinds and what it makes for them is missing (so the ruleset gate approves
  only the rules the named rows are tested under), and what else upstream is
  out of date — or exists but is stale or flagged — comes back as
  `left_as_is` rather than being rebuilt; `include_upstream` asks for the
  whole closure.
  Asked to run one row's tests, the closure had planned 14 outlines, a new
  cycle, a redrafted matrix and 18 promotions first. A `planning.rcm_revised` naming no
  row decides about the whole matrix and is refused until the loop has asked
  the auditor (`_guard_whole_matrix`): asked to throw the matrix away, the 6d
  spike's loop retired every row three times out of three. So does a fourth
  destructive action in one request (`_guard_destructive`), since refused the
  revision it deleted the rows one at a time instead. A test is linked to any
  criterion with `link_test_to_criterion` (`rcm:<id>` or
  `requirement:<register>/<item>`), a gap assessment names its register as a
  `requirement_register:` ref, and a skill is run as its record's `run_with`
  says (`skills.ran` with `skill:<name>` and its inputs). Registers and
  matrices are written by registered actions through `run_action`:
  create a register, add, edit and remove its requirements, add a column,
  answer a cell (`set_register_cell`, recorded as the model's; it refuses an
  auditor's cell and a gap-assessment column), create and edit a matrix, move
  rows into one, and declare the criteria sources. Each restamps what it
  wrote as the run's (`artifact_provenance.authored_by_run` /
  `edited_by_run`), since the stores stamp the editing person. What the
  auditor asks it to write that no artifact holds is a Markdown free file:
  `create_file` (its `input_refs` stamped as parents) and `revise_file`
  against the `sha1` read, or `edit_document_text` on `file:<id>` for one
  passage. A file stays a draft until a person signs it off
  (`POST /files/<id>/sign-off`); no action signs off, and the sign-off is
  outside the file's material hash.
- `max_read_turns` counts consecutive loop turns that only read. At the limit
  the loop is told to decide; at twice it the request ends saying it found
  nothing it could carry out. Reading always looks like progress and never
  commits, so a request no outcome can satisfy would otherwise spend the whole
  turn budget on it. A **chat turn is not counted**: most typed messages are
  questions, and for a question reading is the work (paging a 55-gap register
  was told to decide after 22). It is bounded as a coding agent is, by
  `max_loop_turns`, `max_tool_calls` and its token budget. In every loop the
  same read (tool and arguments) made again with nothing non-read in between
  is run again — an old result may have been trimmed from the conversation —
  and marked `repeated`; on a chat turn, a third such read draws one
  decide-now nudge, since repetition, not volume, is what being stuck looks
  like.
- Registered actions are tools the loop calls one at a time through
  `ActionExecution` (`agent/action_execution.py`) — the same ledger, target
  resolution, optimistic precondition, approval interaction, receipt and
  reconciler the action engine used, without the model-written DAG in front of
  it. `loop_tools.action_tools()` expands only high-frequency actions in
  `TOP_LEVEL_ACTIONS` (`edit_document_text`) directly into the loop's tool list,
  while every other callable registered action is inspected with
  `describe_action` and invoked through `run_action` — both derived from the
  catalog so adding an action offers it to the loop and nothing is written
  twice. `IntakeRunner` is the one retained protocol
  runner: folder intake is a
  single-unit protocol over a staged batch whose authoritative state lives under
  `Imports/`, not a capability graph over the workspace. The decision, and the
  document-test migration that deleted `DocTestRunner`, are recorded in
  `docs/agent-protocol-runner-decisions.md`.
- `WorkflowRunner` is the main capability scheduler and now serves five declared
  workflows (the fifth, `skills_workflow_v1`, runs one auditor-authored skill —
  `skills.ran` — and files its output as a free file; see below): the RCM audit lifecycle (`audit_workflow_v3`), the exploratory
  data-analysis workflow (`analysis_workflow_v1`, which infers table
  relationships, materializes only evidence-supported joins, proposes rerunnable
  analysis definitions, and executes them locally), the document-analysis
  workflow (`documents_workflow_v1`: extract, map each bounded source chunk,
  reduce, and separately await auditor review), and the standalone document-test
  workflow (`doc_tests_workflow_v2`: definition readiness, item execution, and
  separately the auditor's own disposition). `workflow_dispatch.py`
  selects the composition from the definition id the run persists. It receives a
  materialized route and registered capability executions, fans outcomes into units, and
  records `next_outcomes` for `Continue audit`. Every audit capability carries
  exactly one binding: a per-unit pipeline binding (registered worker plus
  registered executor) or a per-unit deterministic computation. A capability
  whose units are of mixed kinds — `fieldwork.executed` — binds each unit at its
  own boundary through the same binder. `audit_execution.py` owns only the
  audit-shaped glue: which worker/executor and declared context a unit uses,
  approval items, post-commit bookkeeping, checkpoint handlers, and the audit
  completion projection.
- The audit graph is 38 capabilities and is documented stage by stage —
  dependencies, readiness rules, unit expansions, per-stage context, worker and
  executor bindings, input/output shapes, budgets, and the on-disk sidecars — in
  [docs/audit-workflow-graph.md](docs/audit-workflow-graph.md). Its structure in
  one line: `sources.imported` heads the graph and the agent can never perform
  it; the document branch (`text_ready` → `pages_transcribed` → `outline_ready`
  and `pages_transcribed` → `categorized` → `segmented` → `types_classified` →
  `evidence_read` → `schemas_stamped`, plus
  `text_ready`+`pages_transcribed`+`outline_ready`+`categorized` →
  `analysis_chunks_ready` → `analysis_groups_merged` → `analysis_generated`) and
  the exploratory-analysis branch both run ahead of planning; planning is
  `context_ready` → `apm_ready` → `cycle_ready` (which also waits for
  `schemas_stamped`) → `rcm_ready`; testing is `cycle_ruleset_approved` →
  `tests.specified` → `tests.promoted_from_analysis` → `fieldwork.executed` →
  `results.rolled_up`; and findings, working papers and the report branch off
  the roll-up into `audit.verified`, the findings branch grouping its exceptions
  (`findings.consolidated`) before it drafts them.
- `routing.classify_command(...)` is the deterministic pass and it is pure: it
  reads the command dict only, and never loads a workspace, executes an action,
  or mutates state. Four cases, in order, and no model turn in any of them: a
  command whose `source` is `loop` is an `agent` route before anything else is
  read (a typed chat message, which is the loop's, and every rule below reads
  the request's words); then explicit `requested_outcomes`; then a registered
  goal template; then a lifecycle-wide phrase. Anything else is a sentence, and
  a sentence is the steering loop's. The phrase tables that used to sit between
  the last two — generation/refresh rules, target-operation markers, scope-wide
  execution, isolated-operation markers, the compound-request splitter — and the
  bounded router turn that guessed when they could not, decided nothing across
  45 recorded runs and are gone. The loop decides the same question with the
  workspace in front of it, and can ask.

### From command to execution

- `assistant_chats._process_message` resolves intent. An `act` intent calls
  `runner.start_command_run`, which enforces one live run per workspace
  (`AgentBusyError`; `AGENT_MAX_CONCURRENT` caps the process), creates the run
  document, calls `routing.resolve_route(...)`, then launches a daemon thread.
- A request is classified exactly once, and in an audit workspace
  `resolve_route` **always returns an engine**. It persists the normalized
  `run["route"]` and the selected `run["engine"]` before the thread starts, and
  installs the materialized graph for a workflow route. There is no pending
  route and no router turn left, so no routing path calls the provider.
  `clarification` is a legacy route value nothing produces any more.
  `unsupported` has one producer: an audit workflow requested in an audit plan
  workspace, which fails closed (no engine) rather than running audit
  capabilities over a plan. `routing.finish_without_engine(...)` brings a record
  carrying either to a terminal status with a reply.
- `runner._run_engine` calls `routing.dispatch_engine(...)` and then dispatches
  on the explicit `run["engine"]`. It is the one engine switch in the process: a
  top-level run reaches it on its own thread through `_execute`, and a child run
  of the steering loop reaches it inline through `run_child_run`, on the loop's
  thread — so the workspace still has exactly one worker thread and the
  one-live-run rule holds by construction. Nothing infers an engine from `kind`,
  `schema_version`, or record contents; a missing or unsupported engine fails
  closed. `_execute` guarantees the run reaches a terminal status even on a
  crash, and in its `finally` starts the next `pending_commands` entry. Control
  flows through a `RunHandle` (cancel, pause, resume, inbox, interaction
  responses) held in the `_HANDLES` registry.
- "Is this a command run?" is `store.is_command_run(run)` — a record-shape test,
  not an engine test — in `steer`, `retry_run`, and the queued-command launcher.
  It predates the engine always being known and outlived it for a better reason:
  command-ness is what the record *is*, and asking the engine would couple three
  control-surface decisions to a dispatch value none of them acts on.
- v3 derives its plan from the registry, not the model.
  `workflow.materialize(...)` takes the transitive `depends_on` closure over
  `audit_capabilities.REGISTRY`, skips any capability whose deterministic
  `readiness()` is already satisfied (content hashes detect staleness, not just
  absence), and calls `expand_units()` to fan the rest into units. Unit IDs are
  semantic, so re-expanding after a resume yields the same work.
- v2 derives its plan from one `[agent:command_interpreter]` turn that returns a
  DAG of registered action types. `ledger.append_actions(...)` normalizes
  created-target references and validates the graph; a rejected batch is fed
  back once with the specific error.
  `_drive_graph` then runs a single-threaded priority loop: pending interaction,
  then proposed action to gate, then ready action to execute.

### Scheduling, concurrency, and budgets

- Stages run strictly in dependency order. Parallelism lives inside a stage:
  `workflow.stable_all_settled(...)` fans model work out under
  `limits.max_llm_concurrency`, all-settled, and returns results in unit-ID
  order so commits stay deterministic.
- Commits are serialized and conflict-aware. Model proposals are written to
  sidecars before commit, so a crash between generation and commit resumes from
  the sidecar instead of re-billing the provider.
- Backpressure is budgetary, not queue-based: per-workspace serialization,
  `pending_commands` FIFO between runs, `max_model_turns` /
  `max_estimated_prompt_tokens` / `max_completion_tokens` (sized in
  `_install_resolution` from actual RCM, planned-test, and Q&A counts, then
  refreshed before every stage), `max_actions`, `max_waves`,
  `max_units_per_stage`, and a runtime deadline extended by time spent blocked
  on the auditor. `DefaultRunRuntime` owns the durable model-budget ledger,
  dynamic limit updates, deadline, checkpoint controls, live inbox draining,
  approval batches, and structured-interaction waits. Offline auditor
  responses are persisted before wakeup and consumed on same-schema restart.

### Model call discipline

- `agent.runtime.DefaultModelGateway.complete` is the only runner path to the
  provider. It reserves turn and token budgets through `RunRuntime` before
  calling, derives the `[agent:<stage>]` tag that drives UI labels and
  per-worker accounting, holds a process-wide semaphore keyed on
  `provider:model`, records debug telemetry, and appends hash-only provenance.
  `BaseRunner._llm_content` is the single call site every engine uses to reach
  it.
- `agent.runtime` defines the target `RunRuntime` and `ModelGateway` structural
  contracts. `DefaultRunRuntime` owns synchronized run saves, event emission,
  durable run timing, status and warning transitions, activity/model-wait
  projections, budgets, dynamic limits, deadlines, checkpoints, controls,
  inbox draining, approvals, and auditor interactions. `BaseRunner` forwards to
  that surface and owns only the shared durable *projections*: the task/stage
  plan, artifact entries, approval batches, and proposal items. `ActionExecution`,
  `IntakeRunner`, and every workflow execution adapter accept an injected
  `RunRuntime` while preserving their existing default construction. The
  domain-neutral `WorkflowRunner` receives `RunRuntime` and all scheduler
  dependencies by composition and inherits nothing.
- `documents.document_chat` accepts an injected `model_adapter` so its calls are
  charged to the same budget and provenance ledger. `doc_tests.run_item` still
  accepts one for the same reason, but no agent path supplies it any more: since
  Phase 10 a Q&A worklist reaches the provider only through the registered
  `fieldwork.document_qa` worker, and `executors.fieldwork.run_document_test`
  raises rather than making an unbudgeted call.
- The Phase 3 gate exercises runtime budgets and controls across both graph
  runners and every active leaf runner, preserves queued follow-ups after a
  terminal crash, and statically confines direct agent provider calls to
  `runtime/model_gateway.py`.
- Phase 4 completed with normalized context declarations and serialization contracts
  under `agent/context/`, plus hash-identified preset and selector registries
  that reject duplicate or unknown keys, unhashable definitions, unsupported
  source types, and invalid privacy combinations. Deterministic source and
  manifest hashes, supplied-size metrics, omission/truncation record helpers,
  and atomic per-unit manifest sidecars now keep durable context records
  content-free while bundles remain local. The resolver enforces declaration
  order, privacy, hard budgets, stable tie-breaking, and a closed provider-free
  selector set: deterministic metadata, local lexical scoring, or local
  embeddings bound to model/index hashes. The APM adapter reuses the existing
  bounded document context, methodology section index, table schema builder,
  and statistical profiler. Table candidates omit category literals, expose no
  row preview, and the context models reject `table_rows` before a bundle can
  reach a worker. Context policy is declaration-only: registered application
  capability and preset definitions are authoritative, while auditor source
  curation and explicit regeneration operate within those declarations. The
  live `planning.apm_ready` capability now declares `planning.apm`, persists
  its content-free manifest before the provider call, and supplies its pure APM
  worker only the resolver bundle. APM proposal recovery rejects sidecars when
  the capability, unit, manifest, spec, resolver, selector, prompt, worker, or
  schema identity changes. Existing usable artifacts still bypass resolution;
  explicit force resolves current candidates, and no automatic freshness
  monitoring was added.
- Phase 5 completed with immutable, hash-identified worker and executor
  contracts plus a runner-independent unit pipeline. The pipeline persists the
  context manifest before a model call, persists an exact-identity proposal
  before approval or mutation, reconciles interrupted commits, persists a
  postcondition receipt, and reevaluates readiness last. The live
  `planning.apm_ready` capability is the first vertical slice: its registered
  worker receives only the resolved local bundle, and its registered executor
  owns parent-guarded workspace mutation and auditor-edit preservation. Resume
  after proposal persistence does not rebill; incompatible context, selector,
  prompt, worker, schema, capability, or unit identities regenerate with stable
  rejection reasons. Workflow units project content-free context, proposal,
  and receipt references; the former APM caller and writer paths were removed.
- Phase 6 completed with `runtime.WorkflowRunner` as the only active capability
  scheduler. It is domain-neutral, composed with `RunRuntime` and validated
  capability executions, and has no `ActionRunner` inheritance or audit-stage
  methods. Routing lives in `agent/routing.py`. The former
  `agent/workflow_runner.py`, legacy adoption, and run-shape translation were
  deleted. Runtime import-boundary tests reject planning, RCM, document,
  finding, report, and audit-domain imports.
- Phase 7 completed with the audit lifecycle declared in exactly one place. The
  dependency graph lives in `agent/workflows/audit.py`; the capability
  declarations live in the grouped `agent/capabilities/` package, which is the
  live registry (twelve at the time, 35 today — see the audit-graph note under
  §6); and each capability's execution is a registered worker/executor
  pair or a deterministic local computation under `agent/workers/` and
  `agent/executors/`, with declared context presets in `agent/context/`. Every
  model-facing input is resolved from a declared preset, so no capability builds
  an ad-hoc prompt bundle. The transitional batch binding kind and every batch
  stage handler are deleted, not merely unused. Two recorded behavior changes:
  planning documents are chosen by a declared deterministic category rule rather
  than a model turn, and planning no longer generates document analyses as a side
  effect — every capability consumes the document material that exists, and
  Phase 9's `documents.analysis_generated` capability restores on-demand
  generation as a declared dependency.
- Phase 8 added the exploratory data-analysis workflow on the same scheduler:
  `data.relationships_inferred` → `data.join_utility_ready` →
  `data.joins_ready` → `analysis.register_ready` →
  `analysis.definitions_ready` → `analysis.executed` → `analysis.summarized`
  (the memo and the register were both added later; see the analysis-summary
  note below and the register note under §4; `analysis.profiled`, the
  population profile, was added beside the register — see the profile note
  under §4). It introduces no workspace
  collection — relationship evidence is run-durable, joins land in
  `workspace.joins`, definitions in `workspace.analyses`, and each execution
  records a bounded `last_result` (shape, verdict, the analytics service's own
  statistics, and the count of rows it flagged) rather than result data. The
  flagged rows themselves are the one exception, and they live in an evidence
  sidecar, not on the definition — see §4. Relationship facts are never
  model-generated: they come from the deterministic diagnostics in
  `agent/joins.py`, and a join is applied automatically only on a single strong
  candidate. Requests such as "perform relevant joins and data analysis" and the
  `data_analysis` goal template now route to this workflow; "run this saved
  analysis" and "pin this result" stay registered actions the loop calls.
- Phase 9 unified document analysis on the same scheduler:
  `documents.text_ready` → `documents.analysis_chunks_ready` →
  `documents.analysis_generated` → `documents.analysis_reviewed`. There is now
  exactly one chunk-map worker, one reduction worker, and one persistence
  executor; `DocumentAnalysisRunner`, the `document_analysis` engine and run
  kind, and the runner-era map/reduce prompts are deleted. A chunk analysis is
  run-local — its durable home is the unit's proposal sidecar, not a workspace
  collection — so chunk units declare the new `all_settled_parallel` barrier and
  are the first proposal-only pipeline units (`UnitPipelineRequest.executor_id`
  may be `None`). Only the reduced analysis is an engagement artifact, committed
  through the existing `Documents/.analysis` sidecars under the document's
  material parent hash and stamped with run/unit/content provenance so an
  interrupted commit is reconciled rather than repeated. The audit graph declares
  the same three generation capabilities and the scoped
  `planning.context_ready → documents.analysis_generated` edge, so planning is
  grounded in generated analyses again; with no planning-relevant document in
  scope every document capability is satisfied and no unit expands. Generated and
  auditor-reviewed remain distinct outcomes: nothing the agent does satisfies
  `documents.analysis_reviewed`.
- Phase 10 settled the two remaining leaf runners with an explicit decision
  record, [docs/agent-protocol-runner-decisions.md](docs/agent-protocol-runner-decisions.md).
  **Document tests migrated:** the standalone `doc_tests_workflow_v2` graph
  (`doc_tests.definitions_ready` → `doc_tests.executed` →
  `doc_tests.dispositioned`) replaced `DocTestRunner`, and the `doc_test` engine
  and run kind are deleted. Both graphs bind Document Test units through one
  function, `doc_tests_execution.bind_document_test_unit`, and expand them
  through one function, `capabilities.doc_tests.document_test_units`, so a
  worklist behaves identically whether an audit run or a standalone request
  scheduled it. A Q&A test therefore reaches the provider only through the
  registered `fieldwork.document_qa` worker and the declared page context, never
  through `doc_tests.run_item`'s model adapter. Nothing the agent does satisfies
  `doc_tests.dispositioned`. **Intake retained:** its authoritative state is the
  staged batch under `Imports/`, not the workspace; there is exactly one unit at
  every step; and `apply_batch` creates the artifacts rather than committing to
  existing ones. `IntakeRunner` was converted onto `RunRuntime`, the registered
  `intake.classification` worker, the declared `intake.classification` context
  preset (a new `staged_files` source type and `file_metadata` representation
  under the deny-by-default `allow_file_metadata` permission), and a
  proposal-only `UnitPipeline` unit, so its one model call is manifested,
  budgeted, and resumable without re-billing.
- Phase 11 gave every request one route and one engine. `agent/routing.py` is
  the only classifier: the goal templates and phrase tables moved out of
  `action_runner.py` into pure functions, `ActionRunner`'s defensive guard is
  now `routing.workflow_owned_request(...)` (the same classification, so the
  guard and the persisted route cannot disagree), and the bounded router returned
  exactly `workflow | action | clarification | unsupported` with outcomes
  validated against the registered workflows and `action_intent` against the
  action registry. (The phrase tables and the router turn were later removed
  outright — see the routing bullet under §3.) `store.RUN_ENGINES` was narrowed
  here, again by Phase 12, and again when the action engine retired; it is now
  `{workflow, agent, intake}`. Eight workflow-owned generators left
  the action catalog — `generate_apm`, `infer_relationships`,
  `run_document_test`, `rollup_rcm_results`, `generate_all_rcm_working_papers`,
  `generate_report`, `verify_audit_completion` — so no
  request is claimed by both engines; target-specific operations on the same
  families stayed. Removing `run_document_test` also closed the last path by
  which a Q&A worklist could reach the provider outside the registered
  `fieldwork.document_qa` worker and the run's budget. The `document_testing`
  goal template is replaced by `document_test_preparation`
  (`tests.specified`) and `document_test_execution`
  (`doc_tests.executed`). A compound request that genuinely needs both engines
  resolves to `clarification` rather than being split by a scheduler.
- Phase 12 retired v1. The fixed-stage `_Runner` pipeline (discovery →
  planning → joins → validation → analyses → dashboard → verify → summary) is
  deleted with its prompts, payload validators, fixed limits, `agent/summary.py`,
  the `analysis` engine value and run kind, and the `discovery` / `domain` /
  `custom_analyses` / `context_notes` projections. The one supported
  exploratory-analysis entry point, `POST /agent/runs` with no command, now
  starts an `analysis_workflow_v1` command run through the registered
  `data_analysis` goal template, carrying any `context.objective` as the command
  text. `runner.py` is a process layer: it creates the record, enforces the
  one-live-run rule, launches the thread, dispatches on the explicit engine, and
  imports no compute or domain module. `store.new_run` accepts only
  `kind="intake"`, and a terminal record that is neither a command run nor an
  `intake` run fails closed instead of being replayed.
- Phase 13 closed the migration. Dead delegation helpers (`llm_markdown`,
  `note_context`) were removed, the `workflow.definition` read-time default was
  deleted so a workflow record without one fails closed in `workflow_dispatch`,
  and three durable gates now hold the architecture in place:
  `test_agent_v1_retirement.py` (no v1 caller, engine, import, API response, or
  UI path), `test_agent_final_boundaries.py` (workflow definitions import only
  graph primitives; capabilities never schedule or persist; workers cannot reach
  a workspace, transaction, or run store; executors cannot reach a worker or the
  gateway; context cannot call a provider; one provider call site), and
  `test_agent_definition_of_done.py` (one test per definition-of-done bullet).
  `BaseRunner` is retained deliberately — not as a delegation facade but as the
  shared run-projection surface both engines and the intake runner write
  through.

### Known duplication

- The obsolete `ActionRunner` full-audit path and its prompt policy were
  removed in Phase 1. Broad-audit and planning requests fail closed if they
  bypass workflow routing; isolated action DAGs remain supported.
- The action ledger is domain-neutral: its audit-lifecycle switch, constants,
  enforcement helper, and catalog-specific artifact mappings have been removed.
  Action-specific reference rules live in the action catalog, while
  `workflows/audit.py` is the authoritative audit graph and
  `capabilities.REGISTRY` its live composition.

### Events and live UI

- Runs persist `run.json` and sidecars under
  `Workspaces/<id>/AgentRuns/<run_id>/`. The replayable event stream is in the
  workspace's `telemetry.db`, keyed by run, so reading forward from a cursor is
  an indexed range read rather than a scan of a growing log.
- The UI consumes SSE from `agent_routes.py`; events are replayable by cursor or
  `Last-Event-ID`.
- `useAgentRun.ts` is the shared client-side run bus for tabs and the assistant
  drawer.

### Debug telemetry

- Debug tracing is local only and lives under the workspace debug store.
- The debug console exposes:
  - LLM call records and retries
  - state transitions and snapshots
  - run timing metrics
  - causal-analysis read models
  - a replayable live event stream
- Historical runs may predate full telemetry. The debug UI explicitly shows
  gaps instead of synthesizing missing history.

## 4. Key Conventions

- Raise `WorkspaceError`, `QueryError`, `SandboxError`, `SettingsError`, or
  `AnalysisConflict` from core modules. `main.py` maps these into stable HTTP
  responses.
- Table payloads are always `{columns, dtypes, rows}` with JSON-safe values.
- Exports re-run the computation; responses stay stateless per request.
- Analytics are registry-driven. Add a backend function plus param metadata;
  the SPA form renders from metadata.
- Saved analyses are spec-not-data. They recompute against current workspace
  frames.
- A saved analysis has exactly one recorded outcome, its bounded `last_result`,
  and `app/analysis_results.py` owns that contract end to end — computing,
  bounding, recording, and classifying it. Both origins go through it: the
  auditor's Run (`POST /analyses/{id}/execute`) and the workflow's
  `analysis.executed` capability. A live recomputation is a *preview* and never
  the procedure's status.
- Spec-not-data has exactly one exception: the rows a procedure *flagged*. A
  conclusion of "2 rows are duplicated" is not reviewable until an auditor can
  see which two, so every execution retains up to
  `analysis_results.EXCEPTION_ROWS` of the analytics test's `detail` frame. They
  are stored under `Analyses/.results/<id>.json`, never on the definition —
  `Analyses/*.json` is an artifact collection whose every file is parsed on each
  workspace load. Both commit paths write them through
  `analysis_results.EvidenceWriter` as a journalled linked write, so the rows and
  the result they support share one revision. Evidence is stamped with its
  `result_sha1` and is discarded whenever the conclusion it supported is: an
  edited spec, a changed outcome policy, a deleted procedure, or a rerun that
  flags nothing. `GET /analyses/{id}/exceptions` reads it back without
  recomputing; the Data Test `exception_frame` is the precedent it follows.
- Listing analyses executes nothing. `GET /analyses` returns definitions and
  recorded outcomes; recomputation happens only where it was asked for — one
  procedure (`GET /analyses/{id}`), an execution, or an export. Reading flagged
  rows executes nothing either — it is a file read.
- The Analysis tab's Summary screen is the **EDA memo**, not a gallery of every
  procedure. `analysis.summarized` is the terminal outcome of the
  `data_analysis` template and of `FULL_AUDIT_OUTCOMES`, so a full audit writes
  it before planning reads it — while still not being a planning *dependency*.
  `analysis_execution` deliberately stops at `analysis.executed`: it exists to
  spend no model turn, and summarising is one.
  The memo is a **derived, read-only artifact**: there is no editor, no `PUT`,
  and no `created_by` ownership flip, so regenerating always replaces it and
  it cannot drift from the results it cites. The worker/executor contract is
  the modern one for this shape. There may be **several**, one per scope of
  tables (`app/analysis_memos.py`), each a native file under `Files/Analysis/`:
  a run's explicit tables pick the memo it writes, and naming none or every one
  is the engagement-wide memo, `analysis_summary:current`, into which the old
  `Analyses/.summary.json` migrates on first read.
  Its structure is fixed in code (`workers.analysis.SUMMARY_SECTIONS`, the
  required core, with `PROFILE_SECTIONS` — where the value is, how the process
  runs, people and authority — drawn between the data received and the
  findings only where the writer supplies them, and `IMPLICATIONS_SECTION`
  before the further work) and enforced by the semantic validator, which also rejects any `embed` fence
  citing a procedure the bundle did not supply — a citation that resolves to
  nothing is worse than none. Staleness is content-hashed by
  `analysis_results.summary_basis_digest`, over each analysis' `result_sha1`,
  so re-running a procedure that concludes the same thing does *not* stale the
  memo; only a changed conclusion does.
  `analysis.summary` is the one context preset that admits row-level
  engagement data, under its own `allow_analysis_exception_rows` permission —
  never `allow_table_rows`. It permits only rows a declared test already
  flagged, capped per procedure by `adapters.MAX_SUMMARY_EXCEPTION_ROWS`, and
  splits them across two sources by severity (`analysis_exceptions` for
  failures, `analysis_anomalies` for warnings) because deterministic selectors
  order candidates by reference: one source let a truncated budget drop a
  backdating failure while keeping a weekend-activity warning.
  A memo repair is a correction, not the first turn again: it is sent the
  reference sheet, the draft and the errors — not the bundle — and returns
  only the parts it changes, the rest carried from the draft. And a repair is
  never what loses a memo: where the provider cannot generate it, or it comes
  back worse than shape, the worker loop (`workers/model.py`) commits the last
  salvageable draft, as it does when the allowance runs out. A memo committed
  that way carries its uncorrected shape faults in `unrepaired`; the run warns
  and the Summary screen says so. Measured on procurement before the change: a
  draft whose one fault was a procedure argued in two sections was lost after
  two six-minute repairs failed at the provider, 189k prompt tokens in all.
- **The assertion register decides what an exploratory run tests, once.**
  `analysis.register_ready` sits between the joins and the definitions and is
  the only stage that reads every frame together. It is built in two passes and
  the asymmetry between them is the whole contract. The floor is deterministic:
  every frame is swept, every nomination that flagged rows is collected, and the
  collection is deduplicated by `analysis_semantic_id` — identity over the
  computation *and* the population, so one check reachable from six frames of a
  join family is one entry while the same spec asked of different rows stays
  several. A second fold merges what identity keeps apart only by route: the
  sweep fingerprints each nomination's flagged rows (hashed, never kept or
  supplied to a model), and entries that are one computation flagging the same
  rows from another root or join key become one entry with `also_on`, after the
  register re-runs them and compares the rows on every shared column — so the
  approver and the requester stay two even where every limit coincides, and a
  single-table check on its own table never merges with the same check read
  through another table's rows. Comparisons are identified with their columns in
  name order, so `A ≥ B` and `B ≤ A` are one analysis. On procurement this took
  the floor from 117 entries to 17. Then one `analysis.reading` turn may **keep** an entry under a better
  name, **add** an assertion no single measurement reaches, **decline** one with
  a written reason, or name what the data cannot answer at all — and silence is
  keeping. A nomination the turn never mentions is committed anyway, under the
  title and note its own measurement derives.
  That is what makes one turn over the whole engagement safe to depend on: its
  worst case is the floor it was handed, so a reading that fails after its
  repair attempt settles as `skipped` and the commit unit writes what was
  measured. Measured on the larger edition of the procurement data against the
  retired A01-A33 key, the floor alone reached 18 of 28 scoreable items with no
  model turn at all. The key is now the P-items of
  `docs/sample-procurement/FACILITATOR_GUIDE.md`, scored by
  `backend/tests/eda_answer_key.py`.
  The capability carries two units of different kinds — `analysis_reading`
  (proposal-only) then `analysis_register` (deterministic commit) — ordered by
  the sequential barrier's sorted-unit-ID rule. Neither unit id names the frames
  it covers: a stage re-expands as joins land, and an id derived from the frame
  list becomes a second, already-billed unit the moment one does.
  The register is run-durable like the relationship evidence beside it, not a
  workspace collection: it is a recomputable reading of frames that already
  exist. The reading is shown the population profile's bounded summaries
  (`data_map.profile_digest`, under `allow_analysis_aggregates`) and must argue
  a decline against them; beside its assertions it may **characterize** the
  data (a fact that changes what can be tested, and what it changes) and
  **explore** it (a question about the population, answered as an
  informational result with a chart). Its characterize and unanswerable lists
  outlive the run in `Data/.cache/analysis_reading.json`, stamped with every
  table's signature (`register.save_reading` / `load_reading`), and reach the
  memo writer as the `analysis_reading` source; the memo's "What the data
  cannot answer" section is assembled from it by code.
  `analysis.definitions_ready` is then **one** authoring unit, not one per
  frame: a single `analysis.definitions` turn answers every authored assertion
  and explore question in the register, once each, as Polars code or a declined
  reason, against the schemas of the frames they name — no catalog, no figures.
  A kept nomination is already an exact spec with its counts measured and is
  never sent there. The executor runs each answer before saving it and drops,
  and says, any that fails or returns its whole frame as exceptions.
- **The profile describes the population before anything is tested.**
  `analysis.profiled` reads the scoped tables into a data map
  (`agent/data_map.py`) — which tables hold transactions and which are masters,
  which hang many to one beneath another, the chain the one-to-one links form,
  the order the dates put the steps in and which role column records who did
  each, and which numbers are amounts, limits, quantities or codes — and saves
  the profile it calls for as ordinary analyses over base tables or a chain
  alignment recipe. No model turn: the procurement benchmark's measurements
  (`docs/sample-procurement/eda-benchmark`) came out of this pass whole. The
  descriptive tests are in `EXCLUDED_ANALYTICS_TEST_IDS`, which now means "no
  model proposes these"; `agent_analyses` still executes the profile's own,
  recognised by their `profile:` semantic id. The cycle turn receives the map's
  dated steps as `data_steps`, names which ones each cycle step is, and local
  code writes the populations; a cycle step with no dated record of its own,
  and a dated record no step names, are warned about on commit. Design and
  phasing: `docs/eda-memo-redesign.md`.
- **The memo feeds the APM.** `planning.apm` declares an optional
  `analysis_summary` source under its own `allow_analysis_summary` permission —
  planning sees the written memo, never the flagged rows behind it, and never
  `allow_analysis_exception_rows`. `apm.md` carries a matching **Data analytics
  performed** section before *Key risks and planned response*, since the risks
  are argued from it; the APM worker's existing validator enforces every
  template heading, so the section is answered for rather than optional.
  Embed directives are flattened to inline citations
  (`analysis_memo.flatten_embeds`) before planning sees them. With no memo the
  source supplies nothing and the section says so; the edge is deliberately
  *not* a graph dependency, so an APM-only request stays independent of data
  analysis.
  **The section itself is the memo's, not a paraphrase.** Where a memo exists,
  the APM executor splices it in at commit (`app/apm_analytics.py`): the memo's
  lead, what was received, the profile sections, the findings, the reliance,
  the implications and what the data cannot answer, one heading level down,
  exhibits and all, between `<!-- analytics-from-memo:<sha> -->` markers — the
  writer is told to leave one sentence there. Three readers, three forms: the
  APM page draws the exhibits (`UiMarkdownDocument`'s `exhibits` prop, through
  `analysis/ExhibitMarkdown.vue`), the Word export carries them (the
  `exhibit` hook of `markdownWord`), and every model that reads the APM — the
  planning presets, the assistant, the report — reads `apm_analytics.for_model`,
  in which the block is a capped digest, because the memo pasted whole would
  push the memorandum's own risks out of a planning budget (`current_apm` is
  48k in `planning.delta` and `planning.apm` for the same reason). The page
  reports the section as `current`, `stale` (the memo was rewritten since),
  `orphaned` or `none` (written prose), and takes the memo's section only when
  asked — `POST /planning/apm/analytics`, ownership left alone — because the
  section may have been edited by hand. Both renderers hide HTML comments and
  draw an embed they cannot resolve as the citation it stands for.
- The agent loop is the one tool loop under `agent/`. It is bounded by
  `max_loop_turns`, `max_child_runs`, `max_tool_calls`, `max_auditor_questions`
  and the run deadline, calls the provider only through `ModelGateway`, and
  changes the workspace only through child runs and registered actions. Every
  other call in `agent/` — every worker, the router, the action interpreter — is
  single-turn, bounded, and budgeted through `BaseRunner`.
  Its prompt-token cap is not the runtime's ten-thousand-a-turn default: at
  start the loop sets `max_estimated_prompt_tokens` to `max_model_turns` times
  the largest request a turn can make (system prompt, every tool definition, the
  conversation cap and one untrimmed result), unless the run already carries
  one. The gateway's estimate counts the tool definitions it sends, which on a
  loop turn are about forty per cent of the request. A loop a limit or the
  provider stops says what its runs committed, or that nothing changed.
- **Frontend foundations** live in `frontend/src/style.css` and two source
  scans hold them (`src/foundations.test.ts`, `src/icons.test.ts`). Icons are
  Lucide glyphs drawn as `aw-icon aw-icon-<lucide name>` classes — the shape
  PrimeVue's `icon` props already take — generated into `src/icons.css` from
  whatever `src/` names; run `npm run icons` after naming a new one. Buttons
  have one size (32 px, whatever `size` says); a screen has at most one filled
  button, the next step; warning, success and info never fill a button, and
  danger is outlined. Type is seven roles (`.aw-type-*`, `.page-head`,
  `.aw-label`): labels are sentence case, uppercase is for table column heads
  only, mono is for figures and identifiers only, and reading text sits at
  `--aw-measure`. Stored lower-case values pass through `format.sentenceCase`
  where they are shown. A piece of the audit file has one of five states,
  drawn by `ui/UiStateIcon.vue` as an icon and a word.
- **The written work products are documents on a sheet.** The planning
  memorandum, the EDA memo and the draft report render on
  `ui/UiDocumentSheet.vue`: a desk, an A4-width sheet, a running head, a cover
  carrying the page's own document control, and an end mark. Their running
  text is the one use of the serif (`--aw-font-serif`, role
  `.aw-type-document`). `markdownToHtml(md, { document })` draws the forms a
  report has — label and value, numbered register, process steps (an ordered
  bold-led list naming the cycle's steps), hanging labels, ruled tables,
  severities, the preliminary band, gaps, and memo citations — from the
  Markdown's own shape, and falls back to the plain rendering whenever the
  shape is not there; chat and narratives never pass `document`. Section
  numbers are computed once in `markdownOutline`, so the outline and the hung
  numbers agree. Nothing here is a prompt or template contract: the report and
  memo are assembled by code, and the memorandum's varying shapes are read as
  they come. Print goes through `ui/printDocument.ts`, which prints a copy of
  the sheet alone, in the light theme. **Export → Word document** builds a
  .docx in the browser (`ui/documentDocx.ts`; the memo's exhibits in
  `analysis/memoDocx.ts`) from the same `ui/markdownForms.ts` and
  `ui/documentUnits.ts` the sheet reads — the detection rules exist once, so
  the file and the page cannot disagree. It sets Georgia and Calibri, writes
  the running head and page numbers into Word's header and footer, leaves the
  on-screen remarks out as print does, and caps an exhibit at eight columns
  (tested first) with the rest counted in its caption. `docx` loads only on
  export, in its own chunk.
- **The memo's exhibits are SVG drawn from a result's own chart spec.** A
  profile test declares its form in its `viz` — `hbar` (bars with value
  labels, an optional reference line and breach flag), `line`, `share`
  (segmented bars), `heatmap` (wide, or long with `row`), `range`, `strip`
  (log scale) and `bridge` — and `analysis/exhibitCharts.ts` lays each out as
  marks that `analysis/ExhibitChart.vue` draws with the `--aw-chart-*` tokens
  (their own steps on the dark sheet). Layout is pure and tested as numbers; a
  spec whose columns the frame lacks lays out as `null` and the frame is shown
  as a table. `ChartView` hands the new forms to it and keeps Chart.js for
  `bar`, `line` and `pie` on the analysis pages; the memo draws every chart
  embed through it. The Word export rasterises each exhibit
  (`analysis/exhibitImage.ts`) with its paint inlined under the light theme.
  The assembler decides chart or table from the test (`_CHART_TESTS`) or an
  authored analysis's own chart (`exhibit` in its projection), and places at
  most three exhibits per profile section and one table of flagged rows per
  finding — the rest stay cited in the prose.
- Existing uncommitted workspace or code changes may be user-owned. Do not
  revert them unless explicitly asked.

## 5. Commands

```bash
# Backend deps (Python 3.12)
uv venv .venv
uv pip install -r backend/requirements-dev.txt
# Search's embedding model (66 MB; copies from fastembed's cache, or add --download)
uv run --no-project python backend/manage.py fetch-embedding-model

# Backend tests -- the whole suite, in parallel (about 4 min; 11.5 serial).
# 8 workers measured faster than -n auto's 12 on this suite's disk-bound tests.
cd backend
uv run --no-project pytest -n 8

# Backend tests while iterating -- only tests whose code you changed
# (first run builds .testmondata at full serial cost; not combinable with -n)
cd backend
uv run --no-project pytest --testmon

# API dev server
uv run --no-project uvicorn app.main:app --app-dir backend --reload

# Frontend dev server
cd frontend
npm run dev

# Frontend type/build gate
cd frontend
npm run build
```

## 6. Current Notes

- The product has moved past the older "Ask AI tab" model. The active UX is the
  persistent right-side assistant drawer backed by durable chats.
- `ProfileTab.vue` is not part of the current shipped workspace navigation even
  though profiling code still exists on the backend.
- Legacy `work_program` and legacy working-paper behavior remain only for
  compatibility and rollback paths. The active audit model is RCM-first.
- A test is a single durable record with a single source. The former
  `rcm[].planned_tests` layer is gone, and the two-pass `tests.drafted` ->
  `tests.specified` flow was merged into one capability: `tests.specified`
  decides each test's source and writes its complete executable definition —
  Polars steps, or document steps with checks/questions — in a single model
  turn per RCM row via the `tests.generate` worker/executor. Nothing durable
  is left in an intermediate `draft` status by the audit workflow (`draft`
  stays a valid status only for manually authored or historical tests). An
  RCM row carries only `test_refs`, and its `execution_rollup` is the tally
  over them (`tests`, `completed`, `passed`, `failed`, `findings`). The
  rationale is in `docs/test-capability-merge-plan.md`.
- Generation deliberately emits a narrow slice of what the stores support:
  Data Tests as multi-step Polars code under `spec.steps` (the analytics and
  validation engines, and the single top-level `spec.code` shape, stay only
  for auditor-authored tests) and Document Tests as `qa` or `vouching` only
  (the `attribute` and `review` builders always route to manual review, so
  generating them buys nothing). `SCHEMA_VERSION` is 3 and there is no
  migration — a pre-3 workspace keeps its rows and loses its planned tests.
- **Test generation reads evidence documents as schemas, not as prose.**
  `tests.generate` was the one turn that read transaction-evidence text for
  something other than reading that document, and it was the largest document
  consumer in the system — measured over the shipped workspaces, 1,026,773
  characters of evidence summaries and citations across 83 units. Its
  `documents` source now carries an evidence document's identity and its
  `document_type`; a second declared source, `evidence_schemas`, carries what a
  document of that type *states*, once per type, under
  `allow_document_schemas` and through the same `schema_catalog` projection
  `planning.cycle` uses. Planning material keeps its summary — a policy has
  no induced schema, and its prose is the thing being reasoned about rather than
  one sample of a population. The schemas are scoped to the row: the types its
  `transaction_cycle` comparisons name, else a weighted lexical match over type
  name, discriminator and field labels, else every type. Scoping is what makes
  the trade pay where documents do not collapse into a few types; unscoped it
  cost more than it saved on a 1:1 engagement. The source also moved to
  `documents.lexical_retained`: the ordinary lexical selector *filters*, and an
  identity-only candidate matches almost nothing, so it dropped 50 of 60
  evidence documents and left units able to name a policy and not one voucher.
  Retaining them raised evidence coverage above where it started — 56 documents
  to 80 on the treasury engagement, because the same budget now buys population
  instead of repetition. `documents.schemas_stamped` was already in
  `tests.specified`'s dependency closure, so no edge was added.
  Details and the measured per-workspace effect are in
  [docs/audit-workflow-graph.md](docs/audit-workflow-graph.md).
- The matrix is written against a **cycle**, and the cycle carries its own
  **ruleset**. `planning.cycle_ready` is one model turn after the schemas are
  stamped: it reads the steps out of the memorandum, places the held document
  types on them as roles, and writes the rules linking those documents — the
  anchor, the identifier join keys, and the assertions (the field-pair floor
  from `cycle_field_pairs`, proposed between types and bound to the roles the
  same response declares). The executor stores the shape and files the
  ruleset as `proposed` in one commit, and stamps the cycle with
  `schema_basis`, so a schema induced later makes the cycle stale and the
  rules are proposed again. The relationships therefore exist whether or not
  the matrix asks for linked evidence. Which approved assertions answer a
  matrix requirement is not the cycle's question: it is answered when that
  row's cycle test is written (`answers` on the test, `unsupported` on the
  response), checked by `agent/workers/cycle_rules.py`, and written back as
  `required_comparisons` in the same commit as the test. The retired
  `tests.cycle_ruleset_proposed` / `tests.cycle_linkage` turn did both halves
  after the matrix, and only where the matrix asked. The cycle's step names are
  the vocabulary a row's `process` is chosen from, so the matrix now waits on
  the evidence read through the cycle. **The memorandum is a live document**: the cycle and every matrix row
  record which memorandum they were drafted from (`apm_sha1`, and
  `planning:apm` in `workflow_parents`), but readiness never holds them stale
  against it (`capabilities.planning.LIVE_PARENTS`). An auditor editing the
  memorandum used to mark the cycle, the matrix and everything tested against
  them out of date. Bringing the plan into line with an edited memorandum is a
  request (`planning.rcm_revised`, `planning.change_assessed`); a run that
  itself redrafts the memorandum still reschedules them through
  `invalidate_on`. A reshaped cycle still stales the matrix.
- `tests.cycle_ruleset_approved` is a gate, and the two run modes part there. In
  `permission` mode it expands no unit: the stage reports from its own readiness
  and the run carries on without a cycle. In `auto` mode the auditor has
  delegated the run's approvals, so one unit makes the waiting proposal
  effective, whether or not the matrix asks for linked evidence yet. Its edge
  into `tests.specified` is partial and must stay partial — generation has
  always been able to proceed without a cycle by writing document-question tests
  instead, and making an unapproved ruleset withhold every test in the
  engagement would break permission-mode runs to serve auto-mode ones.
- **Auto mode confirms the findings its report carries.** The report takes
  only `auditor_confirmed` findings, and no stage confirmed one, so an auto
  Full audit wrote a report stating no findings over a register of drafts.
  `report.working_draft`'s binding now confirms, in `auto` mode only and
  immediately before assembly, every finding passing `support_issues` that is
  not absorbed and not in an undecided consolidation, recording
  `confirmed_by_kind: "agent"`. The report prints that beside the finding, the
  record keeps it as a `run_confirmed_findings` debt until an auditor confirms
  it themselves, and the stage's readiness is `missing` in auto mode while a
  finding is confirmable so an earlier empty report is not reused. It is the
  same delegation `tests.cycle_ruleset_approved` exercises.
- Dashboard curation is no longer a workflow stage. Arranging tiles over results
  the roll-up already produced changes how an engagement is *read*, not what it
  establishes: nothing downstream ever took it as an input, and it was already
  excluded from verification's prerequisites, which left it a leaf the
  full-audit template scheduled and nothing consumed. The dashboard and its
  tiles are untouched; only the mid-audit obligation is gone, and pinning a tile
  remains a registered action the steering loop calls.
- Exploratory data analysis is a declared workflow too. `POST /agent/runs`
  without a command no longer starts a fixed pipeline: it requests
  `analysis.executed` through the `data_analysis` goal template. There is no
  frontend caller left for that path (`useAgentRun.startRun` is deleted); the
  endpoint remains an active API surface.
- `analysis_execution` is a second goal template requesting the same terminal
  outcome (`analysis.executed`) as `data_analysis`, for "run the saved
  analyses" / "/run analyses" — the scheduler reuses whatever definitions
  already exist and spends no model turn when there is nothing left to
  propose. `data_analysis` and `table_relationships` also accept a `tables`
  run-context key (`analysis_execution` additionally accepts `analysis_ids`),
  so the Analysis tab can scope a run to what is on screen instead of falling
  into the bounded `MAX_SCOPE_TABLES` fallback and its scope-ambiguity
  checkpoint. The cap counts populations only: a table of at most
  `REFERENCE_SCOPE_ROWS` rows and a tenth of the largest is reference data — a
  policy list, a limit matrix — and is always in scope. Manual analysis execution (`POST /analyses/{id}/execute`,
  auditor-initiated) and workflow execution write through the same contract in
  `app/analysis_results.py`; a manual result's `run_id` is prefixed
  `manual_...` and opens nothing in the run drawer, unlike an agent run's id.
- Document analysis is a declared workflow, not a leaf runner. The Documents tab
  still calls `/documents/analysis-runs`, but that endpoint now starts a
  `documents_workflow_v1` command run.
- Document-test execution is likewise a declared workflow.
  `POST /doc-tests/{test_id}/run` starts a `doc_tests_workflow_v2` command run
  naming that test as a workflow target, and since Phase 11 the DocTests tab's
  own Run and Prepare buttons send the `document_test_execution` and
  `document_test_preparation` workflow templates through assistant chat. Run
  context is a per-template scope allowlist (`routing.TEMPLATE_RUN_CONTEXT_KEYS`),
  so the Run button can name its test without widening the route.
- **The audit plan (`audit_plan` workspace kind) has its own assistant.** The
  chat and the steering loop read it through the plan read tools
  (`app/audit_plan/assistant_read.py`, each collection capped with its total)
  plus the shared document tools, and change it through the plan actions in
  `agent/actions_plan.py`. Every action, command and read tool declares the
  workspace kinds it belongs to (`workspace_kinds`, default `("audit",)`); the
  loop's tool lists, the artifact operations and `ActionExecution` all filter on
  it, so neither kind can call the other's — save for `save_to_documents`
  (`agent/actions_documents.py`), which both declare: it saves files an MCP
  connector's tool returned (`mcp_files`) and pages and PDFs fetched with
  `fetch_webpage` (`urls`) to Documents as the files they are (only what a
  tool returned or the loop fetched, so nothing lands there unread), and/or a
  Markdown note
  the model writes, which never writes over a document that is not its own
  note. Plan actions carry
  `requires_approval=False` and log every change with `source="model"`, which
  the Changes tab shows as the assistant's. Locking (approving) and unlocking a
  year are not actions: they are the auditor's, on the plan page. A plan loop
  may run one workflow, `risk_assessment_workflow_v1` (`risk.revised`, the
  `/revise risk` command), whose proposal the auditor approves item by item.
- The debug console is a first-class local diagnostics surface, not just test
  scaffolding.
- PrimeVue `Select` still needs the full pointer event sequence in UI-driving
  tests; bare synthetic `.click()` remains unreliable on this machine.
