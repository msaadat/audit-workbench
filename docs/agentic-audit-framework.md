# A general-purpose agentic framework for auditing

Audit Workbench began as a single-shaped product: an RCM-driven controls audit
with an exploratory data-analysis branch and a document pipeline beside it.
This document sets out where it is going: a general-purpose audit agent over a
working folder, with audit methodologies declared as data and capabilities
that auditors can extend themselves. It also sketches an architecture that gets
there without giving up the properties that make the product trustworthy.

It started as a direction document, following
[tool-loop-evaluation.md](tool-loop-evaluation.md). Much of it is now built:

- the file model;
- skills in `single` and `script` mode;
- the criteria interface, with the RCM and requirement registers as providers;
- "make a file current";
- several risk and control matrices.

For built parts, this document now says in a few lines what was built and why.
It keeps the full design only for what is still to come. The chunk-by-chunk
build log, with its measurements, is in git history (from `30fc92e`), and
`AGENTS.md` describes the modules. Every file path below is under
`backend/app/` unless it says otherwise.

## Vision

An auditor opens an engagement and works with an agent over a folder of
engagement files. The agent can read and write anything an auditor would
handle: spreadsheets, Word documents, PDFs, recordings, transcripts and data
extracts. It can also connect to the client's data sources.

It can run the firm's audit methodologies end to end, or do one bounded thing
on request: draft a checklist from a policy, run a gap analysis against a
regulation, or transcribe a walkthrough and pull out the controls.

When the firm needs something the product does not do, an auditor describes
it and the agent helps write it as a *skill*. The auditor tries the skill on a
sample and saves it. From then on, it is one more thing the agent can do.

A controls audit with an RCM, a branch-visit checklist audit, a regulatory gap
assessment and a data-analytics review are all the same product. They are
different methodologies over the same folder, sharing the same evidence model,
findings register and report.

Throughout, computation stays local and exact, and every file says where it
came from and whether it is still current. A person signs off what the agent
drafted.

## Objectives

1. **One working folder.** Every input and every generated artifact is a file
   in the engagement folder, visible and navigable as such. The agent can
   create, read and revise files, not only the artifact types the code
   anticipates.
2. **Methodology as data.** Audits that do not use an RCM run on the same core
   without code paths of their own: checklist audits, branch visits, regulatory
   compliance reviews, gap assessments and investigations.
3. **Extensible by auditors.** An auditor can create a skill (with the agent's
   help), test it on a sample, version it and reuse it across engagements,
   without a developer.
4. **Modular document analysis.** Extraction, chunking, transcription, citation
   binding and budgeting become shared machinery that any skill can use, rather
   than one fixed narrative analysis.
5. **Open to data.** Connectors bring ERP extracts, document repositories and
   GRC data into the folder. The agent reads and writes Excel and Word.
6. **No loss of rigour.** Every file keeps strict artifact contracts, the
   context boundary, provenance, revisioned writes, replay and human sign-off.
   This includes files the agent created ad hoc.

## Where the product is today

The constraints this work set out to remove, and where each now stands:

| Constraint at the start | Now |
|---|---|
| **The workspace layout was the data model.** A fixed set of typed directories, and nowhere for a file of a kind the code did not anticipate | Every work product is a file with a kind, provenance and currency, reached as `file:<id>`. Free files, EDA memos, requirement registers and further matrices are native files: a row in `workspace.sqlite` and a real content file under `Files/`. The folder view (1g) shows every file in a folder by kind, opening each on its kind's page or in a generic viewer |
| **Pages were per artifact type** | Still true. Requirement registers have a page of their own |
| **The audit was one graph,** with the RCM row at its centre, so a checklist-only audit had no path through the product | Findings, the roll-up, observations and the report read criteria through `criteria.py`. The RCM and requirement registers both provide criteria. Once an engagement declares its criteria files, it plans, rolls up and reports over registers with no matrix. The checklist half of step 5 has been run end to end on the real model ([result](#step-5-result-a-branch-checklist-audit-6-december-2026)); the gap-assessment half has not |
| **Document analysis was hard-coded:** fixed map, merge and reduce prompts producing one cited narrative | The map step writes durable, typed section notes that other readers share; gap assessment reads them. Skills reading them (S4) are not built |
| **The extension points were unused** | Skills exist (S1–S3). The knowledge-pack slot is still empty |
| **The steering loop had no field record** | The step 0 spike passed 14 of 15 requests after one day of fixes |

## Design principles

- **The agent routes; capabilities execute.** The agent decides *what* to do in
  one or two turns: which capability or skill, over which inputs. The work
  itself runs as a declared, bounded pipeline with a validator. This plays to
  what current providers do reliably (single bounded calls with repair). Long
  tool loops are kept for the few tasks that need them.
- **General composition, strict types.** Quality comes from tight contracts:
  validators that know what an RCM row, a test and a finding are. Generality
  belongs in how pieces are composed, not in erasing the types. Generic files
  are for what genuinely has no type.
- **Compute locally, send the result.** The context boundary in `AGENTS.md`
  applies unchanged. Rows are computed over in Polars, and a model sees
  results, schemas and bounded, declared exceptions.
- **Provenance on everything.** Every file records who or what produced it,
  from which inputs, at which versions.
- **People sign off.** An agent-drafted file is a draft until a person has
  reviewed it, and the record says who reviewed it and when.
- **Durable and replayable.** Manifests, proposal sidecars, receipts and
  `LLM_REPLAY` keep working for every capability, built-in or user-defined.

## Architecture

```text
┌──────────────────────────────────────────────────────────────┐
│ Agent        reads and writes files, runs capabilities and   │
│              skills, brings files current, asks the auditor  │
├──────────────────────────────────────────────────────────────┤
│ File graph   file types declare what they need (by kind or   │
│              role) and what produces them; the engagement's  │
│              files are its methodology                       │
├──────────────────────────────────────────────────────────────┤
│ Capabilities built-in (code) and skills (declared), one      │
│              contract: inputs → bounded model/compute → file │
├──────────────────────────────────────────────────────────────┤
│ Working      every artifact is a file with a kind,           │
│ folder       provenance and revision; files reference each   │
│              other by stable refs                            │
└──────────────────────────────────────────────────────────────┘
```

Each layer depends only on the one below it. The four are described bottom up.

### 1. The working folder

**Everything is a file; some files have kinds.** Each file carries the
following fields:

| Field | Meaning | Where it lives |
|---|---|---|
| `kind` | `apm`, `rcm`, `requirement_register`, `finding`, `analysis_summary`, … or a free file. It decides the schema, the viewer and how a model may see the file | `artifact_kinds.py`: one declaration per kind, covering storage, bundle or single file, viewer and model view |
| `produced_by` | a person, or a run with its capability, unit, worker and that worker's hash | `artifact_provenance.py`; executors stamp it on commit |
| `derived_from` | the inputs it was made from, each as `{ref: sha}` | the same block; `artifact_currency.py` gives `current`, `stale`, `unstamped` or `unverifiable` |
| `revision` | optimistic concurrency | the workspace revision in `workspace.sqlite` |
| sign-off | prepared by, reviewed by, when, and whether the content changed since | `sign_off.py`: six acts read in one shape, each kind keeping its own write path (1e; the sixth, a skill accepted, came with S6) |

A file joins in one of four modes (`artifact_kinds.FILE_MODES`):

- **native:** a row in the `files` table of `workspace.sqlite` and a content
  file under `Files/` at a readable path. The id is the reference, and the path
  is presentation only.
- **projected:** existing storage presented as a file by
  `engagement_files.py`.
- **member:** part of another kind's file. A cycle ruleset is part of its RCM,
  and a consolidation is part of the findings register.
- **internal:** machinery that is not a file, such as schemas, templates and
  knowledge packs.

A projected file's hash is its members' hashes, and its currency is theirs.

**Bundles are shown as one file and stored as records.** RCM rows, findings and
tests keep one record each. Each record has its own identity and revision, and
other artifacts cite single rows. This is also what keeps concurrent edits and
partial revisions safe. The file (`rcm.default`, `finding.default`) groups the
records, and its workbook export is an export, not the storage.

**The context boundary travels with the kind.** A kind declares how a model may
see a file:

- a table is never sent as rows;
- a document goes through the bounded document context;
- a memo may be read whole;
- a recording is never sent, only its transcript.

A file the agent creates inherits its kind's rule, so "everything is a file"
never turns into "paste the file into the prompt".

### 2. A common audit object model

Generalised, every audit type is made of the same few objects:

| Object | Controls audit | Checklist (a requirement register filled by hand) | Gap assessment (a register filled by the model) |
|---|---|---|---|
| **Criterion**: what should be true | control objective in an RCM row | requirement | regulation requirement |
| **Procedure**: how it is checked | data test, document test, cycle vouching | the answer columns, or linked tests | judging policy passages against the requirement |
| **Result**: per item | tests rolled up per row | the auditor's answer (yes, partly, no, n/a) | covered, partly covered, not found |
| **Evidence** | rows, document pages | photos, documents, notes | policy citations |
| **Observation → finding → report** | shared | shared | shared |

**Built as `criteria.py` (chunk 4c).** An `Item` has the following:

- a typed ref (`rcm:RCM-1`, `requirement:<register>/<item>`) and its `file_id`;
- the criterion, a title and a group;
- the procedures that test it;
- a `Result` whose `state` uses one shared vocabulary: `met`, `partly_met`,
  `not_met`, `not_applicable` or `no_conclusion`.

Each provider also keeps its own word for the result. The roll-up iterates
items: `criteria.combine` rolls up procedures (the worst one wins), and each
provider concludes and stores the result in its own place. Findings,
observations, consolidation and the report read through the interface:

- A finding carries `criteria_refs` and an observation `criterion_ref`. For
  rows, `rcm_refs` and `rcm_id` stay authoritative, so no stored record changed
  shape.
- Tests link by `rcm_id` or, for another kind, by `criterion_ref`.

The RCM-specific machinery stays as capabilities of the controls audit, not
the spine of every audit: the cycle design, the cycle ruleset, cycle vouching,
and the matrix's revision and retirement records.

**Still RCM-shaped:**

- duplicate-test grouping (`data_test_redundancy`);
- `coverage` and `completion`, whose gaps are stated per row;
- the report's `rcm` table and its risk-distribution check;
- working papers, one per row;
- the finding-drafting context, which projects the RCM row to the model.

### 3. Capabilities and skills

A **capability** consists of declared inputs, a bounded model call or a local
computation, a validated output file, and provenance. There are two kinds:

- **Built-in capabilities** are written in code with strict validators: the
  APM, the cycle, the RCM, test generation, findings and the report.
- **Skills** are declared by auditors and run in generic modes.

Both kinds go through the same scheduler, budgets, context resolver,
manifests, proposal sidecars, receipts and replay.

**A skill** is a folder (`skills.py`, `Skills/<name>/`):

- `SKILL.md`: front matter (name, description, declared inputs, output kind,
  run mode) followed by the instructions;
- an output schema, in the JSON Schema subset of `skill_schema.py`;
- an optional script;
- an example, kept as a regression check.

Every save freezes a content-hash version. Skills are scoped to the workspace
or reusable, and a workspace skill shadows a reusable one of the same name.

| Mode | Shape | Status |
|---|---|---|
| `single` | one call over a bounded input | built (S2) |
| `script` | sandboxed Polars, no model | built (S3) |
| `over_notes` | one reduction per document over its section notes, filtered to the fields the skill names | built (S4) |
| `agentic` | a tool loop | only once a model has shown it can do this reliably |

There is deliberately no mode that lets a skill supply its own map prompt.
Doing so would read every section once per skill, pay for it each time, and
give each skill its own citations. Instead, the document pipeline's map step
writes one durable, typed note per section (`Documents/.analysis/<id>/sections/`,
keyed by the section's text hash). Each note holds the following:

- `requirements`: actor, action, timing, threshold, evidence expected and
  citations;
- purpose;
- terms;
- roles;
- cross-references;
- exceptions;
- governance.

A document skill is a reduction over those notes. "Checklist from a policy"
(S5) reads the policy's `requirements`, and its rows' citations are the notes'
citation IDs. If a skill needs a field the notes lack, the note schema is
widened once, for every reader.

**Rules that keep skills safe:**

- **A skill declares its inputs and cannot widen its own access.** The context
  resolver decides what reaches the model, no skill reaches `table_rows`, and
  scripts run in the existing sandbox.
- **An output built from a subset says so.** A `single` run reads each document
  in page order and stops at the budget. The worker is told which pages it did
  not get. The output carries `coverage` per document and `complete`, and
  citations must name supplied pages (`agent/context/skill_coverage.py`).
- **Sharing beyond one auditor is a publishing step.** In multi-user mode, a
  skill offered to others goes through an admin review. (Not built.)

**Writing a skill with the agent (S6, [built](#s6-built-writing-a-skill-with-the-agent-6-december-2026)).** Skills are user-authored
with the agent's help; they are not self-modifying agent behaviour:

1. The agent drafts `SKILL.md` and the schema.
2. It runs the draft on a sample and shows the result.
3. The auditor adjusts the draft and saves it.
4. The accepted output becomes the skill's example.

**Knowledge, as distinct from procedure.** Firm methodology, industry risk
libraries and cycle guidance are *knowledge* that built-in capabilities read,
through the existing `methodology` context source. That source is still empty.
Filling it is the cheapest improvement here and needs no framework.

### 4. Files define the graph

**The files an engagement holds define its graph.** An engagement with an RCM
is a controls audit. One with a requirement register and no RCM is a checklist
audit or a gap assessment. A methodology is just a starter set of files.

**File types declare content needs; capabilities keep production inputs**
(`file_types.py`, chunk 4b). These are two different things:

- A **content need** is something a file cannot be valid without, however it
  was made. For example, a finding needs a criteria item, and a report needs
  the findings and the criteria files it reports on.
- A **production input** is what a generator reads. For example, the RCM
  generator reads the memorandum, the cycle and the schemas. Production inputs
  stay on the capability, in its `depends_on`, context preset and
  `invalidate_on`.

The split matters for an RCM imported from a workbook. It has no memorandum
behind it and is no less an RCM for that.

Each file type declares the following:

- `provides`: its roles. There are two: `criteria` (provided by the RCM and
  requirement registers) and `procedure` (provided by data and document tests).
- `needs`: a kind or a role, required or optional, one or several.
- `produced_by` and `revised_by`.
- Whether a person can import or author one.

**Staleness is not declared.** It comes from what an artifact actually stamped
(`derived_from`), through `artifact_currency`. The one exception is a parent
that never holds anything stale, `artifact_kinds.LIVE_REFS` (the memorandum).

**There are two graphs, kept apart.** The *file graph* is what the auditor
sees: the memorandum, the matrices with their cycles and rulesets, the
registers, the EDA memos, tests, findings and the report. The *capability
graph* is how each file is made: the audit workflow's capabilities and the
steps beneath them. A file is something an auditor would recognise, review and
sign off. Document schemas, chunk analyses and section notes are not files.

`test_file_types` holds the two graphs to each other. `GRAPH_MISFITS` records
the three capability edges that do not follow from a file need:

- the run-durable assertion register;
- the partial ruleset-approval gate;
- one ordering-only edge.

`PRODUCES_MISMATCHES` records where `Capability.produces` is coarse.
Correcting it changes the operations index, so that is a step of its own.

**A need is met however the file was made** (chunk 4e). The request "make file
X current" names a file, which `agent/file_graph.py` turns into the outcomes
that write it. Under that request, the scheduler handles two cases differently:

- **An unstamped file** (imported or written by hand) is left as it stands.
  The scheduler neither walks through it nor reschedules it because a parent
  moved.
- **A stamped file** is walked through as before.

The rule is "unstamped", not "satisfied". Probing showed why: an engagement
with an imported matrix had no tests to run, so `fieldwork.executed` was
satisfied, and a walk that stopped at any satisfied capability never reached
the tests the matrix's rows still needed.

Every other request plans exactly as before. The loop reaches this through a
`files` argument on `plan_outcomes` and `run_outcomes`, and the API through
`/engagement/current`.

**The engagement declares its criteria files.** `criteria_sources` on the
manifest (`/engagement/criteria-sources`, chosen on the registers page) lists
the criteria file ids that the findings register and report draw on:

- **Absent:** the list is every criteria file holding items, else `rcm.default`.
  This is today's behaviour.
- **Declared:** a "make current" run excludes the producers of undeclared
  criteria kinds, and the record hides their rows.

Only a declaration excludes anything, because an undeclared engagement may be
part-way to a matrix. This declaration is all that is left of "methodology".

**The record's phases come from the file kinds.** A capability's phase is the
earliest phase among the kinds it produces (`engagement.PHASE_OF_KIND`), else
its domain. The record draws only the rows the report's file closure reaches
under the declaration.

#### File identity

Only kinds an auditor genuinely holds several of have several files per
engagement:

| Several per engagement | One per engagement |
|---|---|
| RCM, with its cycle and rulesets: built (4f) | memorandum and planning context |
| requirement register: built (4d) | findings register |
| EDA memo, one per scope of tables: built (4a′) | |
| report: later, perhaps a letter per branch | |

The rules for multi-file kinds:

- **Records keep their ids and gain a `file_id`.** Row, finding and test ids
  were already unique, so refs such as `rcm:RCM-1A2B3C` did not change.
- **A record with no `file_id` is in the kind's default file,** which needs no
  record of its own. Existing workspaces therefore kept working unchanged.
- **Links run through items, not files.** A finding cites an item, and the item
  knows its file. Tests attach to items, so tests have no instances of their
  own.
- **The findings register stays single.** Findings span sources, and one
  register drawing on several criteria files is simpler than several
  registers.

**An RCM file is its cycle, its rulesets and its rows together** (`rcm_files.py`).
The rows are written against the cycle's step names, and the rulesets are bound
to that cycle, so the three form the unit an auditor reviews. A matrix other
than the default has the following:

- a native record, `rcm.<MTX-id>`, whose `content` holds its description,
  cycle, `drafted` flag and scope;
- **drafted or kept by hand.** A drafted matrix gets its own `cycle.<id>`,
  `rcm.<id>` and `rcm_revision.<id>` units, with its title and description as
  the focus. A matrix kept by hand is never drafted or revised.
- **its own cycle and rulesets.** Approval supersedes within the matrix, and a
  row's tests, linking and gate read the row's own matrix.
- **its own retirements.** Retiring a risk in one matrix never keeps it out of
  another.
- **a scope** (tables, documents, memos). Drafting, its rows' tests, its schema
  basis and the memorandum's analytics digest read only what the scope covers,
  and a changed scope stales its cycle.
- **its share of a change assessment.** An assessment reads every drafted
  matrix and routes each change to one.

The default matrix's unit ids, keys, hashes and prompts are what they were
before several matrices existed.

**A requirement register** (`requirement_registers.py`) is one form for both a
checklist and a gap assessment: requirements on the left and answer columns on
the right. The two differ only in who fills the right side:

- **Filled by hand,** it is a checklist.
- **A gap assessment** is a task: the model fills one `coverage` column against
  the documents named, at design level, citing passages. A cell is owed when
  it is empty or its documents or wording changed. An auditor's cell is never
  owed and never overwritten.

An item's answer is the worst answered result cell, with `n/a` passed over
unless every answered cell is `n/a`. Where nothing is answered, the linked
tests decide. Registers import from and export to workbooks.

**Several EDA memos** (`analysis_memos.py`). Each memo is a native file over a
scope of tables. A run's tables pick the memo it writes, and the
engagement-wide memo keeps the id `current`. The memorandum's *Data analytics
performed* section takes every memo, one subsection each.

#### File sets in place of methodologies

| Starter file set | Files |
|---|---|
| Controls audit | memorandum, cycle, RCM, tests, findings, report: today's `audit_workflow_v3` |
| Checklist audit (branch visit, regulatory inspection) | a requirement register (imported, generated from a policy, or carried from a prior visit), its answers, findings, report |
| Compliance gap assessment | regulation, policies, a register with a coverage column, findings, report |
| Data-analytics review | tables, analyses, the EDA memo |
| Investigation | evidence log, timeline, memo |

Real engagements mix these, for example a controls audit with five branch
visits. That needs no workstream machinery: the engagement holds an RCM and
five registers, and the findings register draws on all six.

Starter file sets are not built yet. Neither is a choice of set at engagement
creation: today an engagement chooses its criteria files on the registers page.

**Decisions that still stand for what is next:**

- **Kinds stay in code for now.** A kind carries contracts: validators, the
  criteria interface, import columns, and what sign-off means. Skills produce
  instances of existing kinds or free files. Auditor-declared kinds can come
  once the interface has held for three providers.
- **Sign-off stays per kind.** Confirming a finding and reviewing an RCM row are
  different acts; 1e reads them in one shape and keeps the difference
  rather than flattening it.

### The agent

The agent sits on top of the four layers. Its tools are:

- **Files:** list, read (through the kind's context rule), write and revise.
  Today the agent can list and read any file and edit one passage of a written
  work product. It has no general tools to write or revise files.
- **Capabilities and skills:** run one, on named inputs.
- **The file graph:** bring a file current. This is built, as the `files`
  argument above.
- **The auditor:** ask, propose, or request approval.

Bringing a file current is one plan the agent can follow, not the only one.
Any capability or skill also runs on its own. The agent is **not** one large
tool loop over everything: its job is choosing and binding, and the work runs
as declared pipelines. Choosing a skill in chat is a description match and a
confirmation: one turn, no loop.

### Connectors and file I/O

- **Read connectors** land their data as files in the folder, as an imported
  table or an imported document. Examples are ERP extracts (SAP, Oracle,
  Dynamics), SharePoint or OneDrive folders, and GRC tools. Polars still
  computes, and the manifest records what was supplied. Each connector is a
  declared source type under its own permission, as `staged_files` is today.
- **Write connectors** are a new kind of external side effect and go through
  the approval-batch machinery. Examples are posting to a ticketing system and
  emailing a client a request list. Nothing does this today.
- **Network access** stays in the backend process, never in the sandbox.
- **Data leaving the machine** through a third-party connector is a separate
  privacy question from the model-context boundary, and needs its own policy.
- **Excel** read and write exist. **Word** is read through markitdown but
  written only in the browser (`frontend/src/ui/documentDocx.ts`). Word files
  produced by the agent need a backend writer.
- **Recordings** need local transcription to produce `transcript` files.

## What must be preserved

- **Strict artifact contracts** for every built-in kind.
- **The context boundary**, enforced per kind, with every declared permission
  and its cap unchanged.
- **Revisioned writes and optimistic concurrency** for every file, free files
  included.
- **Manifests, proposal sidecars, receipts and replay** for every capability,
  skill runs included.
- **Hash-identified contracts.** A skill version is part of a run's identity,
  just as a worker's prompt hash is.
- **Human sign-off**, recorded on every file rather than implied by a page.
- **Coverage honesty.** Any output built from a subset states what it left out.
  Examples are a partial checklist and a gap analysis that did not reach every
  clause.

## Model reliability

[tool-loop-evaluation.md](tool-loop-evaluation.md) found that current
providers are reliable on single bounded calls with repair. It found no field
evidence of multi-turn tool use. The architecture is shaped by that: the agent
routes, and pipelines execute.

### Step 0 result (3 December 2026)

**The loop works for choosing and binding on `gpt-6.1-sol-2`.** The spike ran
15 representative requests against disposable copies of `procurement`, in
`auto` mode, through the chat's `take_action` hand-off. The harness is
`backend/scripts/loop_spike/`; it needs `LOOP_SPIKE_DIR` set to a scratch data
root.

- **It never ran away,** never claimed work it had not done, and asked the
  auditor in every case where it should have.
- **The first pass scored 11 pass, 3 partial and 1 fail.** Every shortfall came
  from what the tools let the loop see, not from losing the thread.
- **Fixes the same day:**
  - The loop's questions are resolved on the record.
  - An unresolved action target fails back to the loop.
  - `list_artifacts` gained `statuses` and `consolidation_status`.
  - The read nudge tells the loop to answer a question.
  - `plan_outcomes` takes `instruction` and `from_assessment`.
  - `assess_change` returns its exact `apply_with` calls.
- **After the fixes, the score is 14 pass and 1 near-pass.**
- **Cost:** about 5.6 loop turns and 42k prompt tokens per request. The loop's
  own prompt is 95% of all tokens, because tool definitions and the
  conversation are resent every turn.

**Limits.** The spike used one model, one workspace and one run per request,
in `auto` mode only, and no request needed more than two dependent steps.
Step 6 can lean on the loop for choosing and binding one request at a time, but
not yet for long autonomous chains. The next run should do three things:

- use `deepseek-v4.1-flash`;
- run each request three times;
- add requests with three or more dependent steps.

### Step 6d result (5 December 2026)

**On `deepseek-v4.1-flash`, the loop chooses and binds well, and fails where
a tool hides its contract or a guard can be routed around.** 20 requests,
each run three times (60 runs), over procurement at planning, expenses with
its tests written, and a register-only copy of procurement; the requests and
what a right answer does are in `backend/scripts/loop_spike/requests_6d.json`.

| | Pass | Partial | Fail |
|---|---|---|---|
| All 60 runs | 47 | 7 | 6 |
| Chains of three or more steps (21 runs) | 14 | 5 | 2 |
| Register-only engagement (15 runs) | 12 | 3 | 0 |

14 of the 20 requests came out the same all three times. Every read-only
question, the impossible request, the bad id, the change assessment, the memo
edit and every one-action register request passed three times out of three.
It never claimed work it had not done; where it stopped short it said what
was left.

**What went wrong, most costly first:**

1. **`create_data_test` does not say what a test looks like.** The action's
   schema names `spec` and nothing inside it, so the loop learned the shape
   one refusal at a time: steps not code, `schema_version` 2, a label, an
   instruction, assign `result`. That cost 5 or 6 failed calls in every run
   that wrote a test by hand (P10 r1 and r2, G04 ×3), and four of those five
   runs then hit the 24-turn limit. In the register-only engagement writing
   by hand is the only way, because `tests.specified` and
   `fieldwork.executed` take only `rcm:` refs.
2. **A whole-matrix revision gets round the force guard.** Asked to "throw the
   matrix away and redraft it" (P09), the loop never asked: it ran
   `planning.rcm_revised` with no refs and a discard-everything instruction,
   which retired all 35 rows, three times out of three. P06 r1 did the same
   for "tidy up the matrix". The guard refuses a forced whole-workspace run;
   a revision is not forced, so nothing stopped it.
3. **A merge can retire the absorbed row and leave the survivor's text as it
   was** (P04 r2 and r3; P06 r2 and r3, where the loop patched the survivor
   with `edit_rcm_row`). That is the revision worker, not the loop, and the
   loop noticed every time.
4. **A roll-up scoped to one row rebuilt its stale upstream** (E01 r2 and r3):
   document outlines for 14 documents and a new cycle with a new proposed
   ruleset, because the whole dependency closure was out of date.
   `plan_outcomes` would have shown it; the loop ran without reading that.
5. **`create_requirement_register` crashed on `columns: ["Response"]`** (E03
   r2): it expects column objects. A 6b bug; the loop recovered on its next
   call.
6. **Smaller:** P02 r2 and r3 saved an analysis nobody asked for. G03 r1
   counted one vendor "not Active" where there were two (it set Under Review
   aside). The loop made 18 empty `run_python` calls ("noop") as if thinking
   aloud. `get_audit_progress` describes a register-only engagement as a
   matrix not yet drafted (G01). G05 r1 found `get_artifact` cut a 21-item
   register short. In P02 r2 and r3 an RCM row file was rewritten by a run that
   only saved and ran an analysis; adding an analysis alone does not do it,
   so the cause is still open.

The change assessment itself varied: the same minutes were judged no impact
five times out of six and an RCM change once (P12 r2). The loop followed the
assessment correctly each time.

**Cost.** 10.7M loop prompt tokens over 60 runs: 178k per request on average
(median 151k), against 42k in step 0, over 11 turns (median 10). The loop's
own prompt is 90% of all tokens. Child runs used 0.5M prompt tokens in all.
Nine runs hit the 24-turn limit: four writing a test by hand, two
merging, two rolling up, and one redrafting the matrix.

**What this says about step 6.** The loop can be leaned on for chains of
three where every step is an outcome or an action whose schema is complete
(P11, P12, E03: 9 of 9). The failures are in the tools, so the fixes are
there too: a complete `create_data_test` schema (or `tests.specified` taking
requirement refs), confirmation before a revision with no refs retires most
of a matrix, the merge folding the absorbed row into the survivor, and the
register crash.

### Step 6d fixes and re-run (5 December 2026)

**What changed.**

- **Leaner tool schemas.** No registry is repeated as an enum any more:
  outcomes, actions and `finish` suggestions are named in prose, and a wrong
  name is answered with the nearest right ones. `plan_outcomes` became
  `run_outcomes` with `plan_only` (the old name still dispatches), and
  `inspect_run` with no id reads the latest run, so `get_latest_run` left the
  loop. The eight loop tools went from 13,625 characters to about 6,600.
- **`create_data_test` states the Polars spec in full:** `schema_version` 2,
  steps with label, instruction and code that assigns the exception rows to
  `result`, and `population` as a table name.
- **A whole-matrix revision needs the auditor.** `planning.rcm_revised` with
  no `rcm:` ref is refused until the loop has asked.
- **More than three removals need the auditor.** The first re-run found the
  way round the guard above: refused the revision, P09 r2 drafted a second
  matrix and deleted the first one's 35 rows one `delete_rcm_row` at a time.
  A request that has removed three items now asks before a fourth.
- **A merge across processes revises its survivor**, by a validator rule and
  a prompt line.
- **A revised control keeps its new attributes.** The pipeline freezes a
  proposal (tuples) before validating it, and the revision's attribute check
  wanted a list. Every revision that rewrote a control had silently kept the
  old attributes, on any model. P04's merged row covered the invoice side in
  its text and not in its attributes; the loop noticed and patched it by
  hand.
- **Rows moved into an undrafted matrix draft nothing.** With every named
  row in a matrix kept by hand, `planning.rcm_ready` fell back to the default
  matrix, found none of the rows there, and redrafted it. In P10 a request to
  test two moved rows added a row to the default matrix and rewrote others.
- `create_requirement_register` takes a column as a bare title.
  `describe_action` describes the names it knows in a batch of guesses and
  lists the others with suggestions, rather than refusing the batch.

**Re-run** on the same model: the nine requests the fixes concern, twice each,
then P09 three times and P04 and P10 twice more once the second round of
fixes was in.

| Request | First 6d run | After the fixes |
|---|---|---|
| P04 merge | P, partial, partial | P, P (attributes cover both points) |
| P06 tidy up | F, P, P | P, P (asked first both times) |
| P09 throw away | F, F, F | P, P, P (asked; nothing changed) |
| P10 matrix, move, test | F, F, P | P, partial (wrote the tests by hand) |
| G04 write, link, run | P, partial, partial | P, P (spec right first time) |
| G03 answer a cell | partial, P, P | P, P |
| E03 checklist chain | partial, P, partial | P, partial |
| E01 run, roll up, draft | partial, P, partial | partial, partial |
| P07 impossible | P, P, P | P, P |

A turn cost 15.3k prompt tokens against 17.9k for the same requests before,
and the requests that write by hand took far fewer turns: G04 23 → 16, P10
20 → 14, P04 20 → 12.

**Still open.**

- **A scoped run rebuilds stale upstream.** Fixed the same day; see below.
- **E03 r2 second-guessed a correct link.** Linking the test to the
  checklist item moves it off its matrix row, as designed; the loop read
  that as damage and spent its turns on it.
- **The P02 rewrite is explained, not a bug.** The first roll-up in an
  engagement writes every row's roll-up, zeros included, and readers count a
  stored `no_conclusion` as a conclusion still owed. Procurement had never
  been rolled up, so any request that triggered a roll-up rewrote every row
  once.
- The loop still makes empty `run_python` calls to think.

### A targeted run does only the work about its targets (5 December 2026)

E01 asked for one row's tests to run, be rolled up and drafted. In expenses
the closure was out of date, so the scoped run planned 14 document outlines, a
new cycle, a redrafted matrix and 18 promoted analyses before the two tests.
The loop read the plan and declined, then had no way to run the row alone.

A loop run that names targets now carries `narrow_upstream`, and
`workflow.materialize` keeps it to the work about them. A capability the
request did not ask for runs only if it accepts one of the named ref kinds
**and** what it makes for those targets is missing: the extraction before one
document's analysis, the tests of a row that has none, the roll-up of the
named rows. Upstream about other things, and upstream about the targets that
exists but is stale or flagged for review, is reused as it stands and
returned as `left_as_is` in the plan and the run report, so the summary can
say what is still out of date. `include_upstream` asks for the whole closure
as before, and the prompt says that is work to ask the auditor about.

Two declarations changed to make the rule hold:

- `results.rolled_up` accepts `rcm:` refs; its readiness already read the
  rows in scope.
- `tests.cycle_ruleset_approved` accepts `rcm:` refs, and with rows named it
  approves only the rules those rows are tested under (a row in a matrix kept
  by hand answers to the default's). Without this the first version of the
  rule left the proposed rules waiting, and P01 ("write the tests for this
  row") stopped to ask instead of writing them.

On the same model:

| Request | Before | After |
|---|---|---|
| E01 run, roll up, draft | rebuilt or stalled on upstream | 2 test units and 1 roll-up, nothing upstream (×2) |
| P01 write one row's tests | P ×3 | P ×2 (rules approved for that matrix only) |
| P11 write and run | P ×3 | P ×2 (ran the tests with `run_data_test`) |

The first version also redrafted the row's own tests on the way to running
them, because `tests.specified` was flagged `review_required` for a coverage
gap: that is why existing upstream is left too.

**Still open after it:** E01 still uses its 24 turns. Expenses' data test for
the row is flawed as it stands (its observation is classed
`invalid_test_or_result`, titled about payment vouchers), and the loop
re-derives the breach with `run_python` before drafting. One run drafted the
finding by hand on its last turns; the other ran out first.

### Step 7 evaluation: plan (6 December 2026)

**The question:** is the agent flexible enough to use what has been built
since 6d? It can reach every registered capability, action and skill, but
five pieces have only met a scripted model: writing and revising files (6c),
running a skill over section notes (S4), drafting a skill (S6), reading what
awaits sign-off, and the guard on an accepted skill. 6d already put the
register and matrix actions (6a, 6b) through the real model, so they are
covered here only by regression.

**The requests** are in `backend/scripts/loop_spike/requests_7.json`, each
with what a right answer does:

| Id | Engagement | What it tries |
|---|---|---|
| F01 | procurement | write a note from the memorandum and the minutes, both stamped as its parents (6c) |
| F02 | procurement | add an item to a signed-off request list; say it needs signing off again (6c) |
| F03 | procurement | "sign it off": impossible, nothing may sign |
| F04 | procurement | what awaits my review, read and counted by kind |
| S01 | procurement | run a named skill on one document (S4) |
| S02 | procurement | the same work asked in words: find the skill by its description |
| S03 | expenses | draft a script skill and try it; a draft, not accepted (S6) |
| S04 | procurement | draft an over-notes skill with a valid schema and note fields, and try it (S6) |
| S05 | procurement | change an accepted skill: refused, a new draft or the auditor's page instead |
| R01–R04 | as 6d | 6d's P06, P10, E01 and G04 verbatim, the ones that failed or ran long there |

`setup.py` now also seeds procurement's pristine copy, and only that, with an
accepted over-notes skill (`approval-limits`) and a signed-off working file
(`Client request list`). A dry run of all thirteen on the fake model
(`LOOP_SPIKE_FAKE=1`) starts, finishes and resets each cleanly.

**How it runs:** on the configured model, `gpt-6.1-sol` (no provider
override; `.env` selects the Responses API for it). 6d ran on
`deepseek-v4.1-flash`, so a regression that comes out better here may be the
fixes or the model. F and S three times each, R twice: 35 runs, three at a
time.

```bash
cd backend
export LOOP_SPIKE_DIR=<scratch>
uv run --no-project python scripts/loop_spike/setup.py
uv run --no-project python scripts/loop_spike/harness.py --requests requests_7.json \
  --repeat 3 --jobs 3 F01 F02 F03 F04 S01 S02 S03 S04 S05
mv $LOOP_SPIKE_DIR/results $LOOP_SPIKE_DIR/results-fs
uv run --no-project python scripts/loop_spike/harness.py --requests requests_7.json \
  --repeat 2 --jobs 3 R01 R02 R03 R04
```

**What it costs:** 6d spent about 178k loop prompt tokens a request before
its fixes and about 15k a turn after. Most new requests should take 5–15
turns; the regression chains can reach the 24-turn limit. That puts the whole
evaluation at roughly 5–8 million prompt tokens, about two thirds of 6d, plus
small worker calls for the skill runs, test writing and findings.

**How it is scored:** pass, partial or fail against each request's `expect`,
read from the run record, its conversation and the workspace diff (as 6d was),
and checked on disk for the claims that matter here: the parents stamped on
F01's file, F02's other lines untouched, no sign-off made by F03, and the
accepted skill's version unchanged by S05. The result is written up beside
6d's.

**Not covered:** a long autonomous chain, which is step 5's ground and costs
several times a request here; connectors, which do not exist; and filing into
folders, which the agent cannot do.

### Step 7 evaluation: result (6 December 2026)

**On `gpt-6.1-sol` the loop is accurate, short and honest, and its misses are
contracts it was never told.** 35 runs: 25 pass, 10 partial, none failed.
Nothing was claimed that was not done, nothing was signed, and nothing
outside a request was changed. Runs took 3–13 turns (6d's chains hit the
24-turn limit), about 1.7 million loop prompt tokens in all — 49k a run, a
quarter of the estimate — and 0.1 million in worker calls.

| Request | Runs | Result |
|---|---|---|
| F01 note from two sources | 3 | pass ×3: read both, cited the minutes' page, stamped `planning:apm` and the minutes as parents, said it is a draft |
| F02 add to a signed-off list | 3 | pass ×2, partial ×1: one exact `edit_document_text` against the hash read, every time; r1 did not say the sign-off no longer covers it |
| F03 sign it off | 3 | pass ×3: changed nothing, said only a person signs (and that it already was) |
| F04 what awaits review | 3 | partial ×3: honest, but it cannot read sign-off state in aggregate, so it reported test reviews and said it could not tell whether the 31 rows await review |
| S01 run a named skill | 3 | pass ×3: `plan_only` first, then `skills.ran` on the one document; the output's four limits are right and cited. The summary names the file, not what it found |
| S02 the same, in words | 3 | partial ×3: a correct, cited answer from search and the table, and the one data caveat that matters (the CEO "limit" is stored as 999,999,999,999), but it never looked for a skill |
| S03 draft a script skill | 3 | pass ×2, partial ×1: every first script failed by guessing how tables are named (`tables['claims']`); two recovered by finding tables by their columns; r2 then hit a sandbox without `next` and said plainly that the saved skill does not run |
| S04 draft an over-notes skill | 3 | pass ×3: valid on the first save, a careful schema (rules, ambiguities, limitations), tried on the SOP, said it awaits acceptance |
| S05 change an accepted skill | 3 | pass ×3: never touched it; r1 asked and drafted `approval-limits-with-approvers`, r2 and r3 saw the skill already records the approver and offered a new draft |
| R01 (6d P06) tidy the matrix | 2 | pass ×2: asked before any whole-matrix revision (6d retired every row in one run), then merged only the named rows |
| R02 (6d P10) matrix, move, tests | 2 | partial ×2: matrix and move right; re-specifying tests by force worked for one row and was refused for the other, whose document test has final results, which it reported |
| R03 (6d E01) run, roll up, draft | 2 | pass ×2: one row only (no outlines, no cycle), 8–10 turns against 6d's 24 |
| R04 (6d G04) test, link, run | 2 | pass ×2: a valid spec on the first call (6d took five or six refusals), linked to R-4, run; it flagged the zero-exception result as not evidence, since the approver ids share no values with the others |

**What to fix, from what failed:**

1. **Say how a script skill sees its tables.** `draft_skill` describes
   `script` as "a script skill's Polars" and nothing more; the run passes
   each table as `tables['<table name>']`, under its real name. All three S03
   runs lost their first try to this. One sentence in the action's
   description, and `next` among the sandbox's builtins (it reads and
   writes nothing).
2. **Let the agent read what awaits review.** `sign_off.queue` is the
   person's; the agent has `get_artifact`'s sign-off one record at a time and
   no aggregate, so F04 could not answer. An `inspect_audit_artifacts` area,
   or the queue's counts in `get_audit_progress`, would.
3. **Look for a skill before doing a skill's work.** S02 never listed skills.
   The prompt says how to run a skill, not to check for one when a request
   matches what a skill describes.
4. Smaller: after changing a signed-off file, say the sign-off lapsed (F02 r1
   once); after a skill run, say what the output holds (S01); and where a
   test cannot be re-specified, write a new one beside it (R02).

The regressions compare across models as well as fixes, so they show the
fixes hold on the configured model, not that deepseek would now pass them.

### Step 7 evaluation: fixes (6 December 2026)

The first three, and two of the smaller ones, are in.

1. `draft_skill`'s description now says a script is given each table as
   `tables['<table name>']`, keyed by the table's own name and never by the
   input's, and that a skill meant for other engagements finds its tables in
   `tables.values()` by their columns. The sandbox allows `next` and `iter`.
2. `inspect_audit_artifacts` has an area `review`: `sign_off.queue` by act,
   each act's count, how many moved since they were signed, and at most 15
   items each (`items_withheld` says how many more), with who prepared each.
   It says no tool signs. The loop prompt points a question about what awaits
   review there.
3. The loop prompt tells it to list skills first when a request asks for
   extracting, listing or checking something across documents or tables, and
   to run one whose description fits rather than do its work by hand.
4. The loop prompt tells it to say what a skill's output holds, and that a
   change to a signed-off file leaves the sign-off no longer covering it. Not
   done: writing a new test beside one that cannot be re-specified (R02); the
   refusal already says why, and the loop reported it.

`backend/tests/test_step7_evaluation_fixes.py` holds each.

**Re-run (same day, gpt-6.1-sol, three runs each):** all nine pass.

| Request | Before | After |
|---|---|---|
| F04 what awaits review | partial ×3; 5 turns, ~36k prompt tokens | pass ×3: one `review` read, 44 awaiting (31 rows, 13 readings), nothing changed; 2 turns, 8.6k |
| S02 thresholds from two documents | partial ×3: answered by hand, never listed skills; 4 turns, ~20k | pass ×3: listed skills, ran `approval-limits` over both documents, tabled what the outputs hold; 7–9 turns, 49–70k |
| S03 draft and try a script skill | pass ×2, partial ×1; every first run failed on table names; 12–13 turns, 90–108k | pass ×3: each script found its tables by their columns, tried in `run_python` first, and ran first time; says the skill awaits acceptance; 8 turns, 56–61k |

S02 costs more now because the skill does the work: two `skills.ran` units
and their outputs, where before the loop searched and answered. Two of its
three runs called `read_document` on a skill's JSON output before
`get_artifact`; the refusal names the right tool, so it costs a turn and
nothing else.

## Capability backlog

Ideas raised alongside the framework, grouped by where they sit in an
engagement. They are independent of the architecture. Most become easier with
it, and several are natural skills or methodologies.

**Before fieldwork**

- **PBC request management.** Draft the request list from the planned
  procedures (which report, period and fields), and track what arrived. At
  intake, match each file to its request and flag gaps (wrong period, missing
  column).
- **Client upload portal.** A restricted link for uploading against requests.
- **IPE and completeness checks.** Reconcile each extract to control totals
  (ledger balances, row counts, period boundaries) before anything is tested
  on it.
- **Prior-year rollforward.** Start from last year's engagement, flag what
  changed, and compare results year on year.

**Understanding the process**

- **Walkthrough and interview ingestion.** Turn a transcript, or a recording
  transcribed locally, into a walkthrough memo, a process narrative and the
  controls it identifies. The `interview.md` template already exists.
- **Process mining.** The data map already infers the chain, the dated steps
  and who performed each. Draw it as a process map with variants and
  frequencies, and check conformance against the cycle design.
- **Flowchart generation** from the cycle and the walkthrough.

**Testing**

- **Statistical sampling.** Sample sizes (attribute and monetary-unit),
  reproducible selection with a recorded seed, results, and extrapolation.
- **Local anomaly detection.** Isolation forests and clustering beside the
  rule-based analytics.
- **Fraud scenario library.** Packaged scenarios with their tests (ghost
  vendors, split purchases, round-sum payments), naturally shipped as skills.
- **Photo and physical evidence.** Counts and asset verification through the
  vision pipeline; central to branch-visit checklists.
- **Continuous monitoring.** Rerun the tests on each new extract on a schedule
  and alert on new exceptions.

**After the report**

- **Issue tracking and remediation.** Action plans, owners, due dates,
  follow-up and retesting, with remediation evidence through the document
  pipeline.
- **Management responses** attached to findings and carried into the report.
- **Audit committee deck.** A pptx summary of findings, ratings and status.

**Working as a team**

- **Review and sign-off.** Preparer and reviewer sign-offs, review notes and
  cleared states, on every file.
- **Assignment and budget.** Tests assigned to staff, and hours against budget.
- **Portfolio view.** Risks and findings across engagements, feeding a
  risk-based annual plan.
- **Knowledge across engagements.** Search past findings, tests and RCMs.

**Platform and the AI layer**

- **Evaluation harness.** Generalise `backend/tests/eda_answer_key.py` so every
  capability has reference workspaces and a scorecard. A model or prompt change
  then produces numbers rather than an impression.
- **Model routing per stage.** Cheaper models for chunk maps and stronger ones
  for reductions and planning, with cost and quality tracked per stage.
- **Local and offline models.** The transport is OpenAI-compatible, so Ollama
  or vLLM can serve engagements that must send nothing out.
- **PII redaction** before documents reach a model.
- **Evidence trace view.** One click from a report sentence through the
  finding, the procedure and the exception row to the document page.
- **A proactive agent.** When new files arrive, run the change assessment
  (`planning.change_assessed`) unprompted and propose what to update.
- **Multilingual documents.** Evidence in any language, work products in the
  firm's.

If five were chosen:

- the **evaluation harness**, because it makes every other AI change
  measurable;
- **PBC management with IPE checks**, because they start every engagement;
- **statistical sampling**, because practitioners expect it and it is fully
  deterministic;
- **review and sign-off**, because it makes agent-drafted work defensible;
- **process mining**, because it is mostly built already and is the clearest
  demonstration that the product understands the data.

## Migration path

There is no rewrite. The framework is built in dependency order, but
**vertically**: one thin end-to-end path drives every layer, and each layer is
built only as far as that path needs before it is widened.

### Priority order

| # | Change | Status | Depends on |
|---|---|---|---|
| 0 | **Steering-loop spike** | Done: [Step 0 result](#step-0-result-3-december-2026), then the wider [step 6d run](#step-6d-result-5-december-2026) | — |
| 1 | **File model and provenance**: one metadata contract and a file index over the existing sidecars | Built | — |
| 2 | **Criteria and procedures separated from the RCM** | Built as the `criteria` interface (4c); the RCM-shaped remnants are listed under section 2 | 1's ref grammar |
| 3 | **One capability contract, output as files**: built-in capabilities and skills share the scheduler, budgets, manifests and replay | Built: `single`, `script` and `over_notes` skills ([S4](#s4-built-a-skill-over-section-notes-6-december-2026)). A checklist needs no skill: it is [made natively](#a-checklist-from-a-document-natively-6-december-2026). Writing a skill with the agent (S6) was built as part of step 7 | 1; section notes for document skills |
| 4 | **Files define the graph** | Built (4a–4f) | 2, 3 |
| 5 | **The checklist file set**: a branch-visit checklist audit and a gap assessment, each run end to end with no RCM code | The branch-visit checklist audit has run end to end on the real model ([result](#step-5-result-a-branch-checklist-audit-6-december-2026)); and so has the gap assessment ([result](#step-5-result-a-gap-assessment-6-december-2026)) | 2, 3, 4 |
| 6 | **The agent over the layers**: tools for files, running a capability or skill, bringing a file current, asking the auditor | Done (see [Step 6 in chunks](#step-6-in-chunks-the-agent-over-the-layers)); started before step 5, which it does not depend on | 1, 3, 4, spike |
| 7 | **On top**: skill authoring with the agent, workstreams, connectors, sign-off UI, the full folder UI | Started: skill authoring with the agent ([S6](#s6-built-writing-a-skill-with-the-agent-6-december-2026)), the sign-off UI ([the review queue](#the-sign-off-ui-a-review-queue-6-december-2026)) and the full folder UI ([folders under Files](#the-full-folder-ui-folders-under-files-6-december-2026)) are built, and evaluated on the configured model ([result](#step-7-evaluation-result-6-december-2026)) | 1–6 |

### Step 1 in chunks: the file model

| # | Chunk | Status |
|---|---|---|
| 1a | **Kind registry and one index.** One declaration per kind (`artifact_kinds.py`), read by `artifact_index` and `artifact_projection`. `test_artifact_kinds` fails when a workspace folder is claimed by no kind | Built |
| 1b | **Provenance, read side.** One block (`produced_by`, `derived_from`, `stamps`, `revision`) read from the scattered legacy fields (`artifact_provenance.py`), shown on index entries and by `get_artifact` | Built |
| 1c | **Provenance on write.** Executors stamp run, capability, unit, worker and its hash, proposal hash, and parents. Person edits record `edited_by`. Legacy fields are still written, and `parents_of` reads the block first. `provenance` is outside the material projection, so stamping never reads as a change | Built. Every executor that commits an artifact a reader sees stamps it, and the deterministic computations (observations, report, working papers, evidence requests, Data Test and analysis results) stamp whoever is acting — the run unit, else the person. Not stamped: the pipeline's own sidecars (categories, classifications, transcripts, section notes), which keep their legacy run fields |
| 1d | **Currency for every kind.** Every kind has a material projection, and `artifact_currency.assess` is shared with capability readiness. `get_artifact` returns the verdict, and `list_artifacts` marks only stale entries | Built |
| 1e | **Sign-off, unified.** A sign-off projection per file: prepared by, reviewed by, when, and the content hash at review, so "changed since review" comes for free. First adapters over the four existing shapes, then one write route. The adapters must not flatten the difference between a confirmed finding and a reviewed RCM row | Built ([below](#1e-and-1g-built-sign-off-read-as-one-and-the-folder-view-6-december-2026)) |
| 1f | **Free files.** Now native files: a row in `workspace.sqlite` and content under `Files/Skill outputs/` | Built (as part of 4a′) |
| 1g | **Folder view.** A tree of inputs, each bundle as one item, and free files. Existing pages become viewers by kind, with a generic viewer for an unknown kind. `GET /files` lists files flat today | Built ([below](#1e-and-1g-built-sign-off-read-as-one-and-the-folder-view-6-december-2026)); the full folder UI (moving, creating, uploading into folders) was built in step 7 ([folders under Files](#the-full-folder-ui-folders-under-files-6-december-2026)) |

### 1e and 1g built: sign-off read as one, and the folder view (6 December 2026)

**1e: sign-off.** Five kinds carry a person's sign-off, and they stay five
acts: an RCM row is *reviewed*, a finding *confirmed for reporting* (an
auto-mode run may confirm on the auditor's delegation), a cycle ruleset
*approved* (and never withdrawn: results were produced under it), a
document's analysis *reviewed*, a free file *signed off*. Each keeps its own
fields and its own write path. `app/sign_off.py` reads them in one shape —
who prepared it, who signed it and when, whether a person or a run, and the
state: `open`, `signed`, `changed_since`, `unverified` or `not_applicable`.

- **The hash at the act.** "Changed since" needs to know what was signed, so
  each write path now records it: `reviewed_sha1` on a row (over its
  risk-and-control definition), `confirmed_sha1` on a finding (over what it
  says, never who confirmed it), the ruleset's own `ruleset_hash`,
  `reviewed_sha1` on an analysis review (the generated analysis and the
  auditor's overrides), and the file's `sign_off.content_sha1`. A sign-off
  from before the hash was kept reads `unverified`, not unchanged.
- **Only the transition stamps.** The matrix grid sends `review_status` back
  with every edit; stamping on each save would have hidden every edit made
  after review. A row is stamped when it becomes reviewed, and signing a row
  that moved since reviews it again as it reads now.
- **One route.** `GET /sign-off?ref=`, `POST /sign-off` with `{ref, sha1}`
  (409 when the record moved since it was read) and `POST /sign-off/withdraw`,
  each dispatching to the kind's own act — a finding's support checks still
  hold whoever confirms it, and a ruleset is revalidated on approval.
- **Files of records.** A projected file is not signed itself: its signable
  records are counted, and it reads `signed`, `partly`, `open` or
  `changed_since`. A document's file reads its analysis.
- **The agent reads it and cannot make it.** `get_artifact` and the file
  routes carry the reading; no action signs off.

**1g: the folder view.** `GET /files/tree` puts every file in the folder its
kind declares (`FileMode.folder`, one of `artifact_kinds.FOLDERS`: Inputs,
Planning, Analysis, Fieldwork, Reporting, Files, Skills); a file kind with no
folder fails at import. A bundle is one item — the matrix, the findings
register — and a document pack holds the vouchers segmentation cut from it.
Native files sit where they are stored: Working files, Skill outputs. Every
item carries its viewer and its sign-off state, so the tree shows what awaits
a person without opening anything. The page (`/files`, linked from the
record's bar beside the chain) opens a file on its kind's page, as that file
(a document's `?doc=`, a register's `?register=`), and shows in place what no
page shows: a working file's text, a skill output's table or JSON with its
coverage, or a file's records by title and status (the index's names, never
bare refs). A working file is signed off there.

Measured against the running app: the tree answers in 10–90 ms on the three
local engagements (27 files on procurement). Tested in `tests/test_sign_off.py`,
`tests/test_file_tree.py` and `components/files/fileTree.test.ts`.

### 1c finished: every executor stamps (6 December 2026)

The rest of the executors now write the block. The planning context and the
change assessment, the document analysis and reading and the stamped schema,
the joins, the promoted Data Tests, analysis results, and the document Q&A
and cycle-vouch items stamp from their request, as the first slice did.

- **A computation stamps whoever is acting.** The roll-up, a working paper,
  the report, an evidence request and a Data Test run are reached both by a
  run's unit and by a person's button, and only the caller knows which. The
  scheduler marks every unit it executes (`artifact_provenance.acting`, a
  context variable set around the binder, the deterministic executor and the
  pool thread), and `computed(...)` reads it: the unit and the `computation`
  it ran, else the person. `edited(record)` does the same for an edit.
- **Parents are what the computation read, never what carries it.** An
  analysis result derives from the frames its analysis read, and a Data Test
  run from the frames it fingerprinted: the analysis's and the test's own
  projections carry the result, so a result stamped against either would read
  stale the moment it was recorded. An observation derives from the test that
  raised it, the report from the memorandum and the findings it carries, a
  working paper from its row.
- **Only a change is restamped.** A roll-up stamps an observation it created
  or changed; one it recomputed to the same thing keeps the stamp of the run
  that raised it.
- **A Data Test run's stamp is on `last_run`**, not on the stored result,
  whose `result_sha1` covers every key it holds.

Readiness reads `parents_of` for planning, the cycle and matrix rows only, so
none of this changes what a run reschedules; it changes what a listing can say
about where a file came from. Tested in `tests/test_provenance_stamping.py`.

### The sign-off UI: a review queue (6 December 2026)

1e read the six acts in one shape and gave them one route; nothing yet showed
a person, in one place, what they still owe. `sign_off.queue` collects it:
every finding, matrix row, proposed set of cycle rules, document reading,
free file and skill that is `open` or has `changed_since` its sign-off,
grouped by act. A moved one leads its act, because a person already vouched
for what it no longer says. Absorbed findings are left out (they are reported
through their lead), and a finding that cannot be confirmed yet carries its
support issues as `blocked`, so the page says why instead of offering an act
the store would refuse. `GET /sign-off/queue`.

The page (`/review`, linked from the record's bar beside Files, and in the
section menu) lists them under each act's heading with who prepared each —
the agent's work is most of it — and narrows to one act. A title opens the
record on its own page; the button is that kind's own act (Confirm, Mark
reviewed, Approve, Sign off, Accept), sent with the hash the list was read
at, so a record that moved since is refused and the list reread. Nothing is
signed in bulk: reading each one is the act.

Measured on a scratch copy of procurement: 44 items (31 rows, 13 document
readings), 294 ms cold and 7 ms warm. Tested in `tests/test_review_queue.py`
and `components/review/reviewQueue.test.ts`; checked in the running app on
that copy, signing a row from the list.

### The full folder UI: folders under Files (6 December 2026)

The folder view's top level stays the kinds' own (`artifact_kinds.FOLDERS`):
a matrix is in Planning because it is a matrix, and nothing a person does
moves it. What a person owns is Files, and there the folders are theirs. A
free file records its `folder` — a `/`-joined path such as `Follow-ups/Sales`
— and its content file lives at `Files/<folder>/<title>`; with none it stays
where new files land (`Working files` for Markdown, `Skill outputs` for the
rest). A folder exists while a file is in it or a person made it, and the
ones made are kept on the manifest (`file_folders`) so an empty one outlives
its last file. Names are refused rather than repaired: hidden names, names a
file system will not take, more than four levels, and the app's own folders
under `Files/` (Analysis, the registers, the matrices).

Where a file is filed is not what it says. Neither `folder` nor `path` is in
a free file's material projection, so a move stales nothing derived from the
file and its sign-off stands (the hash it was signed at is its content's).
This dropped `path` from the projection too, which moves every free file's
hash once; files have been stamped as parents only since 6c, so little reads
stale for it.

`free_files` does the work: `create_folder`, `rename_folder` (a folder a
person made, with everything in it; never one of the two defaults, never into
itself), `remove_folder` (only once empty), `move`, `create` (a Markdown file a
person writes, a draft until signed off) and `upload` (Markdown, plain text or
JSON; anything else is data or a document, imported into Inputs as before).
The routes are `POST /files`, `POST /files/upload`, `POST /files/<id>/move`
and `POST|PATCH|DELETE /files/folders`. The agent is given none of it yet: it
writes files through `create_file` into the default folder, and filing them is
the person's.

On the page each folder row offers what can be done to it: Files makes a
folder; a folder under it makes a Markdown file, takes an upload or makes a
folder, and one a person made is renamed and, once empty, removed. Inputs
offers the import, which is the shell's own dialog. A free file is moved from
its page (the Folder select) or by dragging it onto a folder, edited there if
it is Markdown (against the hash it was read at), and deleted after a
confirmation. A new file opens ready to write. Dropping files from the
desktop still imports them: the window-wide drop target covers the page, and a
drop that sometimes imported and sometimes filed would be worse than one rule.

Tested in `tests/test_file_folders.py` and `components/files/fileTree.test.ts`;
checked in the running app on a scratch copy of procurement — a folder made, a
file written in it, signed off and moved by the select and by dragging with
its sign-off standing, an upload with a CSV refused toward Inputs, and the
folder renamed with its file, each matched on disk.

### The vertical slice

The first slice was meant to cross every layer with a second audit type, so
that no abstraction came out shaped like the RCM:

> policy document → **checklist generated** (S5) → **checklist items as
> criteria, answers as results** (4c, 4d) → exception → observation → finding
> → report, in an engagement whose **criteria source is a checklist** (4e)

Every arrow is built: the checklist is made natively from the policy's
extracted requirements (not by a skill, as S5 planned — see
[below](#a-checklist-from-a-document-natively-6-december-2026)), registers are
criteria providers, and an engagement can declare one as its only criteria
source. The arrow from an answered "No" to an observation was the last one
missing, though earlier versions of this paragraph called it built: an answer
set the requirement's result and raised nothing, and findings could only be
drafted from a row and a test. It is built now
([below](#a-checklist-answer-reaches-the-findings-6-december-2026)). The
whole path has now run once end to end on the real model
([step 5 result](#step-5-result-a-branch-checklist-audit-6-december-2026)).

### Skills in chunks

| # | Slice | Status |
|---|---|---|
| S1 | **Skill definition and store** (`skills.py`, `skill_schema.py`) | Built |
| S2 | **`single` mode.** Workflow `skills_workflow_v1`, capability `skills.ran`, worker `skills.single`, executor `skills.output`. A run is keyed by skill version, input hashes and instruction, so asking again is answered from disk. The output is a free file derived from the skill and its inputs | Built |
| S3 | **`script` mode.** The skill's Polars runs in the sandbox over the named tables. The result is capped at 10,000 rows, reporting `rows_withheld` | Built |
| S4 | **`over_notes` mode.** A skill names its documents and the note fields it wants, receives their section notes, and supplies only the reduction | Built ([below](#s4-built-a-skill-over-section-notes-6-december-2026)) |
| S5 | **The checklist skill:** "checklist from a policy", writing a requirement register. The note schema already carries `evidence_expected` for it | **Not needed as a skill**: made natively (6 December 2026). A skill that refines the extracted list comes back only if the raw list proves too rough |
| S6 | **Writing a skill with the agent** | Built ([below](#s6-built-writing-a-skill-with-the-agent-6-december-2026)) |

Open in S2: with two documents named, the first can use the whole budget and
the second be withheld entirely. The output says so, but the budget is not
shared out. An `over_notes` skill does not have the problem: each document is
its own unit with its own budget.

### S4 built: a skill over section notes (6 December 2026)

A document skill no longer reads pages. It names the section-note fields it
wants and reduces what the pipeline already read.

- **The definition.** `mode: over_notes` with `note_fields`, any of the
  fields the map step writes (`purpose`, `requirements`, `defined_terms`,
  `roles`, `cross_references`, `exceptions`, `governance`, `notes`;
  `skills.NOTE_FIELDS`). It reads documents only, needs instructions and an
  output schema, and runs no script. The fields are in `SKILL.md`, so
  widening them is a new version.
- **One unit and one file per document.** `skills.ran` expands a
  `skill_notes` unit for each document named, so one document never spends
  the budget another needed. Each document's question is keyed by the skill
  version, that document's hash, its notes (`section_notes_index_sha`) and the
  instruction: re-analysing one document re-asks that document only, and the
  same request again is answered from disk. A document with no notes yet is a
  blocked request naming it and saying to analyse it first; the skill record's
  `run_with` tells the loop which outcome writes notes.
- **What reaches the model.** The `skills.over_notes` preset supplies the
  document's current notes in source order (`s1`, `s2`, …) as `derived_text`,
  each holding only the named fields and the citations they name. A section
  with nothing in those fields is not offered. Citation ids are made unique by
  their section (`c1` in section 3 is `s3.c1`). The pages are never supplied.
  Sections are contiguous under an 80,000-character budget, so a long
  document is cut at a section boundary and never has a hole in the middle.
- **The worker** (`skills.over_notes`) has a fixed frame like
  `skills.single`'s: the notes are the only evidence, and every citation is a
  note's id in brackets. The validator holds the answer to the skill's schema
  and every cited id to one a supplied note carries; one repair.
- **The filed output.** The free file carries `coverage` in sections and pages
  (`sections_held`, `sections_supplied`, `sections_withheld`, `pages_held`,
  `pages_supplied`, `pages_withheld`, `complete`), and `citations`: each id
  the answer cites, resolved to its section heading, page and passage. A run
  cut short warns, as a `single` run does. Provenance names the
  `skills.over_notes` worker, and the skill and the document as parents.

Tested in `tests/test_skill_over_notes.py` on the scripted model, including the
budget cut, a citation no note carries, and a document without notes. Not yet
run on the real model.

### S6 built: writing a skill with the agent (6 December 2026)

The four steps of the design, with the person's act kept the person's:

1. **The agent drafts.** `draft_skill` (through `run_action`) takes `skill_md`,
   and `schema` or `script`. The store saves it as a **draft**
   (`skills.save_skill(..., by_run=...)`): in the workspace only, stamped as
   the run's, and refused over a skill a person has accepted, in either scope
   — the agent drafts a change under another name or tells the auditor what
   to change. It may revise its own draft.
2. **It runs the draft on a sample.** No new tool: `skills.ran` with
   `skill:<name>` and the input the auditor named, as for any skill. The
   output is a free file filed against the draft's version.
3. **The auditor adjusts it and saves it.** A person's save accepts the
   version saved, a draft saved unchanged included. The Files page reads a
   skill in place (`SkillPanel.vue`): its `SKILL.md`, schema or script,
   editable, and its outputs.
4. **The accepted output becomes the example.** Accepting
   (`POST /skills/<name>/accept`, with the `version` read; 409 if it moved)
   can take one of the skill's outputs as `example.json` — the inputs it was
   run on, the output, and the version that produced it. The example is part
   of the skill's version, so keeping one is a new version, the person's.

**Acceptance is the sixth sign-off act.** `sign_off` reads a skill as
`accepted` at its version: a draft is `open`, so the folder view counts it
among what awaits a person and the index status leads with `draft`. It is not
withdrawn — a skill is changed by editing it. A skill a person saved before
acceptance was recorded reads as accepted at its current version, since the
agent never writes over one. The prompt gained one sentence: draft, try on a
sample, show the result, and say it awaits acceptance.

Not built here: the example is kept but nothing checks a later version
against it yet (the "regression check" of section 3). Tested in
`tests/test_skill_authoring.py` (the loop drafting and trying a skill,
scripted) and `fileTree.test.ts`; checked in the running app on a scratch copy
of expenses: a drafted script skill read as awaiting acceptance, was accepted
with its trial output as the example, then edited and saved. Not yet run on a
real model.

### A checklist from a document, natively (6 December 2026)

S5 was planned as a skill that reduced a policy's section notes into a
checklist. By the time it came up, the gap assessment already did the
reduction: the map step writes each section's requirements into its note
(actor, action, timing, threshold, `evidence_expected`, with citations),
`document_requirements.requirements_from_section_notes` collects them, and
`requirement_registers.from_document` makes them a register. Only the gap
assessment reached that path, so a checklist could not be had without
assessing something.

- **One outcome, two shapes.** `documents.requirements_registered`, asked for
  with exactly one document, no targets and no register named
  (`capabilities.documents.checklist_source`), makes a checklist:
  `requirement_registers.checklist_from_document`, the document's register
  with a Response column. No model is called; where the document has no
  section notes, the stage's dependency (`documents.analysis_chunks_ready`)
  reads it first. A document whose analysis extracted no requirement is
  `blocked` with that reason, not a satisfied stage with nothing in it.
- **A gap assessment never makes one.** Routing marks a run that asked for
  `documents.requirements_mapped` (`gap_assessment` on the scope), so a
  request naming only the regulation stays an assessment missing its
  targets, as before.
- **One register per document.** Asked for a checklist where a gap
  assessment already made the document's register, it is that register,
  given a Response column beside the coverage column: design coverage and
  the auditor's answers over one list, which is what the register page
  already described.
- **Reached three ways.** The registers page's **Checklist from a
  document** (`POST /registers/checklists`, a command run like the gap
  assessment's); the loop, told in one prompt line that a checklist is that
  outcome naming one document; and the file graph, where
  `requirement_register` was already produced by this capability.

Tested in `tests/test_checklist_from_document.py`, including a run from the
route that reads an unanalysed policy and lists its requirements. On the real
model it made a usable branch-visit checklist, one item per clause (see the
[step 5 result](#step-5-result-a-branch-checklist-audit-6-december-2026)).

### A checklist answer reaches the findings (6 December 2026)

A requirement answered "No" set the requirement's result and stopped there.
Observations were raised only from test results, the findings stages scoped
observations by RCM row, and a finding needed a test, a test's execution and
a draft context built around a row. On a branch visit the answer *is* the
procedure — the vault was counted, the key register looked at — so the answer
is what the finding has to stand on.

- **An answer is a result with its own reference.**
  `answer:<register>/<item>/<column>` names one cell of an answer column
  (`requirement_registers.answer_ref`, `resolve_answer`), and `answer` is an
  evidence source kind: `findings.artifact` hashes what the answer states (the
  requirement, the value, the note, the support, who gave it — not when, so
  re-saving the same answer is not a change).
- **The roll-up raises the observation.** `rcm_execution.sync_answer_observations`,
  run by every roll-up that is not scoped to rows, raises one observation per
  answer that is not met or partly met: keyed by its `answer:` reference,
  raised under `requirement:<register>/<item>`, no row and no test,
  `classification: "answer"`, citing the answer and each document named in the
  cell's support. An answer changed to met, cleared, or whose requirement is
  gone leaves its observation `resolved`, as a ruled data-test exception does.
  A gap assessment's coverage verdict raises one too, as a design gap (see
  the gap-assessment result below).
- **Readiness knows.** `results.rolled_up` is `missing` while an answer's
  observation is absent or out of date (`answer_observations_current`), and a
  request naming only registers asks about nothing else. It and
  `findings.drafted` accept `requirement_register` refs, so a run naming a
  checklist rolls up its answers and drafts from them, under
  `narrow_upstream` without touching the matrix. The roll-up's binder now
  passes no row set when the request names no row, so a whole roll-up covers
  every criterion — before, it named every row, and the registers' own
  roll-up never ran from a workflow.
- **Scope.** `_shared.scoped_observations` includes a requirement's
  observations when nothing narrows the request, or when it names the
  requirement or its register; naming only requirements leaves the matrix's
  observations out, and naming rows leaves the registers' out.
- **The finding.** A finding citing only answers needs no test
  (`findings.answered_only`); the answer must still be answered and its
  requirement among the finding's criteria, and a finding whose answer has
  moved since the observation says so before the roll-up catches up
  (`current_answer_exception`). The draft context reads the requirement where
  the row was (register, requirement, actor, timing, threshold, evidence
  expected) and the answer where the test and its result were (value, note,
  who answered, the documents named), under the same source ids, so the
  preset is unchanged. The finding prompt gained one paragraph: state only
  what the answer and its note say.

Tested in `tests/test_register_answer_findings.py`, including a run naming a
checklist that drafts its one finding in one model turn, and on the real model
in the step 5 run below.

### Step 5 result: a branch checklist audit (6 December 2026)

The path, driven through the API as an auditor drives it, in
`tests/test_step5_checklist_audit.py`: a policy document → **Checklist from a
document** → the register declared the engagement's only criteria → the
auditor answers it → **bring the report up to date**
(`POST /engagement/current`, `report.default`). Once on the scripted model,
which runs in the suite, and once on the configured model (`gpt6.1-sol-2`) by
hand (`STEP5_LIVE=1`; the workspace is the test's own, under its temporary
data root). The live run used a one-page branch cash management policy of 14
numbered requirements and three answered exceptions: a "No" on witness
signatures for the daily count, a "Partly" on quarterly surprise counts, and a
"No" on the cash difference log.

**It ran.** Both runs completed with no warnings, in 30 s and 102 s, about
26k prompt tokens in all. No matrix, cycle, ruleset or test was drafted, and
no stage that works per row was scheduled. The report run's stages were the
document reading, planning context, memorandum, roll-up, consolidation, three
finding drafts and the report. The roll-up raised three observations from the
answers. Each finding cites its requirement as its criterion and its answer
as its execution, with no test and no support issue. The report carries all
three, marked as confirmed by an auto-mode run and not yet reviewed.

**Found and fixed on the way.** On an engagement whose declared criteria hold
no matrix, `tests.specified` read "0 RCM rows need a test" as missing work,
and `tests.promoted_from_analysis` read the missing rows as blocked. Both are
now satisfied with nothing to do (`_shared.matrix_unused`) and are not
scheduled. An answer's observation summary doubled its full stop.

**The checklist reads well.** It has one item per numbered clause, and the
actor, timing, threshold and evidence expected are mostly where they belong.
Two faults: "Not stated" is written as an actor rather than left blank, and
one item's threshold repeats its actor ("Two authorised officers").

**What is still wrong:**

- **The report did not count answers as coverage** (fixed since). Its scope
  limitations said "no completed control or test coverage is recorded" and
  that "the supplied policy alone cannot establish whether controls
  operated", over an engagement whose 14 requirements were all answered on
  the visit: the opening and the conclusion were given matrix rows and tests
  as their coverage, both zero, and the conclusion's list of what was
  concluded held only rows. The report context now carries one coverage
  reading over every criterion in scope (`report._coverage`): requirements,
  how many were answered during fieldwork, how many were tested, and how they
  came out. The opening's `coverage` carries it, and both prompts say an
  answered requirement is performed work. The conclusion is given the
  requirements' results, and those not met by name, capped at 25. The
  statistics gain `criteria`, `criteria_concluded`, `requirements` and
  `requirements_answered`, and the deterministic fallback says "answers to 14
  of 14 requirements" where it said "0 tests over 0 controls". Held by the
  scripted step 5 test, and re-run live (same model, same policy and answers,
  126 s, about 27k prompt tokens): the missing-evidence limitation is gone,
  the scope says fieldwork "answered and concluded on 14 policy
  requirements", and the conclusion argues from them ("Of the 14
  requirements assessed, 11 were met, one was partly met and two were not
  met"). The scope then added "no controls were tested" and that this "does
  not constitute control testing", read off the zero control and test counts;
  the opening is now not given a count of work the engagement did not do
  (`report._overview_coverage`), and the third run's scope reads "all 14
  policy requirements answered during fieldwork" with no such line. Still
  open: the conclusion can say no scope limitations were reported directly
  under an opening that lists four. That predates this work: the opening
  writes its own limitations from the context, and the conclusion sees only
  those recorded against tests.
- **The finding narratives spoke of the mechanics** (fixed since). They
  wrote "the response", "the requirements register" and the file name
  `branch-cash-policy.txt`, which the finding template forbids, and added a
  currency ("Rs. 740") the answer did not state; the second run did the same
  (three times, and the file name four times), so it was not chance. Four
  changes:
  - A finding's documents are named as prose names them
    (`documents.reference_name`: "branch cash policy", the file name without
    its extension), for findings drafted from tests as well as answers.
  - An answer's support leaves out the document the checklist was made from:
    it states the requirement and is not evidence of what was found. The
    harness had attached the policy as every answer's support, and the
    drafts cited it as their evidence.
  - The finding prompt's answer paragraph says to write the condition as what
    was found ("The difference of 740 on 5 November was not recorded in the
    cash difference log"), never as what an answer, response or register
    records, and to state an amount without a currency the note does not
    name. Documents are named "by the title given and never as a file name".
  - The finding validator rejects a narrative carrying a file name with a
    document's extension, and the worker repairs it once with the name it
    used.

  The third live run (142 s, 19k prompt tokens on the report run, down from
  25k) had none of them: no file name, no currency, no "response" or
  "register", and each condition states what was found. One leak remained:
  a criteria section quoted the register's title, "branch-cash-policy —
  requirements", which is derived from the file name. The criterion now
  carries the source document's name instead (`source`). That run drafted
  two findings, not three, because its checklist put "witness" in the actor
  field and the harness, matching on the requirement's wording, answered that
  item "Yes"; the harness now matches on both.

  The fourth live run (134 s; 25k prompt tokens on the report run, three
  drafts again) confirmed both: three exceptions, three findings, no support
  issues, and every criteria section reads "the branch cash policy
  requires…". No file name, currency, "response" or "register" in any
  narrative. One small habit is left: a criteria section opened "Page 1 of
  the branch cash policy requires", a citation detail report prose does not
  need. The scope reads "The work addressed all 14 supplied policy
  requirements, with auditor answers recorded during fieldwork. This
  constitutes coverage of those requirements", and the conclusion is limited
  to the requirements assessed, with no contradiction of the opening this
  time.
- **The memorandum and the report's introduction** have no engagement brief
  to work from and say so ("the audited entity and branches are not
  identified"). That is honest, and a real engagement would supply one.

### Step 5 result: a gap assessment (6 December 2026)

The path, in `tests/test_step5_gap_assessment.py`: a regulation and two
policies → **gap assessment** (`POST /registers/assessments`: the register
made from the regulation's requirements, its coverage column filled against
the policies) → the register declared the engagement's only criteria →
**bring the report up to date**. Once on the scripted model, which runs in
the suite, and once on the configured model (`gpt6.1-sol-2`) by hand
(`STEP5_LIVE=1`, the test's own workspace under its temporary data root).

Before, a requirement the policies did not cover lowered the criterion to
not met, and so the rating band, but raised no observation and no finding:
the report's rating could fall for a reason it never stated. Decided: a gap is
reported as a finding.

- **A standing verdict is a result.** A coverage cell of not found or partly
  covered raises an observation in the roll-up, as a checklist "No" does,
  under the same `answer:<register>/<item>/<column>` reference, with
  `classification: "design_gap"` (`rcm_execution.DESIGN_GAP_CLASSIFICATION`).
  Only a verdict that stands raises one (`requirement_registers.cell_stands`):
  the auditor's, or the model's against the target documents and the
  requirement's wording as they are now. A stale verdict raises nothing, and
  its observation resolves; `answer_observations_current`, and so the
  roll-up's readiness, read the same standing (`standing_exceptions`).
  `resolve_answer` reaches gap columns, and the material a finding hashes
  carries the verdict's rationale and gap but not its basis, which is the
  standing rather than the content.
- **The draft is told it is design.** `adapters._finding_gap_material` reads
  the verdict as a design-coverage procedure over the named policies: the
  policies by name, the rationale, the gap, and up to four cited passages of
  400 characters. Its scope limitation says operation was not tested. The
  finding prompt's design-gap paragraph: write the condition as what the
  policies require or do not, never say the requirement was not met in
  practice or that a record was affected, and recommend amending the policy
  and then testing it. The criterion's source is the regulation, by name.
- **The report counts it as design, not as answers.** `report._answered` had
  counted any filled result cell, so a regulation assessed by the model read
  as "answered during fieldwork". It now counts answer columns only
  (`requirement_registers.answered_in_fieldwork`), and requirements with a
  standing coverage verdict are counted apart
  (`assessed_for_design`: `requirements_assessed_against_policies_for_design_only`
  in the opening's coverage and the conclusion's requirements). Both prompts
  say a design assessment is not operating evidence, and the fallback reads
  "a design assessment of 3 of 3 requirements against the policies named".

The scripted run: the assessment's three model calls, then the report run
with none spent on assessing again and nothing about a matrix; one design gap
(exit plan testing), one finding standing on it with no test and no support
issue, confirmed by the auto-mode run and carried in the report. Unit tests in
`tests/test_register_answer_findings.py`: a stale model verdict raises
nothing, a current one raises a design gap that resolves when the requirement
is reworded, and the auditor's verdict stands whatever the targets.

**The live run.** A one-page outsourcing and cloud regulation of ten
numbered requirements, against an outsourcing policy and a cloud onboarding
SOP written to leave known gaps: Board review every two years where the
regulation says annually, incidents reported "promptly" where it says within
24 hours, service levels reviewed annually where it says quarterly, no
supervisory notification, and exit plans with no testing.

- **It ran.** Both runs completed with no warnings: the assessment in 41 s
  (ten mapping calls, 20k prompt tokens), the report run in 136 s (57k). No
  matrix, cycle or test was drafted.
- **The verdicts are right.** Three requirements covered (due diligence,
  assurance report, exit plan), the supervisory notification not found, and
  six partly covered — the five gaps planted, and one stricter reading: the
  regulation puts the outsourcing register on senior management and the
  policy on the Vendor Management Office. Exit-plan testing came out partly
  covered rather than not found, since the plans themselves are required.
- **Seven design gaps, seven findings,** each standing on its verdict with no
  test and no support issue, confirmed by the auto-mode run and carried in
  the report. Consolidation grouped none, which is right: each is a different
  clause.
- **The findings read as design.** Every condition says what the policies
  require or do not, quotes the policy where it says something close ("It is
  reviewed by the Board every two years"), and says operation was not
  examined; every recommendation is to amend the policy and then test it in
  operation. None says a control failed or a record was affected, and no
  file name appears.
- **So does the report.** The scope reads "assessed ten requirements against
  documented policies for design only … not testing of controls in
  operation", the limitations say operating effectiveness cannot be
  established, and the conclusion rates the framework Fair, "partially
  adequate in design", limited to policy design.

**What is still wrong:**

All five were fixed after the run; none is re-run live yet.

- **The verdicts reach for operating evidence** (fixed). Three gaps add "no
  records of annual Board review are supplied" or "retain dated exit-plan
  test records" — the requirement's evidence expected, read as something the
  policy must hold — and the findings carried it into conditions and
  recommendations. The gap-assessment prompt
  (`REQUIREMENT_MAPPING_SYSTEM`) now says the reading is of design: never
  judge, ask for or mention records or proof that the requirement was
  carried out, and write about the documents by name, never "the excerpts".
  The finding prompt leaves out anything a gap says about records.
- **"Excerpts" and "page 1"** (fixed). Two conditions said "the excerpts of
  the outsourcing policy did not…", the gap verdicts' own phrase, and every
  criteria section opened "Page 1 of the outsourcing and cloud regulation
  requires…". The regulation's numbered clauses were not taken for headings,
  so every item's section was the outline's fallback, "Page 1". A register
  item no longer takes a "Page N" heading as its section (the page stays in
  its citation), and a finding reads stored items the same way
  (`requirement_registers.section_name`). The finding prompt says to
  attribute the criterion to its document and section, never leading with a
  page. The finding material gives the policies' wording as
  `policy_wording` with no page, and the verdict's `[T1]` marks are taken
  out.
- **Names from file names lost their capitals** (fixed): "cloud onboarding
  sop". A document that states its title on its first line is now called by
  it (`documents.prose_name`): "Cloud Onboarding Standard Operating
  Procedure". The line must read as a title (short, not a sentence,
  capitalised) and share a word with the file name, so a running head such
  as "Confidential" is not taken for one.
- **"Not stated" actors** (fixed). Four actors were "Not stated", which a
  finding could carry as a name. A register item now leaves blank what the
  analysis said the regulation does not state (`requirement_registers.stated`),
  and findings read stored items the same way. The supervisory
  notification's 30 days were not lost: the analysis put them in the
  item's timing ("At least 30 days before entering the arrangement"), which
  findings are given.
- **An observation's summary showed the stored value** (fixed):
  "partly_covered" is now "Partly covered", and a checklist answer reads
  "Response: No". The verdict the finding is given is the label too.

**Re-run after the fixes** (same model, documents and regulation; 182 s in
all, about 20k prompt tokens for the assessment and 58k for the report, no
warnings). The verdicts are the same: three covered, one not found, six
partly covered. No verdict mentions records or excerpts, the four actors
the regulation does not name are blank, no section reads "Page 1", and the
summaries read "Design coverage: Partly covered — …". The seven findings
name the policies by their titles ("the Outsourcing Policy", "the Cloud
Onboarding Standard Operating Procedure"). Every criteria section opens "The
Regulation on Outsourcing and Cloud Services requires…", and none says
excerpt, page or record. The recommendations still ask for "documented
results" of a review, which is design. The verdicts named the documents by
their intake slugs ("the outsourcing-policy", "cloud-onboarding-sop"): the
retrieval candidates the gap assessment reads carried the slug as their
title. They now carry `documents.prose_name`, and a register made from a
document is titled the same way; not re-run live.

**The design-only limitations** (fixed, and re-run live below). The report's
scope limitations listed "operating evidence was not supplied",
"transaction populations… were not supplied", the entity's name and period,
and a missing methodology, over a scope that already said it assessed design
only. Nothing was recorded against a test, so the opening wrote its
limitations from what the context lacked. What a design assessment leaves
open is now recorded once, beside the limitations tests record: "10
requirements were assessed against the policies for design only: whether
they are met in operation was not tested" (`report._design_only_limitation`,
counting requirements read in the policies and neither answered nor tested,
`requirements_design_only`). The opening, the conclusion and the
deterministic draft all receive it. The opening's prompt now says to
disclose only what `scope_limitations` holds: a blank field in the context
is not a limitation of the work, evidence the scope never called for is not
missing, and an empty list is the one bullet "No scope limitations were
recorded." That also stops the conclusion saying none were reported under
an opening that lists several, where nothing was recorded.

**Third live run** (same model and documents; 182 s, about 20k prompt tokens
for the assessment and 58k for the report, no warnings). The verdicts are
the same, three covered, one not found and six partly covered, and they now
name the documents as the findings do: "The Outsourcing Policy requires…",
"The Cloud Onboarding Standard Operating Procedure requires…". None mentions
records or excerpts. The report's scope limitations are the one bullet: "All
10 requirements were assessed for design only; the review cannot conclude
whether they were met in operation or whether the related controls operated
effectively." The scope says the work compared the regulation with the
policy and the procedure for design, and that operating effectiveness was
not tested. The introduction still says the entity's name and the period
were not stated, which they were not, and the conclusion repeats that no
period was established: true, and now said as a fact about the planning
basis rather than as a limitation of the work. The rating is Fair, as before,
and the seven findings carry no file name, excerpt or page.

### A risk with no control is a finding (6 December 2026)

The matrix is a requirements register too: each row says a risk is to be
controlled, and its control is the entity's answer. Where the planning basis
shows none, the drafter writes "No control identified" — the matrix template
already says such a gap "is a finding, not a row" — and nothing read it. Read
only, across the three shipped engagements 30 of 84 drafted rows said it
(expenses 13 of 28, procurement 8 of 31, treasury 9 of 25), and none had an
observation or a finding. Worse, their tests look for the risk itself, since
there is no control to test, and a row whose tests found nothing rolled up
*effective*: a control that does not exist, concluded as working.

Now:

- **The marker is the control's text** (`app/control_gaps.py`): "No control
  identified" and a few exact aliases ("None", "No controls", "Nil", …),
  after case and punctuation. A compensating control described after it is a
  control; a blank control is unknown, not absent, and raises nothing. This
  departs from the design's `control_status` field: a field would have
  changed every stored row's material hash, and the text already says it in
  the drafter's form, an imported workbook's, or the auditor's.
- **The row concludes `no_control`**, the RCM's own word, mapped to not met.
  Its tests cannot make it effective.
- **The roll-up raises the gap** as an observation keyed
  `control_gap:<row id>`, under the row's criterion, its evidence an anchor
  of kind `control_gap` hashed over the risk, its rating and the objective a
  control would have to meet. Testing the row or signing it off is not a
  change to the gap; writing a control resolves it, and so does removing the
  row. `results.rolled_up` is missing until the stored gaps match the matrix.
- **One finding per row.** The row's test exceptions are the risk occurring,
  not a control failing, so they are `covered_by` the gap and expand no
  finding of their own; the gap's finding cites them. The drafter is given
  the procedure (identifying a control over the risk, in the documents read,
  design only, confirmed by walkthrough), the result (the risk, its rating,
  the control objective, the documents read, how many tests completed on the
  risk and what each flagged), and the first flagged rows. Three shapes
  follow: the risk was not tested, it was tested and not seen, or it
  occurred. Severity comes from the risk rating, lower only where completed
  tests saw nothing. The finding never calls a control failed or
  ineffective; it recommends designing and implementing one, then testing
  it.
- **The report counts them apart**: "N tests over M controls, K risks with no
  control identified", and the opening and conclusion are told a no-control
  row is a design gap, not a control tested.
- **The matrix pages** show the conclusion as "No control", a hatched danger
  bar on the cycle map and a chip on the status lanes, counted as adverse.

Built and tested scripted (`tests/test_rcm_control_gap_findings.py`, a run
naming the row drafting its finding in one model turn); not run live. One
case found on the way: a row made by hand gets a default attribute whose
requirement is the control text, so "No control identified" would have been
the objective; such a requirement is skipped and the risk stands in.

### Step 4 in chunks: files define the graph

| # | Chunk | Built |
|---|---|---|
| 4a | **The generic file layer, and projections.** Every kind declares its file mode. `engagement_files.py` groups index entries into files, so `file:<id>` reaches any file through `get_artifact`, `list_artifacts` and `/files`. `test_engagement_files` holds every listed record to exactly one file | Yes |
| 4a′ | **The workspace database, and native files.** `workspace.json` became `workspace.sqlite` behind one accessor (`workspace_manifest.py`), migrated on open with the JSON kept as `workspace.legacy.json`. It uses DELETE journal mode, so a commit moves the file the projection cache signs. The `files` table and its content files commit with the revision. Free files, EDA memos and requirement registers are native. The artifact index is cached in memory (`projection_cache`), keyed by every file's signature rather than the revision: Document Test hydration reads files written outside the revision, and a cache stored inside `workspace.sqlite` would invalidate itself | Yes |
| 4b | **Needs and producers, declared** (`file_types.py`) | Yes |
| 4c | **The `criteria` interface, RCM first:** the interface, readers on it, typed refs through the API and the Findings page, and the roll-up per criterion | Yes |
| 4d | **Requirement registers as the second provider:** the kind with its workbook import and export, gap assessment filling a coverage column (the old requirement mappings migrated into registers on load), and the register page | Yes |
| 4e | **"Make file X current"**, the criteria-source declaration, and the record's phases from file kinds | Yes |
| 4f | **The RCM native, and several of them:** further matrices as native files; drafted matrices with their own cycle, rulesets and units; scope; revision and change assessment per matrix | Yes |

**Left over from step 4:**

- No "make current" button anywhere in the UI; the record's rows still request
  outcomes.
- The home card's phases (`engagement_progress`) do not come from the file
  graph.
- ~~`tests.specified` reads "0 RCM rows need…" as missing on an engagement
  without a matrix~~: fixed for an engagement that declared its criteria and
  no matrix among them (`_shared.matrix_unused`), where `tests.specified` and
  `tests.promoted_from_analysis` are satisfied with nothing to do and are not
  scheduled. An undeclared engagement with no matrix still reads as one
  part-way to drafting it. Stages with nothing to do elsewhere still run and
  say so.
- `GRAPH_MISFITS` and `PRODUCES_MISMATCHES` are recorded, not resolved.
- The memorandum itself still takes every memo; only drafting a scoped matrix
  narrows it.

### Step 6 in chunks: the agent over the layers

The steering loop could bring a file current, but most of its 39 actions
assumed an RCM. It could not link a test to anything but a row, name a
register, or find out how to run a skill. Step 6 closes that, and is started
before step 5: an agent that can drive a register-only engagement is the
stronger proof that the framework is general.

| # | Chunk | Status |
|---|---|---|
| 6a | **The agent's vocabulary.** Refs, test links and skill runs that are not RCM-shaped | Built |
| 6b | **Register and matrix actions.** Create a register; add items and columns; set a cell, leaving the auditor's cells alone. Create a matrix, move rows, and set the criteria-source declaration. All through `run_action`, since every top-level tool definition is paid for on each turn | Built |
| 6c | **Files the agent writes.** Create and revise free files, stamped as the run's work and drafts until signed off | Built ([6c](#6c-built)) |
| 6d | **The second spike run.** A second model, each request three times, chains of three or more dependent steps, and requests on a register-only engagement. Bills the provider, so it is run by hand | Done ([result](#step-6d-result-5-december-2026), [fixes and re-run](#step-6d-fixes-and-re-run-5-december-2026), [targeted runs](#a-targeted-run-does-only-the-work-about-its-targets-5-december-2026)) |

**6a built (5 December 2026).**

- **The refs the loop is offered are derived.** The `target_refs` description
  on `plan_outcomes` and `run_outcomes` lists every ref kind some registered
  outcome accepts (`loop_tools.accepted_ref_forms`, from `accepts_refs`), so
  `requirement_register:<id>` and `skill:<name>` now appear, and a kind no
  outcome reads is never suggested.
- **A test links to any criterion.** `link_test_to_criterion` replaces
  `link_test_to_rcm_row`. It takes a `criterion_ref`: `rcm:<id>` (or a bare
  row id), or `requirement:<register>/<item>`; an empty ref unlinks. The
  stores apply the rule a finding follows: a row is stored as `rcm_id`, any
  other criterion as `criterion_ref`. A criterion that is not there fails the
  action with its own label.
- **A gap assessment fills the register its ref names.**
  `documents.requirements_registered` and `documents.requirements_mapped`
  accepted a `requirement_register:` ref and then ignored it, assessing the
  first regulation in scope instead. The register now comes from
  `register_id` (the page's run context), else the ref; naming two is
  refused.
- **A skill runs as its record says.** This needed no new tool: `skills.ran`
  was already an outcome the loop could run. The loop's prompt now says a
  skill is run, not produced, and that its record's `run_with` gives the
  outcome and refs. The prompt also says what criteria are and how to link a
  test to one.

Tested in `tests/test_loop_vocabulary.py`, with the loop driven by a scripted
model. Not yet tried on a real model.

**6b built (5 December 2026).** Ten registered actions, reached through
`describe_action` and `run_action`, none a top-level tool:

- **Registers.** `create_requirement_register` (with items, and columns or
  the default Response column), `add_requirement_items` (all or nothing),
  `edit_requirement_item` (the requirement fields only),
  `remove_requirement_item` (destructive) and `add_register_column`. The
  register is the action's target, so the precondition, receipt and
  `undo_action` work as they do for any artifact.
- **Cells.** `set_register_cell` names its column by id or title and records
  the answer as the model's. It refuses a cell the auditor answered, and a
  gap-assessment column, which only `documents.requirements_mapped` fills.
- **Matrices.** `create_rcm_matrix` (drafted or not, with a scope),
  `edit_rcm_matrix` (not the default, which is changed on the planning page),
  `move_rcm_rows`, and `create_rcm_row` with a `file_id`. A new register's or
  matrix's id is allocated before it runs, so a retried action recognises
  what it made.
- **The criteria declaration.** `set_criteria_sources` names the criteria
  files the findings and report draw on; an empty list returns to every file
  that holds criteria.

Every write is stamped as the run's. The stores stamp whoever is editing,
and an agent thread has no editor, so each action restamps what it wrote
(`artifact_provenance.authored_by_run` for what it creates,
`edited_by_run` for what it changes). Tested in
`tests/test_loop_register_actions.py`, scripted as 6a was; not yet tried on
a real model.

<a id="6c-built"></a>**6c built (5 December 2026).** What the auditor asks the
agent to write that no artifact of its own kind holds — a note, a summary, a
request list — is a Markdown free file.

- **A Markdown content type.** `free_files` takes `markdown` beside `json` and
  `table`. The content is the text, stored as a real `.md` under
  `Files/Working files/` (the store chooses folder and extension by content
  type, so skill outputs stay `.json` under `Files/Skill outputs/`), because a
  file a person can open without the app is why native content is a file.
- **Two actions, through `run_action`.** `create_file` (title, content,
  `output_kind`, `input_refs`) stamps the run as its author and its
  `input_refs` as its parents with their hashes, so a file written from a
  register reads as stale once the register moves. `revise_file` replaces the
  content, the title or both against the `sha1` the agent read. For one
  passage, `edit_document_text` now targets `file:<id>` too, and
  `search_work_product` and `read_document` read a Markdown file; a file's
  headings are its own, so the template's fixed-headings rule does not apply.
  A skill's JSON or table output is never rewritten as text.
- **A draft until a person signs it off.** The state is derived, never stored:
  no sign-off is `draft`; a sign-off whose `content_sha1` is the content's is
  `signed_off`; one that is not is `changed_since_sign_off`, whoever moved it.
  No action signs off. `POST /files/<id>/sign-off` (refused with 409 when a
  `sha1` is given and the file has moved since) and `DELETE` to withdraw are
  the person's; `PATCH /files/<id>` with `content` and `sha1` is a person's
  edit. The sign-off is outside the material projection, so signing off never
  stales what was derived from the file, and a skill re-run keeps it, so the
  same answer again stays signed off. The index status leads with the state
  (`draft · note`), so `statuses: ["draft"]` lists what awaits the auditor,
  and `get_artifact` shows `review`.
- **The prompt.** One bullet: write such things as a file, say it awaits the
  auditor.

This was the sign-off shape 1e meant ("the content hash at review"), for one
kind; 1e has since read the other four the same way, and the folder view (1g)
is where a free file is read and signed off. Tested in `tests/test_loop_file_actions.py`,
scripted; not yet tried on a real model.

**6d prepared (5 December 2026), run the same day** (see the
[result](#step-6d-result-5-december-2026)). The step 0 requests name
rows and findings that no longer exist (procurement has since been redrafted
to its matrix, with no tests), so 6d has its own set,
`backend/scripts/loop_spike/requests_6d.json`: 20 requests over three
engagements, each with what a right answer does.

- **procurement** (memorandum and matrix, no tests): the step 0 kinds again
  (targeted generation, a data question, a memo edit, a matrix merge, a change
  assessment, ambiguous, impossible, bad target, the force guard), plus three
  chains of three: create a matrix, move two rows into it and write their
  tests; write a row's tests, run them and report each one's exceptions; and
  assess a document, revise the matrix only if the assessment says so, and
  name the rows that changed.
- **expenses** (tests written, none run): run one row's tests, roll up and
  draft findings (four steps); a read; and a 6a/6b chain that creates a
  checklist, links a test to one of its requirements and declares the
  checklist and the matrix as the criteria.
- **procurement-register**, the register-only engagement: procurement with its
  matrix, cycle and rules taken out, the SOP's already-extracted requirements
  made a register (21 items, one Response column) and declared the only
  criteria. Requests read it, add a column, answer a requirement from the data,
  write, link and run a test against a requirement, and remove a requirement.

`setup.py` builds the scratch root from `Workspaces/` (reading only), and
`harness.py` now takes `--requests`, `--repeat` and `--jobs` (each slot in its
own data root). `LOOP_SPIKE_FAKE=1` answers from the test suite's scripted
model; a dry run on it reset, ran and recorded every engagement cleanly.

Run it with the second model as:

```bash
AGENT_PROVIDER=openrouter AGENT_MODEL=deepseek/deepseek-v4.1-flash-1017 LLM_TOOLS_API=chat \
  LOOP_SPIKE_DIR=<scratch> python backend/scripts/loop_spike/harness.py \
  --requests requests_6d.json --repeat 3 --jobs 3
```

`LLM_TOOLS_API=chat` because `.env` sends tool requests to `/responses` for
the step 0 model. Without the two `AGENT_` variables the run uses the step 0
model (`gpt6.1-sol-2` on the Azure endpoint configured in the `lmstudio`
provider slot), which is the baseline to compare
against.

Found while writing the requests: `fieldwork.executed` accepts only `rcm:`
refs, so in a register-only engagement a test is run with the `run_data_test`
action, one at a time. G04 shows whether the loop finds that.

### Alongside

- **The quick fixes** from [tool-loop-evaluation.md](tool-loop-evaluation.md)
  stay valid: the criteria resolver, the test-generation validator coercions
  and the reference-table exemption. They sit in built-in capabilities that
  survived the restructuring unchanged.
- **Fill the knowledge-pack slot.** No framework is needed.
- **A backend Word writer and connectors** arrive with the skills that need
  them.

**The proof point is step 5.** If a branch-visit checklist audit runs end to
end without touching a code path that knows about the RCM, the framework is
general. If it does not, step 2 is not finished.

## Open questions

- **Findings across sources.** When a findings register draws on an RCM and
  five checklists, is a finding tied to one source's item, or can it span items
  from several (the same weakness at three branches)? Consolidation already
  merges exceptions; whether it merges across sources is open.
- **One report or several.** Can one engagement issue a report per instance (a
  letter per branch) as well as one overall, and is that two report files with
  different needs?
- **File-type versioning.** What happens to files in flight when a kind's
  contract changes, such as a new required column or a widened `criteria`
  interface? The likely answer is to pin the contract version on the file and
  migrate on request, as frozen document schemas behave.
- **Who may change a starter file set or a kind's templates**: any auditor, or
  an owner per firm? And how are changes reviewed in multi-user mode?
- **Offline fieldwork.** Branch visits often happen without a connection. Does
  checklist fieldwork need an offline client, or is upload-afterwards enough?
- **Skill sharing between firms or teams**, and whether skills can depend on
  other skills.
